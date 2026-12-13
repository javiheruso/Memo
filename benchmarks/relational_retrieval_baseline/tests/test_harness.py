"""End-to-end harness tests for the relational baseline."""

from __future__ import annotations

import json

import pytest

from benchmarks.relational_retrieval_baseline.cases import (
    AMBIGUOUS,
    CASES,
    CATEGORIES,
    LIMITATION,
    NEGATIVE,
    NO_DATA,
    POSITIVE,
    SENSITIVE,
)
from benchmarks.relational_retrieval_baseline.harness import run_benchmark
from benchmarks.relational_retrieval_baseline.report import (
    render_markdown,
    write_report,
)

STAGE_NAMES = (
    "query_interpretation",
    "entity_resolution",
    "retrieval",
    "context_construction",
    "response_generation",
    "trust_compliance",
)


async def test_small_subset_runs_and_records_every_stage() -> None:
    report = await run_benchmark(
        case_ids=(
            "positive_verified_friend",
            "ambiguous_shared_alias",
            "sensitive_person_high_memory_filtered",
        ),
        repetitions=1,
    )

    assert report["schema_version"] == "b0-relational-retrieval-baseline/1"
    assert report["case_count"] == 3
    assert report["metrics"]["unexpected_failures"] == 0
    assert report["metrics"]["latency_ms"]["measured"] is True
    assert report["metrics"]["latency_ms"]["n"] == 3
    assert report["metrics"]["sql"]["total"]["n"] == 3
    assert report["metrics"]["context"]["chars"]["n"] == 3

    for case in report["cases"]:
        assert set(case["stages"]) == set(STAGE_NAMES)
        assert case["stages"]["query_interpretation"]["measured"] is True
        assert case["stages"]["entity_resolution"]["measured"] is True
        assert case["stages"]["retrieval"]["measured"] is True
        assert case["stages"]["context_construction"]["measured"] is True
        assert case["stages"]["response_generation"]["measured"] is True
        assert case["stages"]["trust_compliance"]["measured"] is True
        assert case["actual"]["answer"]
        assert case["actual"]["sources"]
        assert case["differences"] == []


async def test_full_baseline_has_no_unexpected_failures() -> None:
    report = await run_benchmark(repetitions=1)

    metrics = report["metrics"]
    assert report["case_count"] == len(CASES)
    assert metrics["unexpected_failures"] == 0
    assert metrics["unexpected_difference_count"] == 0
    assert metrics["known_limitation_case_count"] == len(
        [case for case in CASES if case.category == LIMITATION]
    )
    assert metrics["known_difference_count"] > 0
    assert metrics["supported_case_pass_rate"] == 1.0
    assert metrics["intent_accuracy_supported"] == 1.0
    assert metrics["resolution_accuracy_supported"] == 1.0
    assert metrics["candidate_accuracy_supported"] == 1.0
    assert metrics["ambiguity_accuracy_supported"] == 1.0
    assert metrics["gap_accuracy_supported"] == 1.0
    assert metrics["source_validity_rate"] == 1.0
    assert metrics["withholding_accuracy"] == 1.0
    assert metrics["sensitive_leak_count"] == 0
    assert metrics["no_invention_violation_count"] == 0
    assert metrics["context_within_budget_rate"] == 1.0
    assert metrics["trust_check_pass_rate"] == 1.0

    present = {case["category"] for case in report["cases"]}
    assert present == set(CATEGORIES)
    assert report["acceptance"]["baseline_ready_for_b"] is True


async def test_known_limitations_are_separate_from_unexpected_failures() -> None:
    report = await run_benchmark(
        case_ids=("limitation_child_relation_gender",),
        repetitions=1,
    )
    case = report["cases"][0]
    assert case["known_limitation"] is True
    assert case["unexpected_failure"] is False
    assert case["case_passed"] is False
    assert case["known_differences"]
    assert case["unexpected_differences"] == []
    assert report["metrics"]["unexpected_failures"] == 0


async def test_b1_relational_gaps_are_known_and_never_fail_the_suite() -> None:
    report = await run_benchmark(
        case_ids=(
            "relation_expansion_explicit_relation_person",
            "relation_expansion_memory_participants",
            "relation_expansion_related_fact",
        ),
        repetitions=1,
    )
    assert report["metrics"]["unexpected_failures"] == 0
    assert report["metrics"]["unexpected_difference_count"] == 0
    for case in report["cases"]:
        assert case["category"] == LIMITATION
        assert case["b1_scope"] == "relational_expansion"
        assert case["known_limitation"] is True
        assert case["unexpected_failure"] is False
        assert case["case_passed"] is False
        assert case["known_differences"]
        assert case["unexpected_differences"] == []
    targets = {
        criterion["id"]: criterion
        for criterion in report["acceptance"]["criteria"]
        if criterion["stage"] == "B1" and criterion["known_baseline_failure"]
    }
    assert set(targets) == {
        "B1-EXPLICIT-RELATION-PERSON",
        "B1-MEMORY-PARTICIPANTS",
        "B1-RELATED-FACT",
    }
    assert all(item["met"] is False for item in targets.values())


async def test_records_expose_required_per_case_fields() -> None:
    report = await run_benchmark(
        case_ids=("positive_spouse_role",),
        repetitions=1,
    )
    case = report["cases"][0]
    for key in (
        "id",
        "category",
        "title",
        "description",
        "query",
        "expected",
        "actual",
        "stages",
        "differences",
        "metrics",
    ):
        assert key in case
    assert case["query"] == "¿Quién es mi marido?"
    assert case["expected"]["intent"] == "person_query"
    assert case["actual"]["intent"] == "person_query"
    assert "person.related" in case["actual"]["source_kinds"]
    assert "source.provenance" in case["actual"]["source_kinds"]
    assert case["stages"]["entity_resolution"]["person"] == "Carmen"


async def test_repetitions_aggregate_samples() -> None:
    report = await run_benchmark(
        case_ids=("positive_verified_friend",),
        repetitions=2,
    )
    case = report["cases"][0]
    assert case["repetitions"] == 2
    assert len(case["samples"]) == 2
    assert report["metrics"]["latency_ms"]["n"] == 2
    assert report["metrics"]["sql"]["total"]["n"] == 2


async def test_report_rendering_and_writing(tmp_path) -> None:
    report = await run_benchmark(
        case_ids=("positive_verified_friend", "negative_unknown_person"),
        repetitions=1,
    )
    markdown = render_markdown(report)
    assert "# Relational Retrieval Baseline (B0)" in markdown
    assert "## Acceptance summary" in markdown
    assert "## Case details" in markdown
    assert "## Deferred tests" in markdown

    json_path = tmp_path / "report.json"
    markdown_path = tmp_path / "report.md"
    write_report(report, json_path=json_path, markdown_path=markdown_path)
    assert json_path.exists()
    assert markdown_path.exists()
    stored = json.loads(json_path.read_text(encoding="utf-8"))
    assert stored["case_count"] == 2
    assert len(stored["cases"]) == 2


async def test_non_time_case_is_deterministic() -> None:
    first = await run_benchmark(
        case_ids=("positive_verified_friend",),
        repetitions=1,
    )
    second = await run_benchmark(
        case_ids=("positive_verified_friend",),
        repetitions=1,
    )
    first_case = first["cases"][0]
    second_case = second["cases"][0]
    assert first_case["actual"]["intent"] == second_case["actual"]["intent"]
    assert first_case["actual"]["answer"] == second_case["actual"]["answer"]
    assert first_case["actual"]["source_kinds"] == second_case["actual"]["source_kinds"]


async def test_acceptance_marks_deferred_profiles() -> None:
    report = await run_benchmark(
        case_ids=("positive_verified_friend",),
        repetitions=1,
    )
    criteria = {item["id"]: item for item in report["acceptance"]["criteria"]}
    assert criteria["B1-POSTGRES"]["met"] is None
    assert criteria["B1-POSTGRES"]["deferred_to"] == "postgres"
    assert criteria["B1-POSTGRES"]["measured"] is False
    assert criteria["B1-REAL-LLM"]["met"] is None
    assert criteria["B1-REAL-LLM"]["deferred_to"] == "llm"
    assert criteria["B1-REAL-LLM"]["measured"] is False


@pytest.mark.parametrize(
    "category", [POSITIVE, NEGATIVE, AMBIGUOUS, SENSITIVE, NO_DATA, LIMITATION]
)
async def test_each_category_has_at_least_one_case(category: str) -> None:
    assert any(case.category == category for case in CASES)
