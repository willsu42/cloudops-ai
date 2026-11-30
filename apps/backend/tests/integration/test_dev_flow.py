"""Week 2 end-to-end path: every dev case through ingest, /api/ask, and /api/sources.

Mock providers only. These checks are structural (the path completes, citations
resolve to the stored passage, abstentions carry limitations, labelled
insufficient-evidence cases abstain). They are not a measure of answer quality:
mock vectors carry no meaning and the mock model only quotes.
"""

from __future__ import annotations

import re

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.evaluation.cases import EvaluationCase, load_cases
from tests.conftest import DATASETS_DIR, ClientFactory, make_settings

pytestmark = pytest.mark.db

DEV_CASES = [c for c in load_cases(DATASETS_DIR / "evaluation") if c.split == "dev"]


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


@pytest.fixture
async def client(
    ingested: AsyncEngine, migrated_database: str, make_client: ClientFactory
) -> AsyncClient:
    return await make_client(make_settings(migrated_database))


def test_dev_set_is_large_enough() -> None:
    assert len(DEV_CASES) >= 10
    assert any(c.should_abstain for c in DEV_CASES)


async def test_corpus_is_fully_indexed(ingested: AsyncEngine) -> None:
    async with ingested.connect() as conn:
        active = await conn.scalar(text("SELECT count(*) FROM chunk_sets WHERE is_active"))
    assert active is not None and active >= 12


async def _check_case(client: AsyncClient, case: EvaluationCase) -> bool:
    """Assert the structural guarantees for one case; return whether it answered."""
    response = await client.post("/api/ask", json={"question": case.question})
    assert response.status_code == 200, case.case_id
    body = response.json()

    if case.should_abstain:
        assert body["abstained"] is True, case.case_id
    if body["abstained"]:
        assert body["claims"] == [], case.case_id
        assert body["limitations"], f"{case.case_id}: abstention without a limitation"
        return False

    assert body["claims"], case.case_id
    assert body["limitations"], case.case_id  # the mock always states its own limitation
    retrieved = {r["chunk_id"]: r for r in body["retrieved"]}
    for claim in body["claims"]:
        assert claim["citations"], f"{case.case_id}: uncited claim shown"
        for citation in claim["citations"]:
            assert citation["chunk_id"] in retrieved, case.case_id
            source = await client.get(f"/api/sources/{citation['chunk_id']}")
            assert source.status_code == 200, case.case_id
            passage = source.json()
            assert passage["document"]["source_key"] == citation["source_key"]
            assert passage["heading_path"] == citation["heading_path"]
            assert (passage["start_line"], passage["end_line"]) == (
                citation["start_line"],
                citation["end_line"],
            )
            assert re.fullmatch(r"[0-9a-f]{64}", passage["version"]["content_sha256"])
            assert passage["version"]["source_file_url"].startswith("https://")
            assert _normalize(claim["text"]) in _normalize(passage["text"]), case.case_id
    return True


async def test_every_dev_case_completes_the_path(client: AsyncClient) -> None:
    answered = [await _check_case(client, case) for case in DEV_CASES]
    # The path must be exercised with citations at least once; how many cases the
    # mock answers is not a quality signal.
    assert any(answered)
