"""S2 fictional classified fact-and-relationship evaluation profile.

This compares three profiles over the same fictional family: the pre-S1/S2
``b2_original`` state (everything unclassified), the ``s1_classified_relations``
state (relationships classified, facts unclassified) and the
``s2_classified_relations_facts`` state (both classified). It uses the real
read-only retriever and an isolated in-memory SQLite session. The original
B0/B1/B2 cases are not modified.
"""

from __future__ import annotations

import pytest

from app.domain.enums import SensitivityLevel
from app.relational.retriever import BlockReason
from benchmarks.relational_sensitivity_s2.cases import OBJECTIVE_EXPECTED_FACT
from benchmarks.relational_sensitivity_s2.harness import run_profile_matrix

B2_ORIGINAL = "b2_original"
S1_RELATIONS = "s1_classified_relations"
S2_CLASSIFIED = "s2_classified_relations_facts"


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
async def test_b2_original_requires_opt_in_for_relations_and_objective(
    db_session, max_sensitivity
) -> None:
    rows = await run_profile_matrix(db_session)
    row = _row(rows, B2_ORIGINAL, max_sensitivity, False)

    # The pre-S1/S2 situation: every relationship and fact is NULL, so the safe
    # default authorizes nothing and reports the relationships as unclassified.
    assert row.authorized_relations == ()
    assert row.blocked_unclassified == 4
    assert row.blocked_above_threshold == 0
    assert row.objective_authorized is False
    assert row.objective_fact is None
    assert row.objective_sensitivity is None
    assert row.objective_resolution == "blocked"

    opted_in = _row(rows, B2_ORIGINAL, max_sensitivity, True)
    assert len(opted_in.authorized_relations) == 4
    assert opted_in.objective_authorized is True
    assert opted_in.objective_fact == OBJECTIVE_EXPECTED_FACT
    # Unclassified never becomes low, even when explicitly opted in.
    assert opted_in.objective_sensitivity is None
    assert opted_in.objective_classified is False


@pytest.mark.parametrize(
    "max_sensitivity,authorized,unclassified,above_threshold",
    [
        (SensitivityLevel.low, ("Lucia",), 1, 2),
        (SensitivityLevel.medium, ("Lucia", "Nora"), 1, 1),
        (SensitivityLevel.high, ("Lucia", "Nora", "Tomas"), 1, 0),
    ],
)
async def test_s1_relations_are_filtered_but_facts_stay_unclassified(
    db_session, max_sensitivity, authorized, unclassified, above_threshold
) -> None:
    rows = await run_profile_matrix(db_session)
    row = _row(rows, S1_RELATIONS, max_sensitivity, False)

    assert row.authorized_relations == authorized
    assert row.blocked_unclassified == unclassified
    assert row.blocked_above_threshold == above_threshold

    # The objective is still blocked because the required fact is NULL; the
    # diagnostic profile keeps the relationship's ``low`` plus the unclassified
    # fact, never collapsing to ``None`` and never claiming fully classified.
    assert row.objective_authorized is False
    assert row.objective_fact == OBJECTIVE_EXPECTED_FACT
    assert row.objective_sensitivity is SensitivityLevel.low
    assert row.objective_classified is False
    assert BlockReason.unclassified_sensitivity in row.objective_blocked_reasons

    opted_in = _row(rows, S1_RELATIONS, max_sensitivity, True)
    assert opted_in.objective_authorized is True
    assert opted_in.objective_fact == OBJECTIVE_EXPECTED_FACT
    assert opted_in.objective_sensitivity is SensitivityLevel.low
    assert opted_in.objective_classified is False


@pytest.mark.parametrize(
    "max_sensitivity,authorized",
    [
        (SensitivityLevel.low, ("Lucia",)),
        (SensitivityLevel.medium, ("Lucia", "Nora")),
        (SensitivityLevel.high, ("Lucia", "Nora", "Tomas")),
    ],
)
async def test_s2_classified_objective_is_authorized_without_opt_in(
    db_session, max_sensitivity, authorized
) -> None:
    rows = await run_profile_matrix(db_session)
    row = _row(rows, S2_CLASSIFIED, max_sensitivity, False)

    # Relationships are filtered exactly as in S1...
    assert row.authorized_relations == authorized
    # ...but the classified fact now lets the objective resolve under the safe
    # default, with a fully classified path.
    assert row.objective_authorized is True
    assert row.objective_fact == OBJECTIVE_EXPECTED_FACT
    assert row.objective_sensitivity is SensitivityLevel.low
    assert row.objective_classified is True
    assert row.objective_resolution == "resolved"
