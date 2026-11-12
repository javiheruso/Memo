from __future__ import annotations

from harness.metrics import (
    Candidate,
    aggregate_outcomes,
    calibrate_threshold,
    compute_query_outcome,
)
from harness.types import QueryRecord


def _candidate(memory_id: str, score: float) -> Candidate:
    return Candidate(
        memory_id=memory_id,
        score=score,
        memory_status="consolidated",
        sensitivity_level="low",
    )


def _query(
    query_id: str,
    relevant: list[str],
    *,
    no_target: bool = False,
) -> QueryRecord:
    return QueryRecord(
        id=query_id,
        split="scored",
        category="negative" if no_target else "direct",
        text="query",
        expected_relevant_ids=tuple(relevant),
        no_target=no_target,
    )


def test_threshold_gated_rank_metrics() -> None:
    query = _query("q1", ["a", "c"])
    ranked = [
        _candidate("a", 0.9),
        _candidate("x", 0.8),
        _candidate("c", 0.7),
        _candidate("y", 0.1),
    ]
    outcome = compute_query_outcome(query, ranked, threshold=0.5, limit=3)
    assert outcome.hit_at_1 is True
    assert outcome.hit_at_3 is True
    assert outcome.reciprocal_rank == 1.0
    assert outcome.precision == 2 / 3
    assert outcome.false_positive_items == 1
    assert outcome.predicted_ids == ("a", "x", "c")


def test_below_threshold_candidates_are_not_predictions() -> None:
    query = _query("q1", ["a"])
    ranked = [
        _candidate("a", 0.4),
        _candidate("b", 0.3),
    ]
    outcome = compute_query_outcome(query, ranked, threshold=0.5, limit=3)
    assert outcome.predicted_ids == ()
    assert outcome.hit_at_1 is False
    assert outcome.hit_at_3 is False
    assert outcome.reciprocal_rank == 0.0
    assert outcome.precision == 0.0


def test_no_target_false_positive_is_counted_separately() -> None:
    query = _query("n1", [], no_target=True)
    outcome = compute_query_outcome(
        query, [_candidate("x", 0.9)], threshold=0.5, limit=3
    )
    assert outcome.no_target_false_positive is True
    assert outcome.hit_at_1 is None
    aggregate = aggregate_outcomes([outcome])
    assert aggregate["no_target_false_positive_queries"] == 1
    assert aggregate["no_target_false_positive_rate"] == 1.0


def test_calibration_uses_pair_f1_and_ties_prefer_higher_threshold() -> None:
    query = _query("c1", ["a", "b"])
    calibration = [
        (
            query,
            [
                _candidate("a", 0.9),
                _candidate("b", 0.8),
                _candidate("x", 0.7),
                _candidate("y", 0.6),
            ],
        )
    ]
    assert calibrate_threshold(calibration) == 0.8
