"""Smoke test for the Bedrock adapters against a real AWS account.

BILLED: one Titan embedding request and two Claude requests (plus at most one
retry each on a malformed draft). Run on the host, not in Compose, with AWS
credentials from the default chain:

    AWS_PROFILE=cloudops AWS_REGION=us-east-1 make smoke-aws

It needs no database. Passages come from one corpus document, chunked the same
way ingestion does. The checks are structural, not a quality measure:

1. embed: one chunk gives a finite, unit-length vector of the expected size.
2. answer: a dev question with its source passages gives a draft that parses
   and passes ``ground()`` with no invalid citations and no dropped claims.
3. abstain: an insufficient-evidence dev question gives a draft that parses
   and cites no unknown labels. Whether it abstains is printed, not asserted.

Passing is the smoke-test item in docs/rag.md; it does not enable
``PROVIDER_MODE=aws`` by itself.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from botocore.exceptions import BotoCoreError

from app.core.config import REPO_ROOT
from app.db.models import EMBEDDING_DIM
from app.evaluation.cases import EvaluationCase, load_cases
from app.providers.bedrock import DEFAULT_LLM_MODEL, TITAN_EMBED_V2
from app.providers.embeddings import EmbeddingError, EmbeddingProvider
from app.providers.llm import Evidence, LLMError, LLMProvider
from app.rag.chunking import chunk_markdown
from app.rag.citations import INVALID_DRAFT, ground
from app.seed import load_manifest

ANSWER_CASE = "dev-quote-001"
ABSTAIN_CASE = "dev-insufficient-001"
MAX_PASSAGES = 5
NORM_TOLERANCE = 1e-3


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    details: list[str] = field(default_factory=list)


def load_inputs(datasets_dir: Path) -> tuple[list[Evidence], EvaluationCase, EvaluationCase]:
    """Passages for the answerable case, plus both dev cases."""
    cases = {c.case_id: c for c in load_cases(datasets_dir / "evaluation")}
    answer, abstain = cases[ANSWER_CASE], cases[ABSTAIN_CASE]
    docs = {d.source_key: d for d in load_manifest(datasets_dir).documents}
    doc = docs[answer.relevant_source_keys[0]]
    source = (datasets_dir.parent / doc.local_path).read_text(encoding="utf-8")
    chunks = chunk_markdown(source)[:MAX_PASSAGES]
    evidence = [
        Evidence(label=f"S{i}", title=doc.title, heading_path=c.heading_path, text=c.text)
        for i, c in enumerate(chunks, start=1)
    ]
    return evidence, answer, abstain


async def check_embedding(embedder: EmbeddingProvider, text: str) -> CheckResult:
    vectors = await embedder.embed([text])
    if len(vectors) != 1:
        return CheckResult("embed", False, [f"expected 1 vector, got {len(vectors)}"])
    vector = vectors[0]
    problems: list[str] = []
    if len(vector) != EMBEDDING_DIM:
        problems.append(f"dimension {len(vector)}, expected {EMBEDDING_DIM}")
    if not all(math.isfinite(x) for x in vector):
        problems.append("vector has non-finite values")
    else:
        norm = math.sqrt(sum(x * x for x in vector))
        if abs(norm - 1.0) > NORM_TOLERANCE:
            problems.append(f"norm {norm:.4f}, expected 1 (normalize=true)")
    if problems:
        return CheckResult("embed", False, problems)
    return CheckResult(
        "embed", True, [f"{embedder.model_id}: {len(vector)} finite values, unit norm"]
    )


async def check_draft(
    name: str,
    llm: LLMProvider,
    question: str,
    evidence: Sequence[Evidence],
    *,
    require_clean_claims: bool,
) -> CheckResult:
    raw = await llm.draft_answer(question, evidence)
    grounded = ground(raw, {e.label: e for e in evidence})
    details = [f"question: {question}", f"abstained: {grounded.abstained}"]
    details += [f"claim [{', '.join(c.labels)}]: {c.text}" for c in grounded.claims]
    details += [f"limitation: {x}" for x in grounded.limitations]

    problems: list[str] = []
    if INVALID_DRAFT in grounded.limitations:
        problems.append("draft did not parse as the required JSON")
    if grounded.invalid_citations:
        problems.append(f"{grounded.invalid_citations} citation(s) to unknown labels")
    if require_clean_claims and grounded.dropped_claims:
        problems.append(f"{grounded.dropped_claims} claim(s) dropped for missing citations")
    if require_clean_claims and grounded.abstained and not problems:
        details.append("warning: abstained on an answerable question (not a failure here)")
    return CheckResult(name, not problems, problems + details)


async def run_smoke(
    embedder: EmbeddingProvider,
    llm: LLMProvider,
    evidence: Sequence[Evidence],
    answer: EvaluationCase,
    abstain: EvaluationCase,
) -> list[CheckResult]:
    return [
        await check_embedding(embedder, evidence[0].text),
        await check_draft("answer", llm, answer.question, evidence, require_clean_claims=True),
        await check_draft("abstain", llm, abstain.question, evidence, require_clean_claims=False),
    ]


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.smoke_bedrock",
        description="BILLED smoke test of the Bedrock adapters (1 Titan + 2 Claude requests).",
    )
    parser.add_argument("--region", default=os.environ.get("AWS_REGION"))
    parser.add_argument("--embedding-model", default=TITAN_EMBED_V2)
    parser.add_argument("--llm-model", default=DEFAULT_LLM_MODEL)
    return parser.parse_args(argv)


def _hint(message: str) -> str:
    if "Credentials" in message or "Token" in message:
        return " (no usable AWS credentials: run `aws sso login` and set AWS_PROFILE)"
    if "AccessDenied" in message or "HTTP 403" in message:
        return " (check IAM permissions and Bedrock model access in this region)"
    return ""


async def _main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.region:
        print("refused: set AWS_REGION or pass --region (this test makes billed calls)")
        return 2

    from app.providers.bedrock import create_bedrock_providers

    evidence, answer, abstain = load_inputs(REPO_ROOT / "datasets")
    print(f"region {args.region}; embeddings {args.embedding_model}; drafting {args.llm_model}")
    try:
        embedder, llm = create_bedrock_providers(
            region=args.region,
            embedding_model_id=args.embedding_model,
            llm_model_id=args.llm_model,
        )
        results = await run_smoke(embedder, llm, evidence, answer, abstain)
    except (EmbeddingError, LLMError) as exc:
        print(f"FAIL  {exc}{_hint(str(exc))}")
        return 1
    except BotoCoreError as exc:  # e.g. credentials resolved by the SDK client
        name = type(exc).__name__
        print(f"FAIL  {name}{_hint(name)}")
        return 1

    for result in results:
        print(f"{'PASS' if result.passed else 'FAIL'}  {result.name}")
        for line in result.details:
            print(f"      {line}")
    passed = all(r.passed for r in results)
    print("smoke test passed" if passed else "smoke test failed")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
