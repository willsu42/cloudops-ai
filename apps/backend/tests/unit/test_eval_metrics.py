"""Metric definitions for the evaluation runner (document-level relevance)."""

from __future__ import annotations

from typing import Any

import pytest

from app.evaluation.metrics import mean, percentile, recall_at_k, reciprocal_rank_at_k
from app.evaluation.run import summarize


@pytest.mark.parametrize(
    ("keys", "relevant", "k", "expected"),
    [
        (["a", "b", "c"], ["a"], 5, 1.0),
        (["x", "y", "a"], ["a", "b"], 5, 0.5),
        (["x", "a", "a", "a"], ["a", "b"], 5, 0.5),  # duplicates of one document count once
        (["x", "y", "z", "w", "v", "a"], ["a"], 5, 0.0),  # beyond k
        ([], ["a"], 5, 0.0),
    ],
)
def test_recall_at_k(keys: list[str], relevant: list[str], k: int, expected: float) -> None:
    assert recall_at_k(keys, relevant, k) == expected


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["a", "x"], 1.0),
        (["x", "y", "a"], 1 / 3),
        (["x", "b", "a"], 0.5),  # first relevant document wins
        (["x", "y", "z", "w", "v", "a"], 0.0),
        ([], 0.0),
    ],
)
def test_reciprocal_rank_at_k(keys: list[str], expected: float) -> None:
    assert reciprocal_rank_at_k(keys, ["a", "b"], 5) == pytest.approx(expected)


def test_metrics_need_relevant_sources() -> None:
    with pytest.raises(ValueError):
        recall_at_k(["a"], [], 5)
    with pytest.raises(ValueError):
        reciprocal_rank_at_k(["a"], [], 5)


def test_mean_and_percentile() -> None:
    assert mean([]) is None
    assert mean([1.0, 2.0]) == 1.5
    assert percentile([], 50) is None
    values = [float(v) for v in range(1, 11)]
    assert percentile(values, 50) == 5.0
    assert percentile(values, 95) == 10.0
    assert percentile([7.0], 95) == 7.0
    with pytest.raises(ValueError):
        percentile(values, 0)


def _row(mode: str, recall: float | None, abstained: bool, should_abstain: bool) -> dict[str, Any]:
    return {
        "mode": mode,
        "should_abstain": should_abstain,
        "recall_at_k": recall,
        "reciprocal_rank_at_k": recall,
        "retrieved": [] if recall is None else [{"rank": 1}],
        "retrieval_ms": 1.0,
        "answer": {
            "abstained": abstained,
            "abstention_correct": abstained == should_abstain,
            "claims": 0 if abstained else 1,
            "citations": 0 if abstained else 2,
            "citations_to_relevant": 0 if abstained else 1,
            "answer_ms": 2.0,
        },
    }


def test_summary_scores_answerable_cases_and_abstention() -> None:
    rows = [
        _row("hybrid", 1.0, abstained=False, should_abstain=False),
        _row("hybrid", 0.0, abstained=True, should_abstain=False),
        _row("hybrid", None, abstained=False, should_abstain=True),
    ]
    entry = summarize(rows, ["hybrid"])["hybrid"]
    assert entry["cases"] == 3 and entry["scored_cases"] == 2
    assert entry["recall_at_k"] == 0.5
    assert entry["empty_retrievals"] == 1
    answers = entry["answers"]
    assert answers["abstention_accuracy"] == pytest.approx(1 / 3)
    assert answers["abstained_on_answerable"] == 1
    assert answers["answered_should_abstain"] == 1
    assert answers["citations"] == 4
    assert answers["citations_to_relevant_fraction"] == 0.5
