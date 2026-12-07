"""The evaluation runner end to end on the dev split, with mock providers.

Structure only: files, run record, row counts, metric ranges, and review rows
that match the answers. No score thresholds: mock vectors carry no meaning.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.evaluation import run as eval_run
from app.evaluation.run import MODES, EvaluationError, RunConfig, run_evaluation
from app.providers.embeddings import MockEmbeddingProvider
from app.providers.llm import MockLLMProvider
from tests.conftest import DATASETS_DIR

pytestmark = pytest.mark.db

PUBLIC = frozenset({"public"})
CONFIG = RunConfig(
    split="dev", modes=MODES, top_k=5, candidates=20, max_distance=0.8, scopes=PUBLIC
)
GIT = ("0123456789abcdef0123456789abcdef01234567", False)


def _squash(value: str) -> str:
    return " ".join(value.split())


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_dev_run_writes_a_complete_record(ingested: AsyncEngine, tmp_path: Path) -> None:
    output = await run_evaluation(
        ingested,
        MockEmbeddingProvider(),
        MockLLMProvider(),
        CONFIG,
        datasets_dir=DATASETS_DIR,
        out_root=tmp_path,
        git=GIT,
    )
    files = {p.name for p in output.directory.iterdir()}
    assert files == {"manifest.json", "cases.jsonl", "summary.json", "review.jsonl"}
    assert output.directory.name.endswith("-0123456")

    manifest = json.loads((output.directory / "manifest.json").read_text())
    case_file = DATASETS_DIR / "evaluation" / "dev.jsonl"
    assert manifest["git_commit"] == GIT[0] and manifest["git_dirty"] is False
    assert manifest["case_file"] == "datasets/evaluation/dev.jsonl"
    assert manifest["case_file_sha256"] == hashlib.sha256(case_file.read_bytes()).hexdigest()
    corpus = DATASETS_DIR / "corpus" / "manifest.json"
    assert manifest["corpus_manifest_sha256"] == hashlib.sha256(corpus.read_bytes()).hexdigest()
    assert manifest["index"] and all(
        i["embedding_model"] == "mock-hash-v1" for i in manifest["index"]
    )
    assert manifest["embedding_model"] == "mock-hash-v1" and manifest["embedding_dim"] == 1024
    assert manifest["llm_model"] == "mock-extractive-v1"
    assert manifest["drafting_prompt_sha256"] is None
    assert manifest["retrieval"] == {
        "modes": list(MODES),
        "top_k": 5,
        "candidates": 20,
        "max_distance": 0.8,
        "access_scopes": ["public"],
    }
    assert manifest["providers"] == "mock" and "not a quality result" in manifest["note"]

    cases = _jsonl(output.directory / "cases.jsonl")
    n_cases = manifest["cases"]
    assert n_cases >= 10
    assert len(cases) == n_cases * len(MODES)
    for row in cases:
        assert len(row["retrieved"]) <= 5
        assert row["answer"] is not None
        if row["kind"] == "answerable":
            assert 0.0 <= row["recall_at_k"] <= 1.0
            assert 0.0 <= row["reciprocal_rank_at_k"] <= 1.0
        else:
            assert row["recall_at_k"] is None

    summary = json.loads((output.directory / "summary.json").read_text())
    assert set(summary) == set(MODES)
    for entry in summary.values():
        assert entry["cases"] == n_cases
        assert entry["answers"]["abstention_accuracy"] is not None

    review = _jsonl(output.directory / "review.jsonl")
    expected = sum(r["answer"]["citations"] for r in cases)
    assert len(review) == expected
    assert expected > 0  # the mock answers at least one case with citations
    for item in review:
        assert item["supported"] is None
        assert item["passage"]
        assert _squash(item["claim"]) in _squash(item["passage"])  # the mock quotes verbatim

    lines = eval_run.summary_lines(output)
    assert any("not a quality result" in line for line in lines)


async def test_retrieval_only_run_skips_answers(ingested: AsyncEngine, tmp_path: Path) -> None:
    config = RunConfig(
        split="dev",
        modes=("lexical",),
        top_k=3,
        candidates=20,
        max_distance=0.8,
        scopes=PUBLIC,
        answers=False,
    )
    output = await run_evaluation(
        ingested,
        MockEmbeddingProvider(),
        MockLLMProvider(),
        config,
        datasets_dir=DATASETS_DIR,
        out_root=tmp_path,
        git=GIT,
    )
    assert output.manifest["llm_model"] is None
    assert all(r["answer"] is None for r in _jsonl(output.directory / "cases.jsonl"))
    assert (output.directory / "review.jsonl").read_text() == ""
    assert output.summary["lexical"]["answers"] is None


async def test_refuses_an_empty_index(seeded: AsyncEngine, tmp_path: Path) -> None:
    async with seeded.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM chunk_sets")) == 0
    with pytest.raises(EvaluationError, match="nothing is indexed"):
        await run_evaluation(
            seeded,
            MockEmbeddingProvider(),
            MockLLMProvider(),
            CONFIG,
            datasets_dir=DATASETS_DIR,
            out_root=tmp_path,
            git=GIT,
        )
    assert os.listdir(tmp_path) == []
