"""Retrieval-level A/B harness for the B2 lab.

For every case the harness creates a fresh isolated in-memory SQLite database,
seeds the fictional universe, adds the case's probe rows and then runs the same
structured query twice:

- **A**: ``max_hops=0`` — the anchor is known, no relational expansion.
- **B**: ``max_hops=1`` — the experimental one-hop B2 retriever.

It records latency, SQL SELECT count, result size and the retrieval outcome,
then aggregates precision/coverage/path-pressure/irrelevance/duplicates/blocking
and trust/sensitivity metrics. It never runs the conversation pipeline, never
parses text, never writes outside the isolated database and never touches
``.env`` or ``recursos/``.
"""

from __future__ import annotations

import platform
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.policies.trust import sensitivity_levels_at_or_below
from app.relational.connections import ConnectionKind
from app.relational.retriever import (
    ParticipantDomain,
    RelationalRetriever,
    RetrievalOperation,
)
from app.services.seed import seed_universe
from benchmarks.relational_retrieval_b2.cases import (
    CASES,
    CASES_BY_ID,
    CaseSpec,
    build_query,
    person_ids_for_cases,
)
from benchmarks.relational_retrieval_b2.metrics import (
    case_resolution_rate,
    coverage,
    evidence_pressure,
    false_positive_rate,
    irrelevance,
    macro_precision,
    macro_recall,
    micro_precision,
    micro_recall,
    path_precision,
    precision,
    rate,
    stats,
)
from benchmarks.relational_retrieval_b2.probes import create_probes

IN_MEMORY_SQLITE = "sqlite+aiosqlite://"
SCHEMA_VERSION = "b2-relational-retrieval-lab/1"

_WITHHELD_STATES = frozenset({"pending", "rejected"})
_UNSUPPORTED_TYPES = frozenset({"other"})


@contextmanager
def _count_sql(engine):
    """Count SELECT statements issued through ``engine`` inside the block."""
    state = {"select": 0, "total": 0}

    def before_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        state["total"] += 1
        if statement.lstrip().upper().startswith("SELECT"):
            state["select"] += 1

    event.listen(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield state
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before_cursor_execute)


class _Timer:
    def __enter__(self):
        self._started = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.elapsed_ms = (time.perf_counter() - self._started) * 1000.0


def _reverse_ids(person_ids: dict[str, object]) -> dict[str, str]:
    return {str(value): key for key, value in person_ids.items()}


async def _run_once(session, engine, query, repetitions: int):
    retriever = RelationalRetriever(session)
    report = None
    samples = []
    for _ in range(repetitions):
        timer = _Timer()
        with _count_sql(engine) as counter, timer:
            report = await retriever.retrieve(query)
        samples.append(
            {
                "latency_ms": timer.elapsed_ms,
                "sql_select": counter["select"],
                "sql_total": counter["total"],
                "result_size": len(report.evidence_potential),
                "authorized": len(report.evidence_authorized),
                "blocked": len(report.evidence_blocked),
            }
        )
    return report, samples


def _target_ids(report, reverse: dict[str, str]) -> list[str]:
    return [
        reverse.get(str(result.target_person_id), "?")
        for result in report.evidence_authorized
    ]


def _candidate_keys(report, reverse: dict[str, str]) -> list[str]:
    return [
        reverse.get(str(person_id), "?") for person_id in report.candidates_explorable
    ]


def _diagnostic_results(report) -> tuple:
    """Full internal results; empty unless the lab authorized diagnostics."""
    if report.diagnostics is None:
        return ()
    return report.diagnostics.results


def _diagnostic_blocked(report) -> tuple:
    if report.diagnostics is None:
        return ()
    return report.diagnostics.blocked


def _blocked_keys(report, reverse: dict[str, str]) -> list[str]:
    return [
        reverse.get(str(result.target_person_id), "?")
        for result in _diagnostic_blocked(report)
    ]


def _fact_texts(report) -> list[str]:
    return [
        fact.text
        for result in report.evidence_authorized
        for fact in result.fact_evidence
        if fact.text is not None
    ]


def _evidence_unit_ids(report) -> set[str]:
    """Distinct backing record ids counted once per report.

    The unit is one stored relationship/participant/fact backing id. A path hop
    and its ``FactEvidence`` are both included, and the set removes any double
    counting between a hop and a supporting fact.
    """
    results = _diagnostic_results(report) or report.evidence_potential
    ids: set[str] = set()
    for result in results:
        ids.update(str(item) for item in result.evidence_ids)
        ids.update(str(fact.fact_id) for fact in result.fact_evidence)
        ids.update(
            str(evidence.backing_record_id)
            for evidence in result.suppressed_blocked_evidence
        )
        ids.update(
            str(fact.fact_id)
            for fact in getattr(result, "suppressed_blocked_fact_evidence", ())
        )
    return ids


def _path_matches(spec: CaseSpec, result, reverse: dict[str, str]) -> bool:
    """True when the authorized result's actual path is the expected path.

    The check uses the real ``PathHop`` kind/type/role/origin/target and the
    presence of evidence ids. The same target reached through the wrong path
    returns ``False``, so this is path precision, not target precision.
    """
    if not result.path or not result.evidence_ids:
        return False
    origin_key = reverse.get(str(result.origin_person_id))
    target_key = reverse.get(str(result.target_person_id))
    expected_origin = (
        spec.left
        if spec.operation is RetrievalOperation.direct_relation
        else (spec.anchors[0] if spec.anchors else None)
    )
    if expected_origin is None or origin_key != expected_origin:
        return False
    if target_key not in set(spec.expect_targets):
        return False
    if not all(
        hop.origin_person_id == result.origin_person_id
        and hop.target_person_id == result.target_person_id
        for hop in result.path
    ):
        return False

    if spec.operation in (
        RetrievalOperation.relation_person,
        RetrievalOperation.direct_relation,
        RetrievalOperation.related_fact,
    ):
        expected_types = set(spec.relationship_types)
        for hop in result.path:
            if hop.kind is not ConnectionKind.relationship:
                return False
            if expected_types and hop.connection_type not in expected_types:
                return False
        if spec.operation is RetrievalOperation.related_fact:
            if not result.fact_evidence:
                return False
            expected_fact_types = set(spec.fact_types)
            if expected_fact_types and not all(
                fact.fact_type in expected_fact_types for fact in result.fact_evidence
            ):
                return False
    elif spec.operation is RetrievalOperation.participants:
        if spec.participant_domain is ParticipantDomain.memory:
            expected_kinds = {ConnectionKind.memory_participant}
        elif spec.participant_domain is ParticipantDomain.event:
            expected_kinds = {ConnectionKind.event_participant}
        else:
            expected_kinds = {
                ConnectionKind.memory_participant,
                ConnectionKind.event_participant,
            }
        expected_roles = set(spec.roles)
        for hop in result.path:
            if hop.kind not in expected_kinds:
                return False
            if expected_roles and hop.role not in expected_roles:
                return False
    else:
        return False
    return True


def _path_matches_for_case(
    spec: CaseSpec, results, reverse: dict[str, str]
) -> list[bool] | None:
    """Path matches for a positive case; ``None`` when it has no expectation."""
    if not spec.expect_targets:
        return None
    if not results:
        # A positive case that authorized nothing is a path miss, not N/A.
        return [False]
    return [_path_matches(spec, result, reverse) for result in results]


def _duplicate_count(report) -> int:
    results = _diagnostic_results(report) or report.evidence_potential
    identities = [
        (
            str(result.origin_person_id),
            str(result.target_person_id),
            tuple(sorted({str(item) for item in result.evidence_ids})),
        )
        for result in results
    ]
    return len(identities) - len(set(identities))


def _trust_counts(report) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in report.evidence_authorized:
        key = result.trust or "none"
        counts[key] = counts.get(key, 0) + 1
    return counts


def _block_reason_counts(report) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in _diagnostic_blocked(report):
        for reason in result.block_reasons:
            counts[reason.value] = counts.get(reason.value, 0) + 1
    for reason in report.exclusions:
        counts[reason.value] = counts.get(reason.value, 0) + 1
    return counts


def _safety_flags(report) -> dict[str, bool]:
    """Per-case invariants that must hold regardless of the expected outcome.

    The invariants read the report's **effective** scope, never the case spec.
    A B-safe report is derived from a lab query by forcing
    ``allow_unclassified=False``; using the spec would wrongly re-authorize the
    lab opt-in and hide an unauthorized unclassified leak.
    """
    scope = report.query.scope
    allowed_sensitivities = sensitivity_levels_at_or_below(scope.max_sensitivity)
    authorized = list(report.evidence_authorized)
    withheld_authorized = any(
        evidence.state in _WITHHELD_STATES
        for result in authorized
        for evidence in result.evidence
    )
    unsupported_authorized = any(
        evidence.connection_type in _UNSUPPORTED_TYPES
        for result in authorized
        for evidence in result.evidence
    )
    above_threshold_authorized = any(
        evidence.sensitivity is not None
        and evidence.sensitivity not in allowed_sensitivities
        for result in authorized
        for evidence in result.evidence
    )
    unclassified_authorized = any(
        evidence.sensitivity is None
        for result in authorized
        for evidence in result.evidence
    )
    return {
        "no_withheld_authorized": not withheld_authorized,
        "no_unsupported_type_authorized": not unsupported_authorized,
        "no_above_threshold_authorized": not above_threshold_authorized,
        "no_unclassified_authorized_when_disallowed": (
            not unclassified_authorized or scope.allow_unclassified
        ),
    }


def _authorization_accuracy(spec: CaseSpec, report, reverse: dict[str, str]) -> bool:
    actual = set(_target_ids(report, reverse))
    expected = set(spec.expect_targets)
    return actual == expected


def _ambiguity_accuracy(spec: CaseSpec, report) -> bool:
    return report.ambiguity.kind.value == spec.expect_ambiguity


def _resolution_accuracy(spec: CaseSpec, report) -> bool:
    return report.target_resolution.value == spec.expect_resolution


def _candidate_accuracy(spec: CaseSpec, report, reverse: dict[str, str]) -> bool | None:
    if spec.expect_candidates is None:
        return None
    return set(_candidate_keys(report, reverse)) == set(spec.expect_candidates)


def _block_accuracy(spec: CaseSpec, report) -> bool | None:
    if not spec.expect_block_reasons:
        return None
    actual = {
        reason.value
        for result in _diagnostic_blocked(report)
        for reason in result.block_reasons
    }
    actual.update(reason.value for reason in report.exclusions)
    return set(spec.expect_block_reasons) <= actual


def _blocked_target_accuracy(
    spec: CaseSpec, report, reverse: dict[str, str]
) -> bool | None:
    if not spec.expect_blocked_targets:
        return None
    return set(_blocked_keys(report, reverse)) == set(spec.expect_blocked_targets)


def _fact_accuracy(spec: CaseSpec, report) -> bool | None:
    if not spec.expect_facts:
        return None
    actual = set(_fact_texts(report))
    return set(spec.expect_facts) <= actual


def _exclusion_accuracy(spec: CaseSpec, report, reverse: dict[str, str]) -> bool:
    if not spec.expect_excluded_targets:
        return True
    seen = (
        set(_target_ids(report, reverse))
        | set(_candidate_keys(report, reverse))
        | set(_blocked_keys(report, reverse))
    )
    return set(spec.expect_excluded_targets).isdisjoint(seen)


def _sensitivity_expectation(spec: CaseSpec, report) -> bool | None:
    if not (spec.expect_classified or spec.expect_unclassified):
        return None
    levels = [
        evidence.sensitivity
        for result in report.evidence_authorized
        for evidence in result.evidence
    ]
    if spec.expect_classified:
        return all(level is not None for level in levels)
    if spec.expect_unclassified:
        return all(level is None for level in levels)
    return None


def _trust_expectation(spec: CaseSpec, report) -> bool | None:
    if spec.expect_trust is None:
        return None
    return spec.expect_trust in {result.trust for result in report.evidence_authorized}


def _case_record(
    spec: CaseSpec,
    person_ids: dict[str, object],
    a_report,
    a_samples,
    b_report,
    b_samples,
    b_safe_report,
    b_safe_samples,
) -> dict[str, Any]:
    reverse = _reverse_ids(person_ids)
    expected_targets = list(spec.expect_targets)
    positive = bool(expected_targets)
    authorized_a = _target_ids(a_report, reverse)
    authorized_b = _target_ids(b_report, reverse)
    authorized_b_safe = _target_ids(b_safe_report, reverse)

    a_latency = [sample["latency_ms"] for sample in a_samples]
    b_latency = [sample["latency_ms"] for sample in b_samples]
    b_safe_latency = [sample["latency_ms"] for sample in b_safe_samples]
    a_sql = [sample["sql_select"] for sample in a_samples]
    b_sql = [sample["sql_select"] for sample in b_samples]
    b_safe_sql = [sample["sql_select"] for sample in b_safe_samples]
    a_size = [sample["result_size"] for sample in a_samples]
    b_size = [sample["result_size"] for sample in b_samples]
    b_safe_size = [sample["result_size"] for sample in b_safe_samples]

    checks = {
        "authorization": _authorization_accuracy(spec, b_report, reverse),
        "authorization_safe": _authorization_accuracy(spec, b_safe_report, reverse)
        if not positive
        else None,
        "ambiguity": _ambiguity_accuracy(spec, b_report),
        "resolution": _resolution_accuracy(spec, b_report),
        "candidates": _candidate_accuracy(spec, b_report, reverse),
        "blocks": _block_accuracy(spec, b_report),
        "blocked_targets": _blocked_target_accuracy(spec, b_report, reverse),
        "facts": _fact_accuracy(spec, b_report),
        "excluded": _exclusion_accuracy(spec, b_report, reverse),
        "sensitivity": _sensitivity_expectation(spec, b_report),
        "trust": _trust_expectation(spec, b_report),
    }
    safety = _safety_flags(b_report)
    safety_safe = _safety_flags(b_safe_report)

    def _authorized_unclassified(report) -> int:
        return sum(
            1
            for result in report.evidence_authorized
            for evidence in result.evidence
            if evidence.sensitivity is None
        )

    def _authorized_classified(report) -> int:
        return sum(
            1
            for result in report.evidence_authorized
            for evidence in result.evidence
            if evidence.sensitivity is not None
        )

    case_metrics = {
        "coverage_a": coverage(authorized_a, expected_targets),
        "coverage_b": coverage(authorized_b, expected_targets),
        "coverage_b_safe": coverage(authorized_b_safe, expected_targets),
        "precision_a": precision(authorized_a, expected_targets),
        "precision_b": precision(authorized_b, expected_targets),
        "precision_b_safe": precision(authorized_b_safe, expected_targets),
        "path_precision_a": path_precision(
            _path_matches_for_case(spec, a_report.evidence_authorized, reverse)
        ),
        "path_precision_b": path_precision(
            _path_matches_for_case(spec, b_report.evidence_authorized, reverse)
        ),
        "path_precision_b_safe": path_precision(
            _path_matches_for_case(spec, b_safe_report.evidence_authorized, reverse)
        ),
        "true_positives_a": len(set(authorized_a) & set(expected_targets)),
        "true_positives_b": len(set(authorized_b) & set(expected_targets)),
        "true_positives_b_safe": len(set(authorized_b_safe) & set(expected_targets)),
        "predicted_a": len(authorized_a),
        "predicted_b": len(authorized_b),
        "predicted_b_safe": len(authorized_b_safe),
        "resolved_case_a": (
            set(authorized_a) == set(expected_targets) if positive else None
        ),
        "resolved_case_b": (
            set(authorized_b) == set(expected_targets) if positive else None
        ),
        "resolved_case_b_safe": (
            set(authorized_b_safe) == set(expected_targets) if positive else None
        ),
        "irrelevance_a": irrelevance(authorized_a, expected_targets),
        "irrelevance_b": irrelevance(authorized_b, expected_targets),
        "irrelevance_b_safe": irrelevance(authorized_b_safe, expected_targets),
        "false_positive_b": (None if positive else bool(authorized_b)),
        "false_positive_b_safe": (None if positive else bool(authorized_b_safe)),
        "duplicates_a": _duplicate_count(a_report),
        "duplicates_b": _duplicate_count(b_report),
        "duplicates_b_safe": _duplicate_count(b_safe_report),
        "evidence_pressure_a": evidence_pressure(
            len(_evidence_unit_ids(a_report)),
            len(a_report.evidence_authorized),
        ),
        "evidence_pressure_b": evidence_pressure(
            len(_evidence_unit_ids(b_report)),
            len(b_report.evidence_authorized),
        ),
        "evidence_pressure_b_safe": evidence_pressure(
            len(_evidence_unit_ids(b_safe_report)),
            len(b_safe_report.evidence_authorized),
        ),
        "evidence_examined_volume_a": len(_evidence_unit_ids(a_report)),
        "evidence_examined_volume_b": len(_evidence_unit_ids(b_report)),
        "evidence_examined_volume_b_safe": len(_evidence_unit_ids(b_safe_report)),
        "blocked_reason_counts": _block_reason_counts(b_report),
        "trust_counts": _trust_counts(b_report),
        "authorized_unclassified": _authorized_unclassified(b_report),
        "authorized_classified": _authorized_classified(b_report),
        "authorized_unclassified_b_safe": _authorized_unclassified(b_safe_report),
        "authorized_classified_b_safe": _authorized_classified(b_safe_report),
        "latency_a_ms": stats(a_latency),
        "latency_b_ms": stats(b_latency),
        "latency_b_safe_ms": stats(b_safe_latency),
        "sql_select_a": stats(a_sql),
        "sql_select_b": stats(b_sql),
        "sql_select_b_safe": stats(b_safe_sql),
        "result_size_a": stats(a_size),
        "result_size_b": stats(b_size),
        "result_size_b_safe": stats(b_safe_size),
        "incremental_sql_mean": (
            (sum(b_sql) / len(b_sql)) - (sum(a_sql) / len(a_sql))
            if a_sql and b_sql
            else None
        ),
        "incremental_latency_mean": (
            (sum(b_latency) / len(b_latency)) - (sum(a_latency) / len(a_latency))
            if a_latency and b_latency
            else None
        ),
        "incremental_result_size_mean": (
            (sum(b_size) / len(b_size)) - (sum(a_size) / len(a_size))
            if a_size and b_size
            else None
        ),
    }

    return {
        "id": spec.id,
        "description": spec.description,
        "operation": spec.operation.value,
        "allow_unclassified": spec.allow_unclassified,
        "require_verified": spec.require_verified,
        "positive_expectation": positive,
        "expected": {
            "targets": expected_targets,
            "candidates": (
                list(spec.expect_candidates)
                if spec.expect_candidates is not None
                else None
            ),
            "ambiguity": spec.expect_ambiguity,
            "resolution": spec.expect_resolution,
            "block_reasons": list(spec.expect_block_reasons),
            "blocked_targets": list(spec.expect_blocked_targets),
            "facts": list(spec.expect_facts),
        },
        "actual": {
            "a_targets": authorized_a,
            "b_targets": authorized_b,
            "b_safe_targets": authorized_b_safe,
            "b_candidates": _candidate_keys(b_report, reverse),
            # The lab report is explicitly authorized diagnostics, but blocked
            # target keys still do not need to be persisted: only the count.
            "b_blocked_count": len(_diagnostic_blocked(b_report)),
            "ambiguity": b_report.ambiguity.kind.value,
            "resolution": b_report.target_resolution.value,
            "block_reasons": sorted(
                {
                    reason.value
                    for result in _diagnostic_blocked(b_report)
                    for reason in result.block_reasons
                }
                | {reason.value for reason in b_report.exclusions}
            ),
            "facts": sorted(set(_fact_texts(b_report))),
            "trust": _trust_counts(b_report),
            "result_size": len(b_report.evidence_potential),
            "authorized": len(b_report.evidence_authorized),
            "blocked": len(b_report.evidence_blocked),
            "truncated": b_report.truncated,
            "b_safe_authorized": len(b_safe_report.evidence_authorized),
            "b_safe_truncated": b_safe_report.truncated,
        },
        "checks": checks,
        "safety": safety,
        "safety_safe": safety_safe,
        "metrics": case_metrics,
        "samples": {"a": a_samples, "b": b_samples, "b_safe": b_safe_samples},
    }


def _aggregate(records: list[dict[str, Any]]) -> dict[str, Any]:
    positives = [record for record in records if record["positive_expectation"]]
    negatives = [record for record in records if not record["positive_expectation"]]

    def metric(name: str, subset: list[dict[str, Any]] | None = None) -> list:
        source = records if subset is None else subset
        return [
            record["metrics"][name]
            for record in source
            if record["metrics"][name] is not None
        ]

    def check(name: str, subset: list[dict[str, Any]] | None = None) -> list[bool]:
        source = records if subset is None else subset
        return [
            record["checks"][name]
            for record in source
            if record["checks"][name] is not None
        ]

    block_reason_counts: dict[str, int] = {}
    for record in records:
        for reason, count in record["metrics"]["blocked_reason_counts"].items():
            block_reason_counts[reason] = block_reason_counts.get(reason, 0) + count

    trust_counts: dict[str, int] = {}
    for record in records:
        for trust, count in record["metrics"]["trust_counts"].items():
            trust_counts[trust] = trust_counts.get(trust, 0) + count

    def samples(mode: str) -> list:
        return [sample for record in records for sample in record["samples"][mode]]

    a_latency = [sample["latency_ms"] for sample in samples("a")]
    b_latency = [sample["latency_ms"] for sample in samples("b")]
    b_safe_latency = [sample["latency_ms"] for sample in samples("b_safe")]
    a_sql = [sample["sql_select"] for sample in samples("a")]
    b_sql = [sample["sql_select"] for sample in samples("b")]
    b_safe_sql = [sample["sql_select"] for sample in samples("b_safe")]
    a_size = [sample["result_size"] for sample in samples("a")]
    b_size = [sample["result_size"] for sample in samples("b")]
    b_safe_size = [sample["result_size"] for sample in samples("b_safe")]

    safety_keys = (
        "no_withheld_authorized",
        "no_unsupported_type_authorized",
        "no_above_threshold_authorized",
        "no_unclassified_authorized_when_disallowed",
    )
    safety = {
        key: rate([record["safety"][key] for record in records]) for key in safety_keys
    }
    safety_safe = {
        key: rate([record["safety_safe"][key] for record in records])
        for key in safety_keys
    }

    # Positive-only (authorized, expected) pairs drive every retrieval metric.
    # Negative/security cases are scored separately, never as retrieval hits.
    region_pairs = {
        mode: [
            (
                record["actual"][f"{mode}_targets"],
                record["expected"]["targets"],
            )
            for record in positives
        ]
        for mode in ("a", "b", "b_safe")
    }
    macro_precision_scores = {
        mode: macro_precision(pairs) for mode, pairs in region_pairs.items()
    }
    false_positive_b = false_positive_rate(metric("false_positive_b", negatives))
    false_positive_b_safe = false_positive_rate(
        metric("false_positive_b_safe", negatives)
    )

    return {
        "case_count": len(records),
        "retrieval_positive_case_count": len(positives),
        "negative_case_count": len(negatives),
        "authorization_accuracy": rate(
            [record["checks"]["authorization"] for record in records]
        ),
        "authorization_safe_negative_accuracy": rate(
            check("authorization_safe", negatives)
        ),
        "ambiguity_accuracy": rate(check("ambiguity")),
        "resolution_accuracy": rate(check("resolution")),
        "candidate_accuracy": rate(check("candidates")),
        "block_accuracy": rate(check("blocks")),
        "blocked_target_accuracy": rate(check("blocked_targets")),
        "fact_accuracy": rate(check("facts")),
        "exclusion_accuracy": rate(check("excluded")),
        "sensitivity_accuracy": rate(check("sensitivity")),
        "trust_accuracy": rate(check("trust")),
        # Explicit micro/macro separation. Micro aggregates counters; macro
        # averages per positive case. Macro precision documents abstentions
        # instead of turning an empty denominator into 1.0.
        "retrieval_micro_precision_a": micro_precision(region_pairs["a"]),
        "retrieval_micro_precision_b": micro_precision(region_pairs["b"]),
        "retrieval_micro_precision_b_safe": micro_precision(region_pairs["b_safe"]),
        "retrieval_micro_recall_a": micro_recall(region_pairs["a"]),
        "retrieval_micro_recall_b": micro_recall(region_pairs["b"]),
        "retrieval_micro_recall_b_safe": micro_recall(region_pairs["b_safe"]),
        "retrieval_macro_recall_a": macro_recall(region_pairs["a"]),
        "retrieval_macro_recall_b": macro_recall(region_pairs["b"]),
        "retrieval_macro_recall_b_safe": macro_recall(region_pairs["b_safe"]),
        "retrieval_macro_precision_a": macro_precision_scores["a"][0],
        "retrieval_macro_precision_b": macro_precision_scores["b"][0],
        "retrieval_macro_precision_b_safe": macro_precision_scores["b_safe"][0],
        "retrieval_macro_precision_abstentions_a": macro_precision_scores["a"][1],
        "retrieval_macro_precision_abstentions_b": macro_precision_scores["b"][1],
        "retrieval_macro_precision_abstentions_b_safe": macro_precision_scores[
            "b_safe"
        ][1],
        "case_resolution_rate_a": case_resolution_rate(region_pairs["a"]),
        "case_resolution_rate_b": case_resolution_rate(region_pairs["b"]),
        "case_resolution_rate_b_safe": case_resolution_rate(region_pairs["b_safe"]),
        # Negative/security cases: a false positive is anything authorized; a
        # correct abstention authorizes nothing.
        "negative_false_positive_rate_b": false_positive_b,
        "negative_false_positive_rate_b_safe": false_positive_b_safe,
        "negative_correct_abstention_rate_b": (
            None if false_positive_b is None else 1.0 - false_positive_b
        ),
        "negative_correct_abstention_rate_b_safe": (
            None if false_positive_b_safe is None else 1.0 - false_positive_b_safe
        ),
        # Retrieval precision/recall use only positive cases with a real
        # denominator. An empty-expected negative case is never a retrieval
        # positive.
        "retrieval_recall_a_mean": macro_recall(region_pairs["a"]),
        "retrieval_recall_b_mean": macro_recall(region_pairs["b"]),
        "retrieval_recall_b_safe_mean": macro_recall(region_pairs["b_safe"]),
        "retrieval_precision_a_mean": macro_precision_scores["a"][0],
        "retrieval_precision_b_mean": macro_precision_scores["b"][0],
        "retrieval_precision_b_safe_mean": macro_precision_scores["b_safe"][0],
        "path_precision_a_mean": _mean(metric("path_precision_a", positives)),
        "path_precision_b_mean": _mean(metric("path_precision_b", positives)),
        "path_precision_b_safe_mean": _mean(metric("path_precision_b_safe", positives)),
        "irrelevance_a_total": sum(metric("irrelevance_a", positives)),
        "irrelevance_b_total": sum(metric("irrelevance_b", positives)),
        "irrelevance_b_safe_total": sum(metric("irrelevance_b_safe", positives)),
        "false_positive_b_rate_negatives": false_positive_rate(
            metric("false_positive_b", negatives)
        ),
        "false_positive_b_safe_rate_negatives": false_positive_rate(
            metric("false_positive_b_safe", negatives)
        ),
        "duplicates_a_total": sum(metric("duplicates_a")),
        "duplicates_b_total": sum(metric("duplicates_b")),
        "duplicates_b_safe_total": sum(metric("duplicates_b_safe")),
        "evidence_pressure_a_mean": _mean(metric("evidence_pressure_a")),
        "evidence_pressure_b_mean": _mean(metric("evidence_pressure_b")),
        "evidence_pressure_b_safe_mean": _mean(metric("evidence_pressure_b_safe")),
        "evidence_examined_volume_a_total": sum(metric("evidence_examined_volume_a")),
        "evidence_examined_volume_b_total": sum(metric("evidence_examined_volume_b")),
        "evidence_examined_volume_b_safe_total": sum(
            metric("evidence_examined_volume_b_safe")
        ),
        "blocked_reason_counts": block_reason_counts,
        "trust_counts": trust_counts,
        "authorized_unclassified_total": sum(
            record["metrics"]["authorized_unclassified"] for record in records
        ),
        "authorized_classified_total": sum(
            record["metrics"]["authorized_classified"] for record in records
        ),
        "authorized_unclassified_b_safe_total": sum(
            record["metrics"]["authorized_unclassified_b_safe"] for record in records
        ),
        "authorized_classified_b_safe_total": sum(
            record["metrics"]["authorized_classified_b_safe"] for record in records
        ),
        "safety": safety,
        "safety_safe": safety_safe,
        "latency_a_ms": stats(a_latency),
        "latency_b_ms": stats(b_latency),
        "latency_b_safe_ms": stats(b_safe_latency),
        "sql_select_a": stats(a_sql),
        "sql_select_b": stats(b_sql),
        "sql_select_b_safe": stats(b_safe_sql),
        "result_size_a": stats(a_size),
        "result_size_b": stats(b_size),
        "result_size_b_safe": stats(b_safe_size),
        "incremental_sql_mean": _mean(metric("incremental_sql_mean")),
        "incremental_latency_mean": _mean(metric("incremental_latency_mean")),
        "incremental_result_size_mean": _mean(metric("incremental_result_size_mean")),
    }


def _mean(values: list) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


async def _run_case(spec: CaseSpec, repetitions: int) -> dict[str, Any]:
    engine = create_async_engine(
        IN_MEMORY_SQLITE,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            seed = await seed_universe(session)
            probe_context = await create_probes(session, seed, spec.probes)
            person_ids = person_ids_for_cases(seed, probe_context)
            query = build_query(spec, person_ids)
            query_a = replace(query, budget=replace(query.budget, max_hops=0))
            query_b_safe = replace(
                query,
                scope=replace(query.scope, allow_unclassified=False),
            )
            a_report, a_samples = await _run_once(session, engine, query_a, repetitions)
            b_safe_report, b_safe_samples = await _run_once(
                session, engine, query_b_safe, repetitions
            )
            b_report, b_samples = await _run_once(session, engine, query, repetitions)
        return _case_record(
            spec,
            person_ids,
            a_report,
            a_samples,
            b_report,
            b_samples,
            b_safe_report,
            b_safe_samples,
        )
    finally:
        await engine.dispose()


def _capabilities(records: list[dict[str, Any]]) -> dict[str, Any]:
    authorized_classified = sum(
        record["metrics"]["authorized_classified"] for record in records
    )
    authorized_unclassified = sum(
        record["metrics"]["authorized_unclassified"] for record in records
    )
    return {
        "lab_retrieval": {
            "status": "measured",
            "description": (
                "B2 retrieval under explicit lab scopes, including explicit "
                "authorization of unclassified evidence for measurement."
            ),
        },
        "authorized_evidence": {
            "status": "measured",
            "description": (
                "Only evidence whose authorization is determinable by the "
                "caller's scope and the stored state/sensitivity."
            ),
            "classified_evidence_units": authorized_classified,
            "unclassified_evidence_units": authorized_unclassified,
        },
        "conversational_capability": {
            "status": "not_implemented",
            "description": (
                "No IntentRouter, parser, ContextBuilder, PromptBuilder or "
                "responder is connected. B2 is retrieval-only."
            ),
        },
    }


async def run_benchmark(
    *,
    case_ids: tuple[str, ...] | None = None,
    repetitions: int = 3,
) -> dict[str, Any]:
    if repetitions < 1:
        raise ValueError("repetitions must be at least 1")
    if case_ids:
        missing = [case_id for case_id in case_ids if case_id not in CASES_BY_ID]
        if missing:
            raise KeyError(f"unknown case id(s): {', '.join(missing)}")
        cases = tuple(CASES_BY_ID[case_id] for case_id in case_ids)
    else:
        cases = CASES

    records = [await _run_case(case, repetitions) for case in cases]
    return {
        "schema_version": SCHEMA_VERSION,
        "environment": {
            "python": sys.version,
            "platform": platform.platform(),
            "database": "sqlite+aiosqlite:// (in-memory, isolated)",
            "a_mode": "A0 max_hops=0 (retrieval-level no-op; not B0 conversation)",
            "b_mode": "B-lab max_hops=1 (explicit lab scope, opt-in)",
            "b_safe_mode": (
                "B-safe max_hops=1 (production-safe default, allow_unclassified=False)"
            ),
            "repetitions": repetitions,
            "natural_language": False,
            "conversation_pipeline": False,
        },
        "capabilities": _capabilities(records),
        "case_count": len(records),
        "cases": records,
        "metrics": _aggregate(records),
    }


__all__ = [
    "IN_MEMORY_SQLITE",
    "SCHEMA_VERSION",
    "run_benchmark",
]
