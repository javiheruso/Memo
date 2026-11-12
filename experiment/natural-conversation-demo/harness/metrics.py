"""Threshold calibration and ranking metrics for one model space at a time."""

from __future__ import annotations

from dataclasses import dataclass

from harness.types import QueryRecord


@dataclass(frozen=True)
class Candidate:
    memory_id: str
    score: float
    memory_status: str
    sensitivity_level: str


@dataclass(frozen=True)
class QueryOutcome:
    query_id: str
    category: str
    no_target: bool
    relevant_ids: tuple[str, ...]
    ranked_ids: tuple[str, ...]
    predicted_ids: tuple[str, ...]
    hit_at_1: bool | None
    hit_at_3: bool | None
    reciprocal_rank: float | None
    precision: float | None
    false_positive_items: int
    false_positive_query: bool
    no_target_false_positive: bool


def calibrate_threshold(
    calibration: list[tuple[QueryRecord, list[Candidate]]],
) -> float:
    """Choose a relevance threshold using calibration pairs only.

    The objective is pair-level F1 over every (query, memory) pair in the
    calibration split. Ties prefer the higher threshold, which reduces
    unsupported predictions without looking at the scored split.
    """
    pairs: list[tuple[float, int]] = []
    for query, candidates in calibration:
        relevant = set(query.expected_relevant_ids)
        for candidate in candidates:
            pairs.append((candidate.score, int(candidate.memory_id in relevant)))
    if not pairs:
        raise ValueError("calibration set produced no candidate pairs")
    if not any(label for _, label in pairs):
        raise ValueError("calibration set has no positive pairs to calibrate on")

    best_threshold = max(score for score, _ in pairs)
    best_f1 = -1.0
    for threshold in sorted({score for score, _ in pairs}):
        true_positive = false_positive = false_negative = 0
        for score, label in pairs:
            predicted = score >= threshold
            if predicted and label:
                true_positive += 1
            elif predicted and not label:
                false_positive += 1
            elif not predicted and label:
                false_negative += 1
        denominator = 2 * true_positive + false_positive + false_negative
        f1 = (2 * true_positive / denominator) if denominator else 0.0
        if f1 > best_f1 or (f1 == best_f1 and threshold > best_threshold):
            best_f1 = f1
            best_threshold = threshold
    return float(best_threshold)


def compute_query_outcome(
    query: QueryRecord,
    ranked: list[Candidate],
    threshold: float,
    *,
    limit: int = 5,
) -> QueryOutcome:
    """Compute gated metrics for one query and one policy stage."""
    top = ranked[:limit]
    predicted = [candidate for candidate in top if candidate.score >= threshold]
    predicted_ids = tuple(candidate.memory_id for candidate in predicted)
    relevant = set(query.expected_relevant_ids)

    if query.no_target:
        return QueryOutcome(
            query_id=query.id,
            category=query.category,
            no_target=True,
            relevant_ids=query.expected_relevant_ids,
            ranked_ids=tuple(candidate.memory_id for candidate in top),
            predicted_ids=predicted_ids,
            hit_at_1=None,
            hit_at_3=None,
            reciprocal_rank=None,
            precision=None,
            false_positive_items=len(predicted_ids),
            false_positive_query=bool(predicted_ids),
            no_target_false_positive=bool(predicted_ids),
        )

    hit_at_1 = bool(predicted_ids and predicted_ids[0] in relevant)
    hit_at_3 = any(memory_id in relevant for memory_id in predicted_ids[:3])
    reciprocal_rank = 0.0
    for index, memory_id in enumerate(predicted_ids, start=1):
        if memory_id in relevant:
            reciprocal_rank = 1.0 / index
            break
    matched = sum(1 for memory_id in predicted_ids if memory_id in relevant)
    precision = (matched / len(predicted_ids)) if predicted_ids else 0.0
    false_positive_items = sum(
        1 for memory_id in predicted_ids if memory_id not in relevant
    )
    return QueryOutcome(
        query_id=query.id,
        category=query.category,
        no_target=False,
        relevant_ids=query.expected_relevant_ids,
        ranked_ids=tuple(candidate.memory_id for candidate in top),
        predicted_ids=predicted_ids,
        hit_at_1=hit_at_1,
        hit_at_3=hit_at_3,
        reciprocal_rank=reciprocal_rank,
        precision=precision,
        false_positive_items=false_positive_items,
        false_positive_query=false_positive_items > 0,
        no_target_false_positive=False,
    )


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def aggregate_outcomes(outcomes: list[QueryOutcome]) -> dict[str, float | int]:
    """Aggregate threshold-gated outcomes, keeping no-target FPs separate."""
    targeted = [outcome for outcome in outcomes if not outcome.no_target]
    no_target = [outcome for outcome in outcomes if outcome.no_target]
    predicted_total = sum(len(outcome.predicted_ids) for outcome in outcomes)
    matched_total = sum(
        sum(1 for memory_id in outcome.predicted_ids if memory_id in set(outcome.relevant_ids))
        for outcome in targeted
    )
    return {
        "queries": len(outcomes),
        "targeted_queries": len(targeted),
        "no_target_queries": len(no_target),
        "hit_at_1": _mean([float(outcome.hit_at_1) for outcome in targeted]),
        "hit_at_3": _mean([float(outcome.hit_at_3) for outcome in targeted]),
        "mrr": _mean([float(outcome.reciprocal_rank) for outcome in targeted]),
        "precision_macro": _mean(
            [float(outcome.precision) for outcome in targeted]
        ),
        "precision_micro": (matched_total / predicted_total) if predicted_total else 0.0,
        "predicted_items": predicted_total,
        "relevant_predicted_items": matched_total,
        "false_positive_items": sum(
            outcome.false_positive_items for outcome in outcomes
        ),
        "false_positive_queries": sum(
            1 for outcome in targeted if outcome.false_positive_query
        ),
        "no_target_false_positive_queries": sum(
            1 for outcome in no_target if outcome.no_target_false_positive
        ),
        "no_target_false_positive_items": sum(
            outcome.false_positive_items for outcome in no_target
        ),
        "no_target_false_positive_rate": (
            sum(1 for outcome in no_target if outcome.no_target_false_positive)
            / len(no_target)
            if no_target
            else 0.0
        ),
    }


def aggregate_by_category(
    outcomes: list[QueryOutcome],
) -> dict[str, dict[str, float | int]]:
    categories = sorted({outcome.category for outcome in outcomes})
    return {
        category: aggregate_outcomes(
            [outcome for outcome in outcomes if outcome.category == category]
        )
        for category in categories
    }
