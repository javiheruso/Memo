"""Deferred PostgreSQL and real-LLM profile tests.

These tests are intentionally outside the default B0 evidence:

- the PostgreSQL test runs only when ``MEMO_TEST_DATABASE_URL`` points at a
  test database with the pgvector extension;
- the real-LLM test is skipped because B0 uses only the deterministic
  responder. The exact deferred command and expectations are documented in
  ``acceptance.DEFERRED_TESTS`` and the generated report.

The default SQLite suite never enables these profiles.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from benchmarks.relational_retrieval_baseline.acceptance import DEFERRED_TESTS
from benchmarks.relational_retrieval_baseline.harness import run_benchmark

# Structured/relational cases only. The seed universe does not write embeddings,
# so the pgvector semantic path is covered by the existing PostgreSQL profile
# tests instead of this baseline.
POSTGRES_CASE_IDS = (
    "positive_verified_friend",
    "positive_probable_relation",
    "positive_spouse_role",
    "positive_fact_verified",
    "positive_event_confirmed",
    "negative_unknown_person",
    "negative_pending_withheld",
    "ambiguous_shared_alias",
    "sensitive_person_high_memory_filtered",
)

_NEEDS_POSTGRES = pytest.mark.skipif(
    not settings.test_database_url,
    reason="MEMO_TEST_DATABASE_URL is not set; using the SQLite B0 profile",
)


@pytest.mark.postgres
@_NEEDS_POSTGRES
async def test_structured_relational_cases_on_postgres() -> None:
    report = await run_benchmark(
        case_ids=POSTGRES_CASE_IDS,
        repetitions=1,
        database_url=settings.test_database_url,
        allow_external=True,
    )
    assert report["metrics"]["unexpected_failures"] == 0
    assert report["metrics"]["source_validity_rate"] == 1.0
    assert report["metrics"]["withholding_accuracy"] == 1.0
    assert report["metrics"]["sensitive_leak_count"] == 0


def test_deferred_tests_are_documented() -> None:
    ids = {item["id"] for item in DEFERRED_TESTS}
    assert "postgres-structured-relational" in ids
    assert "postgres-pgvector-semantic" in ids
    assert "real-llm-responder" in ids
    for item in DEFERRED_TESTS:
        assert item["measured_in_b0"] is False
        assert item["command"]
        assert item["description"]


@pytest.mark.skip(
    reason=(
        "Requires an external loopback OpenAI-compatible server and model; "
        "B0 measures only the deterministic responder. See DEFERRED_TESTS and "
        "the generated report for the exact command."
    )
)
async def test_real_llm_profile_runs_the_same_cases() -> None:
    # Placeholder for B1. The intended shape is to run the same case catalogue
    # through the real responder and then evaluate source validity, claim
    # grounding and fail-closed fallbacks with the same checks.
    raise AssertionError("unreachable: the real-LLM profile is deferred")
