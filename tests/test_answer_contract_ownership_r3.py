"""R3.2 original-record ownership metadata tests (pure, non-DB).

These tests exercise only pure in-memory DTOs/builders and ORM objects without
opening a database session, starting a real service runtime or calling
providers/LLM models. Importing ``ConversationService`` for metadata-only
producer call-site coverage transitively imports ``app.core.config``, whose
module-level ``Settings()`` reads ``.env`` from the current directory. To keep
the repository ``.env`` untouched, all app imports below run in an empty
temporary directory with ambient ``MEMO_*`` environment variables removed;
both are restored immediately after import. Run with ``--noconftest``.
"""

from __future__ import annotations

import dataclasses
import os
import tempfile
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

_ORIGINAL_CWD = os.getcwd()
_ORIGINAL_MEMO_ENV = {
    key: os.environ.pop(key) for key in tuple(os.environ) if key.startswith("MEMO_")
}
_ISOLATED_IMPORT_DIR = tempfile.TemporaryDirectory(prefix="memo-r3-2-import-")
os.chdir(_ISOLATED_IMPORT_DIR.name)
try:
    from app.domain.answer_contract import (
        AnswerContractError,
        EventOwnership,
        FactOwnership,
        MediaOwnership,
        MediaParticipant,
        MemoryOwnership,
        ParticipantRole,
        RelationshipOwnership,
    )
    from app.domain.enums import (
        EpistemicKind,
        EventStatus,
        FactStatus,
        Intent,
        MemoryStatus,
        RelationshipStatus,
        RelationshipType,
        SensitivityLevel,
        SourceType,
    )
    from app.domain.evidence_metadata import RetrievalOrigin
    from app.models import (
        Event,
        EventPerson,
        Fact,
        Media,
        MediaPerson,
        Memory,
        MemoryPerson,
        Person,
        Relationship,
        Source,
    )
    from app.relational.retriever import TargetResolution
    from app.retrieval.context_builder import (
        ContextBuilder,
        EventItem,
        FactItem,
        MediaItem,
        MemoryItem,
        RelationshipItem,
        contract_ready_media_items,
    )
    from app.retrieval.entity_resolver import Resolution
    from app.retrieval.relational_plan import RelationalPattern, RelationalPlan
    from app.retrieval.semantic_retriever import SemanticHit, SemanticSearchResult
    from app.retrieval.structured_retriever import PersonData
    from app.services import conversation as conversation_module
    from app.services.conversation import ConversationService
    from app.services.relational_adapter import AdmittedParticipant
finally:
    os.chdir(_ORIGINAL_CWD)
    os.environ.update(_ORIGINAL_MEMO_ENV)
    _ISOLATED_IMPORT_DIR.cleanup()


def _source(label: str = "family") -> Source:
    return Source(
        id=uuid.uuid4(),
        source_type=SourceType.family_member,
        description=label,
    )


def _person(name: str) -> Person:
    return Person(id=uuid.uuid4(), first_name=name, display_name=name)


def _fact(
    subject_id: uuid.UUID,
    *,
    related_id: uuid.UUID | None = None,
    fact_type: str = "comida_favorita",
    source: Source | None = None,
) -> Fact:
    source = source or _source()
    return Fact(
        id=uuid.uuid4(),
        subject_person_id=subject_id,
        related_person_id=related_id,
        fact_type=fact_type,
        value_text="Arroz al horno",
        status=FactStatus.verified,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
    )


def _relationship(
    person_a: Person,
    person_b: Person,
    *,
    relationship_type: RelationshipType = RelationshipType.parent_of,
    source: Source | None = None,
) -> Relationship:
    source = source or _source()
    return Relationship(
        id=uuid.uuid4(),
        person_a_id=person_a.id,
        person_b_id=person_b.id,
        relationship_type=relationship_type,
        status=RelationshipStatus.verified,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
        person_a=person_a,
        person_b=person_b,
    )


def _memory(
    participants: list[tuple[uuid.UUID, str | None]],
    *,
    title: str = "Tardes de pesca",
    narrative: str = "Carmen y Antonio iban a pescar.",
    source: Source | None = None,
) -> Memory:
    source = source or _source()
    memory_id = uuid.uuid4()
    memory = Memory(
        id=memory_id,
        title=title,
        narrative=narrative,
        memory_status=MemoryStatus.consolidated,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
    )
    memory.people = [
        MemoryPerson(memory_id=memory_id, person_id=person_id, role=role)
        for person_id, role in participants
    ]
    return memory


def _event(
    participants: list[tuple[uuid.UUID, str | None]],
    *,
    source: Source | None = None,
) -> Event:
    source = source or _source()
    event_id = uuid.uuid4()
    event = Event(
        id=event_id,
        title="Visita de María",
        start_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        status=EventStatus.planned,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
    )
    event.people = [
        EventPerson(event_id=event_id, person_id=person_id, role=role)
        for person_id, role in participants
    ]
    return event


def _media(
    participants: list[tuple[uuid.UUID, bool]],
    *,
    source: Source | None = None,
) -> Media:
    source = source or _source()
    media_id = uuid.uuid4()
    media = Media(
        id=media_id,
        media_type="photo",
        storage_path="albums/foto.jpg",
        title="Foto de familia",
        description="Foto antigua",
        place_text="Santa Pola",
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
    )
    media.people = [
        MediaPerson(media_id=media_id, person_id=person_id, is_primary=is_primary)
        for person_id, is_primary in participants
    ]
    return media


def test_structured_context_populates_original_record_metadata() -> None:
    anchor = _person("Elena")
    other = _person("Rosa")
    source = _source("family_album")
    fact = _fact(anchor.id, related_id=other.id, source=source)
    relationship = _relationship(anchor, other, source=source)
    memory = _memory([(anchor.id, "subject"), (other.id, "friend")], source=source)
    event = _event([(anchor.id, "participant"), (other.id, "companion")], source=source)
    media = _media([(anchor.id, True), (other.id, False)], source=source)
    resolution = Resolution.from_people(anchor.display_name, [anchor])

    context = ContextBuilder().build_from_person_data(
        PersonData(
            person=anchor,
            relationships=[relationship],
            facts=[fact],
            memories=[memory],
            events=[event],
            media=[media],
        ),
        resolution,
    )

    fact_item = context.facts[0]
    assert fact_item.subject_person_id == anchor.id
    assert fact_item.related_person_id == other.id
    assert fact_item.source_id == source.id
    assert fact_item.source_type == "family_member"
    assert fact_item.source_label == "family_album"
    assert fact_item.sensitivity_level is SensitivityLevel.low
    assert fact_item.retrieval_origin is RetrievalOrigin.structured
    assert fact_item.provenance.source_id == source.id
    assert fact_item.provenance.source_type is SourceType.family_member
    assert fact_item.provenance.label == "family_album"
    assert fact_item.contract_ownership() == FactOwnership(
        subject_person_id=anchor.id, related_person_id=other.id
    )
    assert fact_item.contract_ready is True

    relation_item = context.verified_relations[0]
    assert relation_item.person_a_id == anchor.id
    assert relation_item.person_b_id == other.id
    assert relation_item.stored_relationship_type is RelationshipType.parent_of
    assert relation_item.oriented_relationship_type is RelationshipType.parent_of
    assert relation_item.relationship_type is RelationshipType.parent_of
    assert relation_item.oriented_from_person_id == anchor.id
    assert relation_item.oriented_to_person_id == other.id
    assert relation_item.sensitivity_level is SensitivityLevel.low
    assert relation_item.source_label == "family_album"
    assert relation_item.provenance.source_id == source.id
    assert relation_item.retrieval_origin is RetrievalOrigin.structured
    assert relation_item.contract_ownership() == RelationshipOwnership(
        person_a_id=anchor.id,
        person_b_id=other.id,
        relationship_type=RelationshipType.parent_of,
        oriented_from_person_id=anchor.id,
        oriented_to_person_id=other.id,
    )
    assert relation_item.contract_ready is True

    memory_item = context.memories[0]
    assert memory_item.participants == (
        ParticipantRole(anchor.id, "subject"),
        ParticipantRole(other.id, "friend"),
    )
    assert memory_item.memory_status is MemoryStatus.consolidated
    assert memory_item.epistemic is EpistemicKind.memory
    assert memory_item.sensitivity_level is SensitivityLevel.low
    assert memory_item.source_id == source.id
    assert memory_item.source_type == "family_member"
    assert memory_item.source_label == "family_album"
    assert memory_item.retrieval_origin is RetrievalOrigin.structured
    assert memory_item.contract_ownership() == MemoryOwnership(
        participants=(
            ParticipantRole(anchor.id, "subject"),
            ParticipantRole(other.id, "friend"),
        )
    )

    event_item = context.events[0]
    assert event_item.participants == (
        ParticipantRole(anchor.id, "participant"),
        ParticipantRole(other.id, "companion"),
    )
    assert event_item.status is EventStatus.planned
    assert event_item.sensitivity_level is SensitivityLevel.low
    assert event_item.source_id == source.id
    assert event_item.retrieval_origin is RetrievalOrigin.structured
    assert event_item.contract_ownership() == EventOwnership(
        participants=(
            ParticipantRole(anchor.id, "participant"),
            ParticipantRole(other.id, "companion"),
        )
    )

    media_item = context.media[0]
    assert media_item.participants == (
        MediaParticipant(anchor.id, is_primary=True),
        MediaParticipant(other.id, is_primary=False),
    )
    assert media_item.primary_participants == (
        MediaParticipant(anchor.id, is_primary=True),
    )
    assert media_item.sensitivity_level is SensitivityLevel.low
    assert media_item.source_id == source.id
    assert media_item.retrieval_origin is RetrievalOrigin.structured
    assert media_item.contract_ownership() == MediaOwnership(
        participants=(
            MediaParticipant(anchor.id, is_primary=True),
            MediaParticipant(other.id, is_primary=False),
        )
    )


def test_relationship_inverted_from_other_endpoint_preserves_orientation() -> None:
    parent = _person("Carmen")
    child = _person("María")
    relationship = _relationship(parent, child)
    resolution = Resolution.from_people(child.display_name, [child])

    context = ContextBuilder().build_from_person_data(
        PersonData(
            person=child,
            relationships=[relationship],
            facts=[],
            memories=[],
            events=[],
            media=[],
        ),
        resolution,
    )

    item = context.verified_relations[0]
    assert item.stored_relationship_type is RelationshipType.parent_of
    assert item.oriented_relationship_type is RelationshipType.child_of
    assert item.relationship_type is RelationshipType.child_of
    assert item.oriented_from_person_id == child.id
    assert item.oriented_to_person_id == parent.id
    ownership = item.contract_ownership()
    assert ownership is not None
    assert ownership.oriented_relationship_type is RelationshipType.child_of
    assert ownership.owns_claim(child.id) is True
    assert ownership.owns_claim(parent.id) is False


def test_semantic_memory_context_marks_semantic_origin() -> None:
    anchor = _person("Elena")
    memory = _memory(
        [(anchor.id, "resident")], title="Pesca", narrative="Elena pescaba"
    )
    result = SemanticSearchResult(
        hits=[SemanticHit(memory=memory, score=0.91)], filtered_count=0
    )

    context = ContextBuilder().build_from_semantic_memories(result)

    item = context.memories[0]
    assert item.retrieval_origin is RetrievalOrigin.semantic
    assert item.participants == (ParticipantRole(anchor.id, "resident"),)
    assert item.source_id == memory.source_id
    assert item.sensitivity_level is SensitivityLevel.low


def test_continuation_producers_mark_continuation_origin() -> None:
    anchor = _person("Elena")
    source = _source()
    memory = _memory([(anchor.id, "resident")], source=source)
    memory_context = ContextBuilder().build_from_memories(
        [memory], retrieval_origin=RetrievalOrigin.continuation
    )
    assert memory_context.memories[0].retrieval_origin is RetrievalOrigin.continuation
    assert memory_context.memories[0].source_id == source.id

    fact = _fact(anchor.id, source=source)
    service = object.__new__(ConversationService)
    service._admission = None
    service._context_builder = ContextBuilder()
    resolution = Resolution.from_people(anchor.display_name, [anchor])
    context = ConversationService._build_person_context(
        service,
        PersonData(
            person=anchor,
            relationships=[],
            facts=[fact],
            memories=[],
            events=[],
            media=[],
        ),
        resolution,
        intent=Intent.fact_query,
        retrieval_origin=RetrievalOrigin.continuation,
    )
    assert context.facts[0].retrieval_origin is RetrievalOrigin.continuation
    assert context.facts[0].subject_person_id == anchor.id


async def test_relational_memory_producer_uses_relational_origin_and_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anchor = _person("Antonio")
    target = _person("Paco")
    source = _source("shared_by_antonio")
    memory = _memory(
        [(anchor.id, "friend"), (target.id, "friend")],
        source=source,
    )
    report = SimpleNamespace(
        truncated=False,
        target_resolution=TargetResolution.resolved,
        evidence_authorized=(object(),),
    )
    plan = RelationalPlan(
        pattern=RelationalPattern.memory_participant_activity,
        anchor_term="Antonio",
        activity="pescar",
    )

    async def _adapt(*args, **kwargs):
        return (
            AdmittedParticipant(
                target_person_id=target.id,
                memories=(memory,),
            ),
        )

    monkeypatch.setattr(conversation_module, "adapt_memory_participants", _adapt)

    class _Admission:
        def admit_memory(self, candidate):
            return candidate is memory

    async def _authorized_person(person_id):
        assert person_id == target.id
        return target

    service = object.__new__(ConversationService)
    service._session = None
    service._admission = _Admission()
    service._context_builder = ContextBuilder()
    service._authorized_person = _authorized_person

    context, resolution = await ConversationService._memory_participant_context(
        service, plan, anchor, report
    )

    assert resolution is None
    item = context.memories[0]
    assert item.retrieval_origin is RetrievalOrigin.relational
    assert item.participants == (
        ParticipantRole(anchor.id, "friend"),
        ParticipantRole(target.id, "friend"),
    )
    assert item.source_id == source.id
    assert item.source_label == "shared_by_antonio"
    assert item.sensitivity_level is SensitivityLevel.low


def test_primary_media_without_media_people_is_not_contract_ready() -> None:
    anchor = _person("Javi")
    source = _source()
    primary_media = _media([], source=source)
    anchor.primary_media_id = primary_media.id
    resolution = Resolution.from_people(anchor.display_name, [anchor])

    context = ContextBuilder().build_from_person_data(
        PersonData(
            person=anchor,
            relationships=[],
            facts=[],
            memories=[],
            events=[],
            media=[primary_media],
        ),
        resolution,
    )

    item = context.media[0]
    assert item.participants == ()
    assert item.contract_ownership() is None
    assert item.contract_ready is False
    assert context.contract_ready_media == ()
    assert contract_ready_media_items(context) == ()


def test_primary_media_with_media_people_is_contract_ready() -> None:
    anchor = _person("Javi")
    media = _media([(anchor.id, True)])
    resolution = Resolution.from_people(anchor.display_name, [anchor])

    context = ContextBuilder().build_from_person_data(
        PersonData(
            person=anchor,
            relationships=[],
            facts=[],
            memories=[],
            events=[],
            media=[media],
        ),
        resolution,
    )

    assert context.contract_ready_media == (context.media[0],)
    assert context.media[0].contract_ownership() == MediaOwnership(
        participants=(MediaParticipant(anchor.id, is_primary=True),)
    )


def test_builders_do_not_access_non_eager_relationships() -> None:
    class Guard:
        def __init__(self, **attrs):
            self.__dict__.update(attrs)

        def __getattr__(self, name):
            raise AssertionError(f"unexpected non-eager/lazy access: {name}")

    anchor = _person("Elena")
    other = _person("Rosa")
    source = Guard(
        id=uuid.uuid4(),
        source_type=SourceType.family_member,
        description="guarded",
    )
    guarded_person_a = Guard(id=anchor.id, display_name=anchor.display_name)
    guarded_person_b = Guard(id=other.id, display_name=other.display_name)
    guarded_fact = Guard(
        id=uuid.uuid4(),
        subject_person_id=anchor.id,
        related_person_id=other.id,
        fact_type="comida_favorita",
        value_text="Arroz",
        place_text=None,
        status=FactStatus.verified,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
    )
    guarded_relationship = Guard(
        id=uuid.uuid4(),
        person_a_id=anchor.id,
        person_b_id=other.id,
        relationship_type=RelationshipType.parent_of,
        status=RelationshipStatus.verified,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
        person_a=guarded_person_a,
        person_b=guarded_person_b,
    )
    guarded_memory = Guard(
        id=uuid.uuid4(),
        title="Pesca",
        narrative="Elena iba a pescar",
        memory_status=MemoryStatus.consolidated,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
        people=(
            Guard(person_id=anchor.id, role="resident"),
            Guard(person_id=other.id, role="friend"),
        ),
    )
    guarded_event = Guard(
        id=uuid.uuid4(),
        title="Visita",
        start_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        status=EventStatus.planned,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
        people=(
            Guard(person_id=anchor.id, role="participant"),
            Guard(person_id=other.id, role="companion"),
        ),
    )
    guarded_media = Guard(
        id=uuid.uuid4(),
        media_type="photo",
        title="Foto",
        description=None,
        approx_date=None,
        place_text="Santa Pola",
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
        source=source,
        people=(
            Guard(person_id=anchor.id, is_primary=True),
            Guard(person_id=other.id, is_primary=False),
        ),
    )
    resolution = Resolution.from_people(anchor.display_name, [anchor])

    context = ContextBuilder().build_from_person_data(
        PersonData(
            person=anchor,
            relationships=[guarded_relationship],
            facts=[guarded_fact],
            memories=[guarded_memory],
            events=[guarded_event],
            media=[guarded_media],
        ),
        resolution,
    )

    assert context.facts[0].contract_ownership() is not None
    assert context.verified_relations[0].contract_ownership() is not None
    assert context.memories[0].participants == (
        ParticipantRole(anchor.id, "resident"),
        ParticipantRole(other.id, "friend"),
    )
    assert context.events[0].participants[1] == ParticipantRole(other.id, "companion")
    assert context.media[0].participants[0] == MediaParticipant(
        anchor.id, is_primary=True
    )


def test_relationship_query_and_method_builders_default_to_relational_origin() -> None:
    anchor = _person("Elena")
    other = _person("Rosa")
    relationship = _relationship(anchor, other)
    context = ContextBuilder().build_from_relationship_query(
        anchor, "hija", [relationship]
    )
    assert context.verified_relations[0].retrieval_origin is RetrievalOrigin.relational
    assert ContextBuilder().fact_item(_fact(anchor.id)).retrieval_origin is (
        RetrievalOrigin.structured
    )
    assert ContextBuilder().media_item(_media([])).retrieval_origin is (
        RetrievalOrigin.structured
    )


def test_metadata_is_immutable_and_manipulation_is_rejected() -> None:
    anchor = _person("Elena")
    source = _source()
    fact = _fact(anchor.id, source=source)
    context = ContextBuilder().build_from_person_data(
        PersonData(
            person=anchor,
            relationships=[_relationship(anchor, _person("Rosa"))],
            facts=[fact],
            memories=[_memory([(anchor.id, "resident")])],
            events=[_event([(anchor.id, "participant")])],
            media=[_media([(anchor.id, True)])],
        ),
        Resolution.from_people(anchor.display_name, [anchor]),
    )
    items = [
        context.facts[0],
        context.verified_relations[0],
        context.memories[0],
        context.events[0],
        context.media[0],
    ]
    for item in items:
        with pytest.raises(dataclasses.FrozenInstanceError):
            item.retrieval_origin = RetrievalOrigin.structured  # type: ignore[misc]
        with pytest.raises(dataclasses.FrozenInstanceError):
            item.source_label = "tampered"  # type: ignore[misc]

    participants = [ParticipantRole(anchor.id, "resident")]
    memory_item = MemoryItem(
        entity_id=uuid.uuid4(),
        title=None,
        narrative="Recuerdo",
        memory_status=MemoryStatus.consolidated,
        epistemic=EpistemicKind.memory,
        participants=participants,
    )
    participants.append(ParticipantRole(uuid.uuid4(), "other"))
    assert memory_item.participants == (ParticipantRole(anchor.id, "resident"),)
    assert isinstance(memory_item.participants, tuple)
    with pytest.raises(AttributeError):
        memory_item.participants.append(ParticipantRole(anchor.id, "x"))  # type: ignore[attr-defined]

    other_id = uuid.uuid4()
    with pytest.raises(AnswerContractError):
        RelationshipItem(
            entity_id=uuid.uuid4(),
            other_display_name="Rosa",
            relationship_type=RelationshipType.child_of,
            status=RelationshipStatus.verified,
            epistemic=EpistemicKind.verified_fact,
            person_a_id=anchor.id,
            person_b_id=other_id,
            stored_relationship_type=RelationshipType.parent_of,
            oriented_relationship_type=RelationshipType.child_of,
            oriented_from_person_id=anchor.id,
            oriented_to_person_id=other_id,
        )
    with pytest.raises(AnswerContractError):
        MemoryItem(
            entity_id=uuid.uuid4(),
            title=None,
            narrative="Recuerdo",
            memory_status=MemoryStatus.consolidated,
            epistemic=EpistemicKind.memory,
            participants=(
                ParticipantRole(anchor.id, "a"),
                ParticipantRole(anchor.id, "b"),
            ),
        )
    with pytest.raises(AnswerContractError):
        EventItem(
            entity_id=uuid.uuid4(),
            title="Visita",
            start_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            status=EventStatus.planned,
            participants=(SimpleNamespace(person_id=anchor.id, role="x"),),
        )
    with pytest.raises(AnswerContractError):
        MediaItem(
            entity_id=uuid.uuid4(),
            media_type="photo",
            title=None,
            description=None,
            approx_date=None,
            place_text=None,
            participants=(MediaParticipant(anchor.id, is_primary="yes"),),  # type: ignore[arg-type]
        )


def test_fact_related_person_never_becomes_owner() -> None:
    anchor = _person("Elena")
    related = _person("Rosa")
    item = FactItem(
        entity_id=uuid.uuid4(),
        text="Arroz",
        status="verified",
        epistemic=EpistemicKind.verified_fact,
        fact_type="comida_favorita",
        related_person_id=related.id,
    )
    assert item.contract_ownership() is None
    assert item.contract_ready is False

    owned = FactItem(
        entity_id=uuid.uuid4(),
        text="Arroz",
        status="verified",
        epistemic=EpistemicKind.verified_fact,
        fact_type="comida_favorita",
        subject_person_id=anchor.id,
        related_person_id=related.id,
    )
    ownership = owned.contract_ownership()
    assert ownership is not None
    assert ownership.subject_person_id == anchor.id
    assert ownership.owns_claim(anchor.id) is True
    assert ownership.owns_claim(related.id) is False


def test_dto_replacement_used_by_relational_producers_preserves_metadata() -> None:
    anchor = _person("Carmen")
    target = _person("María")
    source = _source("family_records")
    relationship = _relationship(
        target,
        anchor,
        relationship_type=RelationshipType.child_of,
        source=source,
    )
    builder = ContextBuilder()
    base = builder.relationship_item(
        relationship,
        target.id,
        retrieval_origin=RetrievalOrigin.relational,
    )
    # relation_person sets the related source to the surfaced target while the
    # original stored orientation must remain unchanged.
    replaced = dataclasses.replace(
        base,
        other_display_name=target.display_name,
        related_person_id=target.id,
    )
    assert replaced.related_person_id == target.id
    assert replaced.oriented_from_person_id == target.id
    assert replaced.oriented_to_person_id == anchor.id
    assert replaced.stored_relationship_type is RelationshipType.child_of
    assert replaced.contract_ownership() == base.contract_ownership()

    fact = _fact(target.id, source=source)
    fact_item = builder.fact_item(fact, retrieval_origin=RetrievalOrigin.relational)
    downgraded = dataclasses.replace(fact_item, epistemic=EpistemicKind.probable_fact)
    assert downgraded.subject_person_id == target.id
    assert downgraded.related_person_id == fact.related_person_id
    assert downgraded.source_label == "family_records"
    assert downgraded.sensitivity_level is SensitivityLevel.low
    assert downgraded.retrieval_origin is RetrievalOrigin.relational
    assert downgraded.contract_ownership() == fact_item.contract_ownership()
