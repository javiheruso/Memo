"""R3.2a normative relevance coverage tests (pure, non-DB).

Covers the approved R2.1 deterministic relevance/selection rules over
already-available request descriptors and original-record item metadata. No
database, service, ``.env``, model or provider is accessed. Run with
``--noconftest``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.domain.answer_contract import MediaParticipant, ParticipantRole, RelevanceState
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    FactStatus,
    Intent,
    MediaType,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.domain.evidence_metadata import RetrievalOrigin
from app.retrieval.context_builder import (
    AnswerContext,
    EventItem,
    FactItem,
    MediaItem,
    MemoryItem,
    RelationshipItem,
)
from app.retrieval.fact_topics import FactTopic
from app.retrieval.query_descriptor import (
    APPROVED_EVENT_TEMPORAL_SCOPE,
    APPROVED_OVERVIEW_MEDIA_SCOPE,
    FactContinuationCheck,
    FactContinuationStatus,
    MediaScope,
    PersonQueryMode,
    RequestClass,
    SubjectOrigin,
    TemporalScope,
)
from app.retrieval.relevance import (
    RelevanceRequest,
    classify_event_relevance,
    classify_fact_relevance,
    classify_item_relevance,
    classify_media_relevance,
    classify_memory_relevance,
    classify_relationship_relevance,
    select_direct_identification_relationships,
    select_event_evidence,
    select_media_evidence,
    select_overview_evidence,
    select_relevant_evidence,
)

SUBJECT = uuid.UUID("00000000-0000-0000-0000-000000000501")
TARGET = uuid.UUID("00000000-0000-0000-0000-000000000502")
OTHER = uuid.UUID("00000000-0000-0000-0000-000000000503")
ANCHOR = uuid.UUID("00000000-0000-0000-0000-000000000504")
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
_UNSET = object()


def _fact(
    *,
    entity_id: uuid.UUID | None = None,
    subject_person_id: uuid.UUID | None = SUBJECT,
    related_person_id: uuid.UUID | None = None,
    fact_type: str | None = "comida_favorita",
    status: FactStatus | str = FactStatus.verified,
    epistemic: EpistemicKind | None = None,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    source_id: uuid.UUID | None = _UNSET,
    source_type: str | None = "family_member",
    origin: RetrievalOrigin = RetrievalOrigin.structured,
) -> FactItem:
    status_value = status.value if isinstance(status, FactStatus) else status
    if epistemic is None:
        epistemic = (
            EpistemicKind.verified_fact
            if status_value == FactStatus.verified.value
            else EpistemicKind.probable_fact
        )
    if source_id is _UNSET:
        source_id = uuid.uuid4()
    return FactItem(
        entity_id=entity_id or uuid.uuid4(),
        text="Contenido",
        status=status_value,
        epistemic=epistemic,
        fact_type=fact_type,
        subject_person_id=subject_person_id,
        related_person_id=related_person_id,
        sensitivity_level=sensitivity,
        retrieval_origin=origin,
        source_id=source_id,
        source_type=source_type,
    )


def _relationship(
    *,
    entity_id: uuid.UUID | None = None,
    person_a_id: uuid.UUID = SUBJECT,
    person_b_id: uuid.UUID = TARGET,
    stored: RelationshipType = RelationshipType.parent_of,
    oriented_from: uuid.UUID | None = None,
    oriented_to: uuid.UUID | None = None,
    oriented_type: RelationshipType | None = None,
    related_person_id: uuid.UUID | None | object = _UNSET,
    status: RelationshipStatus = RelationshipStatus.verified,
    epistemic: EpistemicKind | None = None,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    source_id: uuid.UUID | None = _UNSET,
    source_type: str | None = "family_member",
) -> RelationshipItem:
    oriented_from = oriented_from or person_a_id
    oriented_to = oriented_to or person_b_id
    if oriented_type is None:
        oriented_type = (
            stored if oriented_from == person_a_id else RelationshipType.child_of
        )
    if epistemic is None:
        epistemic = (
            EpistemicKind.verified_fact
            if status is RelationshipStatus.verified
            else EpistemicKind.probable_fact
        )
    if source_id is _UNSET:
        source_id = uuid.uuid4()
    if related_person_id is _UNSET:
        related_person_id = oriented_to
    return RelationshipItem(
        entity_id=entity_id or uuid.uuid4(),
        other_display_name="Rosa",
        relationship_type=oriented_type,
        status=status,
        epistemic=epistemic,
        related_person_id=related_person_id,
        source_id=source_id,
        source_type=source_type,
        person_a_id=person_a_id,
        person_b_id=person_b_id,
        stored_relationship_type=stored,
        oriented_relationship_type=oriented_type,
        oriented_from_person_id=oriented_from,
        oriented_to_person_id=oriented_to,
        sensitivity_level=sensitivity,
        retrieval_origin=RetrievalOrigin.structured,
    )


def _memory(
    *,
    entity_id: uuid.UUID | None = None,
    title: str | None = "Tardes de pesca",
    narrative: str = "Carmen iba a pescar con Antonio",
    participants: tuple[ParticipantRole, ...] = (
        ParticipantRole(SUBJECT, "friend"),
        ParticipantRole(TARGET, "friend"),
    ),
    status: MemoryStatus = MemoryStatus.consolidated,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    source_id: uuid.UUID | None = _UNSET,
    source_type: str | None = "family_member",
    epistemic: EpistemicKind = EpistemicKind.memory,
) -> MemoryItem:
    if source_id is _UNSET:
        source_id = uuid.uuid4()
    return MemoryItem(
        entity_id=entity_id or uuid.uuid4(),
        title=title,
        narrative=narrative,
        memory_status=status,
        epistemic=epistemic,
        participants=participants,
        source_id=source_id,
        source_type=source_type,
        sensitivity_level=sensitivity,
        retrieval_origin=RetrievalOrigin.structured,
    )


def _event(
    *,
    entity_id: uuid.UUID | None = None,
    participants: tuple[ParticipantRole, ...] = (
        ParticipantRole(SUBJECT, "participant"),
    ),
    status: EventStatus = EventStatus.planned,
    start_at: datetime = NOW + timedelta(days=1),
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    source_id: uuid.UUID | None = _UNSET,
    source_type: str | None = "family_member",
) -> EventItem:
    if source_id is _UNSET:
        source_id = uuid.uuid4()
    return EventItem(
        entity_id=entity_id or uuid.uuid4(),
        title="Visita",
        start_at=start_at,
        status=status,
        participants=participants,
        source_id=source_id,
        source_type=source_type,
        sensitivity_level=sensitivity,
        retrieval_origin=RetrievalOrigin.structured,
    )


def _media(
    *,
    entity_id: uuid.UUID | None = None,
    participants: tuple[MediaParticipant, ...] = (
        MediaParticipant(SUBJECT, is_primary=True),
    ),
    media_type: str | MediaType = MediaType.photo,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    source_id: uuid.UUID | None = _UNSET,
    source_type: str | None = "family_member",
) -> MediaItem:
    if source_id is _UNSET:
        source_id = uuid.uuid4()
    return MediaItem(
        entity_id=entity_id or uuid.uuid4(),
        media_type=media_type.value
        if isinstance(media_type, MediaType)
        else media_type,
        title="Foto",
        description=None,
        approx_date=None,
        place_text="Santa Pola",
        participants=participants,
        source_id=source_id,
        source_type=source_type,
        sensitivity_level=sensitivity,
        retrieval_origin=RetrievalOrigin.structured,
    )


def _event_request(**overrides) -> RelevanceRequest:
    values = {
        "intent": Intent.event_query,
        "request_class": RequestClass.event_upcoming,
        "temporal_scope": APPROVED_EVENT_TEMPORAL_SCOPE,
        "dialogue_subject_id": SUBJECT,
        "claim_subject_id": SUBJECT,
        "now": NOW,
    }
    values.update(overrides)
    return RelevanceRequest(**values)


def _overview_request(**overrides) -> RelevanceRequest:
    values = {
        "intent": Intent.person_query,
        "request_class": RequestClass.person_overview,
        "person_query_mode": PersonQueryMode.overview,
        "dialogue_subject_id": SUBJECT,
        "claim_subject_id": SUBJECT,
        "media_scope": APPROVED_OVERVIEW_MEDIA_SCOPE,
    }
    values.update(overrides)
    return RelevanceRequest(**values)


def test_event_upcoming_rules_and_selection() -> None:
    request = _event_request()
    future = _event()
    confirmed = _event(status=EventStatus.confirmed)
    at_now = _event(start_at=NOW)
    assert classify_event_relevance(future, request) is RelevanceState.relevant
    assert classify_event_relevance(confirmed, request) is RelevanceState.relevant
    assert classify_event_relevance(at_now, request) is RelevanceState.relevant

    past = _event(start_at=NOW - timedelta(seconds=1))
    assert classify_event_relevance(past, request) is RelevanceState.irrelevant
    for status in (EventStatus.cancelled, EventStatus.completed):
        assert (
            classify_event_relevance(_event(status=status), request)
            is RelevanceState.irrelevant
        )
    other_event = _event(participants=(ParticipantRole(OTHER, "participant"),))
    assert classify_event_relevance(other_event, request) is RelevanceState.irrelevant

    assert (
        classify_event_relevance(future, _event_request(temporal_scope=None))
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(future, _event_request(now=None))
        is RelevanceState.indeterminate
    )
    naive_now = NOW.replace(tzinfo=None)
    assert (
        classify_event_relevance(future, _event_request(now=naive_now))
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(
            _event(start_at=(NOW + timedelta(days=1)).replace(tzinfo=None)), request
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(_event(source_id=None, source_type=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(_event(source_type=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(_event(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(_event(sensitivity=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(future, _event_request(semantic_only=True))
        is RelevanceState.indeterminate
    )
    manipulated_scope = TemporalScope(
        upcoming=True, allowed_statuses=(EventStatus.completed,)
    )
    completed_future = _event(status=EventStatus.completed)
    assert (
        classify_event_relevance(
            completed_future, _event_request(temporal_scope=manipulated_scope)
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(
            future,
            _event_request(
                temporal_scope=TemporalScope(upcoming=False, allowed_statuses=())
            ),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(future, _event_request(claim_subject_id=OTHER))
        is RelevanceState.irrelevant
    )
    both_participants = _event(
        participants=(
            ParticipantRole(SUBJECT, "participant"),
            ParticipantRole(TARGET, "participant"),
        )
    )
    assert (
        classify_event_relevance(
            both_participants,
            _event_request(dialogue_subject_id=SUBJECT, claim_subject_id=TARGET),
        )
        is RelevanceState.indeterminate
    )
    # Legacy request class None still requires the explicit router intent/scope.
    legacy = RelevanceRequest(
        intent=Intent.event_query,
        temporal_scope=APPROVED_EVENT_TEMPORAL_SCOPE,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        now=NOW,
    )
    assert classify_event_relevance(future, legacy) is RelevanceState.relevant
    assert (
        classify_event_relevance(future, RelevanceRequest(intent=Intent.event_query))
        is RelevanceState.indeterminate
    )

    second_future = _event()
    selected = select_event_evidence(
        [future, past, completed_future, second_future], request
    )
    assert selected == (future, second_future)
    assert select_relevant_evidence([future, past, completed_future], request) == (
        future,
    )
    assert (
        select_event_evidence(
            [future, past], _event_request(), now=NOW + timedelta(days=2)
        )
        == ()
    )


def test_explicit_media_rules_and_selection() -> None:
    request = RelevanceRequest(
        intent=Intent.general_chat,
        request_class=RequestClass.media_metadata,
        media_scope=MediaScope.explicit_metadata((MediaType.photo,)),
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    photo = _media(media_type=MediaType.photo)
    second_photo = _media(media_type="photo")
    video = _media(media_type=MediaType.video)
    assert classify_media_relevance(photo, request) is RelevanceState.relevant
    assert classify_media_relevance(video, request) is RelevanceState.irrelevant
    assert (
        classify_media_relevance(
            _media(
                media_type=MediaType.photo,
                participants=(MediaParticipant(OTHER, is_primary=True),),
            ),
            request,
        )
        is RelevanceState.irrelevant
    )
    # Legacy primary_media_id-only rows have no MediaPerson ownership.
    assert (
        classify_media_relevance(_media(participants=()), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(sensitivity=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_media_relevance(_media(source_id=None, source_type=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(media_type="unknown"), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(
            photo,
            RelevanceRequest(
                intent=Intent.general_chat,
                request_class=RequestClass.media_metadata,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
            ),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(
            photo,
            RelevanceRequest(
                request_class=RequestClass.media_metadata,
                media_scope=APPROVED_OVERVIEW_MEDIA_SCOPE,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
            ),
        )
        is RelevanceState.indeterminate
    )
    manipulated_class = RelevanceRequest(
        intent=Intent.event_query,
        request_class=RequestClass.event_upcoming,
        media_scope=MediaScope.explicit_metadata((MediaType.photo,)),
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert (
        classify_media_relevance(photo, manipulated_class) is RelevanceState.irrelevant
    )
    assert (
        classify_media_relevance(
            photo,
            RelevanceRequest(
                request_class=RequestClass.media_metadata,
                media_scope=MediaScope.explicit_metadata((MediaType.photo,)),
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    assert select_media_evidence([photo, video, second_photo], request) == (
        photo,
        second_photo,
    )
    assert select_relevant_evidence([photo, video, second_photo], request) == (
        photo,
        second_photo,
    )


def test_overview_primary_photo_rules_and_selection_limit() -> None:
    request = _overview_request()
    primary = _media()
    assert classify_media_relevance(primary, request) is RelevanceState.relevant
    # Overview implied scope is also valid when descriptor scope is absent.
    no_scope_request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.person_overview,
        person_query_mode=PersonQueryMode.overview,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert (
        classify_media_relevance(primary, no_scope_request) is RelevanceState.relevant
    )
    assert (
        classify_media_relevance(
            _media(participants=(MediaParticipant(SUBJECT, is_primary=False),)),
            request,
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(media_type=MediaType.video), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(
            _media(participants=(MediaParticipant(OTHER, is_primary=True),)),
            request,
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_media_relevance(_media(participants=()), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_media_relevance(_media(sensitivity=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(source_id=None, source_type=None), request)
        is RelevanceState.indeterminate
    )
    second_primary = _media()
    assert select_media_evidence([primary, second_primary], request) == (primary,)
    assert select_overview_evidence([primary, second_primary], request) == (primary,)
    assert select_relevant_evidence([primary, second_primary], request) == (primary,)


def test_explicit_general_facts_rules_and_selection() -> None:
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        request_class=RequestClass.general_person_facts,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    owned = _fact(fact_type="hobby")
    other_owned = _fact(subject_person_id=TARGET, fact_type="hobby")
    assert classify_fact_relevance(owned, request) is RelevanceState.relevant
    assert classify_fact_relevance(other_owned, request) is RelevanceState.irrelevant
    for status in (FactStatus.pending, FactStatus.rejected):
        assert (
            classify_fact_relevance(_fact(status=status), request)
            is RelevanceState.irrelevant
        )
    assert (
        classify_fact_relevance(_fact(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_fact_relevance(_fact(sensitivity=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(_fact(source_id=None, source_type=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(
            owned,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.general,
                request_class=RequestClass.general_person_facts,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(
            owned,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.general,
                request_class=RequestClass.general_person_facts,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=TARGET,
            ),
        )
        is RelevanceState.indeterminate
    )
    # Stray general without the explicit class remains indeterminate.
    stray_general = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(owned, stray_general) is RelevanceState.indeterminate
    assert (
        classify_fact_relevance(
            owned,
            RelevanceRequest(
                intent=Intent.general_chat,
                fact_topic=FactTopic.general,
                request_class=RequestClass.general_person_facts,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
            ),
        )
        is RelevanceState.indeterminate
    )
    relationship = _relationship()
    memory = _memory()
    event = _event()
    media = _media()
    for item in (relationship, memory, event, media):
        assert classify_item_relevance(item, request) is RelevanceState.irrelevant
    second = _fact(fact_type="residencia")
    assert select_relevant_evidence(
        [owned, other_owned, second, relationship, memory, event, media], request
    ) == (owned, second)


def test_direct_identification_rules_and_tier_selection() -> None:
    request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.direct_identification,
        person_query_mode=PersonQueryMode.direct_identification,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    owned = _relationship(
        person_a_id=SUBJECT,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=SUBJECT,
        oriented_to=TARGET,
        oriented_type=RelationshipType.parent_of,
    )
    assert classify_relationship_relevance(owned, request) is RelevanceState.relevant
    wrong_orientation = _relationship(
        person_a_id=TARGET,
        person_b_id=SUBJECT,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=SUBJECT,
        oriented_type=RelationshipType.parent_of,
    )
    assert (
        classify_relationship_relevance(wrong_orientation, request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(_relationship(related_person_id=OTHER), request)
        is RelevanceState.irrelevant
    )
    for status in (RelationshipStatus.pending, RelationshipStatus.rejected):
        assert (
            classify_relationship_relevance(_relationship(status=status), request)
            is RelevanceState.irrelevant
        )
    assert (
        classify_relationship_relevance(
            _relationship(sensitivity=SensitivityLevel.high), request
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(_relationship(sensitivity=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_relationship_relevance(
            _relationship(source_id=None, source_type=None), request
        )
        is RelevanceState.indeterminate
    )
    other_type = _relationship(
        person_a_id=SUBJECT,
        person_b_id=TARGET,
        stored=RelationshipType.other,
        oriented_from=SUBJECT,
        oriented_to=TARGET,
        oriented_type=RelationshipType.other,
    )
    assert (
        classify_relationship_relevance(other_type, request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(
            owned,
            RelevanceRequest(
                intent=Intent.person_query,
                request_class=RequestClass.direct_identification,
                person_query_mode=PersonQueryMode.direct_identification,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    for item in (_fact(), _memory(), _event(), _media()):
        assert classify_item_relevance(item, request) is RelevanceState.irrelevant
    probable = _relationship(
        status=RelationshipStatus.probable,
        epistemic=EpistemicKind.probable_fact,
    )
    verified_second = _relationship(
        person_a_id=SUBJECT,
        person_b_id=OTHER,
        stored=RelationshipType.friend_of,
        oriented_from=SUBJECT,
        oriented_to=OTHER,
        oriented_type=RelationshipType.friend_of,
    )
    assert classify_relationship_relevance(probable, request) is RelevanceState.relevant
    assert select_direct_identification_relationships(
        [probable, verified_second, owned], request
    ) == (verified_second, owned)
    assert select_direct_identification_relationships([probable], request) == (
        probable,
    )
    assert select_relevant_evidence(
        [probable, verified_second, _fact(), _memory(), _event(), _media()],
        request,
    ) == (verified_second,)
    assert select_direct_identification_relationships([], request) == ()

    # Inherited pronoun identification requires a cited and freshly revalidated
    # carried subject; caller flags cannot bypass that dependency.
    inherited = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.direct_identification,
        person_query_mode=PersonQueryMode.direct_identification,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(SUBJECT,),
        revalidated_source_ids=(SUBJECT,),
    )
    assert classify_relationship_relevance(owned, inherited) is RelevanceState.relevant
    for overrides, expected in (
        ({"revalidated_source_ids": ()}, RelevanceState.indeterminate),
        ({"revalidated_source_ids": (TARGET,)}, RelevanceState.irrelevant),
        ({"cited_source_ids": (TARGET,)}, RelevanceState.irrelevant),
        (
            {"cited_source_ids": (), "revalidated_source_ids": ()},
            RelevanceState.indeterminate,
        ),
    ):
        values = {
            "intent": Intent.person_query,
            "request_class": RequestClass.direct_identification,
            "person_query_mode": PersonQueryMode.direct_identification,
            "dialogue_subject_id": SUBJECT,
            "claim_subject_id": SUBJECT,
            "subject_origin": SubjectOrigin.inherited,
            "cited_source_ids": (SUBJECT,),
            "revalidated_source_ids": (SUBJECT,),
        }
        values.update(overrides)
        assert (
            classify_relationship_relevance(owned, RelevanceRequest(**values))
            is expected
        )


def test_bounded_overview_tiers_and_no_association_dump() -> None:
    request = _overview_request()
    verified_relation = _relationship(
        person_a_id=SUBJECT,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=SUBJECT,
        oriented_to=TARGET,
        oriented_type=RelationshipType.parent_of,
    )
    probable_relation = _relationship(
        person_a_id=SUBJECT,
        person_b_id=OTHER,
        stored=RelationshipType.friend_of,
        oriented_from=SUBJECT,
        oriented_to=OTHER,
        oriented_type=RelationshipType.friend_of,
        status=RelationshipStatus.probable,
        epistemic=EpistemicKind.probable_fact,
    )
    fact = _fact(fact_type="hobby")
    other_fact = _fact(subject_person_id=TARGET)
    primary_photo = _media()
    second_photo = _media()
    memory = _memory()
    event = _event()

    assert select_overview_evidence(
        [
            verified_relation,
            probable_relation,
            fact,
            other_fact,
            primary_photo,
            second_photo,
            memory,
            event,
        ],
        request,
    ) == (verified_relation,)
    assert select_overview_evidence(
        [probable_relation, fact, primary_photo, memory, event], request
    ) == (probable_relation,)
    assert select_overview_evidence(
        [fact, other_fact, primary_photo, memory, event], request
    ) == (fact,)
    assert select_overview_evidence(
        [primary_photo, second_photo, memory, event], request
    ) == (primary_photo,)
    assert select_overview_evidence([memory, event], request) == ()
    assert select_overview_evidence([], request) == ()

    assert classify_fact_relevance(fact, request) is RelevanceState.relevant
    assert classify_fact_relevance(other_fact, request) is RelevanceState.irrelevant
    assert (
        classify_fact_relevance(_fact(status=FactStatus.pending), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_fact_relevance(_fact(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    # Memories and events have no positive overview signal by association.
    assert classify_memory_relevance(memory, request) is RelevanceState.indeterminate
    assert classify_event_relevance(event, request) is RelevanceState.indeterminate
    wrong_memory = _memory(participants=(ParticipantRole(OTHER, "friend"),))
    wrong_event = _event(participants=(ParticipantRole(OTHER, "participant"),))
    assert classify_memory_relevance(wrong_memory, request) is RelevanceState.irrelevant
    assert classify_event_relevance(wrong_event, request) is RelevanceState.irrelevant
    assert select_relevant_evidence(
        [primary_photo, second_photo, memory, event], request
    ) == (primary_photo,)

    # Inherited overview also requires a cited/revalidated subject.
    inherited = _overview_request(
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(SUBJECT,),
        revalidated_source_ids=(SUBJECT,),
    )
    assert classify_fact_relevance(fact, inherited) is RelevanceState.relevant
    missing_revalidation = _overview_request(
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(SUBJECT,),
        revalidated_source_ids=(),
    )
    assert (
        classify_fact_relevance(fact, missing_revalidation)
        is RelevanceState.indeterminate
    )


def test_fact_continuation_membership_and_subject_rules() -> None:
    fact_a = _fact(fact_type="hobby")
    fact_b = _fact(fact_type="comida_favorita")
    fact_c = _fact(fact_type="hobby")
    other_fact = _fact(subject_person_id=TARGET, fact_type="hobby")
    check = FactContinuationCheck(
        status=FactContinuationStatus.valid,
        subject_person_id=SUBJECT,
        cited_fact_ids=(fact_a.entity_id, fact_b.entity_id),
        revalidated_fact_ids=(fact_a.entity_id,),
    )
    request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        request_class=RequestClass.accepted_offer_fact,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(fact_a.entity_id, fact_b.entity_id),
        revalidated_source_ids=(fact_a.entity_id,),
        fact_continuation_check=check,
    )
    assert classify_fact_relevance(fact_a, request) is RelevanceState.relevant
    # Cited but not revalidated.
    assert classify_fact_relevance(fact_b, request) is RelevanceState.irrelevant
    # Same subject but outside the cited/revalidated record set.
    assert classify_fact_relevance(fact_c, request) is RelevanceState.irrelevant
    assert classify_fact_relevance(other_fact, request) is RelevanceState.irrelevant
    assert (
        classify_fact_relevance(
            fact_a,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.general,
                request_class=RequestClass.accepted_offer_fact,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                cited_source_ids=(fact_a.entity_id,),
                revalidated_source_ids=(TARGET,),
                fact_continuation_check=check,
            ),
        )
        is RelevanceState.irrelevant
    )
    # Request and check subject must agree; caller flags cannot forge it.
    assert (
        classify_fact_relevance(
            fact_a,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.general,
                request_class=RequestClass.accepted_offer_fact,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=TARGET,
                cited_source_ids=(fact_a.entity_id,),
                revalidated_source_ids=(fact_a.entity_id,),
                fact_continuation_check=check,
            ),
        )
        is RelevanceState.indeterminate
    )
    # Valid flag with empty cited/revalidated membership sets fails closed.
    empty_check = FactContinuationCheck(
        status=FactContinuationStatus.valid, subject_person_id=SUBJECT
    )
    assert (
        classify_fact_relevance(
            fact_a,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.general,
                request_class=RequestClass.accepted_offer_fact,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                fact_continuation_check=empty_check,
            ),
        )
        is RelevanceState.indeterminate
    )
    for status in (
        FactContinuationStatus.mixed_subjects,
        FactContinuationStatus.missing_ownership,
        FactContinuationStatus.revoked_or_unauthorized,
        FactContinuationStatus.incomplete_sources,
        FactContinuationStatus.no_evidence,
    ):
        assert (
            classify_fact_relevance(
                fact_a,
                RelevanceRequest(
                    intent=Intent.fact_query,
                    fact_topic=FactTopic.general,
                    request_class=RequestClass.accepted_offer_fact,
                    dialogue_subject_id=SUBJECT,
                    claim_subject_id=SUBJECT,
                    fact_continuation_check=FactContinuationCheck(status=status),
                ),
            )
            is RelevanceState.indeterminate
        )
    assert select_relevant_evidence([fact_a, fact_b, fact_c], request) == (fact_a,)

    follow_up = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.hobby,
        request_class=RequestClass.fact_continuation,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(SUBJECT,),
        revalidated_source_ids=(SUBJECT,),
    )
    hobby_fact = _fact(fact_type="hobby")
    assert classify_fact_relevance(hobby_fact, follow_up) is RelevanceState.relevant
    assert (
        classify_fact_relevance(_fact(fact_type="comida_favorita"), follow_up)
        is RelevanceState.irrelevant
    )
    assert (
        classify_fact_relevance(
            _fact(subject_person_id=TARGET, fact_type="hobby"), follow_up
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_fact_relevance(
            hobby_fact,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.hobby,
                request_class=RequestClass.fact_continuation,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                subject_origin=SubjectOrigin.inherited,
                cited_source_ids=(SUBJECT,),
                revalidated_source_ids=(),
            ),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(
            hobby_fact,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.hobby,
                request_class=RequestClass.fact_continuation,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                subject_origin=SubjectOrigin.inherited,
                cited_source_ids=(SUBJECT,),
                revalidated_source_ids=(TARGET,),
            ),
        )
        is RelevanceState.irrelevant
    )


def test_memory_continuation_membership_and_generic_semantic_abstention() -> None:
    memory_a = _memory()
    memory_b = _memory()
    memory_c = _memory()
    request = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.accepted_offer_memory,
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(memory_a.entity_id, memory_b.entity_id),
        revalidated_source_ids=(memory_a.entity_id,),
    )
    assert classify_memory_relevance(memory_a, request) is RelevanceState.relevant
    assert classify_memory_relevance(memory_b, request) is RelevanceState.irrelevant
    assert classify_memory_relevance(memory_c, request) is RelevanceState.irrelevant
    empty_membership = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.accepted_offer_memory,
        subject_origin=SubjectOrigin.inherited,
    )
    assert (
        classify_memory_relevance(memory_a, empty_membership)
        is RelevanceState.indeterminate
    )
    wrong_claim_request = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.accepted_offer_memory,
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(memory_a.entity_id, memory_b.entity_id),
        revalidated_source_ids=(memory_a.entity_id,),
        claim_subject_id=OTHER,
    )
    assert (
        classify_memory_relevance(memory_a, wrong_claim_request)
        is RelevanceState.irrelevant
    )
    participant_claim = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.accepted_offer_memory,
        subject_origin=SubjectOrigin.inherited,
        cited_source_ids=(memory_a.entity_id,),
        revalidated_source_ids=(memory_a.entity_id,),
        claim_subject_id=SUBJECT,
    )
    assert (
        classify_memory_relevance(memory_a, participant_claim)
        is RelevanceState.relevant
    )
    assert (
        classify_memory_relevance(_memory(status=MemoryStatus.candidate), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(_memory(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(_memory(sensitivity=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(_memory(source_type=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(
            memory_a,
            RelevanceRequest(
                intent=Intent.memory_query,
                request_class=RequestClass.accepted_offer_memory,
                subject_origin=SubjectOrigin.inherited,
                cited_source_ids=(memory_a.entity_id,),
                revalidated_source_ids=(memory_a.entity_id,),
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    # Generic semantic memory recall stays indeterminate even when continuation
    # flags/citations are merely present; no score/rank/association authority.
    generic = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.memory_recall,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(memory_a.entity_id,),
        revalidated_source_ids=(memory_a.entity_id,),
        semantic_only=False,
    )
    assert classify_memory_relevance(memory_a, generic) is RelevanceState.indeterminate
    assert (
        classify_memory_relevance(
            memory_a,
            RelevanceRequest(
                intent=Intent.memory_query,
                request_class=RequestClass.memory_recall,
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    assert select_relevant_evidence([memory_a, memory_b, memory_c], request) == (
        memory_a,
    )


def test_memory_activity_metadata_and_selection() -> None:
    request = RelevanceRequest(
        intent=Intent.memory_query,
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    fishing = _memory()
    dancing = _memory(
        title="Baile del sábado",
        narrative="Carmen y Antonio bailaban en el salón del pueblo",
    )
    assert classify_memory_relevance(fishing, request) is RelevanceState.relevant
    assert classify_memory_relevance(dancing, request) is RelevanceState.indeterminate
    assert (
        classify_memory_relevance(_memory(sensitivity=SensitivityLevel.high), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(_memory(status=MemoryStatus.archived), request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(_memory(source_id=None), request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(
            fishing,
            RelevanceRequest(
                intent=Intent.memory_query,
                relational_pattern="memory_participant_activity",
                request_class=RequestClass.memory_participant_activity,
                activity="pescar",
                allowed_roles=("friend",),
            ),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(
            fishing,
            RelevanceRequest(
                intent=Intent.memory_query,
                relational_pattern="memory_participant_activity",
                request_class=RequestClass.memory_participant_activity,
                activity="pescar",
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                allowed_roles=("daughter",),
            ),
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(
            fishing,
            RelevanceRequest(
                intent=Intent.memory_query,
                relational_pattern="memory_participant_activity",
                request_class=RequestClass.memory_participant_activity,
                activity="pescar",
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    assert select_relevant_evidence([fishing, dancing], request) == (fishing,)


def test_personal_continuation_uses_overview_bounds_and_excludes_cited() -> None:
    old_relationship = _relationship()
    new_relationship = _relationship(
        person_a_id=SUBJECT,
        person_b_id=OTHER,
        stored=RelationshipType.friend_of,
        oriented_from=SUBJECT,
        oriented_to=OTHER,
        oriented_type=RelationshipType.friend_of,
    )
    old_fact = _fact()
    new_fact = _fact(fact_type="hobby")
    media = _media()
    memory = _memory()
    event = _event()
    request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.accepted_offer_person,
        person_query_mode=PersonQueryMode.overview,
        subject_origin=SubjectOrigin.inherited,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(SUBJECT, old_relationship.entity_id, old_fact.entity_id),
        revalidated_source_ids=(SUBJECT,),
    )
    assert (
        classify_relationship_relevance(old_relationship, request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(new_relationship, request)
        is RelevanceState.relevant
    )
    assert classify_fact_relevance(old_fact, request) is RelevanceState.irrelevant
    assert classify_fact_relevance(new_fact, request) is RelevanceState.relevant
    assert classify_media_relevance(media, request) is RelevanceState.relevant
    assert classify_memory_relevance(memory, request) is RelevanceState.indeterminate
    assert classify_event_relevance(event, request) is RelevanceState.indeterminate
    assert select_overview_evidence(
        [
            old_relationship,
            new_relationship,
            old_fact,
            new_fact,
            media,
            memory,
            event,
        ],
        request,
    ) == (new_relationship,)
    fact_overview_request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.accepted_offer_person,
        person_query_mode=PersonQueryMode.overview,
        subject_origin=SubjectOrigin.inherited,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(SUBJECT, old_fact.entity_id),
        revalidated_source_ids=(SUBJECT,),
    )
    assert select_overview_evidence(
        [old_fact, new_fact, media, memory, event], fact_overview_request
    ) == (new_fact,)
    assert (
        classify_fact_relevance(
            new_fact,
            RelevanceRequest(
                intent=Intent.person_query,
                request_class=RequestClass.accepted_offer_person,
                person_query_mode=PersonQueryMode.overview,
                subject_origin=SubjectOrigin.inherited,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                cited_source_ids=(SUBJECT,),
                revalidated_source_ids=(),
            ),
        )
        is RelevanceState.indeterminate
    )


def test_relationship_related_fact_and_role_endpoint_orientation_validation() -> None:
    relation_request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        dialogue_subject_id=ANCHOR,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
    )
    relation = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
    )
    # Production relation_person replaces the display pointer with the
    # surfaced target (oriented_from), while related_fact keeps the anchor.
    relation_pointer = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
        related_person_id=TARGET,
    )
    assert (
        classify_relationship_relevance(relation_pointer, relation_request)
        is RelevanceState.relevant
    )
    # A pointer to the anchor is not the surfaced relation target.
    assert (
        classify_relationship_relevance(relation, relation_request)
        is RelevanceState.irrelevant
    )
    wrong_orientation = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=ANCHOR,
        oriented_to=TARGET,
        oriented_type=RelationshipType.parent_of,
    )
    assert (
        classify_relationship_relevance(wrong_orientation, relation_request)
        is RelevanceState.irrelevant
    )
    wrong_endpoint = _relationship(
        person_a_id=OTHER,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=OTHER,
        oriented_type=RelationshipType.child_of,
    )
    assert (
        classify_relationship_relevance(wrong_endpoint, relation_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(
            _relationship(
                person_a_id=ANCHOR,
                person_b_id=TARGET,
                stored=RelationshipType.parent_of,
                oriented_from=TARGET,
                oriented_to=ANCHOR,
                oriented_type=RelationshipType.child_of,
                related_person_id=OTHER,
            ),
            relation_request,
        )
        is RelevanceState.irrelevant
    )
    other_relation = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.other,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.other,
    )
    assert (
        classify_relationship_relevance(other_relation, relation_request)
        is RelevanceState.irrelevant
    )
    missing_types = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        dialogue_subject_id=ANCHOR,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
    )
    assert (
        classify_relationship_relevance(relation_pointer, missing_types)
        is RelevanceState.indeterminate
    )

    related_fact_request = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        dialogue_subject_id=TARGET,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
    )
    assert (
        classify_relationship_relevance(relation, related_fact_request)
        is RelevanceState.relevant
    )
    assert (
        classify_relationship_relevance(wrong_endpoint, related_fact_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(wrong_orientation, related_fact_request)
        is RelevanceState.irrelevant
    )
    resident_fact = _fact(subject_person_id=TARGET, fact_type="residencia")
    wrong_anchor_fact = _fact(subject_person_id=ANCHOR, fact_type="residencia")
    wrong_type_fact = _fact(subject_person_id=TARGET, fact_type="hobby")
    assert (
        classify_fact_relevance(resident_fact, related_fact_request)
        is RelevanceState.relevant
    )
    assert (
        classify_fact_relevance(wrong_anchor_fact, related_fact_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_fact_relevance(wrong_type_fact, related_fact_request)
        is RelevanceState.irrelevant
    )
    # Related-fact identification dependency rejects an endpoint outside the
    # resolved anchor set.
    wrong_anchor_request = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        dialogue_subject_id=TARGET,
        claim_subject_id=TARGET,
        anchor_person_id=OTHER,
        relationship_types=("child_of",),
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
    )
    assert (
        classify_relationship_relevance(relation, wrong_anchor_request)
        is RelevanceState.irrelevant
    )
    assert select_relevant_evidence(
        [relation, resident_fact, wrong_anchor_fact, wrong_type_fact],
        related_fact_request,
    ) == (relation, resident_fact)

    role_request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relationship_role,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        relationship_types=("spouse_of",),
        query_relationship_types=("spouse_of",),
    )
    spouse = _relationship(
        person_a_id=OTHER,
        person_b_id=SUBJECT,
        stored=RelationshipType.spouse_of,
        oriented_from=SUBJECT,
        oriented_to=OTHER,
        oriented_type=RelationshipType.spouse_of,
    )
    assert (
        classify_relationship_relevance(spouse, role_request) is RelevanceState.relevant
    )
    assert (
        classify_relationship_relevance(
            _relationship(
                person_a_id=OTHER,
                person_b_id=SUBJECT,
                stored=RelationshipType.spouse_of,
                oriented_from=OTHER,
                oriented_to=SUBJECT,
                oriented_type=RelationshipType.spouse_of,
            ),
            role_request,
        )
        is RelevanceState.irrelevant
    )
    wrong_role_type = _relationship(
        person_a_id=SUBJECT,
        person_b_id=OTHER,
        stored=RelationshipType.friend_of,
        oriented_from=SUBJECT,
        oriented_to=OTHER,
        oriented_type=RelationshipType.friend_of,
    )
    assert (
        classify_relationship_relevance(wrong_role_type, role_request)
        is RelevanceState.irrelevant
    )
    missing_role_types = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relationship_role,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert (
        classify_relationship_relevance(spouse, missing_role_types)
        is RelevanceState.indeterminate
    )


def test_memory_activity_requires_distinct_anchor_target_and_allowed_roles() -> None:
    request = RelevanceRequest(
        intent=Intent.memory_query,
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    positive = _memory()
    anchor_only = _memory(participants=(ParticipantRole(SUBJECT, "friend"),))
    null_target_role = _memory(
        participants=(
            ParticipantRole(SUBJECT, "friend"),
            ParticipantRole(TARGET, None),
        )
    )
    disallowed_target_role = _memory(
        participants=(
            ParticipantRole(SUBJECT, "friend"),
            ParticipantRole(TARGET, "daughter"),
        )
    )
    assert classify_memory_relevance(positive, request) is RelevanceState.relevant
    assert classify_memory_relevance(anchor_only, request) is RelevanceState.irrelevant
    assert (
        classify_memory_relevance(null_target_role, request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_memory_relevance(disallowed_target_role, request)
        is RelevanceState.irrelevant
    )
    for allowed_roles in (None, ()):
        missing_roles = RelevanceRequest(
            intent=Intent.memory_query,
            relational_pattern="memory_participant_activity",
            request_class=RequestClass.memory_participant_activity,
            activity="pescar",
            dialogue_subject_id=SUBJECT,
            claim_subject_id=SUBJECT,
            allowed_roles=allowed_roles,
        )
        assert (
            classify_memory_relevance(positive, missing_roles)
            is RelevanceState.indeterminate
        )
    assert select_relevant_evidence(
        [anchor_only, null_target_role, disallowed_target_role, positive], request
    ) == (positive,)


def test_relation_and_related_fact_require_anchor_and_exact_oriented_endpoints() -> (
    None
):
    production_relation = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
        related_person_id=TARGET,
    )
    relation_request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        dialogue_subject_id=ANCHOR,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
    )
    assert (
        classify_relationship_relevance(production_relation, relation_request)
        is RelevanceState.relevant
    )
    # Either anchor metadata field is sufficient when consistent.
    dialogue_only_anchor = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        dialogue_subject_id=ANCHOR,
        claim_subject_id=TARGET,
        relationship_types=("child_of",),
    )
    anchor_only_metadata = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
    )
    assert (
        classify_relationship_relevance(production_relation, dialogue_only_anchor)
        is RelevanceState.relevant
    )
    assert (
        classify_relationship_relevance(production_relation, anchor_only_metadata)
        is RelevanceState.relevant
    )
    wrong_endpoint = _relationship(
        person_a_id=OTHER,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=OTHER,
        oriented_type=RelationshipType.child_of,
        related_person_id=TARGET,
    )
    wrong_orientation = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=ANCHOR,
        oriented_to=TARGET,
        oriented_type=RelationshipType.parent_of,
        related_person_id=TARGET,
    )
    assert (
        classify_relationship_relevance(wrong_endpoint, relation_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(wrong_orientation, relation_request)
        is RelevanceState.irrelevant
    )
    missing_anchor = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        claim_subject_id=TARGET,
        relationship_types=("child_of",),
    )
    inconsistent_anchor = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        dialogue_subject_id=ANCHOR,
        claim_subject_id=TARGET,
        anchor_person_id=OTHER,
        relationship_types=("child_of",),
    )
    assert (
        classify_relationship_relevance(production_relation, missing_anchor)
        is RelevanceState.indeterminate
    )
    assert (
        classify_relationship_relevance(production_relation, inconsistent_anchor)
        is RelevanceState.indeterminate
    )

    related_fact_request = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        dialogue_subject_id=TARGET,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
    )
    related_fact_relation = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
        related_person_id=ANCHOR,
    )
    target_fact = _fact(subject_person_id=TARGET, fact_type="residencia")
    anchor_fact = _fact(subject_person_id=ANCHOR, fact_type="residencia")
    assert (
        classify_relationship_relevance(related_fact_relation, related_fact_request)
        is RelevanceState.relevant
    )
    assert (
        classify_fact_relevance(target_fact, related_fact_request)
        is RelevanceState.relevant
    )
    assert (
        classify_relationship_relevance(wrong_endpoint, related_fact_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_relationship_relevance(wrong_orientation, related_fact_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_fact_relevance(anchor_fact, related_fact_request)
        is RelevanceState.irrelevant
    )
    missing_fact_anchor = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        dialogue_subject_id=TARGET,
        claim_subject_id=TARGET,
        relationship_types=("child_of",),
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
    )
    assert (
        classify_relationship_relevance(related_fact_relation, missing_fact_anchor)
        is RelevanceState.indeterminate
    )
    assert (
        classify_fact_relevance(target_fact, missing_fact_anchor)
        is RelevanceState.indeterminate
    )


def test_relation_person_accepts_production_target_display_pointer() -> None:
    request = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        dialogue_subject_id=ANCHOR,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
    )
    production = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
        related_person_id=TARGET,
    )
    assert (
        classify_relationship_relevance(production, request) is RelevanceState.relevant
    )
    for pointer in (ANCHOR, OTHER):
        wrong_pointer = _relationship(
            person_a_id=ANCHOR,
            person_b_id=TARGET,
            stored=RelationshipType.parent_of,
            oriented_from=TARGET,
            oriented_to=ANCHOR,
            oriented_type=RelationshipType.child_of,
            related_person_id=pointer,
        )
        assert (
            classify_relationship_relevance(wrong_pointer, request)
            is RelevanceState.irrelevant
        )
    wrong_endpoint_pointer = _relationship(
        person_a_id=OTHER,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=OTHER,
        oriented_type=RelationshipType.child_of,
        related_person_id=TARGET,
    )
    assert (
        classify_relationship_relevance(wrong_endpoint_pointer, request)
        is RelevanceState.irrelevant
    )
    missing_anchor = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.relation_person,
        relational_pattern="relation_person",
        claim_subject_id=TARGET,
        relationship_types=("child_of",),
    )
    assert (
        classify_relationship_relevance(production, missing_anchor)
        is RelevanceState.indeterminate
    )


def test_media_overview_rejects_explicit_scope_and_enforces_primary_photo_cap() -> None:
    overview = _overview_request()
    primary = _media()
    second_primary = _media()
    assert classify_media_relevance(primary, overview) is RelevanceState.relevant
    assert select_media_evidence([primary, second_primary], overview) == (primary,)
    assert select_overview_evidence([primary, second_primary], overview) == (primary,)
    assert (
        classify_media_relevance(
            _media(participants=(MediaParticipant(SUBJECT, is_primary=False),)),
            overview,
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(_media(media_type=MediaType.video), overview)
        is RelevanceState.indeterminate
    )
    assert (
        classify_media_relevance(
            _media(participants=(MediaParticipant(OTHER, is_primary=True),)),
            overview,
        )
        is RelevanceState.irrelevant
    )
    explicit_scope = MediaScope.explicit_metadata((MediaType.photo,))
    inconsistent_overview = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.person_overview,
        person_query_mode=PersonQueryMode.overview,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        media_scope=explicit_scope,
    )
    assert (
        classify_media_relevance(primary, inconsistent_overview)
        is RelevanceState.indeterminate
    )
    assert select_media_evidence([primary, second_primary], inconsistent_overview) == (
        ()
    )
    inconsistent_offer_overview = RelevanceRequest(
        intent=Intent.person_query,
        request_class=RequestClass.accepted_offer_person,
        person_query_mode=PersonQueryMode.overview,
        subject_origin=SubjectOrigin.inherited,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(SUBJECT,),
        revalidated_source_ids=(SUBJECT,),
        media_scope=explicit_scope,
    )
    assert (
        classify_media_relevance(primary, inconsistent_offer_overview)
        is RelevanceState.indeterminate
    )
    explicit_request = RelevanceRequest(
        intent=Intent.general_chat,
        request_class=RequestClass.media_metadata,
        media_scope=explicit_scope,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert (
        classify_media_relevance(primary, explicit_request) is RelevanceState.relevant
    )
    assert (
        classify_media_relevance(_media(media_type=MediaType.video), explicit_request)
        is RelevanceState.irrelevant
    )
    assert (
        classify_media_relevance(
            primary,
            RelevanceRequest(
                intent=Intent.general_chat,
                request_class=RequestClass.media_metadata,
                media_scope=APPROVED_OVERVIEW_MEDIA_SCOPE,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
            ),
        )
        is RelevanceState.indeterminate
    )


def test_general_person_facts_requires_fact_query_and_subject_owner() -> None:
    positive_request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        request_class=RequestClass.general_person_facts,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    owned = _fact(fact_type="hobby")
    other_owned = _fact(subject_person_id=TARGET, fact_type="hobby")
    assert classify_fact_relevance(owned, positive_request) is RelevanceState.relevant
    assert (
        classify_fact_relevance(other_owned, positive_request)
        is RelevanceState.irrelevant
    )
    for intent in (
        Intent.memory_query,
        Intent.person_query,
        Intent.event_query,
        Intent.general_chat,
    ):
        wrong_intent = RelevanceRequest(
            intent=intent,
            fact_topic=FactTopic.general,
            request_class=RequestClass.general_person_facts,
            dialogue_subject_id=SUBJECT,
            claim_subject_id=SUBJECT,
        )
        assert (
            classify_fact_relevance(owned, wrong_intent) is RelevanceState.indeterminate
        )
    missing_subject_cases = (
        {"dialogue_subject_id": None, "claim_subject_id": SUBJECT},
        {"dialogue_subject_id": SUBJECT, "claim_subject_id": None},
        {"dialogue_subject_id": SUBJECT, "claim_subject_id": TARGET},
        {"dialogue_subject_id": None, "claim_subject_id": None},
    )
    for overrides in missing_subject_cases:
        values = {
            "intent": Intent.fact_query,
            "fact_topic": FactTopic.general,
            "request_class": RequestClass.general_person_facts,
            "dialogue_subject_id": SUBJECT,
            "claim_subject_id": SUBJECT,
        }
        values.update(overrides)
        assert (
            classify_fact_relevance(owned, RelevanceRequest(**values))
            is RelevanceState.indeterminate
        )
    assert (
        classify_fact_relevance(
            owned,
            RelevanceRequest(
                intent=Intent.fact_query,
                fact_topic=FactTopic.general,
                request_class=RequestClass.general_person_facts,
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )


def test_event_missing_status_or_ownership_indeterminate_and_bad_status_irrelevant() -> (
    None
):
    request = _event_request()
    assert classify_event_relevance(_event(), request) is RelevanceState.relevant
    assert (
        classify_event_relevance(_event(status=None), request)  # type: ignore[arg-type]
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(_event(participants=()), request)
        is RelevanceState.indeterminate
    )
    for status in (
        "cancelled",
        EventStatus.cancelled,
        "completed",
        EventStatus.completed,
    ):
        assert (
            classify_event_relevance(_event(status=status), request)
            is RelevanceState.irrelevant
        )
    completed_scope = TemporalScope(
        upcoming=True, allowed_statuses=(EventStatus.completed,)
    )
    assert (
        classify_event_relevance(
            _event(status=EventStatus.completed),
            _event_request(temporal_scope=completed_scope),
        )
        is RelevanceState.irrelevant
    )


def test_generic_memory_recall_indeterminate_with_stray_activity() -> None:
    memory = _memory()
    typed_request = RelevanceRequest(
        intent=Intent.memory_query,
        relational_pattern="memory_participant_activity",
        request_class=RequestClass.memory_participant_activity,
        activity="pescar",
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
    )
    assert classify_memory_relevance(memory, typed_request) is RelevanceState.relevant
    generic_with_stray_activity = RelevanceRequest(
        intent=Intent.memory_query,
        request_class=RequestClass.memory_recall,
        relational_pattern="memory_participant_activity",
        activity="pescar",
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        allowed_roles=("friend",),
        cited_source_ids=(memory.entity_id,),
        revalidated_source_ids=(memory.entity_id,),
    )
    assert (
        classify_memory_relevance(memory, generic_with_stray_activity)
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(
            memory,
            RelevanceRequest(
                intent=Intent.memory_query,
                request_class=RequestClass.memory_recall,
                relational_pattern="memory_participant_activity",
                activity="crucero",
                dialogue_subject_id=SUBJECT,
                claim_subject_id=SUBJECT,
                allowed_roles=("friend",),
                semantic_only=True,
            ),
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_memory_relevance(
            _memory(sensitivity=SensitivityLevel.high),
            generic_with_stray_activity,
        )
        is RelevanceState.irrelevant
    )


def test_fact_and_legacy_relationship_subject_metadata_fail_closed() -> None:
    fact = _fact(fact_type="hobby")
    fact_request = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.hobby,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(fact, fact_request) is RelevanceState.relevant
    subject_cases = (
        {"dialogue_subject_id": None, "claim_subject_id": SUBJECT},
        {"dialogue_subject_id": SUBJECT, "claim_subject_id": None},
        {"dialogue_subject_id": None, "claim_subject_id": None},
        {"dialogue_subject_id": SUBJECT, "claim_subject_id": TARGET},
    )
    for overrides in subject_cases:
        values = {
            "intent": Intent.fact_query,
            "fact_topic": FactTopic.hobby,
            "dialogue_subject_id": SUBJECT,
            "claim_subject_id": SUBJECT,
        }
        values.update(overrides)
        assert (
            classify_fact_relevance(fact, RelevanceRequest(**values))
            is RelevanceState.indeterminate
        )
    explicit_topic = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.topic_fact,
        fact_topic=FactTopic.hobby,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(fact, explicit_topic) is RelevanceState.indeterminate
    related_fact_missing_dialogue = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
    )
    assert (
        classify_fact_relevance(
            _fact(subject_person_id=TARGET, fact_type="residencia"),
            related_fact_missing_dialogue,
        )
        is RelevanceState.indeterminate
    )

    relationship = _relationship(
        person_a_id=SUBJECT,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=SUBJECT,
        oriented_to=TARGET,
        oriented_type=RelationshipType.parent_of,
    )
    legacy_request = RelevanceRequest(
        intent=Intent.person_query,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        relationship_types=("parent_of",),
    )
    assert (
        classify_relationship_relevance(relationship, legacy_request)
        is RelevanceState.relevant
    )
    for overrides in subject_cases:
        values = {
            "intent": Intent.person_query,
            "relationship_types": ("parent_of",),
        }
        values.update(overrides)
        assert (
            classify_relationship_relevance(relationship, RelevanceRequest(**values))
            is RelevanceState.indeterminate
        )


def test_contradictory_request_classes_fail_closed() -> None:
    owned = _fact(fact_type="comida_favorita")
    general_facts = RelevanceRequest(
        intent=Intent.fact_query,
        fact_topic=FactTopic.general,
        request_class=RequestClass.general_person_facts,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(owned, general_facts) is RelevanceState.relevant
    for topic in (FactTopic.food, FactTopic.place, None):
        contradictory = RelevanceRequest(
            intent=Intent.fact_query,
            fact_topic=topic,
            fact_types=("comida_favorita",),
            request_class=RequestClass.general_person_facts,
            dialogue_subject_id=SUBJECT,
            claim_subject_id=SUBJECT,
        )
        assert (
            classify_fact_relevance(owned, contradictory)
            is RelevanceState.indeterminate
        )
    wrong_intent_general = RelevanceRequest(
        intent=Intent.person_query,
        fact_topic=FactTopic.general,
        request_class=RequestClass.general_person_facts,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert (
        classify_fact_relevance(owned, wrong_intent_general)
        is RelevanceState.indeterminate
    )

    future = _event()
    assert classify_event_relevance(future, _event_request()) is RelevanceState.relevant
    for intent in (
        Intent.person_query,
        Intent.fact_query,
        Intent.memory_query,
        Intent.general_chat,
        Intent.unknown,
    ):
        assert (
            classify_event_relevance(future, _event_request(intent=intent))
            is RelevanceState.indeterminate
        )


def test_related_fact_selection_requires_separately_supplied_relevant_hop() -> None:
    request = RelevanceRequest(
        intent=Intent.fact_query,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        dialogue_subject_id=TARGET,
        claim_subject_id=TARGET,
        anchor_person_id=ANCHOR,
        relationship_types=("child_of",),
        fact_topic=FactTopic.place,
        fact_types=("residencia",),
    )
    hop = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
        related_person_id=ANCHOR,
    )
    wrong_endpoint_hop = _relationship(
        person_a_id=OTHER,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=OTHER,
        oriented_type=RelationshipType.child_of,
        related_person_id=OTHER,
    )
    wrong_type_hop = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.friend_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.friend_of,
        related_person_id=ANCHOR,
    )
    incomplete_hop = _relationship(
        person_a_id=ANCHOR,
        person_b_id=TARGET,
        stored=RelationshipType.parent_of,
        oriented_from=TARGET,
        oriented_to=ANCHOR,
        oriented_type=RelationshipType.child_of,
        related_person_id=ANCHOR,
        sensitivity=None,
    )
    target_fact = _fact(subject_person_id=TARGET, fact_type="residencia")
    anchor_fact = _fact(subject_person_id=ANCHOR, fact_type="residencia")
    assert classify_fact_relevance(target_fact, request) is RelevanceState.relevant
    assert select_relevant_evidence([target_fact], request) == ()
    assert select_relevant_evidence([target_fact, anchor_fact], request) == ()
    for bad_hop in (wrong_endpoint_hop, wrong_type_hop, incomplete_hop):
        assert select_relevant_evidence([bad_hop, target_fact], request) == ()
    assert select_relevant_evidence([hop, target_fact, anchor_fact], request) == (
        hop,
        target_fact,
    )
    assert select_relevant_evidence([target_fact, hop], request) == (
        target_fact,
        hop,
    )


def test_orientation_is_not_item_relevance() -> None:
    request = RelevanceRequest(
        intent=Intent.orientation_query,
        request_class=RequestClass.orientation,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
    )
    assert classify_fact_relevance(_fact(), request) is RelevanceState.indeterminate
    for item in (_relationship(), _memory(), _event(), _media()):
        assert classify_item_relevance(item, request) is RelevanceState.irrelevant


def test_request_derives_now_and_anchor_from_context_metadata_only() -> None:
    context = AnswerContext(
        intent=Intent.fact_query,
        now=NOW,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        dialogue_subject_id=TARGET,
        claim_subject_id=TARGET,
        related_people=[SimpleNamespace(id=ANCHOR, display_name="Carmen")],
    )
    request = RelevanceRequest.from_context(context)
    assert request.now == NOW
    assert request.anchor_person_id == ANCHOR
    with pytest.raises(TypeError):
        RelevanceRequest(now="not-a-datetime")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        RelevanceRequest(anchor_person_id="not-a-uuid")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        select_relevant_evidence([], object())  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        classify_item_relevance(object(), RelevanceRequest())
