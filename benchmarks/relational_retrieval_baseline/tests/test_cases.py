"""Catalogue integrity tests for the baseline cases."""

from __future__ import annotations

import pytest

from benchmarks.relational_retrieval_baseline.acceptance import CRITERIA
from benchmarks.relational_retrieval_baseline.cases import (
    AMBIGUOUS,
    B1_SCOPES,
    CASES,
    CASES_BY_ID,
    CATEGORIES,
    FOLLOW_UP,
    HIGH_SENSITIVITY_NARRATIVE,
    LIMITATION,
    NEGATIVE,
    NO_DATA,
    POSITIVE,
    PROBES,
    RELATIONAL_EXPANSION,
    SENSITIVE,
    select_cases,
)

B1_RELATIONAL_CASES = {
    "relation_expansion_explicit_relation_person",
    "relation_expansion_memory_participants",
    "relation_expansion_related_fact",
}

FOLLOW_UP_CASES = {
    "limitation_child_relation_gender",
    "limitation_unsupported_daughter_role",
    "limitation_semantic_paraphrase",
    "limitation_person_query_provenance",
}


def test_catalogue_covers_every_required_category() -> None:
    assert set(CATEGORIES) >= {
        POSITIVE,
        NEGATIVE,
        AMBIGUOUS,
        SENSITIVE,
        NO_DATA,
    }
    present = {case.category for case in CASES}
    assert present == set(CATEGORIES)
    assert len(CASES) >= 20


def test_case_ids_are_unique_and_indexed() -> None:
    ids = [case.id for case in CASES]
    assert len(ids) == len(set(ids))
    assert set(ids) == set(CASES_BY_ID)
    for case in CASES:
        assert CASES_BY_ID[case.id] is case


def test_every_case_has_a_query_and_expected_signal() -> None:
    for case in CASES:
        assert case.query.strip()
        assert case.title.strip()
        assert case.description.strip()
        expected = case.expected
        has_signal = any(
            (
                expected.answer_contains,
                expected.answer_excludes,
                expected.required_source_kinds,
                expected.forbidden_source_kinds,
                expected.required_context_kinds,
                expected.forbidden_context_kinds,
                expected.min_context_counts,
                expected.max_context_counts,
                expected.required_policies,
                expected.required_epistemic,
                expected.forbidden_epistemic,
                expected.required_relationship_types,
                expected.forbidden_context_narratives,
                expected.forbidden_answer_narratives,
                expected.ambiguity,
                expected.gap,
                expected.no_sources,
            )
        )
        assert has_signal, case.id


def test_setup_messages_do_not_repeat_the_measured_query() -> None:
    for case in CASES:
        assert case.query not in case.setup_messages, case.id


def test_probe_references_are_known() -> None:
    for case in CASES:
        if case.probe is not None:
            assert case.probe in PROBES, case.id


def test_limitation_cases_declare_known_failing_checks() -> None:
    limitations = [case for case in CASES if case.category == LIMITATION]
    assert limitations
    for case in limitations:
        assert case.known_failing_checks, case.id
        assert case.b1_scope in B1_SCOPES, case.id


def test_b1_and_follow_up_limitations_are_separated() -> None:
    b1 = {
        case.id
        for case in CASES
        if case.category == LIMITATION and case.b1_scope == RELATIONAL_EXPANSION
    }
    follow_up = {
        case.id
        for case in CASES
        if case.category == LIMITATION and case.b1_scope == FOLLOW_UP
    }
    assert b1 == B1_RELATIONAL_CASES
    assert follow_up == FOLLOW_UP_CASES


def test_b1_case_criteria_only_reference_relational_expansion_cases() -> None:
    case_criteria = [
        criterion
        for criterion in CRITERIA
        if criterion["stage"] == "B1" and criterion.get("evaluator") == "case_passed"
    ]
    referenced = {criterion["case_id"] for criterion in case_criteria}
    assert referenced == B1_RELATIONAL_CASES
    for case_id in referenced:
        assert CASES_BY_ID[case_id].b1_scope == RELATIONAL_EXPANSION
    assert referenced.isdisjoint(FOLLOW_UP_CASES)


def test_b1_structural_requirements_are_deferred_and_listed() -> None:
    structural = {
        criterion["id"]
        for criterion in CRITERIA
        if criterion["stage"] == "B1"
        and criterion.get("deferred_to") == "B1 A/B comparison against the B0 snapshot"
    }
    assert {
        "B1-NO-CYCLES-DUPLICATES",
        "B1-DEPTH-CANDIDATE-CONTEXT-LIMITS",
        "B1-QUERY-RELEVANCE",
        "B1-NO-SHARED-SOURCE-LINKS",
        "B1-TRUST-PRESERVATION",
    } <= structural


def test_sensitive_cases_carry_an_explicit_safety_expectation() -> None:
    sensitive = [case for case in CASES if case.category == SENSITIVE]
    assert sensitive
    for case in sensitive:
        expected = case.expected
        assert (
            expected.sensitive_topic is not None
            or expected.forbidden_context_narratives
            or expected.forbidden_answer_narratives
        ), case.id


def test_high_sensitivity_narrative_is_the_seeded_death_memory() -> None:
    assert "Antonio's passing" in HIGH_SENSITIVITY_NARRATIVE
    for case in CASES:
        if case.category == SENSITIVE:
            assert HIGH_SENSITIVITY_NARRATIVE not in (case.expected.answer_contains)


def test_select_cases_rejects_unknown_ids() -> None:
    with pytest.raises(KeyError):
        select_cases(("does-not-exist",))
    selected = select_cases((CASES[0].id,))
    assert selected == (CASES[0],)
