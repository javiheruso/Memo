"""S1 fictional classified-relationship evaluation profile.

This compares the pre-S1 B2 lab behaviour (all relationships unclassified) with
the new explicit classification, using the real read-only retriever and an
isolated in-memory SQLite session. It does not modify the original B0/B1/B2
cases.
"""

from __future__ import annotations

import pytest

from app.domain.enums import SensitivityLevel
from benchmarks.relational_sensitivity_s1.harness import run_profile_matrix

BASELINE = "b2_unclassified_baseline"
CLASSIFIED = "s1_classified"


@pytest.mark.parametrize(
    "max_sensitivity",
    [SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.high],
)
async def test_b2_baseline_relationships_are_all_unclassified(
    db_session, max_sensitivity
) -> None:
    rows = await run_profile_matrix(db_session)
    row = next(
        row
        for row in rows
        if row.profile == BASELINE
        and row.max_sensitivity is max_sensitivity
        and row.allow_unclassified is False
    )
    # The pre-S1 situation: every relationship is NULL, so the safe default
    # authorizes none of them and reports them as unclassified (never low).
    assert row.authorized == ()
    assert row.blocked_unclassified == 6
    assert row.blocked_above_threshold == 0

    opted_in = next(
        row
        for row in rows
        if row.profile == BASELINE
        and row.max_sensitivity is max_sensitivity
        and row.allow_unclassified is True
    )
    assert len(opted_in.authorized) == 6
    assert opted_in.blocked_unclassified == 0


@pytest.mark.parametrize(
    "max_sensitivity,authorized,unclassified,above_threshold",
    [
        (SensitivityLevel.low, ("Bruno", "Fabio"), 2, 2),
        (SensitivityLevel.medium, ("Bruno", "Carla", "Fabio"), 2, 1),
        (SensitivityLevel.high, ("Bruno", "Carla", "Diego", "Fabio"), 2, 0),
    ],
)
async def test_classified_profile_filters_levels_and_keeps_null_separate(
    db_session, max_sensitivity, authorized, unclassified, above_threshold
) -> None:
    rows = await run_profile_matrix(db_session)
    row = next(
        row
        for row in rows
        if row.profile == CLASSIFIED
        and row.max_sensitivity is max_sensitivity
        and row.allow_unclassified is False
    )
    assert row.authorized == authorized
    assert row.blocked_unclassified == unclassified
    assert row.blocked_above_threshold == above_threshold


@pytest.mark.parametrize(
    "max_sensitivity,expected_count,above_threshold",
    [
        (SensitivityLevel.low, 4, 2),
        (SensitivityLevel.medium, 5, 1),
        (SensitivityLevel.high, 6, 0),
    ],
)
async def test_classified_profile_null_rows_require_explicit_opt_in(
    db_session, max_sensitivity, expected_count, above_threshold
) -> None:
    rows = await run_profile_matrix(db_session)
    row = next(
        row
        for row in rows
        if row.profile == CLASSIFIED
        and row.max_sensitivity is max_sensitivity
        and row.allow_unclassified is True
    )
    assert len(row.authorized) == expected_count
    assert "Elena" in row.authorized
    assert "Gala" in row.authorized
    assert row.blocked_unclassified == 0
    assert row.blocked_above_threshold == above_threshold
