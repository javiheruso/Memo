"""R3.2 deterministic three-state relevance classifier tests (pure, non-DB).

No database, service, ``.env``, model or provider is accessed. Run with
``--noconftest``.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.domain.answer_contract import (
    MediaParticipant,
    ParticipantRole,
    RelevanceState,
)
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    Intent,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.domain.evidence_metadata import RetrievalOrigin
from app.retrieval.context_builder import (
    EventItem,
    FactItem,
    MediaItem,
    MemoryItem,
    RelationshipItem,
)
from app.retrieval.fact_topics import FactTopic, fact_matches_topic
from app.retrieval.query_descriptor import (
    FactContinuationCheck,
    FactContinuationStatus,
    MediaScope,
    RequestClass,
    SubjectOrigin,
)
from app.retrieval.relational_plan import (
    RelationalPattern,
    RelationalPlan,
    parse_relational_plan,
)
from app.retrieval.relevance import (
    RelevanceRequest,
    classify_event_relevance,
    classify_fact_relevance,
    classify_item_relevance,
    classify_media_relevance,
    classify_memory_relevance,
    classify_relationship_relevance,
    classify_relevance,
)

SUBJECT = uuid.UUID("00000000-0000-0000-0000-000000000101")
TARGET = uuid.UUID("00000000-0000-0000-0000-000000000102")
OTHER = uuid.UUID("00000000-0000-0000-0000-000000000103")


def _fact(
    *,
    subject_person_id: uuid.UUID | None = SUBJECT,
    fact_type: str | None = "comida_favorita",
    text: str = "Arroz al horno",
    origin: RetrievalOrigin = RetrievalOrigin.structured,
) -> FactItem:
    return FactItem(
        entity_id=uuid.uuid4(),
        text=text,
        status="verified",
        epistemic=EpistemicKind.verified_fact,
        fact_type=fact_type,
        subject_person_id=subject_person_id,
        related_person_id=OTHER if subject_person_id == SUBJECT else None,
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=origin,
        source_id=uuid.uuid4(),
        source_type="family_member",
    )


def _relationship(
    *,
    person_a_id: uuid.UUID = SUBJECT,
    person_b_id: uuid.UUID = TARGET,
    stored: RelationshipType = RelationshipType.parent_of,
    oriented_from: uuid.UUID | None = None,
    oriented_to: uuid.UUID | None = None,
    oriented_type: RelationshipType | None = None,
    origin: RetrievalOrigin = RetrievalOrigin.structured,
) -> RelationshipItem:
    oriented_from = oriented_from or person_a_id
    oriented_to = oriented_to or person_b_id
    if oriented_type is None:
        oriented_type = (
            stored if oriented_from == person_a_id else (RelationshipType.child_of)
        )
    return RelationshipItem(
        entity_id=uuid.uuid4(),
        other_display_name="Rosa",
        relationship_type=oriented_type,
        status=RelationshipStatus.verified,
        epistemic=EpistemicKind.verified_fact,
        related_person_id=oriented_to,
        source_id=uuid.uuid4(),
        source_type="family_member",
        person_a_id=person_a_id,
        person_b_id=person_b_id,
        stored_relationship_type=stored,
        oriented_relationship_type=oriented_type,
        oriented_from_person_id=oriented_from,
        oriented_to_person_id=oriented_to,
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=origin,
    )


def _memory(
    *,
    title: str | None = "Tardes de pesca",
    narrative: str = "Carmen iba a pescar con Antonio",
    participants: tuple[ParticipantRole, ...] = (
        ParticipantRole(SUBJECT, "friend"),
        ParticipantRole(TARGET, "friend"),
    ),
    origin: RetrievalOrigin = RetrievalOrigin.structured,
) -> MemoryItem:
    return MemoryItem(
        entity_id=uuid.uuid4(),
        title=title,
        narrative=narrative,
        memory_status=MemoryStatus.consolidated,
        epistemic=EpistemicKind.memory,
        participants=participants,
        source_id=uuid.uuid4(),
        source_type="family_member",
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=origin,
    )


def _event(
    participants: tuple[ParticipantRole, ...] = (
        ParticipantRole(SUBJECT, "participant"),
    ),
) -> EventItem:
    return EventItem(
        entity_id=uuid.uuid4(),
        title="Visita",
        start_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        status=EventStatus.planned,
        participants=participants,
        source_id=uuid.uuid4(),
        source_type="family_member",
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=RetrievalOrigin.structured,
    )


def _media(
    participants: tuple[MediaParticipant, ...] = (
        MediaParticipant(SUBJECT, is_primary=True),
    ),
) -> MediaItem:
    return MediaItem(
        entity_id=uuid.uuid4(),
        media_type="photo",
        title="Foto",
        description=None,
        approx_date=None,
        place_text="Santa Pola",
        participants=participants,
        source_id=uuid.uuid4(),
        source_type="family_member",
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=RetrievalOrigin.structured,
    )


def test_fact_topic_match_and_explicit_mismatch() -> None:
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.food,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(_fact(fact_type="comida_favorita"), request) is (
        RelevanceState.relevant
    )
    assert classify_fact_relevance(_fact(fact_type="hobby"), request) is (
        RelevanceState.irrelevant
    )
    assert classify_fact_relevance(_fact(fact_type=None), request) is (
        RelevanceState.indeterminate
    )
    assert classify_fact_relevance(_fact(subject_person_id=None), request) is (
        RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(_fact(subject_person_id=TARGET), request)
        is RelevanceState.irrelevant
    )


def test_general_fact_topic_is_indeterminate_despite_broad_matcher() -> None:
    # The reusable matcher treats ``general`` as matching every fact, but that
    # broad family is not a demonstrated precise relevance signal.
    assert fact_matches_topic("comida_favorita", topic=FactTopic.general) is True
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(_fact(), request) is RelevanceState.indeterminate
    with_plan_types = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        fact_types=("comida_favorita",),
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(_fact(), with_plan_types) is (
        RelevanceState.indeterminate
    )


@pytest.mark.parametrize("intent", [Intent.general_chat, Intent.unknown])
def test_general_or_unknown_intent_is_indeterminate_regardless_of_fact_signals(
    intent: Intent,
) -> None:
    request = RelevanceRequest(
        intent=intent,
        fact_topic=FactTopic.food,
        fact_types=("comida_favorita",),
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(_fact(), request) is RelevanceState.indeterminate


@pytest.mark.parametrize("intent_name", ["general_chat", "unknown"])
def test_from_plan_general_or_unknown_intent_is_indeterminate(
    intent_name: str,
) -> None:
    plan = SimpleNamespace(
        pattern=RelationalPattern.related_fact,
        intent_name=intent_name,
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
        target_relationship_types=(),
        activity=None,
    )
    request = RelevanceRequest.from_plan(plan, claim_subject_id=TARGET)
    assert request.intent is Intent(intent_name)
    assert request.fact_topic is FactTopic.place
    assert request.fact_types == ("residencia",)
    assert (
        classify_fact_relevance(
            _fact(subject_person_id=TARGET, fact_type="residencia"), request
        )
        is RelevanceState.indeterminate
    )

    parsed = parse_relational_plan("¿Dónde vive la hija de Carmen?")
    assert parsed is not None
    overridden = RelevanceRequest.from_plan(
        parsed,
        claim_subject_id=TARGET,
        intent=Intent(intent_name),
    )
    assert (
        classify_fact_relevance(
            _fact(subject_person_id=TARGET, fact_type="residencia"), overridden
        )
        is RelevanceState.indeterminate
    )


def test_from_plan_general_fact_topic_is_indeterminate_before_plan_fact_types() -> None:
    plan = RelationalPlan(
        pattern=RelationalPattern.related_fact,
        anchor_term="carmen",
        target_relationship_types=("child_of",),
        fact_topic=FactTopic.general,
        fact_types=("comida_favorita",),
    )
    request = RelevanceRequest.from_plan(plan, claim_subject_id=TARGET)
    assert request.intent is Intent.fact_query
    assert request.fact_topic is FactTopic.general
    assert request.fact_types == ("comida_favorita",)
    assert (
        classify_fact_relevance(
            _fact(subject_person_id=TARGET, fact_type="comida_favorita"), request
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(
            _fact(subject_person_id=TARGET, fact_type="hobby"), request
        )
        is RelevanceState.indeterminate
    )


def test_related_fact_typed_plan_owner_and_exact_type() -> None:
    plan = parse_relational_plan("¿Dónde vive la hija de Carmen?")
    assert plan is not None
    assert plan.pattern.value == "related_fact"
    request = replace(
        RelevanceRequest.from_plan(
            plan, claim_subject_id=TARGET, anchor_person_id=SUBJECT
        ),
        dialogue_subject_id=TARGET,
    )

    resident = _fact(subject_person_id=TARGET, fact_type="residencia")
    assert classify_fact_relevance(resident, request) is RelevanceState.relevant

    wrong_subject = _fact(subject_person_id=SUBJECT, fact_type="residencia")
    assert classify_fact_relevance(wrong_subject, request) is (
        RelevanceState.irrelevant
    )

    wrong_type = _fact(subject_person_id=TARGET, fact_type="aficion")
    assert classify_fact_relevance(wrong_type, request) is RelevanceState.irrelevant


def test_b4_2_cross_person_fact_misattribution_is_irrelevant() -> None:
    # B4.2 controlled context: Antonio queried, Carmen's move fact supplied.
    antonio = uuid.UUID("00000000-0000-0000-0000-000000000201")
    carmen = uuid.UUID("00000000-0000-0000-0000-000000000202")
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.place,
        dialogue_subject_id=antonio,
        claim_subject_id=antonio,
    )
    carmen_move = _fact(
        subject_person_id=carmen,
        fact_type="residencia",
        text="Se mudó a Santa Pola en 1985",
    )
    assert classify_fact_relevance(carmen_move, request) is (RelevanceState.irrelevant)
    antonio_move = _fact(
        subject_person_id=antonio,
        fact_type="residencia",
        text="Vive en Guardamar",
    )
    assert classify_fact_relevance(antonio_move, request) is (RelevanceState.relevant)


def test_relationship_typed_orientation_and_wrong_endpoint() -> None:
    plan = parse_relational_plan("¿Quién es la hija de Carmen?")
    assert plan is not None
    # Carmen is the anchor; the relation item is oriented from the target
    # ("hija de Carmen" -> target is child_of anchor).
    request = RelevanceRequest.from_plan(
        plan, claim_subject_id=TARGET, anchor_person_id=SUBJECT
    )
    target_relative = replace(
        _relationship(
            person_a_id=SUBJECT,
            person_b_id=TARGET,
            stored=RelationshipType.parent_of,
            oriented_from=TARGET,
            oriented_to=SUBJECT,
            oriented_type=RelationshipType.child_of,
        ),
        related_person_id=TARGET,
    )
    assert classify_relationship_relevance(target_relative, request) is (
        RelevanceState.relevant
    )

    wrong_orientation = replace(
        _relationship(
            person_a_id=TARGET,
            person_b_id=SUBJECT,
            stored=RelationshipType.parent_of,
            oriented_from=TARGET,
            oriented_to=SUBJECT,
            oriented_type=RelationshipType.parent_of,
        ),
        related_person_id=TARGET,
    )
    assert classify_relationship_relevance(wrong_orientation, request) is (
        RelevanceState.irrelevant
    )

    wrong_owner = RelevanceRequest(
        relational_pattern="relation_person",
        dialogue_subject_id=SUBJECT,
        anchor_person_id=SUBJECT,
        relationship_types=("child_of",),
        claim_subject_id=OTHER,
    )
    assert classify_relationship_relevance(target_relative, wrong_owner) is (
        RelevanceState.irrelevant
    )

    incomplete = RelationshipItem(
        entity_id=uuid.uuid4(),
        other_display_name="Rosa",
        relationship_type=RelationshipType.child_of,
        status=RelationshipStatus.verified,
        epistemic=EpistemicKind.verified_fact,
    )
    assert classify_relationship_relevance(incomplete, request) is (
        RelevanceState.indeterminate
    )


def test_memory_activity_exact_match_relevant_and_limits_indeterminate() -> None:
    request = RelevanceRequest(
        relational_pattern="memory_participant_activity",
        activity="pescar",
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    fishing = _memory()
    assert classify_memory_relevance(fishing, request) is RelevanceState.relevant

    dancing = _memory(
        title="Baile del sábado",
        narrative="Carmen y Antonio bailaban en el salón del pueblo",
    )
    assert classify_memory_relevance(dancing, request) is (RelevanceState.indeterminate)

    partial = _memory(
        title="Tardes de pesca",
        narrative="Carmen pescaba los domingos y bailaba a veces",
    )
    partial_request = RelevanceRequest(
        relational_pattern="memory_participant_activity",
        activity="pescar los sábados",
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    assert classify_memory_relevance(partial, partial_request) is (
        RelevanceState.indeterminate
    )

    negated = _memory(
        title="Tardes de pesca",
        narrative="Carmen no iba a pescar con Antonio",
    )
    assert classify_memory_relevance(negated, request) is (RelevanceState.indeterminate)

    synonym = _memory(
        title="Salidas al mar",
        narrative="Carmen salía a navegar con Antonio",
    )
    assert classify_memory_relevance(synonym, request) is (RelevanceState.indeterminate)

    semantic = _memory(origin=RetrievalOrigin.semantic)
    assert (
        classify_memory_relevance(
            semantic, RelevanceRequest(intent=Intent.memory_query)
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(
            fishing,
            RelevanceRequest(
                relational_pattern="memory_participant_activity",
                activity="pescar",
                claim_subject_id=SUBJECT,
                allowed_roles=("friend",),
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )

    role_mismatch = RelevanceRequest(
        relational_pattern="memory_participant_activity",
        activity="pescar",
        claim_subject_id=SUBJECT,
        allowed_roles=("daughter",),
    )
    assert classify_memory_relevance(fishing, role_mismatch) is (
        RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(
            fishing,
            RelevanceRequest(
                relational_pattern="memory_participant_activity",
                activity="pescar",
                claim_subject_id=OTHER,
                allowed_roles=("friend",),
            ),
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(
            _memory(participants=()),
            request,
        )
        is RelevanceState.indeterminate
    )


def test_general_unknown_event_and_media_are_indeterminate() -> None:
    general_fact = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(_fact(), general_fact) is (
        RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(
            _fact(),
            RelevanceRequest(intent=Intent.general_chat, claim_subject_id=SUBJECT),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(
            _fact(), RelevanceRequest(intent=Intent.unknown, claim_subject_id=SUBJECT)
        )
        is RelevanceState.indeterminate
    )

    event = _event()
    assert (
        classify_event_relevance(
            event, RelevanceRequest(intent=Intent.event_query, claim_subject_id=SUBJECT)
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(
            event, RelevanceRequest(intent=Intent.event_query, claim_subject_id=OTHER)
        )
        is RelevanceState.irrelevant
    )

    media = _media()
    assert (
        classify_media_relevance(
            media,
            RelevanceRequest(intent=Intent.person_query, claim_subject_id=SUBJECT),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(
            _media(participants=()),
            RelevanceRequest(intent=Intent.person_query, claim_subject_id=SUBJECT),
        )
        is RelevanceState.indeterminate
    )


def test_b4_2_controlled_relevance_defects() -> None:
    fishing_request = RelevanceRequest(
        relational_pattern="memory_participant_activity",
        activity="pescar",
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    fishing = _memory()
    dancing = _memory(
        title="Baile del sábado",
        narrative="Carmen y Antonio bailaban juntos en el salón del pueblo",
    )
    move = _memory(
        title="Mudanza",
        narrative="Se mudó a Santa Pola en 1985",
    )
    assert classify_memory_relevance(fishing, fishing_request) is (
        RelevanceState.relevant
    )
    for candidate in (dancing, move):
        state = classify_memory_relevance(candidate, fishing_request)
        assert state is not RelevanceState.relevant
        assert state is RelevanceState.indeterminate

    cruise_request = RelevanceRequest(
        relational_pattern="memory_participant_activity",
        activity="crucero",
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    for candidate in (fishing, dancing):
        assert classify_memory_relevance(candidate, cruise_request) is (
            RelevanceState.indeterminate
        )

    food_request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.food,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    hobby_fact = _fact(fact_type="hobby", text="pescar")
    assert classify_fact_relevance(hobby_fact, food_request) is (
        RelevanceState.irrelevant
    )


def test_r3_2a_fact_continuation_check_controls_relevance() -> None:
    fact_a = _fact(subject_person_id=SUBJECT, fact_type="hobby")
    fact_b = _fact(subject_person_id=TARGET, fact_type="hobby")
    valid = FactContinuationCheck(
        status=FactContinuationStatus.valid,
        subject_person_id=SUBJECT,
        cited_fact_ids=(fact_a.entity_id, fact_b.entity_id),
        revalidated_fact_ids=(fact_a.entity_id, fact_b.entity_id),
    )
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        request_class=RequestClass.accepted_offer_fact,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(fact_a.entity_id, fact_b.entity_id),
        revalidated_source_ids=(fact_a.entity_id, fact_b.entity_id),
        fact_continuation_check=valid,
    )
    assert classify_fact_relevance(fact_a, request) is RelevanceState.relevant
    # Valid check subject still rejects a fact owned by another person.
    assert classify_fact_relevance(fact_b, request) is RelevanceState.irrelevant

    for status in (
        FactContinuationStatus.mixed_subjects,
        FactContinuationStatus.missing_ownership,
        FactContinuationStatus.revoked_or_unauthorized,
        FactContinuationStatus.incomplete_sources,
        FactContinuationStatus.no_evidence,
    ):
        invalid = FactContinuationCheck(status=status)
        invalid_request = RelevanceRequest(
            intent=Intent.fact_query,
            fact_topic=FactTopic.general,
            request_class=RequestClass.accepted_offer_fact,
            dialogue_subject_id=SUBJECT,
            claim_subject_id=SUBJECT,
            fact_continuation_check=invalid,
        )
        assert classify_fact_relevance(fact_a, invalid_request) is (
            RelevanceState.indeterminate
        )


def test_r3_2a_generic_semantic_memory_remains_indeterminate() -> None:
    semantic_memory = _memory(origin=RetrievalOrigin.semantic)
    request = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.memory_recall,
        semantic_only=True,
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(semantic_memory.entity_id,),
        revalidated_source_ids=(semantic_memory.entity_id,),
        media_scope=MediaScope.overview_primary_photo(),
    )
    assert classify_memory_relevance(semantic_memory, request) is (
        RelevanceState.indeterminate
    )
    # Without an approved deterministic activity/continuation signal, even an
    # ordinary memory item stays indeterminate.
    assert classify_memory_relevance(_memory(), request) is (
        RelevanceState.indeterminate
    )


def test_r3_2a_relevance_request_descriptor_defaults_and_validation() -> None:
    legacy = RelevanceRequest()
    assert legacy.request_class is None
    assert legacy.dialogue_subject_id is None
    assert legacy.cited_source_ids == ()
    assert legacy.temporal_scope is None
    assert legacy.media_scope is None
    with pytest.raises(ValueError):
        RelevanceRequest(request_class="not-a-class")
    with pytest.raises(TypeError):
        RelevanceRequest(dialogue_subject_id="not-a-uuid")  # type: ignore[arg-type]


def test_classifier_dispatch_is_deterministic_and_closed() -> None:
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.food,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    items = [
        _fact(),
        _relationship(),
        _memory(),
        _event(),
        _media(),
    ]
    for item in items:
        first = classify_relevance(item, request)
        second = classify_item_relevance(item, request)
        assert first is second
        assert first in set(RelevanceState)
    with pytest.raises(ValueError):
        classify_item_relevance(object(), request)
