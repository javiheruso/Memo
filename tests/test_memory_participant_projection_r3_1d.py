"""R3.1d per-memory verbalizable participant projection tests (pure, non-DB).

Run with ``--noconftest``. Imports run behind the reusable R1 pre-import gate in
an empty temporary working directory with ambient ``MEMO_*`` variables removed
and restored. No database, service runtime, ``.env``, model or provider is
accessed.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from tests.r1_test_gate import r1_pre_import_gate

with r1_pre_import_gate() as R1_GATE_STATE:
    from app.domain.answer_contract import (
        AnswerContract,
        AnswerDecision,
        AnswerReason,
        ContractSourceRef,
        EvidenceKind,
        EvidenceUnit,
        MemoryDisplay,
        MemoryOwnership,
        ParticipantRole,
        PersonDisplay,
        Provenance,
        RelevanceState,
        UnitSensitivity,
        derive_dependencies,
    )
    from app.domain.enums import (
        EpistemicKind,
        EventStatus,
        Intent,
        MediaType,
        MemoryStatus,
        RelationshipStatus,
        RelationshipType,
        SensitivityLevel,
        SourceType,
    )
    from app.domain.evidence_metadata import RetrievalOrigin
    from app.relational.connections import ConnectionKind
    from app.relational.retriever import AuthorizedScope, TargetResolution
    from app.retrieval.context_builder import (
        AnswerContext,
        ContextBuilder,
        MemoryItem,
    )
    from app.retrieval.entity_resolver import PersonCandidate, ResolutionKind
    from app.retrieval.query_descriptor import (
        APPROVED_EVENT_TEMPORAL_SCOPE,
        MediaScope,
        RequestClass,
    )
    from app.retrieval.relational_plan import (
        RelationalPattern,
        RelationalPlan,
        parse_relational_plan,
    )
    from app.services import conversation as conversation_module
    from app.services.admission import EvidenceAdmission
    from app.services.answer_contract_builder import (
        AnswerContractBuilder,
        AnswerContractBuildInput,
        ContractEvidenceRecord,
    )
    from app.services.conversation import (
        ConversationService,
        _apply_route_descriptor,
        _relational_plan_route,
    )
    from app.services.relational_adapter import AdmittedParticipant


NOW = datetime(2026, 12, 15, 18, 12, tzinfo=UTC)
ANTONIO = uuid.UUID("00000000-0000-0000-0000-000000000201")
PACO = uuid.UUID("00000000-0000-0000-0000-000000000202")
CARLOS = uuid.UUID("00000000-0000-0000-0000-000000000203")
ROSA = uuid.UUID("00000000-0000-0000-0000-000000000204")
CARMEN = uuid.UUID("00000000-0000-0000-0000-000000000205")
MARIA = uuid.UUID("00000000-0000-0000-0000-000000000206")
ELENA = uuid.UUID("00000000-0000-0000-0000-000000000207")
GHOST = uuid.UUID("00000000-0000-0000-0000-000000000208")
SOURCE_ID = uuid.UUID("00000000-0000-0000-0000-000000000220")
MEMORY_FISHING = uuid.UUID("00000000-0000-0000-0000-000000000210")
MEMORY_DANCING = uuid.UUID("00000000-0000-0000-0000-000000000211")
EVENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000212")
MEDIA_ID = uuid.UUID("00000000-0000-0000-0000-000000000213")
REL_ID = uuid.UUID("00000000-0000-0000-0000-000000000214")
SOURCE_LABEL = "Contado por la propia Carmen (ficticio)."

PEOPLE_BY_ID = {
    ANTONIO: SimpleNamespace(id=ANTONIO, display_name="Antonio"),
    PACO: SimpleNamespace(id=PACO, display_name="Paco Navarro"),
    CARLOS: SimpleNamespace(id=CARLOS, display_name="Carlos"),
    ROSA: SimpleNamespace(id=ROSA, display_name="Rosa"),
    CARMEN: SimpleNamespace(id=CARMEN, display_name="Carmen"),
    MARIA: SimpleNamespace(id=MARIA, display_name="María"),
    ELENA: SimpleNamespace(id=ELENA, display_name="Elena"),
}


def _source(
    *, person_id: uuid.UUID | None = CARMEN, label: str = SOURCE_LABEL
) -> SimpleNamespace:
    return SimpleNamespace(
        id=SOURCE_ID,
        person_id=person_id,
        source_type=SourceType.user,
        description=label,
    )


def _scope(
    *,
    person_ids: tuple[uuid.UUID, ...],
    roles: tuple[str, ...],
) -> AuthorizedScope:
    return AuthorizedScope(
        allowed_kinds=frozenset(ConnectionKind),
        allowed_relationship_types=frozenset(
            {
                RelationshipType.parent_of.value,
                RelationshipType.child_of.value,
                RelationshipType.spouse_of.value,
            }
        ),
        allowed_roles=frozenset(roles),
        authorized_person_ids=frozenset(person_ids),
    )


def _admission(
    *,
    person_ids: tuple[uuid.UUID, ...] = (
        ANTONIO,
        PACO,
        CARLOS,
        ROSA,
        CARMEN,
        MARIA,
        ELENA,
    ),
    roles: tuple[str, ...] = (
        "marido",
        "amigo",
        "friend",
        "participant",
        "daughter",
        "companion",
    ),
) -> EvidenceAdmission:
    return EvidenceAdmission(_scope(person_ids=person_ids, roles=roles))


def _memory(
    memory_id: uuid.UUID,
    participants: tuple[tuple[uuid.UUID, str | None], ...],
    *,
    title: str | None = "Tardes de pesca",
    narrative: str = (
        "Carmen recuerda las tardes de pesca con Antonio y Paco en Guardamar."
    ),
    source: SimpleNamespace | None = None,
) -> SimpleNamespace:
    source = source or _source()
    return SimpleNamespace(
        id=memory_id,
        title=title,
        narrative=narrative,
        memory_status=MemoryStatus.consolidated,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
        people=[
            SimpleNamespace(person_id=person_id, role=role)
            for person_id, role in participants
        ],
    )


def _memory_item(
    record: SimpleNamespace,
    *,
    projection: tuple[PersonDisplay, ...] = (),
) -> MemoryItem:
    item = ContextBuilder().memory_item(
        record, retrieval_origin=RetrievalOrigin.relational
    )
    if projection:
        item = dataclasses.replace(item, verbalizable_participants=projection)
    return item


def _build(
    context: AnswerContext,
    records: list[ContractEvidenceRecord] | tuple[ContractEvidenceRecord, ...],
    *,
    admission: EvidenceAdmission | None = None,
    people: tuple[Any, ...] | None = None,
):
    request = AnswerContractBuildInput(
        context=dataclasses.replace(context, now=NOW),
        admission=admission or _admission(),
        evidence=tuple(records),
        people=people if people is not None else tuple(PEOPLE_BY_ID.values()),
    )
    return AnswerContractBuilder().build(request)


def _activity_context() -> RelationalPlan:
    return RelationalPlan(
        pattern=RelationalPattern.memory_participant_activity,
        anchor_term="Antonio",
        activity="pescar",
    )


async def _produce_context(
    monkeypatch: pytest.MonkeyPatch,
    *,
    matches: tuple[AdmittedParticipant, ...],
    anchor: SimpleNamespace = PEOPLE_BY_ID[ANTONIO],
    plan: RelationalPlan | None = None,
    admission: Any = None,
    authorized_people: dict[uuid.UUID, SimpleNamespace] | None = None,
):
    calls = {"adapt": 0, "authorized": []}

    async def _adapt(*args, **kwargs):
        calls["adapt"] += 1
        return tuple(matches)

    monkeypatch.setattr(conversation_module, "adapt_memory_participants", _adapt)
    people = authorized_people or PEOPLE_BY_ID

    async def _authorized_person(person_id: uuid.UUID):
        calls["authorized"].append(person_id)
        return people.get(person_id)

    service = object.__new__(ConversationService)
    service._session = None
    service._admission = admission or _admission()
    service._context_builder = ContextBuilder()
    service._authorized_person = _authorized_person
    selected_plan = plan or _activity_context()
    report = SimpleNamespace(
        truncated=False,
        target_resolution=TargetResolution.resolved,
        evidence_authorized=(object(),),
    )
    context, resolution = await ConversationService._memory_participant_context(
        service, selected_plan, anchor, report
    )
    return context, resolution, selected_plan, calls


def _route(context: AnswerContext, plan: RelationalPlan) -> AnswerContext:
    route = _relational_plan_route(plan)
    return _apply_route_descriptor(context, route, resolution=None)


class _FakeAdmission:
    """Small admission double for strict projection validation branches."""

    def __init__(
        self,
        *,
        roles: tuple[str, ...],
        authorized_ids: tuple[uuid.UUID, ...],
        admit_memory: bool = True,
        authorize: bool = True,
    ) -> None:
        self.scope = SimpleNamespace(
            allowed_roles=frozenset(roles),
            authorized_person_ids=frozenset(authorized_ids),
        )
        self._admit_memory = admit_memory
        self._authorize = authorize

    def admit_memory(self, memory: object) -> bool:
        return self._admit_memory

    def person_authorized(self, person_id: uuid.UUID) -> bool:
        return (
            self._authorize
            and isinstance(person_id, uuid.UUID)
            and person_id in self.scope.authorized_person_ids
        )


# ---------------------------------------------------------------------------
# Producer: exact AdmittedParticipant association, order and deduplication


async def test_producer_projects_exact_admitted_per_memory_associations_and_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fishing = _memory(
        MEMORY_FISHING,
        (
            (ANTONIO, "marido"),
            (CARLOS, "friend"),
            (PACO, "amigo"),
        ),
    )
    dancing = _memory(
        MEMORY_DANCING,
        ((ANTONIO, "marido"), (ROSA, "friend")),
        title="Bailes de los sábados",
        narrative="Carmen y Antonio bailaban juntos en el salón del pueblo.",
    )
    matches = (
        AdmittedParticipant(CARLOS, (fishing,)),
        AdmittedParticipant(ROSA, (dancing,)),
        AdmittedParticipant(PACO, (fishing,)),
        AdmittedParticipant(CARLOS, (fishing,)),
    )
    context, resolution, _, calls = await _produce_context(monkeypatch, matches=matches)

    assert resolution is None
    assert calls["adapt"] == 1
    assert calls["authorized"] == [CARLOS, ROSA, PACO, CARLOS]
    assert [item.entity_id for item in context.memories] == [
        MEMORY_FISHING,
        MEMORY_DANCING,
    ]
    fishing_item, dancing_item = context.memories
    # Later same-memory mappings are not lost when the memory item is
    # deduplicated; the order follows first-seen match/memory order.
    assert fishing_item.verbalizable_participants == (
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(PACO, "Paco Navarro"),
    )
    assert dancing_item.verbalizable_participants == (PersonDisplay(ROSA, "Rosa"),)
    assert [candidate.id for candidate in context.related_people] == [
        CARLOS,
        ROSA,
        PACO,
    ]
    # Original participants and roles stay untouched and complete.
    assert fishing_item.participants == (
        ParticipantRole(ANTONIO, "marido"),
        ParticipantRole(CARLOS, "friend"),
        ParticipantRole(PACO, "amigo"),
    )
    assert dancing_item.participants == (
        ParticipantRole(ANTONIO, "marido"),
        ParticipantRole(ROSA, "friend"),
    )
    assert not any(
        projected.person_id == ANTONIO
        for item in context.memories
        for projected in item.verbalizable_participants
    )

    # Repeated production is deterministic.
    repeated, _, _, _ = await _produce_context(monkeypatch, matches=matches)
    assert repeated.memories == context.memories


@pytest.mark.parametrize(
    ("label", "target", "memory_participants", "admission", "override_target"),
    [
        (
            "unauthorized_person",
            PACO,
            ((ANTONIO, "marido"), (PACO, "amigo")),
            _FakeAdmission(
                roles=("marido", "amigo"),
                authorized_ids=(ANTONIO,),
                authorize=False,
            ),
            None,
        ),
        (
            "non_participant",
            PACO,
            ((ANTONIO, "marido"), (ROSA, "friend")),
            _admission(),
            None,
        ),
        (
            "null_role",
            PACO,
            ((ANTONIO, "marido"), (PACO, None)),
            _admission(),
            None,
        ),
        (
            "disallowed_role",
            PACO,
            ((ANTONIO, "marido"), (PACO, "amigo")),
            _FakeAdmission(
                roles=("marido",),
                authorized_ids=(ANTONIO, PACO),
            ),
            None,
        ),
        (
            "untrusted_display",
            PACO,
            ((ANTONIO, "marido"), (PACO, "amigo")),
            _admission(),
            SimpleNamespace(id=PACO, display_name="Paco\nNavarro"),
        ),
    ],
)
async def test_producer_strictly_rejects_invalid_projected_people(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    target: uuid.UUID,
    memory_participants: tuple[tuple[uuid.UUID, str | None], ...],
    admission: Any,
    override_target: SimpleNamespace | None,
) -> None:
    memory = _memory(MEMORY_FISHING, memory_participants)
    authorized = dict(PEOPLE_BY_ID)
    if override_target is not None:
        authorized[target] = override_target
    context, resolution, _, _ = await _produce_context(
        monkeypatch,
        matches=(AdmittedParticipant(target, (memory,)),),
        admission=admission,
        authorized_people=authorized,
    )

    assert resolution is None, label
    assert len(context.memories) == 1, label
    assert context.memories[0].verbalizable_participants == (), label
    assert context.memories[0].participants == tuple(
        ParticipantRole(person_id, role) for person_id, role in memory_participants
    ), label


async def test_producer_skips_anchor_projection_and_keeps_authorized_target_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _memory(
        MEMORY_FISHING,
        ((ANTONIO, "marido"), (PACO, "amigo")),
    )
    matches = (
        AdmittedParticipant(ANTONIO, (memory,)),
        AdmittedParticipant(PACO, (memory,)),
    )
    context, resolution, _, calls = await _produce_context(monkeypatch, matches=matches)

    assert resolution is None
    assert calls["authorized"] == [PACO]
    assert context.memories[0].verbalizable_participants == (
        PersonDisplay(PACO, "Paco Navarro"),
    )
    assert context.memories[0].participants == (
        ParticipantRole(ANTONIO, "marido"),
        ParticipantRole(PACO, "amigo"),
    )


async def test_producer_rejects_cross_memory_association_mixing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # M2 has Paco as an allowed original participant, but the admitted match
    # associates Paco only with M1. M2 must never inherit Paco by name or by
    # being present in related_people.
    fishing = _memory(
        MEMORY_FISHING,
        ((ANTONIO, "marido"), (PACO, "amigo")),
    )
    other = _memory(
        MEMORY_DANCING,
        ((ANTONIO, "marido"), (PACO, "amigo"), (ROSA, "friend")),
        title="Bailes de los sábados",
        narrative="Carmen y Antonio bailaban juntos en el salón del pueblo.",
    )
    matches = (
        AdmittedParticipant(PACO, (fishing,)),
        AdmittedParticipant(ROSA, (other,)),
    )
    context, resolution, _, _ = await _produce_context(monkeypatch, matches=matches)

    assert resolution is None
    by_id = {item.entity_id: item for item in context.memories}
    assert by_id[MEMORY_FISHING].verbalizable_participants == (
        PersonDisplay(PACO, "Paco Navarro"),
    )
    assert by_id[MEMORY_DANCING].verbalizable_participants == (
        PersonDisplay(ROSA, "Rosa"),
    )


# ---------------------------------------------------------------------------
# Six B3.2 positive Paco Navarro memory-participant turns


@pytest.mark.parametrize(
    ("case_id", "message"),
    [
        ("mp_fishing_canonical_followup_t1", "¿Con quién iba Antonio a pescar?"),
        (
            "mp_fishing_variants_t1",
            "con quien compartia antonio las tardes de pesca",
        ),
        ("mp_fishing_variants_t2", "¿Con quién iba a pescar Antonio?"),
        (
            "mp_event_only_excluded_then_positive_t2",
            "¿Con quién iba Antonio a pescar?",
        ),
        (
            "mp_role_none_probe_then_positive_t2",
            "¿Con quién iba Antonio a pescar?",
        ),
        (
            "mp_unknown_anchor_then_positive_t2",
            "¿Con quién iba Antonio a pescar?",
        ),
    ],
)
async def test_six_b3_2_paco_memory_participant_cases_preserve_projection(
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    message: str,
) -> None:
    plan = parse_relational_plan(message)
    assert plan is not None, case_id
    assert plan.pattern is RelationalPattern.memory_participant_activity, case_id
    assert plan.anchor_term.casefold() == "antonio", case_id
    fishing = _memory(
        MEMORY_FISHING,
        ((ANTONIO, "marido"), (PACO, "amigo")),
    )
    matches = (AdmittedParticipant(PACO, (fishing,)),)
    admission = _admission(
        person_ids=(ANTONIO, PACO, CARMEN),
        roles=("marido", "amigo"),
    )
    context, resolution, selected_plan, _ = await _produce_context(
        monkeypatch,
        matches=matches,
        plan=plan,
        admission=admission,
        authorized_people={
            ANTONIO: PEOPLE_BY_ID[ANTONIO],
            PACO: PEOPLE_BY_ID[PACO],
        },
    )
    assert resolution is None, case_id
    context = _route(context, selected_plan)
    record = ContractEvidenceRecord(item=context.memories[0], record=fishing)
    contract = _build(
        context,
        [record],
        admission=admission,
        people=(
            PEOPLE_BY_ID[ANTONIO],
            PEOPLE_BY_ID[PACO],
            PEOPLE_BY_ID[CARMEN],
        ),
    )

    assert contract.decision is AnswerDecision.grounded, case_id
    assert contract.reason is AnswerReason.grounded_memory, case_id
    assert contract.dialogue_subject == PersonDisplay(ANTONIO, "Antonio"), case_id
    unit = contract.units[0]
    assert unit.kind is EvidenceKind.memory, case_id
    assert isinstance(unit.display, MemoryDisplay), case_id
    assert unit.display.verbalizable_participants == (
        PersonDisplay(PACO, "Paco Navarro"),
    ), case_id
    assert unit.display.participants == (
        PersonDisplay(ANTONIO, "Antonio"),
        PersonDisplay(PACO, "Paco Navarro"),
    ), case_id
    assert unit.ownership == MemoryOwnership(
        participants=(
            ParticipantRole(ANTONIO, "marido"),
            ParticipantRole(PACO, "amigo"),
        )
    ), case_id
    assert contract.source_refs == (
        ContractSourceRef("person", ANTONIO, "subject"),
        ContractSourceRef("person", PACO, "related"),
        ContractSourceRef("memory", MEMORY_FISHING, "memory"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    ), case_id


# ---------------------------------------------------------------------------
# Core contract and deep immutability / ordering


def test_projection_is_deeply_immutable_deterministic_and_ordered() -> None:
    projection = (
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(PACO, "Paco Navarro"),
    )
    record = _memory(
        MEMORY_FISHING,
        (
            (ANTONIO, "marido"),
            (PACO, "amigo"),
            (CARLOS, "friend"),
        ),
    )
    item = _memory_item(record, projection=projection)
    display = MemoryDisplay(
        title=record.title,
        participants=(
            PersonDisplay(ANTONIO, "Antonio"),
            PersonDisplay(PACO, "Paco Navarro"),
            PersonDisplay(CARLOS, "Carlos"),
        ),
        verbalizable_participants=projection,
    )

    assert item.verbalizable_participants == projection
    assert item.verbalizable_related_participants == projection
    assert display.verbalizable_participants == projection
    assert display.verbalizable_related_participants == projection
    for value in (item.verbalizable_participants, display.verbalizable_participants):
        assert isinstance(value, tuple)
        assert all(isinstance(entry, PersonDisplay) for entry in value)
        assert not hasattr(value[0], "__dict__")
    assert not hasattr(display, "__dict__")
    mutable_source = [PersonDisplay(CARLOS, "Carlos")]
    frozen_item = MemoryItem(
        entity_id=MEMORY_FISHING,
        title="Tardes de pesca",
        narrative="Narrativa.",
        memory_status=MemoryStatus.consolidated,
        epistemic=EpistemicKind.memory,
        participants=(
            ParticipantRole(ANTONIO, "marido"),
            ParticipantRole(CARLOS, "friend"),
        ),
        verbalizable_participants=mutable_source,  # type: ignore[arg-type]
    )
    mutable_source.clear()
    assert frozen_item.verbalizable_participants == (PersonDisplay(CARLOS, "Carlos"),)
    with pytest.raises(dataclasses.FrozenInstanceError):
        display.verbalizable_participants = ()  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        item.verbalizable_participants = ()  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        projection[0].display_name = "Otro"  # type: ignore[misc]

    # Deterministic canonical construction produces equal immutable values.
    again = _memory_item(record, projection=projection)
    assert again == item
    assert again.verbalizable_participants == (
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(PACO, "Paco Navarro"),
    )


def test_memory_core_rejects_malformed_or_unauthorized_projection_shapes() -> None:
    antonio = PersonDisplay(ANTONIO, "Antonio")
    carlos = PersonDisplay(CARLOS, "Carlos")
    with pytest.raises(ValueError):
        MemoryDisplay(
            participants=(antonio,),
            verbalizable_participants=(carlos,),
        )
    with pytest.raises(ValueError):
        MemoryDisplay(
            participants=(antonio, carlos),
            verbalizable_participants=(PersonDisplay(CARLOS, "Otro"),),
        )
    with pytest.raises(ValueError):
        MemoryDisplay(
            participants=(antonio, carlos),
            verbalizable_participants=(carlos, carlos),
        )
    with pytest.raises(ValueError):
        MemoryItem(
            entity_id=MEMORY_FISHING,
            title="Tardes de pesca",
            narrative="Narrativa.",
            memory_status=MemoryStatus.consolidated,
            epistemic=EpistemicKind.memory,
            participants=(ParticipantRole(ANTONIO, "marido"),),
            verbalizable_participants=("Carlos",),  # type: ignore[arg-type]
        )

    # Direct EvidenceUnit cannot project a null-role participant.
    with pytest.raises(ValueError):
        EvidenceUnit(
            kind=EvidenceKind.memory,
            entity_id=MEMORY_FISHING,
            claim_subject_id=ANTONIO,
            claim_text="Narrativa.",
            epistemic=EpistemicKind.memory,
            status=MemoryStatus.consolidated,
            provenance=Provenance(source_id=SOURCE_ID, source_type=SourceType.user),
            ownership=MemoryOwnership(
                participants=(
                    ParticipantRole(ANTONIO, "marido"),
                    ParticipantRole(CARLOS, None),
                )
            ),
            relevance=RelevanceState.relevant,
            sensitivity=UnitSensitivity(
                level=SensitivityLevel.low, admitted=True, redacted=False
            ),
            authorized=True,
            admitted=True,
            display=MemoryDisplay(
                title="Tardes de pesca",
                participants=(
                    PersonDisplay(ANTONIO, "Antonio"),
                    PersonDisplay(CARLOS, "Carlos"),
                ),
                verbalizable_participants=(PersonDisplay(CARLOS, "Carlos"),),
            ),
        )


def test_answer_contract_core_rejects_anchor_or_subjectless_projection() -> None:
    antonio = PersonDisplay(ANTONIO, "Antonio")
    carlos = PersonDisplay(CARLOS, "Carlos")

    def _unit(projected: PersonDisplay, claim_subject_id: uuid.UUID | None):
        return EvidenceUnit(
            kind=EvidenceKind.memory,
            entity_id=MEMORY_FISHING,
            claim_subject_id=claim_subject_id,
            claim_text="Narrativa.",
            epistemic=EpistemicKind.memory,
            status=MemoryStatus.consolidated,
            provenance=Provenance(source_id=SOURCE_ID, source_type=SourceType.user),
            ownership=MemoryOwnership(
                participants=(
                    ParticipantRole(ANTONIO, "participant"),
                    ParticipantRole(CARLOS, "friend"),
                )
            ),
            relevance=RelevanceState.relevant,
            sensitivity=UnitSensitivity(
                level=SensitivityLevel.low, admitted=True, redacted=False
            ),
            authorized=True,
            admitted=True,
            display=MemoryDisplay(
                title="Tardes de pesca",
                participants=(antonio, carlos),
                verbalizable_participants=(projected,),
            ),
        )

    anchor_unit = _unit(antonio, ANTONIO)
    with pytest.raises(ValueError):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_memory,
            dialogue_subject=antonio,
            units=(anchor_unit,),
            dependencies=derive_dependencies(
                dialogue_subject=antonio, units=(anchor_unit,)
            ),
        )

    subjectless_unit = _unit(carlos, None)
    with pytest.raises(ValueError):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_memory,
            dialogue_subject=None,
            units=(subjectless_unit,),
            dependencies=derive_dependencies(
                dialogue_subject=None, units=(subjectless_unit,)
            ),
        )


# ---------------------------------------------------------------------------
# Builder: propagation, no enumeration, strict validation


def test_builder_propagates_projection_without_changing_core_evidence_fields() -> None:
    record = _memory(
        MEMORY_FISHING,
        (
            (ANTONIO, "participant"),
            (CARLOS, "friend"),
            (ROSA, "friend"),
        ),
    )
    projection = (
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(ROSA, "Rosa"),
    )
    context = AnswerContext(
        intent=Intent.memory_query,
        term="Antonio",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(ANTONIO, "Antonio"),
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        dialogue_subject_id=ANTONIO,
        claim_subject_id=ANTONIO,
        memories=[_memory_item(record, projection=projection)],
    )
    baseline_context = dataclasses.replace(context, memories=[_memory_item(record)])
    projected = _build(
        context,
        [ContractEvidenceRecord(item=context.memories[0], record=record)],
    )
    baseline = _build(
        baseline_context,
        [ContractEvidenceRecord(item=baseline_context.memories[0], record=record)],
    )

    assert projected.decision is AnswerDecision.grounded
    assert baseline.decision is AnswerDecision.grounded
    projected_unit = projected.units[0]
    baseline_unit = baseline.units[0]
    assert isinstance(projected_unit.display, MemoryDisplay)
    assert isinstance(baseline_unit.display, MemoryDisplay)
    assert projected_unit.display.verbalizable_participants == projection
    assert baseline_unit.display.verbalizable_participants == ()
    assert (
        dataclasses.replace(projected_unit.display, verbalizable_participants=())
        == baseline_unit.display
    )

    for field_name in (
        "kind",
        "entity_id",
        "claim_subject_id",
        "claim_text",
        "epistemic",
        "status",
        "provenance",
        "ownership",
        "relevance",
        "sensitivity",
        "authorized",
        "admitted",
        "origin",
    ):
        assert getattr(projected_unit, field_name) == getattr(
            baseline_unit, field_name
        ), field_name
    for field_name in (
        "decision",
        "reason",
        "dialogue_subject",
        "dependencies",
        "source_refs",
        "continuity",
        "copy_inputs",
        "audit",
        "identification_dependencies",
        "expression_allowed",
    ):
        assert getattr(projected, field_name) == getattr(baseline, field_name), (
            field_name
        )
    assert projected_unit.provenance == Provenance(
        source_id=SOURCE_ID,
        source_type=SourceType.user,
        label=SOURCE_LABEL,
    )
    assert projected_unit.display.participants == (
        PersonDisplay(ANTONIO, "Antonio"),
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(ROSA, "Rosa"),
    )
    assert projected_unit.ownership == MemoryOwnership(
        participants=(
            ParticipantRole(ANTONIO, "participant"),
            ParticipantRole(CARLOS, "friend"),
            ParticipantRole(ROSA, "friend"),
        )
    )


def test_builder_no_projection_means_no_enumeration_from_other_context_data() -> None:
    record = _memory(
        MEMORY_FISHING,
        ((ANTONIO, "participant"), (CARLOS, "friend")),
    )
    context = AnswerContext(
        intent=Intent.memory_query,
        term="Antonio",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(ANTONIO, "Antonio"),
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        dialogue_subject_id=ANTONIO,
        claim_subject_id=ANTONIO,
        related_people=[PersonCandidate(CARLOS, "Carlos")],
        memories=[_memory_item(record)],
    )
    contract = _build(
        context,
        [
            ContractEvidenceRecord(
                item=context.memories[0],
                record=record,
            )
        ],
    )

    assert contract.decision is AnswerDecision.grounded
    unit = contract.units[0]
    assert isinstance(unit.display, MemoryDisplay)
    assert unit.display.verbalizable_participants == ()
    # Ownership/display still preserve all original participants and roles.
    assert unit.display.participants == (
        PersonDisplay(ANTONIO, "Antonio"),
        PersonDisplay(CARLOS, "Carlos"),
    )
    assert unit.ownership == MemoryOwnership(
        participants=(
            ParticipantRole(ANTONIO, "participant"),
            ParticipantRole(CARLOS, "friend"),
        )
    )


@pytest.mark.parametrize(
    ("label", "extra_participants", "projected", "context_roles", "people_override"),
    [
        (
            "non_participant",
            (),
            (PersonDisplay(GHOST, "Fantasma"),),
            None,
            None,
        ),
        (
            "null_role",
            ((ROSA, None),),
            (PersonDisplay(ROSA, "Rosa"),),
            None,
            None,
        ),
        (
            "disallowed_effective_role",
            ((ROSA, "daughter"),),
            (PersonDisplay(ROSA, "Rosa"),),
            ("friend",),
            None,
        ),
        (
            "anchor_subject",
            (),
            (PersonDisplay(ANTONIO, "Antonio"),),
            None,
            None,
        ),
        (
            "display_mismatch",
            (),
            (PersonDisplay(CARLOS, "Carlos Falso"),),
            None,
            None,
        ),
    ],
)
def test_builder_strictly_filters_invalid_projected_people_without_evidence_change(
    label: str,
    extra_participants: tuple[tuple[uuid.UUID, str | None], ...],
    projected: tuple[PersonDisplay, ...],
    context_roles: tuple[str, ...] | None,
    people_override: tuple[Any, ...] | None,
) -> None:
    participants = (
        (ANTONIO, "participant"),
        (CARLOS, "friend"),
        *extra_participants,
    )
    record = _memory(MEMORY_FISHING, participants)
    item = _memory_item(record, projection=projected)
    context = AnswerContext(
        intent=Intent.memory_query,
        term="Antonio",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(ANTONIO, "Antonio"),
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        allowed_roles=context_roles,
        dialogue_subject_id=ANTONIO,
        claim_subject_id=ANTONIO,
        memories=[item],
    )
    baseline_item = _memory_item(record)
    baseline_context = dataclasses.replace(context, memories=[baseline_item])
    projected_contract = _build(
        context,
        [ContractEvidenceRecord(item=item, record=record)],
        people=people_override,
    )
    baseline_contract = _build(
        baseline_context,
        [ContractEvidenceRecord(item=baseline_item, record=record)],
        people=people_override,
    )

    assert projected_contract.decision is AnswerDecision.grounded, label
    assert projected_contract.units[0].display.verbalizable_participants == (), label
    assert projected_contract.source_refs == baseline_contract.source_refs, label
    assert projected_contract.dependencies == baseline_contract.dependencies, label
    assert (
        projected_contract.units[0].ownership == baseline_contract.units[0].ownership
    ), label
    assert (
        projected_contract.units[0].display.participants
        == baseline_contract.units[0].display.participants
    ), label


def test_builder_filters_invalid_entries_but_preserves_valid_projection_order() -> None:
    record = _memory(
        MEMORY_FISHING,
        (
            (ANTONIO, "participant"),
            (CARLOS, "friend"),
            (ROSA, "friend"),
        ),
    )
    projection = (
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(ANTONIO, "Antonio"),
        PersonDisplay(GHOST, "Fantasma"),
        PersonDisplay(ROSA, "Rosa"),
    )
    item = _memory_item(record, projection=projection)
    context = AnswerContext(
        intent=Intent.memory_query,
        term="Antonio",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(ANTONIO, "Antonio"),
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        dialogue_subject_id=ANTONIO,
        claim_subject_id=ANTONIO,
        memories=[item],
    )
    contract = _build(context, [ContractEvidenceRecord(item=item, record=record)])

    assert contract.decision is AnswerDecision.grounded
    assert contract.units[0].display.verbalizable_participants == (
        PersonDisplay(CARLOS, "Carlos"),
        PersonDisplay(ROSA, "Rosa"),
    )
    assert contract.units[0].ownership == MemoryOwnership(
        participants=(
            ParticipantRole(ANTONIO, "participant"),
            ParticipantRole(CARLOS, "friend"),
            ParticipantRole(ROSA, "friend"),
        )
    )


def test_builder_drops_projection_outside_memory_activity_and_keeps_generic_memory() -> (
    None
):
    record = _memory(
        MEMORY_FISHING,
        ((ANTONIO, "participant"), (CARLOS, "friend")),
    )
    item = _memory_item(record, projection=(PersonDisplay(CARLOS, "Carlos"),))
    offer_context = AnswerContext(
        intent=Intent.memory_query,
        request_class=RequestClass.accepted_offer_memory,
        cited_source_ids=(MEMORY_FISHING,),
        revalidated_source_ids=(MEMORY_FISHING,),
        memories=[item],
    )
    offer = _build(offer_context, [ContractEvidenceRecord(item=item, record=record)])

    assert offer.decision is AnswerDecision.grounded
    offer_unit = offer.units[0]
    assert isinstance(offer_unit.display, MemoryDisplay)
    assert offer_unit.display.verbalizable_participants == ()
    assert offer_unit.ownership == MemoryOwnership(
        participants=(
            ParticipantRole(ANTONIO, "participant"),
            ParticipantRole(CARLOS, "friend"),
        )
    )

    generic_context = AnswerContext(
        intent=Intent.memory_query,
        request_class=RequestClass.memory_recall,
        semantic_only=True,
        term="Antonio",
        memories=[item],
    )
    generic = _build(
        generic_context, [ContractEvidenceRecord(item=item, record=record)]
    )
    assert generic.decision is AnswerDecision.abstain
    assert generic.reason is AnswerReason.indeterminate_relevance
    assert generic.units == ()
    assert generic.source_refs == ()
    assert generic.audit[0].entity_id == MEMORY_FISHING
    assert generic.audit[0].state is RelevanceState.indeterminate


# ---------------------------------------------------------------------------
# No event/media/relation/generic memory regressions


def test_no_event_media_relation_or_generic_memory_regression() -> None:
    source = _source()
    builder = ContextBuilder()
    source_type = source.source_type.value
    source_label = source.description

    event_record = SimpleNamespace(
        id=EVENT_ID,
        title="Visita de María",
        start_at=NOW + timedelta(days=1),
        status=EventStatus.confirmed,
        sensitivity_level=SensitivityLevel.low,
        source_id=SOURCE_ID,
        source=source,
        people=[
            SimpleNamespace(person_id=MARIA, role="participant"),
            SimpleNamespace(person_id=ANTONIO, role="companion"),
        ],
    )
    event_item = builder.event_item(event_record)
    event_context = AnswerContext(
        intent=Intent.event_query,
        term="María",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(MARIA, "María"),
        request_class=RequestClass.event_upcoming,
        temporal_scope=APPROVED_EVENT_TEMPORAL_SCOPE,
        dialogue_subject_id=MARIA,
        claim_subject_id=MARIA,
        events=[event_item],
    )
    event_contract = _build(
        event_context,
        [ContractEvidenceRecord(item=event_item, record=event_record)],
    )
    assert event_contract.decision is AnswerDecision.grounded
    assert event_contract.reason is AnswerReason.grounded_event
    assert event_contract.source_refs == (
        ContractSourceRef("person", MARIA, "subject"),
        ContractSourceRef("person", ANTONIO, "related"),
        ContractSourceRef("event", EVENT_ID, "confirmed"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )

    media_record = SimpleNamespace(
        id=MEDIA_ID,
        media_type="photo",
        title="Foto de familia",
        description="Foto antigua",
        approx_date=None,
        place_text="Santa Pola",
        sensitivity_level=SensitivityLevel.low,
        source_id=SOURCE_ID,
        source=source,
        people=[
            SimpleNamespace(person_id=ELENA, is_primary=True),
            SimpleNamespace(person_id=ROSA, is_primary=False),
        ],
    )
    media_item = builder.media_item(media_record)
    media_context = AnswerContext(
        intent=Intent.general_chat,
        term=None,
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(ELENA, "Elena"),
        request_class=RequestClass.media_metadata,
        media_scope=MediaScope.explicit_metadata((MediaType.photo,)),
        dialogue_subject_id=ELENA,
        claim_subject_id=ELENA,
        media=[media_item],
    )
    media_contract = _build(
        media_context,
        [ContractEvidenceRecord(item=media_item, record=media_record)],
    )
    assert media_contract.decision is AnswerDecision.grounded
    assert media_contract.reason is AnswerReason.grounded_media
    assert media_contract.source_refs == (
        ContractSourceRef("person", ELENA, "subject"),
        ContractSourceRef("person", ROSA, "related"),
        ContractSourceRef("media", MEDIA_ID, "media"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )

    relation_record = SimpleNamespace(
        id=REL_ID,
        person_a_id=CARMEN,
        person_b_id=MARIA,
        person_a=PEOPLE_BY_ID[CARMEN],
        person_b=PEOPLE_BY_ID[MARIA],
        relationship_type=RelationshipType.parent_of,
        status=RelationshipStatus.verified,
        sensitivity_level=SensitivityLevel.low,
        source_id=SOURCE_ID,
        source=source,
    )
    relation_item = dataclasses.replace(
        builder.relationship_item(relation_record, subject_id=MARIA),
        related_person_id=MARIA,
        other_display_name="María",
    )
    relation_context = AnswerContext(
        intent=Intent.person_query,
        term="Carmen",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(CARMEN, "Carmen"),
        relational_pattern="relation_person",
        request_class=RequestClass.relation_person,
        relationship_types=("child_of",),
        query_relationship_types=("parent_of",),
        dialogue_subject_id=CARMEN,
        claim_subject_id=None,
        related_people=[PersonCandidate(MARIA, "María")],
        verified_relations=[relation_item],
    )
    relation_contract = _build(
        relation_context,
        [ContractEvidenceRecord(item=relation_item, record=relation_record)],
    )
    assert relation_contract.decision is AnswerDecision.grounded
    assert relation_contract.reason is AnswerReason.grounded_relationship
    assert relation_contract.source_refs == (
        ContractSourceRef("person", CARMEN, "subject"),
        ContractSourceRef("person", MARIA, "related"),
        ContractSourceRef("relationship", REL_ID, "verified_fact"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )

    accepted_memory = _memory(
        MEMORY_FISHING,
        ((ANTONIO, "participant"), (CARLOS, "friend")),
    )
    accepted_item = _memory_item(
        accepted_memory, projection=(PersonDisplay(CARLOS, "Carlos"),)
    )
    accepted_context = AnswerContext(
        intent=Intent.memory_query,
        request_class=RequestClass.accepted_offer_memory,
        cited_source_ids=(MEMORY_FISHING,),
        revalidated_source_ids=(MEMORY_FISHING,),
        memories=[accepted_item],
    )
    accepted_contract = _build(
        accepted_context,
        [ContractEvidenceRecord(item=accepted_item, record=accepted_memory)],
    )
    assert accepted_contract.decision is AnswerDecision.grounded
    assert accepted_contract.reason is AnswerReason.grounded_memory
    assert accepted_contract.units[0].display.verbalizable_participants == ()
    assert source_type == "user"
    assert source_label == SOURCE_LABEL
    assert event_contract.units[0].ownership.participants == (
        ParticipantRole(MARIA, "participant"),
        ParticipantRole(ANTONIO, "companion"),
    )
    assert media_contract.units[0].ownership is not None
    assert relation_contract.units[0].kind is EvidenceKind.relationship
    assert accepted_contract.continuity.required_dependencies == (
        accepted_contract.dependencies
    )
