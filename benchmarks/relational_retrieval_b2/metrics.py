"""Pure retrieval-level metrics for the B2 lab.

Nothing here touches the database, the network or the application state. The
helpers only transform observed A/B values into stable, JSON-serializable
records and compute descriptive statistics.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any


def percentile(values: Iterable[float], p: float) -> float | None:
    """Linear-interpolation percentile, without external dependencies."""
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[int(rank)]
    return ordered[lower] * (upper - rank) + ordered[upper] * (rank - lower)


def stats(values: Iterable[float]) -> dict[str, Any]:
    ordered = [float(value) for value in values]
    if not ordered:
        return {
            "measured": True,
            "n": 0,
            "mean": None,
            "p50": None,
            "p95": None,
            "min": None,
            "max": None,
        }
    return {
        "measured": True,
        "n": len(ordered),
        "mean": sum(ordered) / len(ordered),
        "p50": percentile(ordered, 50),
        "p95": percentile(ordered, 95),
        "min": min(ordered),
        "max": max(ordered),
    }


def rate(values: Iterable[bool]) -> float | None:
    items = list(values)
    if not items:
        return None
    return sum(1 for item in items if item) / len(items)


def safe_div(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def precision(authorized: Sequence[str], expected: Sequence[str]) -> float | None:
    """Per-case precision, or ``None`` when nothing was authorized.

    A zero denominator is N/A, never a perfect score. This is what keeps an
    empty negative retrieval from being reported as ``1.0`` precision.
    """
    authorized_set = set(authorized)
    if not authorized_set:
        return None
    expected_set = set(expected)
    return len(authorized_set & expected_set) / len(authorized_set)


def coverage(authorized: Sequence[str], expected: Sequence[str]) -> float | None:
    """Per-case recall (coverage), or ``None`` when there is no expectation.

    A positive case that authorized nothing scores ``0.0`` (an abstention is a
    miss), never a silently dropped denominator.
    """
    expected_set = set(expected)
    if not expected_set:
        return None
    return len(set(authorized) & expected_set) / len(expected_set)


def _tally(
    pairs: Sequence[tuple[Sequence[str], Sequence[str]]],
) -> tuple[int, int, int]:
    """Return ``(true_positives, predicted, expected)`` over the pairs."""
    true_positives = 0
    predicted = 0
    expected_total = 0
    for authorized, expected in pairs:
        authorized_set = set(authorized)
        expected_set = set(expected)
        true_positives += len(authorized_set & expected_set)
        predicted += len(authorized_set)
        expected_total += len(expected_set)
    return true_positives, predicted, expected_total


def micro_precision(
    pairs: Sequence[tuple[Sequence[str], Sequence[str]]],
) -> float | None:
    """Micro precision: true positives over every predicted target.

    ``None`` when no target was predicted in any case (N/A denominator).
    """
    true_positives, predicted, _ = _tally(pairs)
    return safe_div(true_positives, predicted)


def micro_recall(
    pairs: Sequence[tuple[Sequence[str], Sequence[str]]],
) -> float | None:
    """Micro recall: true positives over every expected target."""
    true_positives, _, expected_total = _tally(pairs)
    return safe_div(true_positives, expected_total)


def macro_recall(
    pairs: Sequence[tuple[Sequence[str], Sequence[str]]],
) -> float | None:
    """Macro recall: mean per-case recall over positive cases.

    An abstention on a positive case contributes ``0.0``; it is never dropped.
    """
    values = [coverage(authorized, expected) for authorized, expected in pairs]
    defined = [value for value in values if value is not None]
    if not defined:
        return None
    return sum(defined) / len(defined)


def macro_precision(
    pairs: Sequence[tuple[Sequence[str], Sequence[str]]],
) -> tuple[float | None, int]:
    """Macro precision plus the number of documented abstentions.

    Cases where nothing was authorized have an undefined precision and are
    excluded from the mean but reported as abstentions, so a mean of ``1.0`` is
    never shown without its abstention count.
    """
    values = [precision(authorized, expected) for authorized, expected in pairs]
    defined = [value for value in values if value is not None]
    abstentions = len(values) - len(defined)
    mean = sum(defined) / len(defined) if defined else None
    return mean, abstentions


def case_resolution_rate(
    pairs: Sequence[tuple[Sequence[str], Sequence[str]]],
) -> float | None:
    """Share of positive cases whose authorized set equals the expected set."""
    if not pairs:
        return None
    resolved = sum(
        1 for authorized, expected in pairs if set(authorized) == set(expected)
    )
    return resolved / len(pairs)


def irrelevance(authorized: Sequence[str], expected: Sequence[str]) -> int:
    return len(set(authorized) - set(expected))


def evidence_pressure(potential_count: int, authorized_count: int) -> float | None:
    """Examined evidence units per accepted evidence result.

    The unit is one distinct backing record id (``Evidence`` or
    ``FactEvidence``) counted once per report, so fact evidence and supporting
    hops are included without double counting.
    """
    if authorized_count == 0:
        return float(potential_count)
    return potential_count / authorized_count


def path_precision(matches: Sequence[bool]) -> float | None:
    """Real path precision over authorized paths.

    ``matches`` holds one boolean per authorized result, computed from the
    actual ``PathHop`` kind/type/role/origin/target and the evidence ids. It is
    not target precision: the same target reached through the wrong path scores
    ``False``. ``None`` when the case has no authorized result to judge.
    """
    if not matches:
        return None
    return sum(1 for match in matches if match) / len(matches)


def false_positive_rate(
    values: Sequence[bool],
) -> float | None:
    """Share of negative cases in which anything was authorized.

    ``values`` is only supplied for cases whose expected target set is empty, so
    an "empty is correct" case can never inflate retrieval recall/precision.
    """
    if not values:
        return None
    return sum(1 for value in values if value) / len(values)


__all__ = [
    "case_resolution_rate",
    "coverage",
    "evidence_pressure",
    "false_positive_rate",
    "irrelevance",
    "macro_precision",
    "macro_recall",
    "micro_precision",
    "micro_recall",
    "path_precision",
    "percentile",
    "precision",
    "rate",
    "safe_div",
    "stats",
]
