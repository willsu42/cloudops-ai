"""Identifier extraction for the lexical channel's exact-phrase priority."""

from __future__ import annotations

import pytest

from app.rag.retrieval import MAX_IDENTIFIERS, identifiers_in


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("What is SHIPPING_ADDR?", ["shipping_addr"]),
        ("db_pool_timeout and DB_POOL_TIMEOUT", ["db_pool_timeout"]),
        (
            "ENVOY_PORT vs NEXT_PUBLIC_OTEL_SERVICE_NAME",
            ["envoy_port", "next_public_otel_service_name"],
        ),
        ("plain words only", []),
        ("_leading and trailing_ underscores", []),
        ("snake_case_2 counts", ["snake_case_2"]),
    ],
)
def test_identifiers_in(query: str, expected: list[str]) -> None:
    assert identifiers_in(query) == expected


def test_identifier_count_is_capped() -> None:
    query = " ".join(f"KEY_{i}" for i in range(MAX_IDENTIFIERS + 3))
    assert len(identifiers_in(query)) == MAX_IDENTIFIERS
