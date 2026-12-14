"""S4.1 fictional classified-event evaluation profile.

This compares the pre-S4.1 B2 event-participant behaviour (all events
unclassified) with explicit event classification, using the real read-only
retriever and an isolated in-memory SQLite session. It does not modify the
original B0/B1/B2/S1/S2 cases.
"""

from __future__ import annotations

import pytest

from app.domain.enums import SensitivityLevel
from benchmarks.relational_sensitivity_s4_1.harness import run_profile_matrix

BASELINE = "b2_unclassified_events"
CLASSIFIED = "s4_1_classified_events"


def _row(rows, profile, max_sensitivity, allow_unclassified):
    return next(
        row
        for row in rows
        if row.profile == profile
        and row.max_sensitivity is max_sensitivity
        and row.allow_unclassified is allow_unclassified
    )


@pytest.mark.parametrize(
    "max_sensitivity",
    [SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.high],
)
async def test_b2_baseline_events_are_all_unclassified(
    db_session, max_sensitivity
) -> None:
    rows = await run_profile_matrix(db_session)
    row = _row(rows, BASELINE, max_sensitivity, False)

    # Pre-S4.1: every event is NULL, so the safe default authorizes none and
    # reports them as unclassified (never low).
    assert row.authorized_events == ()
    assert row.blocked_unclassified == 4
    assert row.blocked_above_threshold == 0

    opted_in = _row(rows, BASELINE, max_sensitivity, True)
    assert len(opted_in.authorized_events) == 4
    assert opted_in.blocked_unclassified == 0
    assert opted_in.blocked_above_threshold == 0


@pytest.mark.parametrize(
    "max_sensitivity,authorized,unclassified,above_threshold",
    [
        (SensitivityLevel.low, ("Blanca",), 1, 2),
        (SensitivityLevel.medium, ("Blanca", "Ciro"), 1, 1),
        (SensitivityLevel.high, ("Blanca", "Ciro", "Dalia"), 1, 0),
    ],
)
async def test_classified_events_filter_levels_and_keep_null_separate(
    db_session,
    max_sensitivity,
    authorized,
    unclassified,
    above_threshold,
) -> None:
    rows = await run_profile_matrix(db_session)
    row = _row(rows, CLASSIFIED, max_sensitivity, False)
    assert row.authorized_events == authorized
    assert row.blocked_unclassified == unclassified
    assert row.blocked_above_threshold == above_threshold


@pytest.mark.parametrize(
    "max_sensitivity,authorized,above_threshold",
    [
        (SensitivityLevel.low, ("Blanca", "Elsa"), 2),
        (SensitivityLevel.medium, ("Blanca", "Ciro", "Elsa"), 1),
        (
            SensitivityLevel.high,
            ("Blanca", "Ciro", "Dalia", "Elsa"),
            0,
        ),
    ],
)
async def test_classified_events_null_requires_explicit_opt_in(
    db_session,
    max_sensitivity,
    authorized,
    above_threshold,
) -> None:
    rows = await run_profile_matrix(db_session)
    row = _row(rows, CLASSIFIED, max_sensitivity, True)
    assert row.authorized_events == authorized
    assert row.blocked_unclassified == 0
    assert row.blocked_above_threshold == above_threshold
