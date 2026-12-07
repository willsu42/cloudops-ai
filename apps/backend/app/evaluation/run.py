"""Evaluation runner: retrieval metrics, answer checks, timing, and a run record.

    python -m app.evaluation.run [--split dev] [--modes vector,lexical,hybrid]

Runs every case of one split through each retrieval mode and, unless
``--no-answers``, through drafting and grounding on that mode's passages. It
writes four files to ``results/eval/<UTC time>-<commit>/``:

- ``manifest.json``: what was run (commit, dataset and corpus hashes, index,
  models, prompt hash, retrieval settings, times).
- ``cases.jsonl``: one row per (case, mode) with ranks, metrics and timings.
- ``summary.json``: per-mode means and timing percentiles.
- ``review.jsonl``: one row per (claim, citation) with the cited passage and an
  empty ``supported`` field for a human reviewer.

With mock providers the numbers say nothing about quality: mock vectors carry
no meaning and the mock model only quotes. The manifest records this.
See docs/evaluation.md.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import REPO_ROOT, ConfigError, load_settings
from app.core.logging import configure_logging
from app.db.models import ChunkSet
from app.db.session import create_engine
from app.evaluation.cases import EvaluationCase, Split, load_cases
from app.evaluation.metrics import mean, percentile, recall_at_k, reciprocal_rank_at_k
from app.providers.bedrock import SYSTEM_PROMPT, BedrockLLMProvider
from app.providers.embeddings import (
    EmbeddingError,
    EmbeddingProvider,
    MockEmbeddingProvider,
    get_embedding_provider,
)
from app.providers.llm import LLMError, LLMProvider, MockLLMProvider, get_llm_provider
from app.rag.answer import Answer, answer_from_retrieved
from app.rag.retrieval import (
    RetrievalError,
    RetrievedChunk,
    lexical_search,
    retrieve,
    vector_search,
)

Mode = Literal["vector", "lexical", "hybrid"]
MODES: tuple[Mode, ...] = get_args(Mode)
MOCK_NOTE = "mock providers: not a quality result"


class EvaluationError(RuntimeError):
    """The run cannot produce meaningful output (e.g. nothing is indexed)."""


@dataclass(frozen=True)
class RunConfig:
    split: Split
    modes: tuple[Mode, ...]
    top_k: int
    candidates: int
    max_distance: float
    scopes: frozenset[str]
    answers: bool = True


@dataclass(frozen=True)
class RunOutput:
    directory: Path
    manifest: dict[str, Any]
    summary: dict[str, Any]


# --- Run record -------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_state(repo_root: Path = REPO_ROOT) -> tuple[str, bool | None]:
    """(commit, dirty) from the working tree, or ("unknown", None) without git."""
    git = shutil.which("git")
    if git is None:
        return "unknown", None

    def _git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed git arguments, no user input
            [git, *args], cwd=repo_root, capture_output=True, text=True, check=True
        ).stdout

    try:
        commit = _git("rev-parse", "HEAD").strip()
        status = _git("status", "--porcelain")
    except (OSError, subprocess.CalledProcessError):
        return "unknown", None
    return commit, bool(status.strip())


async def active_index(engine: AsyncEngine) -> list[dict[str, Any]]:
    """Active chunk sets grouped by (embedding model, chunker version)."""
    stmt = (
        select(ChunkSet.embedding_model, ChunkSet.chunker_version, func.count())
        .where(ChunkSet.is_active)
        .group_by(ChunkSet.embedding_model, ChunkSet.chunker_version)
        .order_by(ChunkSet.embedding_model, ChunkSet.chunker_version)
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    return [
        {"embedding_model": model, "chunker_version": chunker, "documents": count}
        for model, chunker, count in rows
    ]


def _prompt_sha256(llm: LLMProvider) -> str | None:
    if isinstance(llm, BedrockLLMProvider):
        return hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()
    return None  # the mock uses no prompt


def _is_mock(embeddings: EmbeddingProvider, llm: LLMProvider) -> bool:
    return isinstance(embeddings, MockEmbeddingProvider) or isinstance(llm, MockLLMProvider)


# --- Per-case work --------------------------------------------------------------


def _searcher(
    mode: Mode, engine: AsyncEngine, embeddings: EmbeddingProvider, config: RunConfig
) -> Callable[[str], Awaitable[list[RetrievedChunk]]]:
    async def search(question: str) -> list[RetrievedChunk]:
        if mode == "vector":
            return await vector_search(
                engine,
                embeddings,
                question,
                top_k=config.top_k,
                max_distance=config.max_distance,
                scopes=config.scopes,
            )
        if mode == "lexical":
            return await lexical_search(engine, question, top_k=config.top_k, scopes=config.scopes)
        return await retrieve(
            engine,
            embeddings,
            question,
            top_k=config.top_k,
            max_distance=config.max_distance,
            candidates=config.candidates,
            scopes=config.scopes,
        )

    return search


def _answer_row(case: EvaluationCase, answer: Answer, elapsed_ms: float) -> dict[str, Any]:
    cited = [c.source_key for claim in answer.claims for c in claim.citations]
    relevant = set(case.relevant_source_keys)
    return {
        "abstained": answer.abstained,
        "abstention_correct": answer.abstained == case.should_abstain,
        "claims": len(answer.claims),
        "citations": len(cited),
        "citations_to_relevant": sum(1 for key in cited if key in relevant),
        "limitations": list(answer.limitations),
        "llm_model": answer.llm_model,
        "answer_ms": round(elapsed_ms, 2),
    }


def _review_rows(
    run_id: str, mode: Mode, case: EvaluationCase, answer: Answer
) -> list[dict[str, Any]]:
    passages = {c.chunk_id: c for c in answer.retrieved}
    rows = []
    for index, claim in enumerate(answer.claims):
        for citation in claim.citations:
            passage = passages[citation.chunk_id]
            rows.append(
                {
                    "run_id": run_id,
                    "mode": mode,
                    "case_id": case.case_id,
                    "question": case.question,
                    "claim_index": index,
                    "claim": claim.text,
                    "label": citation.label,
                    "chunk_id": str(citation.chunk_id),
                    "source_key": citation.source_key,
                    "relevant_source": citation.source_key in case.relevant_source_keys,
                    "heading_path": list(citation.heading_path),
                    "start_line": citation.start_line,
                    "end_line": citation.end_line,
                    "passage": passage.text,
                    "supported": None,  # reviewer: true / false / "partial"
                    "reviewer_notes": "",
                }
            )
    return rows


async def _run_case(
    case: EvaluationCase,
    mode: Mode,
    search: Callable[[str], Awaitable[list[RetrievedChunk]]],
    llm: LLMProvider,
    embeddings: EmbeddingProvider,
    config: RunConfig,
    run_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    started = time.perf_counter()
    retrieved = await search(case.question)
    retrieval_ms = (time.perf_counter() - started) * 1000
    keys = [c.source_key for c in retrieved]
    scored = bool(case.relevant_source_keys)
    row: dict[str, Any] = {
        "case_id": case.case_id,
        "mode": mode,
        "kind": case.kind,
        "should_abstain": case.should_abstain,
        "relevant_source_keys": case.relevant_source_keys,
        "retrieved": [
            {
                "rank": rank,
                "chunk_id": str(c.chunk_id),
                "source_key": c.source_key,
                "heading_path": list(c.heading_path),
                "score": c.score,
                "vector_distance": c.vector_distance,
                "lexical_score": c.lexical_score,
            }
            for rank, c in enumerate(retrieved, start=1)
        ],
        "recall_at_k": recall_at_k(keys, case.relevant_source_keys, config.top_k)
        if scored
        else None,
        "reciprocal_rank_at_k": reciprocal_rank_at_k(keys, case.relevant_source_keys, config.top_k)
        if scored
        else None,
        "retrieval_ms": round(retrieval_ms, 2),
        "answer": None,
    }
    review: list[dict[str, Any]] = []
    if config.answers:
        started = time.perf_counter()
        answer = await answer_from_retrieved(
            llm, case.question, retrieved, embedding_model=embeddings.model_id
        )
        row["answer"] = _answer_row(case, answer, (time.perf_counter() - started) * 1000)
        review = _review_rows(run_id, mode, case, answer)
    return row, review


# --- Summary --------------------------------------------------------------------


def _ms(values: list[float]) -> dict[str, float | None]:
    return {"p50": percentile(values, 50), "p95": percentile(values, 95)}


def summarize(rows: Sequence[dict[str, Any]], modes: Sequence[Mode]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for mode in modes:
        mine = [r for r in rows if r["mode"] == mode]
        scored = [r for r in mine if r["recall_at_k"] is not None]
        entry: dict[str, Any] = {
            "cases": len(mine),
            "scored_cases": len(scored),
            "recall_at_k": mean([r["recall_at_k"] for r in scored]),
            "mrr_at_k": mean([r["reciprocal_rank_at_k"] for r in scored]),
            "empty_retrievals": sum(1 for r in mine if not r["retrieved"]),
            "retrieval_ms": _ms([r["retrieval_ms"] for r in mine]),
            "answers": None,
        }
        answered = [r for r in mine if r["answer"] is not None]
        if answered:
            answers = [r["answer"] for r in answered]
            citations = sum(a["citations"] for a in answers)
            entry["answers"] = {
                "abstention_accuracy": mean([float(a["abstention_correct"]) for a in answers]),
                "abstained_on_answerable": sum(
                    1 for r in answered if r["answer"]["abstained"] and not r["should_abstain"]
                ),
                "answered_should_abstain": sum(
                    1 for r in answered if not r["answer"]["abstained"] and r["should_abstain"]
                ),
                "claims": sum(a["claims"] for a in answers),
                "citations": citations,
                "citations_to_relevant_fraction": (
                    sum(a["citations_to_relevant"] for a in answers) / citations
                    if citations
                    else None
                ),
                "answer_ms": _ms([a["answer_ms"] for a in answers]),
            }
        summary[mode] = entry
    return summary


# --- Run ------------------------------------------------------------------------


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")


async def run_evaluation(
    engine: AsyncEngine,
    embeddings: EmbeddingProvider,
    llm: LLMProvider,
    config: RunConfig,
    *,
    datasets_dir: Path,
    out_root: Path,
    git: tuple[str, bool | None] | None = None,
) -> RunOutput:
    case_file = datasets_dir / "evaluation" / f"{config.split}.jsonl"
    if not case_file.exists():
        raise EvaluationError(f"no {config.split} split: {case_file.name} does not exist")
    cases = [c for c in load_cases(datasets_dir / "evaluation") if c.split == config.split]
    if not cases:
        raise EvaluationError(f"the {config.split} split has no cases")
    index = await active_index(engine)
    if not index:
        raise EvaluationError("nothing is indexed: run `make seed` and `make ingest` first")

    commit, dirty = git if git is not None else git_state()
    started = datetime.now(UTC)
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit[:7]}"
    directory = out_root / run_id
    directory.mkdir(parents=True, exist_ok=False)

    rows: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    for mode in config.modes:
        search = _searcher(mode, engine, embeddings, config)
        for case in cases:
            row, rows_for_review = await _run_case(
                case, mode, search, llm, embeddings, config, run_id
            )
            rows.append(row)
            review.extend(rows_for_review)

    summary = summarize(rows, config.modes)
    mock = _is_mock(embeddings, llm)
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "git_commit": commit,
        "git_dirty": dirty,
        "split": config.split,
        "cases": len(cases),
        "case_file": case_file.relative_to(datasets_dir.parent).as_posix(),
        "case_file_sha256": _sha256(case_file),
        "corpus_manifest_sha256": _sha256(datasets_dir / "corpus" / "manifest.json"),
        "index": index,
        "embedding_model": embeddings.model_id,
        "embedding_dim": embeddings.dim,
        "llm_model": llm.model_id if config.answers else None,
        "drafting_prompt_sha256": _prompt_sha256(llm) if config.answers else None,
        "retrieval": {
            "modes": list(config.modes),
            "top_k": config.top_k,
            "candidates": config.candidates,
            "max_distance": config.max_distance,
            "access_scopes": sorted(config.scopes),
        },
        "answers": config.answers,
        "providers": "mock" if mock else "real",
        "note": MOCK_NOTE if mock else "",
    }
    _write_json(directory / "manifest.json", manifest)
    _write_jsonl(directory / "cases.jsonl", rows)
    _write_json(directory / "summary.json", summary)
    _write_jsonl(directory / "review.jsonl", review)
    return RunOutput(directory, manifest, summary)


def _fmt(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def summary_lines(output: RunOutput) -> list[str]:
    manifest, top_k = output.manifest, output.manifest["retrieval"]["top_k"]
    lines = [f"run {manifest['run_id']} ({manifest['split']}, {manifest['cases']} cases)"]
    if manifest["note"]:
        lines.append(f"NOTE: {manifest['note']}")
    lines.append(
        f"{'mode':<8} {'recall@' + str(top_k):>9} {'mrr@' + str(top_k):>7} "
        f"{'ret p50/p95 ms':>16} {'abst acc':>9} {'cites rel':>10}"
    )
    for mode, entry in output.summary.items():
        answers = entry["answers"] or {}
        ret = entry["retrieval_ms"]
        lines.append(
            f"{mode:<8} {_fmt(entry['recall_at_k']):>9} {_fmt(entry['mrr_at_k']):>7} "
            f"{_fmt(ret['p50'], 1) + '/' + _fmt(ret['p95'], 1):>16} "
            f"{_fmt(answers.get('abstention_accuracy')):>9} "
            f"{_fmt(answers.get('citations_to_relevant_fraction')):>10}"
        )
    lines.append(f"written to {output.directory}")
    return lines


def _modes(value: str) -> tuple[Mode, ...]:
    modes = tuple(m.strip() for m in value.split(",") if m.strip())
    unknown = [m for m in modes if m not in MODES]
    if unknown or not modes:
        raise argparse.ArgumentTypeError(f"modes must be a subset of {','.join(MODES)}")
    return tuple(m for m in MODES if m in modes)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.run")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--modes", type=_modes, default=MODES)
    parser.add_argument("--top-k", type=int)
    parser.add_argument("--candidates", type=int)
    parser.add_argument("--max-distance", type=float)
    parser.add_argument("--no-answers", action="store_true")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results" / "eval")
    return parser.parse_args(argv)


async def _main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc)
        return 2
    configure_logging("WARNING")
    config = RunConfig(
        split=args.split,
        modes=args.modes,
        top_k=args.top_k or settings.retrieval_top_k,
        candidates=args.candidates or settings.retrieval_candidates,
        max_distance=args.max_distance or settings.retrieval_max_distance,
        scopes=settings.allowed_scopes,
        answers=not args.no_answers,
    )
    engine = create_engine(settings, application_name="cloudops-eval")
    try:
        output = await run_evaluation(
            engine,
            get_embedding_provider(settings),
            get_llm_provider(settings),
            config,
            datasets_dir=settings.datasets_dir,
            out_root=args.out,
        )
    except (EvaluationError, RetrievalError, EmbeddingError, LLMError) as exc:
        print(f"evaluation failed: {exc}")
        return 1
    finally:
        await engine.dispose()
    for line in summary_lines(output):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
