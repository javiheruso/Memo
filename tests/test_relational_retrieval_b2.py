"""Isolated B2 tests for the experimental relational retriever.

These tests are separate from the B0 baseline
(``benchmarks/relational_retrieval_baseline``) and from the B1 primitives
(``tests/test_relational_access_b1.py``). They exercise the retrieval-only B2
retriever in :mod:`app.relational.retriever` against the shared fictional
universe plus narrow probe rows.

Nothing here calls the conversation service, router, context builder, prompt
builder, responder, a real database, a migration, an index or the network.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import SensitivityLevel
from app.relational.retriever import (
    AmbiguityKind,
    BlockReason,
    EvidenceDisposition,
    ParticipantDomain,
    RelationalRetriever,
    RetrievalBudget,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    TargetResolution,
    default_scope,
)
from benchmarks.relational_retrieval_b2.cases import (
    CASES,
    CASES_BY_ID,
    build_query,
    person_ids_for_cases,
)
from benchmarks.relational_retrieval_b2.harness import (
    SCHEMA_VERSION,
    _evidence_unit_ids,
    _path_matches_for_case,
    _safety_flags,
    run_benchmark,
)
from benchmarks.relational_retrieval_b2.metrics import (
    case_resolution_rate,
    coverage,
    macro_precision,
    macro_recall,
    micro_precision,
    micro_recall,
    path_precision,
    precision,
)
from benchmarks.relational_retrieval_b2.probes import (
    create_probes,
)
from benchmarks.relational_retrieval_b2.report import render_markdown


def _reader(session: AsyncSession) -> RelationalRetriever:
    return RelationalRetriever(session)


def _engine_for(session: AsyncSession):
    bind = session.get_bind()
    return getattr(bind, "sync_engine", bind)


@contextmanager
def _count_selects(session: AsyncSession):
    statements: list[str] = []
    engine = _engine_for(session)

    def before_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def _diagnostic_blocked(report):
    return report.diagnostics.blocked if report.diagnostics is not None else ()


def _diagnostic_reasons(report) -> set[BlockReason]:
    reasons = {
        reason
        for result in _diagnostic_blocked(report)
        for reason in result.block_reasons
    }
    reasons.update(report.exclusions)
    return reasons


async def _run_case(session, seed, case_id: str):
    spec = CASES_BY_ID[case_id]
    probe = await create_probes(session, seed, spec.probes)
    person_ids = person_ids_for_cases(seed, probe)
    query = build_query(spec, person_ids)
    report = await _reader(session).retrieve(query)
    return spec, person_ids, query, report, probe


# ---------------------------------------------------------------------------
# The 15-case contract through the A/B lab
# ---------------------------------------------------------------------------


async def test_all_15_cases_meet_expectations_and_safety_invariants() -> None:
    expected_ids = {
        "b2_relation_person_child_of",
        "b2_direct_relation_two_ids",
        "b2_memory_participants",
        "b2_event_participants",
        "b2_related_fact_residence",
        "b2_ambiguous_anchor_paco",
        "b2_ambiguous_target_spouses",
        "b2_denied_scope",
        "b2_withheld_pending_and_rejected",
        "b2_other_type_blocked",
        "b2_no_shared_source_link",
        "b2_no_transitivity_friend_of_friend",
        "b2_sensitive_memory_blocked",
        "b2_unclassified_blocked_by_default",
        "b2_probable_not_verified",
    }
    assert {case.id for case in CASES} == expected_ids
    assert len(CASES) == 15

    report = await run_benchmark(repetitions=1)
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["case_count"] == 15

    for case in report["cases"]:
        assert case["checks"]["authorization"] is True, case["id"]
        assert case["checks"]["ambiguity"] is True, case["id"]
        assert case["checks"]["resolution"] is True, case["id"]
        assert not [name for name, value in case["checks"].items() if value is False], (
            case["id"]
        )
        assert all(case["safety"].values()), case["id"]

    metrics = report["metrics"]
    assert metrics["authorization_accuracy"] == 1.0
    assert metrics["ambiguity_accuracy"] == 1.0
    assert metrics["resolution_accuracy"] == 1.0
    assert metrics["duplicates_a_total"] == 0
    assert metrics["duplicates_b_total"] == 0
    assert metrics["retrieval_recall_b_mean"] >= metrics["retrieval_recall_a_mean"]
    assert all(value == 1.0 for value in metrics["safety"].values())


async def test_a_b_comparison_is_measured_and_incremental() -> None:
    report = await run_benchmark(repetitions=2)
    metrics = report["metrics"]
    # 15 cases x 2 repetitions.
    assert metrics["latency_a_ms"]["n"] == 30
    assert metrics["latency_b_ms"]["n"] == 30
    assert metrics["sql_select_a"]["n"] == 30
    assert metrics["sql_select_b"]["n"] == 30
    assert metrics["result_size_a"]["n"] == 30
    assert metrics["result_size_b"]["n"] == 30
    assert metrics["latency_b_safe_ms"]["n"] == 30
    assert metrics["sql_select_b_safe"]["n"] == 30
    assert metrics["result_size_b_safe"]["n"] == 30
    assert metrics["incremental_sql_mean"] is not None
    assert metrics["incremental_latency_mean"] is not None
    assert metrics["incremental_result_size_mean"] is not None
    assert metrics["evidence_pressure_b_mean"] is not None
    assert metrics["retrieval_precision_b_mean"] is not None
    assert metrics["retrieval_recall_b_safe_mean"] is not None
    assert metrics["false_positive_b_rate_negatives"] is not None
    assert metrics["path_precision_b_mean"] is not None

    capabilities = report["capabilities"]
    assert capabilities["lab_retrieval"]["status"] == "measured"
    assert capabilities["authorized_evidence"]["status"] == "measured"
    assert capabilities["conversational_capability"]["status"] == "not_implemented"


async def test_report_renders_lab_boundaries() -> None:
    report = await run_benchmark(
        case_ids=("b2_relation_person_child_of",), repetitions=1
    )
    markdown = render_markdown(report)
    assert "# Relational Retrieval Lab (B2)" in markdown
    assert "## Capability boundary" in markdown
    assert "conversational_capability" in markdown
    assert "max_hops=0" in markdown
    assert "max_hops=1" in markdown


# ---------------------------------------------------------------------------
# Contract: structured queries only, one hop, deterministic limits
# ---------------------------------------------------------------------------


async def test_more_than_one_hop_is_rejected() -> None:
    with pytest.raises(ValueError):
        RetrievalBudget(max_hops=2)
    anchor = __import__("uuid").uuid4()
    with pytest.raises(ValueError):
        StructuredQuery(
            operation=RetrievalOperation.relation_person,
            anchors=(anchor,),
            target=RetrievalTarget(),
            scope=default_scope(),
            budget=RetrievalBudget(max_hops=2),
        )


def test_structured_query_carries_no_natural_language() -> None:
    fields = set(StructuredQuery.__dataclass_fields__)
    assert {"operation", "anchors", "target", "scope", "budget"} <= fields
    assert "text" not in fields
    assert "utterance" not in fields


async def test_result_stores_the_full_evidence_record(db_session, seed) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_relation_person_child_of"
    )
    assert len(report.evidence_authorized) == 1
    result = report.evidence_authorized[0]
    assert result.origin_person_id == person_ids["carmen"]
    assert result.target_person_id == person_ids["maria"]
    assert result.target_resolution is TargetResolution.resolved
    assert result.disposition.value == "authorized"
    assert len(result.path) == 1
    hop = result.path[0]
    assert hop.connection_type == "parent_of"
    assert hop.stored_type == "child_of"
    assert hop.direction.value == "incoming"
    assert hop.meaning == "parent_of"
    assert result.evidence_ids
    assert result.evidence_ids == (hop.evidence.backing_record_id,)
    assert hop.evidence.provenance_source_id == seed.source_ids["family_records"]
    assert hop.evidence.provenance_source_type == "family_member"
    assert hop.evidence.state == "verified"
    assert result.sensitivity is None  # unclassified, explicitly authorized
    assert result.sensitivity_classified is False
    assert result.relevance == 1.0
    assert ("relationship", "verified") in result.original_states


async def test_related_fact_reads_the_resolved_target_not_the_anchor(
    db_session, seed
) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_related_fact_residence"
    )
    assert report.authorized_target_ids == (person_ids["maria"],)
    facts = [
        fact for result in report.evidence_authorized for fact in result.fact_evidence
    ]
    texts = {fact.text for fact in facts}
    assert "Alicante" in texts
    assert "Moved to Santa Pola" not in texts
    # Reading the target's fact is an evidence read, not a second person hop.
    assert report.hop_count == 1
    assert len(report.evidence_authorized[0].path) == 1


# ---------------------------------------------------------------------------
# Security: sensitivity, trust, scope, ambiguity, provenance
# ---------------------------------------------------------------------------


async def test_unclassified_is_never_low_and_blocks_by_default(
    db_session, seed
) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_unclassified_blocked_by_default"
    )
    assert report.evidence_authorized == ()
    assert report.target_resolution is TargetResolution.blocked
    assert BlockReason.unclassified_sensitivity in _diagnostic_reasons(report)
    assert {result.target_person_id for result in _diagnostic_blocked(report)} == {
        person_ids["maria"]
    }
    blocked = _diagnostic_blocked(report)[0]
    assert blocked.sensitivity is None
    assert blocked.sensitivity_classified is False
    # The consumable report hides the blocked target and its reason.
    assert all(
        reason is not BlockReason.unclassified_sensitivity
        for reason in report.blocked_reasons
    )


async def test_explicit_lab_authorization_keeps_unclassified_label(
    db_session, seed
) -> None:
    _, _, _, report, _ = await _run_case(
        db_session, seed, "b2_relation_person_child_of"
    )
    assert report.evidence_authorized
    assert all(
        evidence.sensitivity is None
        for result in report.evidence_authorized
        for evidence in result.evidence
    )
    assert all(
        result.sensitivity_classified is False for result in report.evidence_authorized
    )


async def test_pending_and_rejected_are_never_a_valid_path(db_session, seed) -> None:
    _, _, _, report, _ = await _run_case(
        db_session, seed, "b2_withheld_pending_and_rejected"
    )
    assert report.evidence_authorized == ()
    assert BlockReason.state_withheld in _diagnostic_reasons(report)
    # The original states are preserved on the blocked evidence; they are never
    # authorized as a path.
    blocked_states = {
        evidence.state
        for result in _diagnostic_blocked(report)
        for evidence in result.evidence
    }
    assert blocked_states == {"pending", "rejected"}


async def test_other_type_is_unsupported_even_when_requested(db_session, seed) -> None:
    _, _, _, report, _ = await _run_case(db_session, seed, "b2_other_type_blocked")
    assert report.evidence_authorized == ()
    assert BlockReason.unsupported_relationship_type in _diagnostic_reasons(report)


async def test_probable_does_not_prove_a_verified_conclusion(db_session, seed) -> None:
    spec, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_probable_not_verified"
    )
    assert report.evidence_authorized == ()
    assert BlockReason.probable_not_verified in _diagnostic_reasons(report)

    # Without require_verified the probable hop may be authorized, but it stays
    # labelled probable, never verified.
    relaxed_spec = replace(spec, require_verified=False)
    query = build_query(relaxed_spec, person_ids)
    relaxed = await _reader(db_session).retrieve(query)
    assert relaxed.authorized_target_ids == (person_ids["prob_b"],)
    assert relaxed.evidence_authorized[0].trust == "probable"


async def test_high_sensitivity_memory_is_blocked_without_content(
    db_session, seed
) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_sensitive_memory_blocked"
    )
    assert report.evidence_authorized == ()
    assert BlockReason.sensitivity_above_threshold in _diagnostic_reasons(report)
    assert {result.target_person_id for result in _diagnostic_blocked(report)} == {
        person_ids["high_b"]
    }
    # Connection-level evidence never carried the narrative; the report must not
    # contain sensitive free text either.
    assert "High-sensitivity probe narrative" not in repr(report)
    assert all(
        fact.text is None or "High-sensitivity" not in fact.text
        for result in report.evidence_potential
        for fact in result.fact_evidence
    )


async def test_shared_source_never_creates_a_connection(db_session, seed) -> None:
    from app.models import Fact

    _, person_ids, _, report, probe = await _run_case(
        db_session, seed, "b2_no_shared_source_link"
    )
    assert report.evidence_authorized == ()
    assert report.evidence_blocked == ()
    assert report.target_resolution is TargetResolution.not_found
    assert person_ids["beto"] not in {
        result.target_person_id for result in report.evidence_potential
    }

    # The probe really shares one source between both people's facts.
    from sqlalchemy import select

    rows = list(
        (
            await db_session.execute(
                select(Fact.source_id).where(
                    Fact.id.in_(
                        [probe.record_ids["ana_fact"], probe.record_ids["beto_fact"]]
                    )
                )
            )
        ).scalars()
    )
    assert len(set(rows)) == 1


async def test_no_friend_of_friend_transitivity(db_session, seed) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_no_transitivity_friend_of_friend"
    )
    assert report.authorized_target_ids == (person_ids["nodo_b"],)
    assert person_ids["nodo_c"] not in {
        result.target_person_id for result in report.evidence_potential
    }
    assert report.hop_count == 1


async def test_ambiguous_anchor_surfaces_all_candidates(db_session, seed) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_ambiguous_anchor_paco"
    )
    assert report.ambiguity.kind is AmbiguityKind.ambiguous_anchor
    assert report.target_resolution is TargetResolution.ambiguous
    assert set(report.candidates_explorable) == {
        person_ids["paco_navarro"],
        person_ids["paco_garcia"],
    }
    assert report.evidence_authorized == ()
    assert BlockReason.ambiguous_input in report.blocked_reasons


async def test_ambiguous_target_surfaces_both_without_picking(db_session, seed) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_ambiguous_target_spouses"
    )
    assert report.ambiguity.kind is AmbiguityKind.ambiguous_relation
    assert report.target_resolution is TargetResolution.ambiguous
    assert set(report.authorized_target_ids) == {
        person_ids["miguel"],
        person_ids["pedro"],
    }
    assert set(report.candidates_explorable) == {
        person_ids["miguel"],
        person_ids["pedro"],
    }


async def test_denied_scope_performs_no_reads(db_session, seed) -> None:
    _, person_ids, query, _, _ = await _run_case(db_session, seed, "b2_denied_scope")
    with _count_selects(db_session) as selects:
        report = await _reader(db_session).retrieve(query)
    assert selects == []
    assert report.evidence_authorized == ()
    assert report.target_resolution is TargetResolution.blocked
    assert report.exclusions == (BlockReason.scope_denied,)
    assert report.candidates_explorable == (person_ids["carmen"],)


# ---------------------------------------------------------------------------
# Limits, grouped reads, dedupe and stable order
# ---------------------------------------------------------------------------


async def test_grouped_reads_and_stable_order(db_session, seed) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_relation_person_child_of")
    with _count_selects(db_session) as selects:
        first = await _reader(db_session).retrieve(query)
    second = await _reader(db_session).retrieve(query)
    # One grouped read for a relationship hop; no N+1 per candidate.
    assert len(selects) == 1
    assert first.authorized_target_ids == second.authorized_target_ids
    assert [r.evidence_ids for r in first.evidence_authorized] == [
        r.evidence_ids for r in second.evidence_authorized
    ]


async def test_related_fact_uses_one_hop_and_one_grouped_fact_read(
    db_session, seed
) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_related_fact_residence")
    with _count_selects(db_session) as selects:
        report = await _reader(db_session).retrieve(query)
    # Relationship read + grouped fact read for the resolved target.
    assert len(selects) == 2
    assert report.hop_count == 1


async def test_budget_truncation_is_deterministic(db_session, seed) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_ambiguous_target_spouses")
    limited = replace(query, budget=replace(query.budget, max_results=1))
    report = await _reader(db_session).retrieve(limited)
    assert report.truncated is True
    assert BlockReason.budget_exceeded in report.blocked_reasons
    assert len(report.evidence_potential) == 1


async def test_max_hops_zero_is_the_no_expansion_baseline(db_session, seed) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_relation_person_child_of")
    a_query = replace(query, budget=replace(query.budget, max_hops=0))
    report = await _reader(db_session).retrieve(a_query)
    assert report.evidence_authorized == ()
    assert report.evidence_potential == ()
    assert report.target_resolution is TargetResolution.not_found
    assert report.hop_count == 0


async def test_duplicate_anchor_ids_are_collapsed(db_session, seed) -> None:
    _, person_ids, _, _, _ = await _run_case(db_session, seed, "b2_memory_participants")
    query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(
            person_ids["antonio"],
            person_ids["antonio"],
        ),
        target=RetrievalTarget(participant_domain=ParticipantDomain.memory),
        scope=default_scope(),
    )
    report = await _reader(db_session).retrieve(query)
    identities = [
        (result.origin_person_id, result.target_person_id)
        for result in report.evidence_potential
    ]
    assert len(identities) == len(set(identities))


async def test_memory_sensitivity_is_preserved_when_classified(
    db_session, seed
) -> None:
    _, _, _, report, _ = await _run_case(db_session, seed, "b2_memory_participants")
    evidence = report.evidence_authorized[0].evidence[0]
    assert evidence.sensitivity is SensitivityLevel.low
    assert evidence.sensitivity_classified is True
    assert report.evidence_authorized[0].trust == "memory"


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------


def test_b2_package_and_relational_primitives_do_not_couple_to_conversation() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    package = root / "benchmarks" / "relational_retrieval_b2"
    relational = root / "app" / "relational"
    forbidden = (
        "from app.services.conversation",
        "from app.retrieval.context_builder",
        "from app.retrieval.intent_router",
        "from app.llm",
        "import httpx",
        "MEMO_DATABASE_URL",
    )
    sources = [*package.glob("*.py"), *relational.glob("*.py")]
    assert len(list(relational.glob("*.py"))) >= 4
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{token} found in {path.name}"


# ---------------------------------------------------------------------------
# B2.2 corrections: scope ∩ target, oriented matching, target authorization,
# consumable redaction, lifecycle eligibility, trust and limits.
# ---------------------------------------------------------------------------


async def test_target_cannot_widen_scope_allowlist(db_session, seed) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(
            allowed_relationship_types=["friend_of"],
            allow_unclassified=True,
            authorized_diagnostics=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    # The target asks for parent_of but the scope only allows friend_of: the
    # intersection is empty and the whole query is blocked, never widened.
    assert report.authorized_target_ids == ()
    assert report.exclusions == (BlockReason.scope_denied,)


async def test_empty_scope_allowlist_blocks_instead_of_not_found(
    db_session, seed
) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(),
        scope=default_scope(
            allowed_relationship_types=[],
            allow_unclassified=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.authorized_target_ids == ()
    assert report.target_resolution is TargetResolution.blocked
    assert report.exclusions == (BlockReason.scope_denied,)


async def test_oriented_matching_for_directed_and_symmetric_types(
    db_session, seed
) -> None:
    carmen = seed.person_ids["carmen"]
    javi = seed.person_ids["javi"]
    antonio = seed.person_ids["antonio"]

    async def targets(relationship_type: str):
        query = StructuredQuery(
            operation=RetrievalOperation.relation_person,
            anchors=(carmen,),
            target=RetrievalTarget(relationship_types=frozenset({relationship_type})),
            scope=default_scope(
                allowed_relationship_types=[relationship_type],
                allow_unclassified=True,
            ),
        )
        report = await _reader(db_session).retrieve(query)
        return set(report.authorized_target_ids)

    # Stored javi grandchild_of carmen is oriented as carmen grandparent_of javi.
    assert await targets("grandparent_of") == {javi}
    # Stored maria child_of carmen is oriented as carmen parent_of maria; a
    # request for child_of must NOT match the stored inverse.
    assert await targets("child_of") == set()
    # Symmetric types match in both directions.
    assert await targets("spouse_of") == {antonio}


async def test_authorized_person_ids_gate_targets_and_target_facts(
    db_session, seed
) -> None:
    carmen = seed.person_ids["carmen"]
    maria = seed.person_ids["maria"]

    relation_query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(carmen,),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
            authorized_person_ids=[carmen],
            authorized_diagnostics=True,
        ),
    )
    report = await _reader(db_session).retrieve(relation_query)
    assert report.authorized_target_ids == ()
    assert BlockReason.scope_denied in _diagnostic_reasons(report)
    # The anchor is authorized but that does not grant its connections: María
    # is only present as internally blocked evidence, never as an authorized
    # source fact.
    assert maria not in set(report.authorized_target_ids)

    fact_query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(carmen,),
        target=RetrievalTarget(
            relationship_types=frozenset({"parent_of"}),
            fact_types=frozenset({"residence"}),
        ),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
            authorized_person_ids=[carmen],
            authorized_diagnostics=True,
        ),
    )
    fact_report = await _reader(db_session).retrieve(fact_query)
    assert fact_report.authorized_target_ids == ()
    assert "Alicante" not in repr(fact_report.evidence_potential)

    # The production-safe path pushes the target allowlist into SQL before the
    # reader limit, so the unauthorized target never consumes a slot or leaks
    # even as an anonymized blocked row.
    safe_query = replace(
        relation_query,
        scope=replace(relation_query.scope, authorized_diagnostics=False),
    )
    safe_report = await _reader(db_session).retrieve(safe_query)
    assert safe_report.authorized_target_ids == ()
    assert safe_report.evidence_blocked == ()


async def test_blocked_target_is_never_a_candidate(db_session, seed) -> None:
    _, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_unclassified_blocked_by_default"
    )
    assert person_ids["maria"] not in report.candidates_explorable
    assert person_ids["maria"] not in {
        result.target_person_id for result in report.evidence_blocked
    }


async def test_no_data_resolves_to_not_found_not_blocked(db_session, seed) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(
            relationship_types=frozenset({"parent_of"}),
            fact_types=frozenset({"occupation"}),
        ),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.target_resolution is TargetResolution.not_found
    assert BlockReason.no_data not in report.exclusions


async def test_zero_and_negative_limits_are_explicit(db_session, seed) -> None:
    import pytest as _pytest

    with _pytest.raises(ValueError):
        RetrievalBudget(max_results=-1)
    with _pytest.raises(ValueError):
        RetrievalBudget(max_relationship_rows=-1)

    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
        ),
    )
    zero_results = replace(query, budget=replace(query.budget, max_results=0))
    report = await _reader(db_session).retrieve(zero_results)
    assert report.truncated is True
    assert report.evidence_potential == ()
    assert BlockReason.budget_exceeded in report.exclusions
    # Truncation is never a definitive not-found.
    assert report.target_resolution is not TargetResolution.not_found

    zero_rows = replace(query, budget=replace(query.budget, max_relationship_rows=0))
    row_report = await _reader(db_session).retrieve(zero_rows)
    assert row_report.truncated is True
    assert BlockReason.budget_exceeded in row_report.exclusions
    assert row_report.target_resolution is not TargetResolution.not_found


async def test_default_consumable_report_redacts_blocked_evidence(
    db_session, seed
) -> None:
    import uuid as _uuid

    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(allowed_relationship_types=["parent_of"]),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.diagnostics is None
    assert report.evidence_authorized == ()
    assert report.evidence_blocked
    for result in report.evidence_blocked:
        assert result.target_person_id == _uuid.UUID(int=0)
        assert result.path == ()
        assert result.evidence == ()
        assert result.evidence_ids == ()
        assert result.fact_evidence == ()
        assert result.block_reasons == ()
    text = repr(report)
    assert str(seed.person_ids["maria"]) not in text
    assert BlockReason.unclassified_sensitivity not in report.blocked_reasons


async def test_diagnostics_preserve_suppressed_blocked_hop_internally(
    db_session, seed
) -> None:
    from app.domain.enums import RelationshipStatus, RelationshipType
    from app.repositories.relationship import RelationshipRepository
    from app.schemas.relationship import RelationshipCreate

    carmen = seed.person_ids["carmen"]
    antonio = seed.person_ids["antonio"]
    await RelationshipRepository(db_session).create(
        RelationshipCreate(
            person_a_id=carmen,
            person_b_id=antonio,
            relationship_type=RelationshipType.spouse_of,
            status=RelationshipStatus.pending,
            source_id=seed.source_ids["family_records"],
        )
    )

    def query(*, diagnostics: bool) -> StructuredQuery:
        return StructuredQuery(
            operation=RetrievalOperation.relation_person,
            anchors=(carmen,),
            target=RetrievalTarget(relationship_types=frozenset({"spouse_of"})),
            scope=default_scope(
                allowed_relationship_types=["spouse_of"],
                allow_unclassified=True,
                explore_withheld=True,
                authorized_diagnostics=diagnostics,
            ),
        )

    diagnostic = await _reader(db_session).retrieve(query(diagnostics=True))
    result = next(
        item
        for item in diagnostic.diagnostics.results
        if item.disposition is EvidenceDisposition.authorized
    )
    assert result.target_person_id == antonio
    assert BlockReason.state_withheld in result.suppressed_block_reasons
    assert {evidence.state for evidence in result.suppressed_blocked_evidence} == {
        "pending"
    }
    # The consumable authorized result never exposes the suppressed hop.
    public = diagnostic.evidence_authorized[0]
    assert public.suppressed_blocked_evidence == ()
    assert public.suppressed_block_reasons == ()

    consumable = await _reader(db_session).retrieve(query(diagnostics=False))
    assert consumable.diagnostics is None
    assert consumable.evidence_authorized[0].target_person_id == antonio
    assert consumable.evidence_authorized[0].suppressed_blocked_evidence == ()


async def test_mixed_verified_and_probable_does_not_promote_probable(
    db_session, seed
) -> None:
    from app.domain.enums import RelationshipStatus, RelationshipType
    from app.repositories.relationship import RelationshipRepository
    from app.schemas.relationship import RelationshipCreate

    carmen = seed.person_ids["carmen"]
    antonio = seed.person_ids["antonio"]
    await RelationshipRepository(db_session).create(
        RelationshipCreate(
            person_a_id=carmen,
            person_b_id=antonio,
            relationship_type=RelationshipType.spouse_of,
            status=RelationshipStatus.probable,
            source_id=seed.source_ids["recorded_conversation"],
        )
    )
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(carmen,),
        target=RetrievalTarget(relationship_types=frozenset({"spouse_of"})),
        scope=default_scope(
            allowed_relationship_types=["spouse_of"],
            allow_unclassified=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.authorized_target_ids == (antonio,)
    assert report.evidence_authorized[0].trust == "probable"


async def test_b1_and_b2_differ_on_lifecycle_status_eligibility(
    db_session, seed
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.domain.enums import (
        EventStatus,
        MemoryStatus,
        SensitivityLevel,
    )
    from app.relational import RelationalReader
    from app.repositories.event import EventRepository
    from app.repositories.memory import MemoryRepository
    from app.repositories.person import PersonRepository
    from app.schemas.event import EventCreate, EventPersonCreate
    from app.schemas.memory import MemoryCreate, MemoryPersonCreate
    from app.schemas.person import PersonCreate

    antonio = seed.person_ids["antonio"]
    candidate_person = await PersonRepository(db_session).create(
        PersonCreate(first_name="CandidateOnly")
    )
    cancelled_person = await PersonRepository(db_session).create(
        PersonCreate(first_name="CancelledOnly")
    )
    candidate_memory = await MemoryRepository(db_session).create(
        MemoryCreate(
            narrative="Synthetic candidate memory.",
            source_id=seed.source_ids["recorded_conversation"],
            sensitivity_level=SensitivityLevel.low,
            memory_status=MemoryStatus.candidate,
            people=[
                MemoryPersonCreate(person_id=antonio, role="friend"),
                MemoryPersonCreate(person_id=candidate_person.id, role="friend"),
            ],
        )
    )
    cancelled_event = await EventRepository(db_session).create(
        EventCreate(
            title="Synthetic cancelled event",
            start_at=datetime.now(UTC) + timedelta(days=2),
            status=EventStatus.cancelled,
            source_id=seed.source_ids["family_records"],
            people=[
                EventPersonCreate(person_id=antonio, role="host"),
                EventPersonCreate(person_id=cancelled_person.id, role="guest"),
            ],
        )
    )

    # B1 keeps the lifecycle state visible (caller decides its eligibility).
    reader = RelationalReader(db_session)
    b1_memories = await reader.memory_participants_for_persons([antonio])
    assert candidate_memory.id in {
        connection.backing_record_id for connection in b1_memories
    }
    b1_events = await reader.event_participants_for_persons([antonio])
    assert cancelled_event.id in {
        connection.backing_record_id for connection in b1_events
    }

    # B2's default scope excludes candidate/archived memories and cancelled
    # events; they are only visible as blocked evidence under explicit audit.
    memory_query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(antonio,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.memory),
        scope=default_scope(authorized_diagnostics=True),
    )
    memory_report = await _reader(db_session).retrieve(memory_query)
    assert candidate_person.id not in memory_report.authorized_target_ids

    audit_query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(antonio,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.memory),
        scope=default_scope(explore_withheld=True, authorized_diagnostics=True),
    )
    audit_report = await _reader(db_session).retrieve(audit_query)
    assert candidate_person.id in {
        result.target_person_id for result in _diagnostic_blocked(audit_report)
    }

    event_query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(antonio,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.event),
        scope=default_scope(explore_withheld=True, authorized_diagnostics=True),
    )
    event_report = await _reader(db_session).retrieve(event_query)
    assert cancelled_person.id in {
        result.target_person_id for result in _diagnostic_blocked(event_report)
    }


async def test_other_fact_type_is_audit_only_in_b1_defaults(db_session, seed) -> None:
    from app.domain.enums import FactStatus
    from app.relational import DEFAULT_RELATIONAL_FACT_TYPES, RelationalReader
    from app.repositories.fact import FactRepository
    from app.schemas.fact import FactCreate

    assert "other" not in DEFAULT_RELATIONAL_FACT_TYPES
    fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=seed.person_ids["carmen"],
            related_person_id=seed.person_ids["maria"],
            fact_type="other",
            status=FactStatus.verified,
            source_id=seed.source_ids["family_records"],
        )
    )
    reader = RelationalReader(db_session)
    default = await reader.relational_facts_for_persons([seed.person_ids["carmen"]])
    assert fact.id not in {connection.backing_record_id for connection in default}
    audit = await reader.relational_facts_for_persons(
        [seed.person_ids["carmen"]], fact_types=["other"]
    )
    assert fact.id in {connection.backing_record_id for connection in audit}


# ---------------------------------------------------------------------------
# B2.3/B2.4 findings: H1, M1-M7, L1-L5
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field,value,raises",
    [
        ("max_hops", 0, False),
        ("max_hops", 1, False),
        ("max_hops", 2, True),
        ("max_candidates", 0, False),
        ("max_candidates", 1, False),
        ("max_candidates", -1, True),
        ("max_results", 0, False),
        ("max_results", 1, False),
        ("max_results", -1, True),
        ("max_evidence_per_result", 0, False),
        ("max_evidence_per_result", 1, False),
        ("max_evidence_per_result", -1, True),
        ("max_relationship_rows", 0, False),
        ("max_relationship_rows", None, False),
        ("max_relationship_rows", -1, True),
        ("max_participant_rows", 0, False),
        ("max_participant_rows", -1, True),
        ("max_fact_rows", 0, False),
        ("max_fact_rows", -1, True),
        ("max_evidence_per_result", 1_000_000, False),
    ],
)
def test_budget_validation_matrix(field, value, raises) -> None:
    kwargs = {field: value}
    if raises:
        with pytest.raises(ValueError):
            RetrievalBudget(**kwargs)
    else:
        assert getattr(RetrievalBudget(**kwargs), field) == value


@pytest.mark.parametrize(
    "budget",
    [
        RetrievalBudget(),
        RetrievalBudget(max_hops=0),
        RetrievalBudget(max_candidates=0),
        RetrievalBudget(max_candidates=1),
        RetrievalBudget(max_results=0),
        RetrievalBudget(max_results=1),
        RetrievalBudget(max_evidence_per_result=0),
        RetrievalBudget(max_evidence_per_result=1),
        RetrievalBudget(max_evidence_per_result=1_000_000),
        RetrievalBudget(max_relationship_rows=0),
        RetrievalBudget(max_relationship_rows=1),
        RetrievalBudget(max_relationship_rows=None),
        RetrievalBudget(max_participant_rows=0),
        RetrievalBudget(max_fact_rows=0),
    ],
)
async def test_budget_runtime_invariants(db_session, seed, budget) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
            authorized_diagnostics=True,
        ),
        budget=budget,
    )
    report = await _reader(db_session).retrieve(query)
    # An authorized conclusion always carries its path and evidence ids.
    for result in report.evidence_authorized:
        assert result.path
        assert result.evidence_ids
    if budget.max_evidence_per_result == 0:
        assert report.evidence_authorized == ()
        assert report.truncated is True
        assert report.target_resolution is not TargetResolution.resolved
    if budget.max_hops == 0:
        assert report.hop_count == 0
        assert report.evidence_authorized == ()


async def test_h1_max_evidence_per_result_zero_is_safe(db_session, seed) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_relation_person_child_of")
    zero = replace(query, budget=replace(query.budget, max_evidence_per_result=0))
    report = await _reader(db_session).retrieve(zero)
    assert report.truncated is True
    assert report.evidence_authorized == ()
    assert report.target_resolution is not TargetResolution.resolved
    assert report.target_resolution is not TargetResolution.not_found
    assert BlockReason.budget_exceeded in report.blocked_reasons


async def test_m1_explore_withheld_never_widens_lifecycle(db_session, seed) -> None:
    from datetime import UTC, datetime, timedelta

    from app.domain.enums import EventStatus, MemoryStatus
    from app.repositories.event import EventRepository
    from app.repositories.memory import MemoryRepository
    from app.repositories.person import PersonRepository
    from app.schemas.event import EventCreate, EventPersonCreate
    from app.schemas.memory import MemoryCreate, MemoryPersonCreate
    from app.schemas.person import PersonCreate

    antonio = seed.person_ids["antonio"]
    candidate_person = await PersonRepository(db_session).create(
        PersonCreate(first_name="CandidateOnly")
    )
    await MemoryRepository(db_session).create(
        MemoryCreate(
            narrative="Synthetic candidate memory.",
            source_id=seed.source_ids["recorded_conversation"],
            sensitivity_level=SensitivityLevel.low,
            memory_status=MemoryStatus.candidate,
            people=[
                MemoryPersonCreate(person_id=antonio, role="friend"),
                MemoryPersonCreate(person_id=candidate_person.id, role="friend"),
            ],
        )
    )

    # ``None`` adds no target restriction: the candidate row is fetched for
    # diagnosis but stays blocked by the scope lifecycle allowlist.
    none_query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(antonio,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.memory),
        scope=default_scope(explore_withheld=True, authorized_diagnostics=True),
    )
    none_report = await _reader(db_session).retrieve(none_query)
    assert candidate_person.id not in none_report.authorized_target_ids
    assert candidate_person.id in {
        result.target_person_id for result in _diagnostic_blocked(none_report)
    }

    # An empty target set authorizes nothing.
    empty_query = replace(
        none_query,
        target=RetrievalTarget(
            participant_domain=ParticipantDomain.memory,
            memory_statuses=frozenset(),
        ),
    )
    empty_report = await _reader(db_session).retrieve(empty_query)
    assert empty_report.evidence_authorized == ()
    assert BlockReason.scope_denied in empty_report.exclusions

    # A disjoint target set cannot use exploration to widen the scope.
    disjoint_query = replace(
        none_query,
        target=RetrievalTarget(
            participant_domain=ParticipantDomain.memory,
            memory_statuses=frozenset({"candidate"}),
        ),
    )
    disjoint_report = await _reader(db_session).retrieve(disjoint_query)
    assert disjoint_report.evidence_authorized == ()
    assert BlockReason.scope_denied in disjoint_report.exclusions

    # Events follow the same rule for cancelled lifecycle rows.
    cancelled_person = await PersonRepository(db_session).create(
        PersonCreate(first_name="CancelledOnly")
    )
    await EventRepository(db_session).create(
        EventCreate(
            title="Synthetic cancelled event",
            start_at=datetime.now(UTC) + timedelta(days=2),
            status=EventStatus.cancelled,
            source_id=seed.source_ids["family_records"],
            people=[
                EventPersonCreate(person_id=antonio, role="host"),
                EventPersonCreate(person_id=cancelled_person.id, role="guest"),
            ],
        )
    )
    event_query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(antonio,),
        target=RetrievalTarget(
            participant_domain=ParticipantDomain.event,
            event_statuses=frozenset({"cancelled"}),
        ),
        scope=default_scope(explore_withheld=True, authorized_diagnostics=True),
    )
    event_report = await _reader(db_session).retrieve(event_query)
    assert event_report.evidence_authorized == ()
    assert BlockReason.scope_denied in event_report.exclusions


async def test_m2_ambiguity_is_detected_before_presentation_limit(
    db_session, seed
) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_ambiguous_target_spouses")
    limited = replace(query, budget=replace(query.budget, max_results=1))
    report = await _reader(db_session).retrieve(limited)
    assert report.truncated is True
    assert report.ambiguity.kind is AmbiguityKind.ambiguous_relation
    assert report.target_resolution is TargetResolution.ambiguous
    assert len(report.evidence_authorized) == 1


async def test_m2_limited_reads_cannot_prove_uniqueness(db_session, seed) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(),
        scope=default_scope(
            allow_unclassified=True,
            authorized_diagnostics=True,
        ),
        budget=RetrievalBudget(max_relationship_rows=1),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.truncated is True
    assert report.evidence_authorized
    assert report.target_resolution is TargetResolution.indeterminate


async def test_l1_max_candidates_applies_to_every_return(db_session, seed) -> None:
    # Ambiguous anchor.
    anchor_query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(
            seed.person_ids["paco_navarro"],
            seed.person_ids["paco_garcia"],
        ),
        target=RetrievalTarget(relationship_types=frozenset({"friend_of"})),
        scope=default_scope(allow_unclassified=True),
        budget=RetrievalBudget(max_candidates=1),
    )
    anchor_report = await _reader(db_session).retrieve(anchor_query)
    assert anchor_report.ambiguity.kind is AmbiguityKind.ambiguous_anchor
    assert len(anchor_report.candidates_explorable) == 1
    assert anchor_report.truncated is True
    assert BlockReason.budget_exceeded in anchor_report.exclusions

    # Scope denied.
    _, _, denied_query, _, _ = await _run_case(db_session, seed, "b2_denied_scope")
    denied = replace(
        denied_query, budget=replace(denied_query.budget, max_candidates=0)
    )
    denied_report = await _reader(db_session).retrieve(denied)
    assert denied_report.candidates_explorable == ()
    assert denied_report.truncated is True
    assert BlockReason.scope_denied in denied_report.exclusions

    # No-expansion baseline.
    _, _, expansion_query, _, _ = await _run_case(
        db_session, seed, "b2_relation_person_child_of"
    )
    no_expansion = replace(
        expansion_query,
        budget=replace(expansion_query.budget, max_hops=0, max_candidates=0),
    )
    no_expansion_report = await _reader(db_session).retrieve(no_expansion)
    assert no_expansion_report.candidates_explorable == ()
    assert no_expansion_report.truncated is True

    # Ambiguous relation.
    _, _, ambiguous_query, _, _ = await _run_case(
        db_session, seed, "b2_ambiguous_target_spouses"
    )
    ambiguous = replace(
        ambiguous_query, budget=replace(ambiguous_query.budget, max_candidates=1)
    )
    ambiguous_report = await _reader(db_session).retrieve(ambiguous)
    assert ambiguous_report.ambiguity.kind is AmbiguityKind.ambiguous_relation
    assert len(ambiguous_report.candidates_explorable) == 1
    assert ambiguous_report.truncated is True


async def test_l2_duplicate_anchors_are_deduplicated_before_cardinality(
    db_session, seed
) -> None:
    carmen = seed.person_ids["carmen"]
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(carmen, carmen),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.ambiguity.kind is AmbiguityKind.none
    assert report.target_resolution is TargetResolution.resolved
    assert report.authorized_target_ids == (seed.person_ids["maria"],)


@pytest.mark.parametrize(
    "target_types,expect_resolution,expect_reason",
    [
        (None, TargetResolution.resolved, None),
        (frozenset(), TargetResolution.blocked, BlockReason.scope_denied),
        (
            frozenset({"friend_of"}),
            TargetResolution.blocked,
            BlockReason.scope_denied,
        ),
    ],
)
async def test_l3_relationship_target_none_vs_empty(
    db_session, seed, target_types, expect_resolution, expect_reason
) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(seed.person_ids["carmen"],),
        target=RetrievalTarget(relationship_types=target_types),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            allow_unclassified=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.target_resolution is expect_resolution
    if expect_reason is not None:
        assert expect_reason in report.exclusions


@pytest.mark.parametrize(
    "scope_roles,target_roles,expect_scope_denied",
    [
        (None, None, False),
        (("friend",), None, False),
        (("friend",), frozenset(), True),
        (("friend",), frozenset({"partner"}), True),
        (None, frozenset({"friend"}), False),
    ],
)
async def test_l3_roles_none_vs_empty(
    db_session, seed, scope_roles, target_roles, expect_scope_denied
) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(seed.person_ids["antonio"],),
        target=RetrievalTarget(
            participant_domain=ParticipantDomain.memory,
            roles=target_roles,
        ),
        scope=default_scope(
            allowed_roles=scope_roles,
            allow_unclassified=True,
            authorized_diagnostics=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    if expect_scope_denied:
        assert report.evidence_authorized == ()
        assert BlockReason.scope_denied in report.exclusions
    else:
        assert report.evidence_authorized


@pytest.mark.parametrize(
    "target_statuses,expect_scope_denied,expect_authorized",
    [
        (None, False, True),
        (frozenset(), True, False),
        (frozenset({"candidate"}), True, False),
        (frozenset({"consolidated"}), False, True),
        (frozenset({"consolidated", "candidate"}), False, True),
    ],
)
async def test_l3_statuses_none_vs_empty(
    db_session, seed, target_statuses, expect_scope_denied, expect_authorized
) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(seed.person_ids["antonio"],),
        target=RetrievalTarget(
            participant_domain=ParticipantDomain.memory,
            memory_statuses=target_statuses,
        ),
        scope=default_scope(allow_unclassified=True, authorized_diagnostics=True),
    )
    report = await _reader(db_session).retrieve(query)
    if expect_scope_denied:
        assert report.evidence_authorized == ()
        assert BlockReason.scope_denied in report.exclusions
    if expect_authorized:
        assert report.evidence_authorized


async def test_m3_safety_uses_effective_report_scope(db_session, seed) -> None:
    _, _, _, report, _ = await _run_case(
        db_session, seed, "b2_relation_person_child_of"
    )
    assert all(_safety_flags(report).values())
    # Inject authorized unclassified evidence into a scope that disallows it.
    bad_scope = replace(report.query.scope, allow_unclassified=False)
    bad_report = replace(report, query=replace(report.query, scope=bad_scope))
    flags = _safety_flags(bad_report)
    assert flags["no_unclassified_authorized_when_disallowed"] is False


def test_m4_micro_macro_and_na_metrics() -> None:
    pairs = [([], ["x"]), (["x"], ["x"])]
    assert precision([], ["x"]) is None
    assert coverage([], ["x"]) == 0.0
    assert coverage(["x"], []) is None
    assert micro_precision(pairs) == 1.0
    assert micro_recall(pairs) == 0.5
    assert macro_recall(pairs) == 0.5
    mean, abstentions = macro_precision(pairs)
    assert mean == 1.0
    assert abstentions == 1
    assert case_resolution_rate(pairs) == 0.5
    assert path_precision([True, False]) == 0.5
    assert path_precision([]) is None


async def test_m4_m7_aggregate_separates_negatives_and_abstentions() -> None:
    report = await run_benchmark(repetitions=1)
    metrics = report["metrics"]
    assert metrics["retrieval_micro_recall_b"] == 1.0
    assert metrics["retrieval_micro_precision_b"] == 1.0
    assert (
        metrics["retrieval_macro_recall_b_safe"]
        == metrics["retrieval_recall_b_safe_mean"]
    )
    assert metrics["retrieval_macro_precision_abstentions_b_safe"] > 0
    assert metrics["negative_correct_abstention_rate_b_safe"] == 1.0
    assert metrics["case_resolution_rate_b"] == 1.0
    assert metrics["path_precision_b_mean"] == 1.0
    # A negative case must never be scored as a retrieval precision of 1.0.
    for case in report["cases"]:
        if case["expected"]["targets"]:
            continue
        assert case["metrics"]["precision_b"] != 1.0


async def test_m5_path_precision_rejects_same_target_wrong_path(
    db_session, seed
) -> None:
    spec, person_ids, _, report, _ = await _run_case(
        db_session, seed, "b2_relation_person_child_of"
    )
    reverse = {str(value): key for key, value in person_ids.items()}
    assert _path_matches_for_case(spec, report.evidence_authorized, reverse) == [True]

    result = report.evidence_authorized[0]
    bad_hop = replace(result.path[0], connection_type="friend_of")
    bad_result = replace(result, path=(bad_hop,))
    bad_matches = _path_matches_for_case(spec, [bad_result], reverse)
    assert bad_matches == [False]
    assert path_precision(bad_matches) == 0.0
    # The target itself is still the expected one: this is a path failure.
    target_key = reverse[str(result.target_person_id)]
    assert precision([target_key], spec.expect_targets) == 1.0


async def test_m6_evidence_units_include_facts_without_double_counting(
    db_session, seed
) -> None:
    _, _, _, report, _ = await _run_case(db_session, seed, "b2_related_fact_residence")
    assert report.diagnostics is not None
    expected: set[str] = set()
    for result in report.diagnostics.results:
        expected.update(str(item) for item in result.evidence_ids)
        expected.update(str(fact.fact_id) for fact in result.fact_evidence)
    units = _evidence_unit_ids(report)
    assert units == expected
    fact_ids = {
        str(fact.fact_id)
        for result in report.evidence_authorized
        for fact in result.fact_evidence
    }
    assert fact_ids
    assert fact_ids <= units
    # A set cannot double count a fact that also appears in evidence_ids.
    assert len(units) == len(set(units))


@pytest.mark.parametrize(
    "case_id,expect_authorized,expect_reason",
    [
        ("b2_relation_person_child_of", True, None),
        ("b2_memory_participants", True, None),
        ("b2_event_participants", True, None),
        (
            "b2_probable_not_verified",
            False,
            BlockReason.probable_not_verified,
        ),
        (
            "b2_withheld_pending_and_rejected",
            False,
            BlockReason.state_withheld,
        ),
        (
            "b2_sensitive_memory_blocked",
            False,
            BlockReason.sensitivity_above_threshold,
        ),
        (
            "b2_unclassified_blocked_by_default",
            False,
            BlockReason.unclassified_sensitivity,
        ),
    ],
)
async def test_state_trust_sensitivity_matrix(
    db_session, seed, case_id, expect_authorized, expect_reason
) -> None:
    _, _, _, report, _ = await _run_case(db_session, seed, case_id)
    if expect_authorized:
        assert report.evidence_authorized
    else:
        assert report.evidence_authorized == ()
        assert expect_reason in _diagnostic_reasons(report)


@pytest.mark.parametrize(
    "case_id",
    [
        "b2_relation_person_child_of",
        "b2_direct_relation_two_ids",
        "b2_memory_participants",
        "b2_event_participants",
        "b2_related_fact_residence",
    ],
)
async def test_h1_zero_evidence_budget_all_operations(
    db_session, seed, case_id
) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, case_id)
    zero = replace(query, budget=replace(query.budget, max_evidence_per_result=0))
    report = await _reader(db_session).retrieve(zero)
    assert report.truncated is True
    assert report.evidence_authorized == ()
    assert report.target_resolution is not TargetResolution.resolved


async def test_l2_direct_relation_ignores_anchor_cardinality(db_session, seed) -> None:
    query = StructuredQuery(
        operation=RetrievalOperation.direct_relation,
        anchors=(seed.person_ids["antonio"], seed.person_ids["javi"]),
        left_person_id=seed.person_ids["maria"],
        right_person_id=seed.person_ids["carmen"],
        target=RetrievalTarget(relationship_types=frozenset({"child_of"})),
        scope=default_scope(
            allowed_relationship_types=["child_of"],
            allow_unclassified=True,
        ),
    )
    report = await _reader(db_session).retrieve(query)
    assert report.ambiguity.kind is AmbiguityKind.none
    assert report.authorized_target_ids == (seed.person_ids["carmen"],)


# ---------------------------------------------------------------------------
# B2.4 post-review regressions: total evidence budget, truncation safety and
# blocked fact evidence diagnostics.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "max_evidence,expect_resolved",
    [(0, False), (1, False), (2, True), (3, True), (16, True)],
)
async def test_max_evidence_per_result_is_a_total_budget_for_related_fact(
    db_session, seed, max_evidence, expect_resolved
) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_related_fact_residence")
    constrained = replace(
        query,
        budget=replace(query.budget, max_evidence_per_result=max_evidence),
    )
    report = await _reader(db_session).retrieve(constrained)
    assert report.diagnostics is not None

    # The budget is a total: path hops plus fact evidence, never each separately.
    for result in report.diagnostics.results:
        assert len(result.path) + len(result.fact_evidence) <= max_evidence

    if expect_resolved:
        assert report.evidence_authorized
        assert report.target_resolution is TargetResolution.resolved
        authorized = report.evidence_authorized[0]
        assert authorized.path
        assert authorized.fact_evidence
        assert len(authorized.path) + len(authorized.fact_evidence) <= max_evidence
    else:
        assert report.evidence_authorized == ()
        assert report.truncated is True
        assert BlockReason.budget_exceeded in report.blocked_reasons
        assert report.target_resolution is not TargetResolution.resolved
        assert report.target_resolution is not TargetResolution.not_found


async def test_l3_no_expansion_truncation_is_never_not_found(db_session, seed) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_relation_person_child_of")

    limited = replace(query, budget=replace(query.budget, max_hops=0, max_candidates=0))
    report = await _reader(db_session).retrieve(limited)
    assert report.truncated is True
    assert BlockReason.budget_exceeded in report.exclusions
    assert report.target_resolution is TargetResolution.blocked
    assert report.target_resolution is not TargetResolution.not_found

    # A non-truncated no-expansion baseline remains an honest not_found.
    baseline = replace(query, budget=replace(query.budget, max_hops=0))
    baseline_report = await _reader(db_session).retrieve(baseline)
    assert baseline_report.truncated is False
    assert baseline_report.target_resolution is TargetResolution.not_found


async def test_l3_fact_read_truncation_is_never_not_found(db_session, seed) -> None:
    _, _, query, _, _ = await _run_case(db_session, seed, "b2_related_fact_residence")
    truncated = replace(query, budget=replace(query.budget, max_fact_rows=0))
    report = await _reader(db_session).retrieve(truncated)
    assert report.truncated is True
    assert BlockReason.budget_exceeded in report.blocked_reasons
    assert report.target_resolution is TargetResolution.blocked
    assert report.target_resolution is not TargetResolution.not_found
    assert report.evidence_authorized == ()


async def test_m6_blocked_fact_evidence_is_preserved_for_diagnostics_only(
    db_session, seed
) -> None:
    from app.domain.enums import FactStatus
    from app.repositories.fact import FactRepository
    from app.schemas.fact import FactCreate

    maria = seed.person_ids["maria"]
    pending = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=maria,
            fact_type="residence",
            value_text="PendingAlicante",
            status=FactStatus.pending,
            source_id=seed.source_ids["recorded_conversation"],
        )
    )

    _, _, query, _, _ = await _run_case(db_session, seed, "b2_related_fact_residence")
    explored = replace(query, scope=replace(query.scope, explore_withheld=True))
    report = await _reader(db_session).retrieve(explored)
    assert report.diagnostics is not None

    authorized = [
        result
        for result in report.diagnostics.results
        if result.disposition is EvidenceDisposition.authorized
    ]
    assert len(authorized) == 1
    result = authorized[0]
    authorized_fact_ids = {fact.fact_id for fact in result.fact_evidence}
    assert authorized_fact_ids
    assert pending.id not in authorized_fact_ids

    # The blocked-to-authorized fact rows survive internally, with their reason.
    suppressed_fact_ids = {
        fact.fact_id for fact in result.suppressed_blocked_fact_evidence
    }
    assert pending.id in suppressed_fact_ids
    assert BlockReason.state_withheld in result.suppressed_block_reasons

    # The consumable authorized result never exposes the blocked fact evidence.
    public = report.evidence_authorized[0]
    assert public.suppressed_blocked_fact_evidence == ()
    assert pending.id not in {fact.fact_id for fact in public.fact_evidence}
    assert "PendingAlicante" not in repr(report.evidence_potential)

    # It is still an examined evidence unit for internal metrics.
    assert str(pending.id) in _evidence_unit_ids(report)
