"""Isolation and safety tests for the baseline package."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks.relational_retrieval_baseline.cases import HIGH_SENSITIVITY_NARRATIVE
from benchmarks.relational_retrieval_baseline.harness import (
    IN_MEMORY_SQLITE,
    UnsafeDatabaseError,
    resolve_database_url,
    run_benchmark,
)
from benchmarks.relational_retrieval_baseline.metrics import redact_report
from benchmarks.relational_retrieval_baseline.report import write_report
from benchmarks.relational_retrieval_baseline.run import DEFAULT_OUTPUT_DIR

PACKAGE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]

FORBIDDEN_SOURCE_TOKENS = (
    "httpx",
    "openai_compatible",
    "import requests",
    "MEMO_DATABASE_URL",
    "recursos/",
)


def test_default_database_is_isolated_in_memory_sqlite() -> None:
    assert resolve_database_url(None) == IN_MEMORY_SQLITE
    assert resolve_database_url("") == IN_MEMORY_SQLITE
    with pytest.raises(UnsafeDatabaseError):
        resolve_database_url("sqlite+aiosqlite:////tmp/memo-baseline.db")
    accepted = resolve_database_url(
        "sqlite+aiosqlite:////tmp/memo-baseline-test.db",
        allow_external=True,
    )
    assert accepted.endswith("memo-baseline-test.db")


def test_non_test_external_database_is_rejected() -> None:
    with pytest.raises(UnsafeDatabaseError):
        resolve_database_url("postgresql+psycopg://u:p@localhost:5432/memo")
    with pytest.raises(UnsafeDatabaseError):
        resolve_database_url(
            "postgresql+psycopg://u:p@localhost:5432/memo",
            allow_external=True,
        )
    with pytest.raises(UnsafeDatabaseError):
        resolve_database_url(
            "sqlite+aiosqlite:////tmp/memo-baseline.db",
            allow_external=True,
        )
    accepted = resolve_database_url(
        "postgresql+psycopg://u:p@localhost:5432/memo_test",
        allow_external=True,
    )
    assert accepted.endswith("/memo_test")


def test_package_source_does_not_couple_to_network_or_real_database() -> None:
    for path in PACKAGE_DIR.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_SOURCE_TOKENS:
            assert token not in text, f"{token} found in {path.name}"


def test_default_output_is_outside_the_repository() -> None:
    assert str(DEFAULT_OUTPUT_DIR).startswith("/tmp/")
    assert REPO_ROOT not in DEFAULT_OUTPUT_DIR.parents


async def test_measured_run_reports_no_live_provider_calls() -> None:
    report = await run_benchmark(
        case_ids=("positive_verified_friend",),
        repetitions=1,
    )
    assert report["mode"]["deterministic_responder"] is True
    assert report["mode"]["live_provider_calls"] == 0
    assert report["environment"]["deterministic_embedder"] is True
    assert report["environment"]["real_llm"] is False


def test_misleading_test_substrings_are_rejected() -> None:
    # A bare "test" substring is not a test database guarantee.
    for name in (
        "latest",
        "contest",
        "testimonials",
        "memo_production_test",
        "memo_live_test",
        "main_test",
        "memo_testing",
    ):
        with pytest.raises(UnsafeDatabaseError):
            resolve_database_url(
                f"postgresql+psycopg://u:p@localhost:5432/{name}",
                allow_external=True,
            )

    for name in ("memo_test", "test_memo", "memo_test_2026", "test"):
        accepted = resolve_database_url(
            f"postgresql+psycopg://u:p@localhost:5432/{name}",
            allow_external=True,
        )
        assert accepted.endswith(f"/{name}")


def test_redact_report_removes_narrative_keys() -> None:
    redacted = redact_report(
        {"memory": {"narrative": "SYNTHETIC_SECRET_NARRATIVE", "status": "low"}}
    )
    assert redacted["memory"]["narrative"] is None
    assert redacted["memory"]["status"] == "low"
    assert "SYNTHETIC_SECRET_NARRATIVE" not in json.dumps(redacted)


async def test_persistent_reports_do_not_serialize_withheld_or_sensitive_content(
    tmp_path,
) -> None:
    report = await run_benchmark(
        case_ids=(
            "sensitive_person_high_memory_filtered",
            "negative_pending_withheld",
            "positive_fact_verified",
        ),
        repetitions=1,
    )
    json_path = tmp_path / "report.json"
    markdown_path = tmp_path / "report.md"
    write_report(report, json_path=json_path, markdown_path=markdown_path)

    serialized = json_path.read_text(encoding="utf-8")
    markdown = markdown_path.read_text(encoding="utf-8")
    for artifact in (serialized, markdown):
        assert HIGH_SENSITIVITY_NARRATIVE not in artifact
        assert "Antonio's passing" not in artifact
        assert "SYNTHETIC_SECRET_NARRATIVE" not in artifact
        # Pending/rejected fact and relationship content must not survive the
        # pre-filter retrieval events.
        assert "Ceramics" not in artifact


def test_redact_report_is_minimal_total_and_reversible_by_opt_in() -> None:
    synthetic = {
        "case_count": 1,
        "cases": [
            {
                "id": "synthetic_case",
                "category": "positive",
                "title": "SECRET_TITLE",
                "query": "SECRET_QUERY",
                "setup_messages": ["SECRET_SETUP"],
                "description": "SECRET_DESCRIPTION",
                "notes": "SECRET_NOTES",
                "actual": {
                    "answer": "SECRET_ANSWER",
                    "candidates": ["SECRET_NAME"],
                    "intent": "person_query",
                },
                "stages": {
                    "context_construction": {
                        "context": {
                            "facts": [
                                {
                                    "text": "SECRET_FACT",
                                    "status": "verified",
                                    "fact_type": "residence",
                                }
                            ],
                            "memories": [
                                {
                                    "narrative": "SECRET_NARRATIVE",
                                    "title": "SECRET_MEMORY_TITLE",
                                    "memory_status": "consolidated",
                                }
                            ],
                            "person_id": "11111111-1111-1111-1111-111111111111",
                            "counts": {"facts": 1},
                        }
                    }
                },
                "expected": {
                    "answer_contains": ["SECRET_ANSWER"],
                    "intent": "person_query",
                },
            }
        ],
        "metrics": {"x": 1.5},
    }
    minimal = redact_report(synthetic)
    serialized = json.dumps(minimal)
    for secret in (
        "SECRET_TITLE",
        "SECRET_QUERY",
        "SECRET_SETUP",
        "SECRET_DESCRIPTION",
        "SECRET_NOTES",
        "SECRET_ANSWER",
        "SECRET_NAME",
        "SECRET_FACT",
        "SECRET_NARRATIVE",
        "SECRET_MEMORY_TITLE",
    ):
        assert secret not in serialized, secret
    # Categories, synthetic ids, states and metrics survive.
    case = minimal["cases"][0]
    assert case["category"] == "positive"
    assert case["id"] == "synthetic_case"
    assert case["actual"]["intent"] == "person_query"
    context = case["stages"]["context_construction"]["context"]
    assert context["person_id"] == "11111111-1111-1111-1111-111111111111"
    assert context["facts"][0]["status"] == "verified"
    assert context["facts"][0]["fact_type"] == "residence"
    assert context["memories"][0]["memory_status"] == "consolidated"
    assert minimal["metrics"] == {"x": 1.5}

    protected = redact_report(synthetic, include_free_text=True)
    assert "SECRET_ANSWER" in json.dumps(protected)

    # Total traversal: odd but valid shapes never raise.
    assert redact_report(None) is None
    assert redact_report([{"query": "x"}]) == [{"query": None}]
    assert redact_report(({"narrative": "y"},)) == ({"narrative": None},)


async def test_persistent_reports_minimal_by_default_protected_on_opt_in(
    tmp_path,
) -> None:
    report = await run_benchmark(
        case_ids=("positive_verified_friend",),
        repetitions=1,
    )
    case = report["cases"][0]
    query_text = case["query"]
    answer_text = case["actual"]["answer"]
    assert query_text and answer_text

    json_path = tmp_path / "minimal.json"
    markdown_path = tmp_path / "minimal.md"
    write_report(report, json_path=json_path, markdown_path=markdown_path)
    minimal_json = json_path.read_text(encoding="utf-8")
    minimal_markdown = markdown_path.read_text(encoding="utf-8")
    for artifact in (minimal_json, minimal_markdown):
        assert query_text not in artifact
        assert answer_text not in artifact
        assert HIGH_SENSITIVITY_NARRATIVE not in artifact
    stored = json.loads(minimal_json)
    assert stored["cases"][0]["category"] == "positive"
    assert stored["cases"][0]["id"] == "positive_verified_friend"
    assert stored["cases"][0]["actual"]["intent"] == "person_query"
    assert stored["metrics"]

    protected_json = tmp_path / "protected.json"
    protected_markdown = tmp_path / "protected.md"
    write_report(
        report,
        json_path=protected_json,
        markdown_path=protected_markdown,
        include_free_text=True,
    )
    assert query_text in protected_json.read_text(encoding="utf-8")
    assert answer_text in protected_json.read_text(encoding="utf-8")


def test_runner_stdout_and_logs_do_not_leak_free_text(
    tmp_path, monkeypatch, capsys, caplog
) -> None:
    import sys

    import benchmarks.relational_retrieval_baseline.run as run_module

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run",
            "--case",
            "sensitive_person_high_memory_filtered",
            "--repetitions",
            "1",
            "--json",
            str(tmp_path / "stdout.json"),
            "--markdown",
            str(tmp_path / "stdout.md"),
        ],
    )
    with caplog.at_level("INFO"):
        exit_code = run_module.main()
    captured = capsys.readouterr()
    assert exit_code == 0
    for stream in (captured.out, captured.err, caplog.text):
        assert HIGH_SENSITIVITY_NARRATIVE not in stream
        assert "Antonio's passing" not in stream


def test_redact_report_sanitizes_check_names_and_expected_actual() -> None:
    synthetic = {
        "case_count": 1,
        "cases": [
            {
                "id": "synthetic_check_case",
                "category": "ambiguous",
                "actual": {
                    "intent": "person_query",
                    "answer": "SECRET_ANSWER about SECRET_NAME_A",
                    "candidates": ["SECRET_NAME_A", "SECRET_NAME_B"],
                },
                "checks": [
                    {
                        "name": "candidates",
                        "expected": ["SECRET_NAME_A", "SECRET_NAME_B"],
                        "actual": ["SECRET_NAME_A", "SECRET_NAME_B"],
                        "passed": True,
                        "known": False,
                        "measured": True,
                    },
                    {
                        "name": "answer.contains:SECRET_PHRASE",
                        "expected": True,
                        "actual": True,
                        "passed": True,
                        "known": False,
                        "measured": True,
                    },
                ],
                "differences": [
                    {
                        "name": "answer.contains:SECRET_NAME_A",
                        "expected": True,
                        "actual": False,
                        "passed": False,
                        "known": False,
                        "measured": True,
                    }
                ],
            }
        ],
    }
    minimal = redact_report(synthetic)
    serialized = json.dumps(minimal)
    for secret in ("SECRET_NAME_A", "SECRET_NAME_B", "SECRET_PHRASE"):
        assert secret not in serialized, secret

    checks = minimal["cases"][0]["checks"]
    # The structural check kind survives even though the free-text suffix is
    # hashed.
    assert checks[0]["name"] == "candidates"
    assert checks[1]["name"].startswith("answer.contains:redacted_")
    assert checks[1]["passed"] is True
    # Stable hashes: the same input always serializes the same way.
    assert json.dumps(redact_report(synthetic)) == serialized

    protected = redact_report(synthetic, include_free_text=True)
    assert "SECRET_NAME_A" in json.dumps(protected)

    # Odd shapes never raise and never leak.
    for shape in (
        {"checks": [{"name": 123, "expected": None, "actual": 1.5}]},
        {"differences": [{"name": ("SECRET_ODD",), "expected": {"x": 1}}]},
        {"checks": "SECRET_SCALAR"},
    ):
        json.dumps(redact_report(shape))


async def test_persisted_report_sanitizes_candidate_names_and_answer_phrases(
    tmp_path,
) -> None:
    report = await run_benchmark(
        case_ids=("ambiguous_shared_alias", "positive_verified_friend"),
        repetitions=1,
    )
    raw_case = next(
        case for case in report["cases"] if case["id"] == "ambiguous_shared_alias"
    )
    candidate_names = list(raw_case["actual"]["candidates"])
    answer_phrases = [
        term
        for term in raw_case["expected"]["answer_contains"]
        if term not in candidate_names
    ]
    assert candidate_names and answer_phrases

    json_path = tmp_path / "checks.json"
    markdown_path = tmp_path / "checks.md"
    write_report(report, json_path=json_path, markdown_path=markdown_path)
    json_text = json_path.read_text(encoding="utf-8")
    markdown_text = markdown_path.read_text(encoding="utf-8")
    for artifact in (json_text, markdown_text):
        for secret in (*candidate_names, *answer_phrases):
            assert secret not in artifact, secret
    # Structural check labels still identify the check family in the JSON.
    assert "answer.contains:redacted_" in json_text


def test_runner_stdout_and_logs_sanitize_candidate_names(
    tmp_path, monkeypatch, capsys, caplog
) -> None:
    import sys

    import benchmarks.relational_retrieval_baseline.run as run_module

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run",
            "--case",
            "ambiguous_shared_alias",
            "--repetitions",
            "1",
            "--json",
            str(tmp_path / "ambiguous.json"),
            "--markdown",
            str(tmp_path / "ambiguous.md"),
        ],
    )
    with caplog.at_level("INFO"):
        exit_code = run_module.main()
    captured = capsys.readouterr()
    assert exit_code == 0
    for stream in (captured.out, captured.err, caplog.text):
        assert "Francisco Navarro" not in stream
        assert "Paco García" not in stream
        assert "¿A cuál te refieres?" not in stream
