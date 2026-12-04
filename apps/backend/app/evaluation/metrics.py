"""Retrieval and answer metrics for the evaluation runner (docs/evaluation.md).

Relevance is document-level: cases label ``relevant_source_keys``, not chunks,
so a retrieved chunk counts as relevant when its document is one of them.
Retrieval metrics apply only to cases that have relevant sources (answerable
cases); callers skip the rest.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence


def recall_at_k(retrieved_keys: Sequence[str], relevant: Iterable[str], k: int) -> float:
    """Fraction of relevant documents with at least one chunk in the top k."""
    wanted = set(relevant)
    if not wanted:
        raise ValueError("recall needs at least one relevant source")
    found = wanted.intersection(retrieved_keys[:k])
    return len(found) / len(wanted)


def reciprocal_rank_at_k(retrieved_keys: Sequence[str], relevant: Iterable[str], k: int) -> float:
    """1 / rank of the first chunk from a relevant document in the top k, else 0."""
    wanted = set(relevant)
    if not wanted:
        raise ValueError("reciprocal rank needs at least one relevant source")
    for rank, key in enumerate(retrieved_keys[:k], start=1):
        if key in wanted:
            return 1.0 / rank
    return 0.0


def mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile (no interpolation); None for no values."""
    if not 0 < pct <= 100:
        raise ValueError("pct must be in (0, 100]")
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]
