"""Cross-scope access (ADR 006): a restricted document never reaches a caller
without its scope, through any channel, the answer API, or a guessed source id.

The fixture adds one restricted document to a copy of the corpus. Its text is
written so that, without the scope filter, it would be the best match for the
queries below in every channel.
"""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import ConfigError
from app.ingest import ingest
from app.providers.embeddings import MockEmbeddingProvider
from app.rag.retrieval import lexical_search, retrieve, vector_search
from app.seed import load_manifest, seed
from tests.conftest import DATASETS_DIR, ClientFactory, make_settings

pytestmark = pytest.mark.db

V1 = MockEmbeddingProvider()
PUBLIC = frozenset({"public"})
BOTH = frozenset({"public", "restricted-ops"})
RESTRICTED_KEY = "fixture-restricted-vault"
QUESTION = "How often do we rotate the PAYMENT_VAULT_TOKEN for the payment service?"
RESTRICTED_DOC = """\
# Payment vault rotation

Rotate the PAYMENT_VAULT_TOKEN for the payment service every 30 days. The
break-glass passphrase is held by the payment on-call lead.

## Steps

Run the vault rotation job, then confirm that the payment service reloads the
PAYMENT_VAULT_TOKEN without dropping orders.
"""


def _datasets_with_restricted_doc(tmp_path: Path) -> Path:
    datasets = tmp_path / "datasets"
    shutil.copytree(DATASETS_DIR / "corpus", datasets / "corpus")
    (datasets / "corpus" / "otel-demo" / "restricted-vault.md").write_text(
        RESTRICTED_DOC, encoding="utf-8"
    )
    manifest_path = datasets / "corpus" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["documents"].append(
        {
            **manifest["documents"][0],
            "source_key": RESTRICTED_KEY,
            "title": "Payment vault rotation",
            "kind": "runbook",
            "service": "payment",
            "local_path": "datasets/corpus/otel-demo/restricted-vault.md",
            "access_scope": "restricted-ops",
        }
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return datasets


@pytest.fixture
async def scoped(seeded: AsyncEngine, tmp_path: Path) -> AsyncEngine:
    datasets = _datasets_with_restricted_doc(tmp_path)
    await seed(seeded, datasets)
    report = await ingest(seeded, datasets, V1)
    assert report.status == "succeeded"
    return seeded


async def _restricted_chunks(engine: AsyncEngine) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT c.id, c.text FROM document_chunks c "
                "JOIN chunk_sets s ON s.id = c.chunk_set_id "
                "JOIN documents d ON d.id = s.document_id "
                "WHERE s.is_active AND d.source_key = :key ORDER BY c.index"
            ),
            {"key": RESTRICTED_KEY},
        )
        return [dict(r._mapping) for r in rows]


def _keys(results: list[Any]) -> set[str]:
    return {r.source_key for r in results}


# --- Retrieval channels ---------------------------------------------------------


async def test_vector_channel_hides_restricted_chunks(scoped: AsyncEngine) -> None:
    target = (await _restricted_chunks(scoped))[0]
    # The exact text has distance 0: without the filter it would rank first.
    hidden = await vector_search(
        scoped, V1, target["text"], top_k=50, max_distance=2.0, scopes=PUBLIC
    )
    assert hidden and RESTRICTED_KEY not in _keys(hidden)
    visible = await vector_search(
        scoped, V1, target["text"], top_k=5, max_distance=2.0, scopes=BOTH
    )
    assert visible[0].chunk_id == target["id"]


async def test_lexical_channel_hides_restricted_chunks(scoped: AsyncEngine) -> None:
    hidden = await lexical_search(scoped, QUESTION, top_k=200, scopes=PUBLIC)
    assert hidden and RESTRICTED_KEY not in _keys(hidden)
    visible = await lexical_search(scoped, QUESTION, top_k=1, scopes=BOTH)
    assert visible[0].source_key == RESTRICTED_KEY


async def test_filter_applies_before_ranking(scoped: AsyncEngine) -> None:
    # top_k=1: if the filter ran after ranking, the restricted best match would
    # be cut and nothing would remain.
    results = await lexical_search(scoped, QUESTION, top_k=1, scopes=PUBLIC)
    assert len(results) == 1 and results[0].source_key != RESTRICTED_KEY


async def test_hybrid_hides_restricted_chunks(scoped: AsyncEngine) -> None:
    target = (await _restricted_chunks(scoped))[0]
    for query in (QUESTION, target["text"]):
        hidden = await retrieve(
            scoped, V1, query, top_k=20, max_distance=2.0, candidates=50, scopes=PUBLIC
        )
        assert RESTRICTED_KEY not in _keys(hidden)
        visible = await retrieve(
            scoped, V1, query, top_k=5, max_distance=0.8, candidates=50, scopes=BOTH
        )
        assert visible[0].source_key == RESTRICTED_KEY


async def test_no_scopes_means_no_results(scoped: AsyncEngine) -> None:
    none: frozenset[str] = frozenset()
    assert await vector_search(scoped, V1, QUESTION, top_k=5, max_distance=2.0, scopes=none) == []
    assert await lexical_search(scoped, QUESTION, top_k=5, scopes=none) == []
    assert (
        await retrieve(scoped, V1, QUESTION, top_k=5, max_distance=2.0, candidates=20, scopes=none)
        == []
    )


# --- API ------------------------------------------------------------------------


async def _client(make_client: ClientFactory, database: str, scopes: str) -> AsyncClient:
    return await make_client(make_settings(database, access_scopes=scopes))


async def test_guessed_source_id_is_indistinguishable_from_unknown(
    scoped: AsyncEngine, migrated_database: str, make_client: ClientFactory
) -> None:
    chunk_id = (await _restricted_chunks(scoped))[0]["id"]
    public = await _client(make_client, migrated_database, "public")
    restricted = await public.get(f"/api/sources/{chunk_id}")
    unknown = await public.get(f"/api/sources/{uuid.uuid4()}")
    assert restricted.status_code == unknown.status_code == 404
    assert restricted.json() == unknown.json()

    allowed = await _client(make_client, migrated_database, "public,restricted-ops")
    response = await allowed.get(f"/api/sources/{chunk_id}")
    assert response.status_code == 200
    assert response.json()["document"]["source_key"] == RESTRICTED_KEY


async def test_ask_never_retrieves_or_cites_restricted_documents(
    scoped: AsyncEngine, migrated_database: str, make_client: ClientFactory
) -> None:
    public = await _client(make_client, migrated_database, "public")
    response = await public.post("/api/ask", json={"question": QUESTION})
    assert response.status_code == 200
    body = response.json()
    assert RESTRICTED_KEY not in {r["source_key"] for r in body["retrieved"]}
    cited = {c["source_key"] for claim in body["claims"] for c in claim["citations"]}
    assert RESTRICTED_KEY not in cited
    assert "passphrase" not in json.dumps(body)

    allowed = await _client(make_client, migrated_database, "public,restricted-ops")
    body = (await allowed.post("/api/ask", json={"question": QUESTION})).json()
    assert RESTRICTED_KEY in {r["source_key"] for r in body["retrieved"]}


# --- Data and configuration ------------------------------------------------------


async def test_existing_documents_default_to_public(scoped: AsyncEngine) -> None:
    async with scoped.connect() as conn:
        result = await conn.execute(text("SELECT source_key, access_scope FROM documents"))
        rows: dict[str, str] = {key: scope for key, scope in result.all()}
    assert rows.pop(RESTRICTED_KEY) == "restricted-ops"
    assert set(rows.values()) == {"public"}


async def test_database_rejects_malformed_scopes(scoped: AsyncEngine) -> None:
    with pytest.raises(IntegrityError):
        async with scoped.begin() as conn:
            await conn.execute(text("UPDATE documents SET access_scope = 'Not A Scope'"))


def test_manifest_rejects_malformed_scope(tmp_path: Path) -> None:
    datasets = _datasets_with_restricted_doc(tmp_path)
    path = datasets / "corpus" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["documents"][-1]["access_scope"] = "Restricted Ops"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid access scope"):
        load_manifest(datasets)


@pytest.mark.parametrize("value", ["", " , ", "Public", "ops team"])
def test_settings_reject_bad_access_scopes(value: str) -> None:
    with pytest.raises(ConfigError, match="ACCESS_SCOPES"):
        make_settings("postgresql+asyncpg://u:p@h/db_test", access_scopes=value)


def test_settings_parse_access_scopes() -> None:
    settings = make_settings(
        "postgresql+asyncpg://u:p@h/db_test", access_scopes="public, restricted-ops"
    )
    assert settings.allowed_scopes == BOTH
