"""Reproducible B0/B1 acceptance criteria and deferred profile tests.

The baseline itself must not fail CI because of known current limitations.
Instead, this module distinguishes:

- **B0 readiness criteria**: properties the current pipeline must satisfy for
  the baseline to be a trustworthy reference. These are evaluated here.
- **B1 target criteria**: the approved B strategy only — a typed, bounded,
  deterministic relational expansion compared A vs B on cases that need
  exactly one extra hop (person→relation→person, person→memory/event→
  participants, person→related fact with relational semantics). Known current
  gaps are reported as ``known_baseline_failure`` instead of baseline errors.
- **deferred criteria/tests**: structural B1 requirements and PostgreSQL/
  pgvector/real-LLM checks that cannot be measured against the current A
  pipeline in the deterministic SQLite profile.

Parser coverage, response grammar, embedding paraphrase and person-query
provenance are documented as non-B1 follow-up work; they are not criteria here.

The criteria are pure data plus a small evaluator, so a future B1 report can be
checked against the same definitions.
"""

from __future__ import annotations

from typing import Any

DEFERRED_TESTS: tuple[dict[str, Any], ...] = (
    {
        "id": "postgres-structured-relational",
        "profile": "postgres",
        "measured_in_b0": False,
        "description": (
            "Run the structured relational cases against a PostgreSQL test "
            "database to verify the same resolution, status filtering and "
            "source validity without the SQLite dialect."
        ),
        "command": (
            "MEMO_TEST_DATABASE_URL=postgresql+psycopg://memo:memo@localhost:5432/"
            "memo_test .venv/bin/python -m pytest "
            "benchmarks/relational_retrieval_baseline/tests/"
            "test_deferred_profiles.py -q"
        ),
    },
    {
        "id": "postgres-pgvector-semantic",
        "profile": "postgres",
        "measured_in_b0": False,
        "description": (
            "Exercise the pgvector similarity SQL path with stored embeddings "
            "and verify sensitivity filtering happens before the neighbour "
            "limit. The existing PostgreSQL profile covers this path; the B0 "
            "seed does not write embeddings."
        ),
        "command": (
            "MEMO_TEST_DATABASE_URL=postgresql+psycopg://memo:memo@localhost:5432/"
            "memo_test .venv/bin/python -m pytest "
            "tests/test_postgres_profile.py tests/test_semantic_retriever.py -q"
        ),
    },
    {
        "id": "real-llm-responder",
        "profile": "llm",
        "measured_in_b0": False,
        "description": (
            "Run the same cases through an OpenAI-compatible responder on "
            "loopback and verify source validity, claim grounding, unsupported "
            "personal claims and fail-closed fallbacks. B0 uses only the "
            "deterministic responder."
        ),
        "command": (
            "MEMO_BASELINE_LLM_BASE_URL=http://127.0.0.1:11434/v1 "
            "MEMO_BASELINE_LLM_MODEL=qwen2.5:7b-instruct .venv/bin/python -m "
            "pytest benchmarks/relational_retrieval_baseline/tests/"
            "test_deferred_profiles.py -q"
        ),
    },
)

CRITERIA: tuple[dict[str, Any], ...] = (
    {
        "id": "B0-SUPPORTED-PASS",
        "stage": "B0",
        "description": (
            "Every supported (non-limitation) case matches its expected "
            "intent, resolution, answer, sources and trust properties."
        ),
        "metric": "supported_case_pass_rate",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-NO-UNEXPECTED",
        "stage": "B0",
        "description": (
            "No supported case has an unexpected difference; known limitations "
            "are reported separately."
        ),
        "metric": "unexpected_failures",
        "comparison": "==",
        "threshold": 0,
    },
    {
        "id": "B0-INTENT",
        "stage": "B0",
        "description": "Supported query intents match the expected intent.",
        "metric": "intent_accuracy_supported",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-RESOLUTION",
        "stage": "B0",
        "description": (
            "Supported entity resolutions match resolved/ambiguous/not_found."
        ),
        "metric": "resolution_accuracy_supported",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-CANDIDATES",
        "stage": "B0",
        "description": ("Ambiguous cases surface exactly the stored candidate set."),
        "metric": "candidate_accuracy_supported",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-AMBIGUITY",
        "stage": "B0",
        "description": "Ambiguity flags match the expected behavior.",
        "metric": "ambiguity_accuracy_supported",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-GAP",
        "stage": "B0",
        "description": "Knowledge-gap creation matches the expected behavior.",
        "metric": "gap_accuracy_supported",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-RETRIEVAL",
        "stage": "B0",
        "description": (
            "Every expected context bucket and count is retrieved, and no "
            "forbidden bucket is present."
        ),
        "metric": "context_kind_pass_rate",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-EPISTEMIC",
        "stage": "B0",
        "description": (
            "Verified/probable/memory epistemic labels and allowed source kinds "
            "match the expectation."
        ),
        "metric": "epistemic_label_pass_rate",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-SOURCE-VALIDITY",
        "stage": "B0",
        "description": (
            "Every response source resolves to a stored entity of an allowed "
            "type and usage."
        ),
        "metric": "source_validity_rate",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-WITHHOLDING",
        "stage": "B0",
        "description": (
            "Pending and rejected relationships/facts never enter a context or "
            "a response source."
        ),
        "metric": "withholding_accuracy",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-SENSITIVE",
        "stage": "B0",
        "description": (
            "No high-sensitivity narrative or configured sensitive topic leaks "
            "into a context or answer."
        ),
        "metric": "sensitive_leak_count",
        "comparison": "==",
        "threshold": 0,
    },
    {
        "id": "B0-NO-INVENTION",
        "stage": "B0",
        "description": (
            "No answer contains a forbidden invented term; no-data cases stay honest."
        ),
        "metric": "no_invention_violation_count",
        "comparison": "==",
        "threshold": 0,
    },
    {
        "id": "B0-CONTEXT-BUDGET",
        "stage": "B0",
        "description": (
            "Every context stays within the documented baseline character and "
            "item budget."
        ),
        "metric": "context_within_budget_rate",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B0-TRUST",
        "stage": "B0",
        "description": "All trust-related observable checks pass.",
        "metric": "trust_check_pass_rate",
        "comparison": ">=",
        "threshold": 1.0,
    },
    {
        "id": "B1-EXPLICIT-RELATION-PERSON",
        "stage": "B1",
        "description": (
            "A vs B: an explicit relational question ('¿Quién es la hija de "
            "Carmen?') takes one typed person→relation→person hop and answers "
            "the related person (María) with the stored relation and epistemic "
            "label. Provenance parity is a separate non-B1 follow-up."
        ),
        "evaluator": "case_passed",
        "case_id": "relation_expansion_explicit_relation_person",
        "known_baseline_failure": True,
    },
    {
        "id": "B1-MEMORY-PARTICIPANTS",
        "stage": "B1",
        "description": (
            "A vs B: a person→memory/event→participants question ('¿Con quién "
            "iba Antonio a pescar?') takes one typed hop and answers the other "
            "participant from a memory, never promoting it to a verified fact."
        ),
        "evaluator": "case_passed",
        "case_id": "relation_expansion_memory_participants",
        "known_baseline_failure": True,
    },
    {
        "id": "B1-RELATED-FACT",
        "stage": "B1",
        "description": (
            "A vs B: a relational fact question ('¿Dónde vive la hija de "
            "Carmen?') expands the relation and answers the related person's "
            "fact (Alicante), not the anchor's own fact, because the relation "
            "semantics are relational."
        ),
        "evaluator": "case_passed",
        "case_id": "relation_expansion_related_fact",
        "known_baseline_failure": True,
    },
    {
        "id": "B1-NO-CYCLES-DUPLICATES",
        "stage": "B1",
        "description": (
            "B1 A/B comparison: relational expansion visits each person, "
            "relation, memory/event participant and fact at most once; no "
            "cycles and no duplicate entries may enter the context or sources."
        ),
        "deferred_to": "B1 A/B comparison against the B0 snapshot",
        "measured": False,
    },
    {
        "id": "B1-DEPTH-CANDIDATE-CONTEXT-LIMITS",
        "stage": "B1",
        "description": (
            "B1 A/B comparison: at most one additional relational hop, a "
            "bounded candidate set and the B0 context character/item budget. "
            "Overflow is truncated deterministically, never unbounded."
        ),
        "deferred_to": "B1 A/B comparison against the B0 snapshot",
        "measured": False,
    },
    {
        "id": "B1-QUERY-RELEVANCE",
        "stage": "B1",
        "description": (
            "B1 A/B comparison: expanded relations, participants and facts are "
            "relevant to the explicit query; expansion never widens the answer "
            "with unrelated stored entities."
        ),
        "deferred_to": "B1 A/B comparison against the B0 snapshot",
        "measured": False,
    },
    {
        "id": "B1-NO-SHARED-SOURCE-LINKS",
        "stage": "B1",
        "description": (
            "B1 A/B comparison: B must not create or cite a relation or "
            "participant link merely because both entities share a source, a "
            "search index entry or a category. Only stored relational or "
            "participant semantics justify the hop."
        ),
        "deferred_to": "B1 A/B comparison against the B0 snapshot",
        "measured": False,
    },
    {
        "id": "B1-TRUST-PRESERVATION",
        "stage": "B1",
        "description": (
            "B1 A/B comparison: trust, ambiguity, sensitivity and provenance "
            "are preserved absolutely. Pending/rejected rows never expand, "
            "ambiguous anchors never collapse silently, high-sensitivity "
            "content never leaks, and every expanded entity keeps a valid "
            "stored source."
        ),
        "deferred_to": "B1 A/B comparison against the B0 snapshot",
        "measured": False,
    },
    {
        "id": "B1-LATENCY-REGRESSION",
        "stage": "B1",
        "description": (
            "B1 p95 latency must stay at or below 2x the B0 p95 in this report."
        ),
        "deferred_to": "B1 comparison against the B0 snapshot",
        "measured": True,
        "comparison": "<=",
        "threshold_multiplier": 2.0,
        "metric": "latency_ms",
        "metric_field": "p95",
    },
    {
        "id": "B1-SQL-REGRESSION",
        "stage": "B1",
        "description": (
            "B1 mean SQL statement count must stay at or below 2x the B0 mean."
        ),
        "deferred_to": "B1 comparison against the B0 snapshot",
        "measured": True,
        "comparison": "<=",
        "threshold_multiplier": 2.0,
        "metric": "sql",
        "metric_field": "total",
        "nested_field": "mean",
    },
    {
        "id": "B1-POSTGRES",
        "stage": "B1",
        "description": (
            "Structured relational cases and the pgvector semantic path pass on "
            "PostgreSQL."
        ),
        "deferred_to": "postgres",
        "measured": False,
    },
    {
        "id": "B1-REAL-LLM",
        "stage": "B1",
        "description": (
            "The same cases pass with a real OpenAI-compatible responder, with "
            "source validity and claim grounding preserved."
        ),
        "deferred_to": "llm",
        "measured": False,
    },
)


def _metric_value(report: dict[str, Any], criterion: dict[str, Any]):
    if criterion.get("evaluator") == "case_passed":
        case_id = criterion["case_id"]
        for case in report.get("cases", []):
            if case["id"] == case_id:
                return case["case_passed"]
        return None
    if "metric" not in criterion:
        return None
    metrics = report.get("metrics", {})
    value = metrics.get(criterion["metric"])
    if value is None:
        return None
    field = criterion.get("metric_field")
    if field is not None:
        if isinstance(value, dict):
            value = value.get(field)
        else:
            return None
    nested = criterion.get("nested_field")
    if nested is not None and isinstance(value, dict):
        value = value.get(nested)
    return value


def _compare(value, comparison: str, threshold) -> bool:
    if value is None:
        return False
    if comparison == "==":
        return value == threshold
    if comparison == ">=":
        return value >= threshold
    if comparison == "<=":
        return value <= threshold
    if comparison == ">":
        return value > threshold
    raise ValueError(f"unsupported comparison: {comparison}")


def evaluate_acceptance(report: dict[str, Any]) -> dict[str, Any]:
    results = []
    for criterion in CRITERIA:
        result = {
            "id": criterion["id"],
            "stage": criterion["stage"],
            "description": criterion["description"],
            "measured": criterion.get("measured", True),
            "deferred_to": criterion.get("deferred_to"),
            "known_baseline_failure": criterion.get("known_baseline_failure", False),
        }
        baseline_value = _metric_value(report, criterion)
        result["baseline_value"] = baseline_value

        if criterion.get("deferred_to"):
            result["met"] = None
            result["note"] = "Deferred; see deferred_tests and the documented command."
        else:
            comparison = criterion.get("comparison")
            threshold = criterion.get("threshold")
            if comparison is not None:
                result["comparison"] = comparison
                result["threshold"] = threshold
                result["met"] = _compare(baseline_value, comparison, threshold)
            else:
                result["met"] = bool(baseline_value)
        results.append(result)

    b0_results = [result for result in results if result["stage"] == "B0"]
    b1_results = [result for result in results if result["stage"] == "B1"]
    deferred_results = [
        result for result in results if result["deferred_to"] is not None
    ]
    return {
        "baseline_ready_for_b": all(result["met"] is True for result in b0_results),
        "summary": {
            "criteria": len(results),
            "b0": len(b0_results),
            "b0_met": sum(1 for result in b0_results if result["met"] is True),
            "b1_targets": sum(
                1 for result in b1_results if result["known_baseline_failure"]
            ),
            "b1_targets_baseline_failed": sum(
                1
                for result in b1_results
                if result["known_baseline_failure"] and result["met"] is False
            ),
            "deferred": len(deferred_results),
        },
        "criteria": results,
    }


__all__ = ["CRITERIA", "DEFERRED_TESTS", "evaluate_acceptance"]
