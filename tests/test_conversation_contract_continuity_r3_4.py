"""R3.4 contract-derived continuity, dependency revalidation and barriers.

Exercises the real protected ``ConversationService`` boundary (fresh
``EvidenceAdmission``/``AuthorizedScope``, real contract builder/renderer,
persisted response sources and the in-memory SQLite profile). The tests cover
positive contract-derived continuity plus dependency revocation, identification
hops, confidence/state/provenance/participant/candidate failures, barrier
fallback prevention, strict accepted-offer rules, legacy fail-closed shapes,
positive-topic contract grounding and sensitive/suppression zero-continuity.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.answer_contract import AnswerContract, AnswerDecision
from app.domain.enums import (
    EventStatus,
    FactStatus,
    Intent,
    MediaType,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.embeddings.deterministic import DeterministicEmbedder
from app.llm.contract_renderer import ContractResponse
from app.models import Event, Fact, ResponseSource
from app.policies.sensitive_topics import SPONTANEOUS_SUPPRESSION_REPLY
from app.repositories.conversation import ConversationRepository, ResponseSourceRef
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.media import MediaRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.event import EventCreate, EventPersonCreate
from app.schemas.fact import FactCreate
from app.schemas.media import MediaCreate, MediaPersonCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.profile import ConversationProfileCreate, SensitiveTopicCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from app.security import issue_chat_session_cookie
from app.services import conversation as conversation_module
from app.services.authorized_scope import build_authorized_scope
from app.services.chat_session import validate_chat_session_cookie
from app.services.conversation import ConversationService, stored_sources_authorized
from app.services.instance_identity import InstanceIdentityService
from demo.natural_conversation.seed import seed_natural_demo

pytestmark = pytest.mark.protected_chat


class _ForbiddenResponder:
    def __init__(self) -> None:
        self.calls = 0

    async def respond(self, context, *, message=None, history=(), style=None):
        self.calls += 1
        raise AssertionError("protected route called legacy responder")


def _spy_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[object, object, AnswerContract]]:
    calls: list[tuple[object, object, AnswerContract]] = []
    original = conversation_module.AnswerContractBuilder.build

    def spy(self, build_input):
        contract = original(self, build_input)
        calls.append((build_input, build_input.context, contract))
        return contract

    monkeypatch.setattr(conversation_module.AnswerContractBuilder, "build", spy)
    return calls


async def _add_person(session: AsyncSession, name: str) -> uuid.UUID:
    return (await PersonRepository(session).create(PersonCreate(first_name=name))).id


async def _source(
    session: AsyncSession, *, person_id: uuid.UUID | None = None
) -> uuid.UUID:
    return (
        await SourceRepository(session).create(
            SourceCreate(
                source_type=SourceType.family_member,
                person_id=person_id,
                description="familiar",
            )
        )
    ).id


async def _ready_subject(
    session: AsyncSession,
    name: str = "Elena",
    *,
    positive_topics: list[str] | None = None,
    sensitive_topics: list[dict] | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, object]:
    subject_id = await _add_person(session, name)
    profile = await ConversationProfileRepository(session).create(
        ConversationProfileCreate(
            person_id=subject_id,
            preferred_name=name,
            conversational_style="Cercano.",
            positive_topics=positive_topics or [],
            sensitive_topics=[
                SensitiveTopicCreate(**topic) for topic in (sensitive_topics or [])
            ],
            is_active=True,
        )
    )
    identity = await InstanceIdentityService(session).bind(subject_id)
    resolution = await InstanceIdentityService(session).resolve()
    return subject_id, profile.id, identity.instance_id, resolution


async def _protected_service(
    session: AsyncSession,
    *,
    subject_id: uuid.UUID,
    profile_id: uuid.UUID,
    instance_id: uuid.UUID,
    authorized_person_ids: frozenset[uuid.UUID] | None = None,
) -> ConversationService:
    resolution = await InstanceIdentityService(session).resolve()
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    assert validated is not None
    scope = await build_authorized_scope(session, resolution, validated)
    if authorized_person_ids is not None:
        scope = replace(scope, authorized_person_ids=authorized_person_ids)
    return ConversationService(
        session,
        _ForbiddenResponder(),
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=subject_id,
        authorized_profile_id=profile_id,
    )


async def _demo_service(session: AsyncSession) -> ConversationService:
    resolution = await InstanceIdentityService(session).resolve()
    assert resolution.is_ready is True
    cookie = issue_chat_session_cookie(uuid.uuid4(), resolution.identity.instance_id)
    validated = validate_chat_session_cookie(cookie, resolution.identity.instance_id)
    assert validated is not None
    scope = await build_authorized_scope(session, resolution, validated)
    return ConversationService(
        session,
        _ForbiddenResponder(),
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=resolution.subject_person.id,
        authorized_profile_id=resolution.profile.id,
    )


async def _persisted_sources(
    session: AsyncSession, conversation_id: uuid.UUID
) -> list[tuple[str, uuid.UUID, str | None]]:
    messages = await ConversationRepository(session).list_messages(conversation_id)
    assistant = [message for message in messages if message.speaker == "assistant"]
    assert assistant
    rows = list(
        (
            await session.execute(
                select(ResponseSource)
                .where(ResponseSource.message_id == assistant[-1].id)
                .order_by(ResponseSource.created_at, ResponseSource.id)
            )
        ).scalars()
    )
    return [
        (row.source_entity_type, row.source_entity_id, row.usage_type) for row in rows
    ]


async def _persist_turn(
    repository: ConversationRepository,
    conversation_id: uuid.UUID,
    *,
    user_text: str,
    assistant_text: str,
    intent: Intent,
    sources: list[ResponseSourceRef],
) -> None:
    await repository.add_message(
        conversation_id, speaker="user", text=user_text, intent=intent.value
    )
    assistant = await repository.add_message(
        conversation_id, speaker="assistant", text=assistant_text, intent=intent.value
    )
    if sources:
        await repository.add_response_sources(assistant.id, sources)


def _source_tuples(contract: AnswerContract) -> list[tuple[str, uuid.UUID, str | None]]:
    return [
        (source.entity_type, source.entity_id, source.usage_type)
        for source in contract.source_refs
    ]


async def test_positive_contract_derived_continuity_and_revalidation(
    db_session: AsyncSession,
) -> None:
    await seed_natural_demo(db_session)
    service = await _demo_service(db_session)

    relation = await service.handle_user_message("¿Quién es la hija de Carmen?")
    revalidated = await service._revalidate_window(
        await service._load_turn_window(relation.conversation_id, None)
    )
    assert revalidated.turns
    assert revalidated.continuity_barrier is False
    assert any(source.entity_type == "relationship" for source in relation.sources)

    follow_anchor = await service.handle_user_message(
        "Háblame sobre su infancia.", conversation_id=relation.conversation_id
    )
    assert follow_anchor.intent is Intent.fact_query
    assert {
        source.entity_id
        for source in follow_anchor.sources
        if source.entity_type == "person" and source.usage_type == "subject"
    }

    related = await service.handle_user_message(
        "¿A qué se dedica la hija de Carmen?", conversation_id=relation.conversation_id
    )
    assert "maestra" in related.answer
    revalidated = await service._revalidate_window(
        await service._load_turn_window(related.conversation_id, None)
    )
    assert revalidated.continuity_barrier is False
    assert revalidated.turns

    memory = await service.handle_user_message("¿Con quién iba Antonio a pescar?")
    memory_window = await service._revalidate_window(
        await service._load_turn_window(memory.conversation_id, None)
    )
    assert memory_window.turns and memory_window.continuity_barrier is False

    event = await service.handle_user_message(
        "¿Viene María el domingo?", conversation_id=memory.conversation_id
    )
    assert "está confirmado" in event.answer
    event_window = await service._revalidate_window(
        await service._load_turn_window(event.conversation_id, None)
    )
    assert event_window.turns and event_window.continuity_barrier is False


async def test_revoked_immediate_turn_blocks_older_fallback_and_revoked_text(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    first_subject = await _add_person(db_session, "Carmen")
    second_subject = await _add_person(db_session, "María")
    source_id = await _source(db_session)
    fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=second_subject,
            fact_type="hobby",
            value_text="maestra",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    fact_id = fact.id
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        conversation.id,
        user_text="u1",
        assistant_text="respuesta antigua Carmen",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", first_subject, "subject")],
    )
    await _persist_turn(
        repository,
        conversation.id,
        user_text="u2",
        assistant_text="respuesta María maestra",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", second_subject, "subject"),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    await FactRepository(db_session).set_sensitivity_level(fact_id, None)

    window = await service._revalidate_window(
        await service._load_turn_window(conversation.id, "owner")
    )
    assert window.turns == ()
    assert window.continuity_barrier is True

    follow = await service.handle_user_message(
        "¿Y de comer?", conversation_id=conversation.id, owner_session_id="owner"
    )
    assert follow.sources == []
    assert "respuesta antigua Carmen" not in follow.answer
    assert "María" not in follow.answer
    assert "maestra" not in follow.answer


async def test_each_dependency_kind_revoke_invalidates_whole_turn(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    related_id = await _add_person(db_session, "Ana")
    third_id = await _add_person(db_session, "Rosa")
    source_id = await _source(db_session)
    source_person_id = await _add_person(db_session, "Fuente")
    foreign_source_id = await _source(db_session, person_id=source_person_id)
    repository = ConversationRepository(db_session)

    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    narrow_service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        authorized_person_ids=frozenset({subject_id, third_id}),
    )

    async def turn_kept(conv_id: uuid.UUID) -> bool:
        window = await service._revalidate_window(
            await service._load_turn_window(conv_id, "owner")
        )
        return bool(window.turns) and not window.continuity_barrier

    # Subject person depends on scope authorization.
    subject_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        subject_conv.id,
        user_text="u",
        assistant_text="subject only",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", related_id, "subject")],
    )
    assert await turn_kept(subject_conv.id) is True
    narrow_window = await narrow_service._revalidate_window(
        await narrow_service._load_turn_window(subject_conv.id, "owner")
    )
    assert narrow_window.turns == ()
    assert narrow_window.continuity_barrier is True

    # Fact dependency.
    fact_record = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    fact_id = fact_record.id
    fact_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        fact_conv.id,
        user_text="u",
        assistant_text="fact",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    assert await turn_kept(fact_conv.id) is True
    await FactRepository(db_session).set_sensitivity_level(
        fact_id, SensitivityLevel.high
    )
    assert await turn_kept(fact_conv.id) is False

    # Relationship dependency.
    relationship_record = await RelationshipRepository(db_session).create(
        RelationshipCreate(
            person_a_id=subject_id,
            person_b_id=related_id,
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    relationship_id = relationship_record.id
    rel_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        rel_conv.id,
        user_text="u",
        assistant_text="relationship",
        intent=Intent.person_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("person", related_id, "related"),
            ResponseSourceRef("relationship", relationship_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    assert await turn_kept(rel_conv.id) is True
    await RelationshipRepository(db_session).set_status(
        relationship_id, RelationshipStatus.pending
    )
    assert await turn_kept(rel_conv.id) is False

    # Memory dependency (participant authorization and status).
    memory_record = await MemoryRepository(db_session).create(
        MemoryCreate(
            title="Pesca",
            narrative="Ana y Elena iban a pescar.",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[
                MemoryPersonCreate(person_id=subject_id, role="friend"),
                MemoryPersonCreate(person_id=related_id, role="friend"),
            ],
        )
    )
    memory_id = memory_record.id
    memory_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        memory_conv.id,
        user_text="u",
        assistant_text="memory",
        intent=Intent.memory_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("person", related_id, "related"),
            ResponseSourceRef("memory", memory_id, "memory"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    assert await turn_kept(memory_conv.id) is True
    narrow_memory_window = await narrow_service._revalidate_window(
        await narrow_service._load_turn_window(memory_conv.id, "owner")
    )
    assert narrow_memory_window.turns == ()
    assert narrow_memory_window.continuity_barrier is True
    await MemoryRepository(db_session).set_memory_status(
        memory_id, MemoryStatus.candidate
    )
    assert await turn_kept(memory_conv.id) is False

    # Event dependency (status state).
    event_record = await EventRepository(db_session).create(
        EventCreate(
            title="Visita",
            start_at=datetime.now(UTC) + timedelta(days=2),
            status=EventStatus.planned,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[
                EventPersonCreate(person_id=subject_id, role="host"),
            ],
        )
    )
    event_id = event_record.id
    event_conv = await repository.get_or_create(None, owner_session_id="owner")
    event_conv_id = event_conv.id
    await _persist_turn(
        repository,
        event_conv_id,
        user_text="u",
        assistant_text="event",
        intent=Intent.event_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("event", event_id, "planned"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    assert await turn_kept(event_conv_id) is True
    await db_session.execute(
        update(Event).where(Event.id == event_id).values(status=EventStatus.cancelled)
    )
    await db_session.commit()
    db_session.expire_all()
    assert await turn_kept(event_conv_id) is False

    # Media dependency (participant/sensitivity, plus legacy unlinked fail).
    media_record = await MediaRepository(db_session).create(
        MediaCreate(
            media_type=MediaType.photo,
            storage_path="tests/elena.jpg",
            title="Foto",
            approx_date=None,
            place_text=None,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[MediaPersonCreate(person_id=subject_id, is_primary=True)],
        )
    )
    media_id = media_record.id
    media_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        media_conv.id,
        user_text="u",
        assistant_text="media",
        intent=Intent.person_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("media", media_id, "media"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    assert await turn_kept(media_conv.id) is True
    await MediaRepository(db_session).set_sensitivity_level(
        media_id, SensitivityLevel.high
    )
    assert await turn_kept(media_conv.id) is False

    legacy_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        legacy_conv.id,
        user_text="u",
        assistant_text="legacy media",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("media", media_id, "media")],
    )
    assert await turn_kept(legacy_conv.id) is False

    # Provenance dependency: foreign/unauthorized source person or missing row.
    prov_fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="leer",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=foreign_source_id,
        )
    )
    prov_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        prov_conv.id,
        user_text="u",
        assistant_text="foreign provenance",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("fact", prov_fact.id, "verified_fact"),
            ResponseSourceRef("source", foreign_source_id, "provenance"),
        ],
    )
    narrow_source_window = await narrow_service._revalidate_window(
        await narrow_service._load_turn_window(prov_conv.id, "owner")
    )
    assert narrow_source_window.turns == ()
    assert narrow_source_window.continuity_barrier is True

    # Use a fresh fact with authorized provenance, but omit its provenance source.
    fresh_fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="nadar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    missing_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        missing_conv.id,
        user_text="u",
        assistant_text="missing provenance fresh",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("fact", fresh_fact.id, "verified_fact"),
        ],
    )
    assert await turn_kept(missing_conv.id) is False
    assert (
        await stored_sources_authorized(
            db_session,
            service._admission,
            [
                ResponseSourceRef("person", subject_id, "subject"),
                ResponseSourceRef("fact", fresh_fact.id, "verified_fact"),
            ],
        )
        is False
    )


async def test_related_fact_hop_confidence_and_state_validation(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    target_id = await _add_person(db_session, "Lucía")
    anchor_id = await _add_person(db_session, "Teresa")
    source_id = await _source(db_session)
    repository = ConversationRepository(db_session)
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )

    relationship = await RelationshipRepository(db_session).create(
        RelationshipCreate(
            person_a_id=target_id,
            person_b_id=anchor_id,
            relationship_type=RelationshipType.child_of,
            status=RelationshipStatus.probable,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    relationship_id = relationship.id
    fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=target_id,
            fact_type="residencia",
            value_text="Villamar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    fact_id = fact.id
    # Valid probable-hop contract downgrade: both hop and verified fact persist
    # probable_fact.
    valid_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        valid_conv.id,
        user_text="u",
        assistant_text="probable",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", target_id, "subject"),
            ResponseSourceRef("person", anchor_id, "related"),
            ResponseSourceRef("relationship", relationship_id, "probable_fact"),
            ResponseSourceRef("fact", fact_id, "probable_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    window = await service._revalidate_window(
        await service._load_turn_window(valid_conv.id, "owner")
    )
    assert window.turns and window.continuity_barrier is False

    # Tampered upgrade: probable hop but fact persists verified_fact.
    tampered_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        tampered_conv.id,
        user_text="u",
        assistant_text="tampered",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", target_id, "subject"),
            ResponseSourceRef("person", anchor_id, "related"),
            ResponseSourceRef("relationship", relationship_id, "probable_fact"),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    tampered_window = await service._revalidate_window(
        await service._load_turn_window(tampered_conv.id, "owner")
    )
    assert tampered_window.turns == ()
    assert tampered_window.continuity_barrier is True

    # Tampered downgrade: verified hop but verified fact persists probable_fact.
    await RelationshipRepository(db_session).set_status(
        relationship_id, RelationshipStatus.verified
    )
    lowered_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        lowered_conv.id,
        user_text="u",
        assistant_text="lowered",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", target_id, "subject"),
            ResponseSourceRef("person", anchor_id, "related"),
            ResponseSourceRef("relationship", relationship_id, "verified_fact"),
            ResponseSourceRef("fact", fact_id, "probable_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    lowered_window = await service._revalidate_window(
        await service._load_turn_window(lowered_conv.id, "owner")
    )
    assert lowered_window.turns == ()

    # Persistent confidence change: fact becomes probable but usage is stale.
    verified_conv = await repository.get_or_create(None, owner_session_id="owner")
    verified_conv_id = verified_conv.id
    await _persist_turn(
        repository,
        verified_conv_id,
        user_text="u",
        assistant_text="verified",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", target_id, "subject"),
            ResponseSourceRef("person", anchor_id, "related"),
            ResponseSourceRef("relationship", relationship_id, "verified_fact"),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    verified_window = await service._revalidate_window(
        await service._load_turn_window(verified_conv_id, "owner")
    )
    assert verified_window.turns
    await db_session.execute(
        update(Fact).where(Fact.id == fact_id).values(status=FactStatus.probable)
    )
    await db_session.commit()
    db_session.expire_all()
    changed_window = await service._revalidate_window(
        await service._load_turn_window(verified_conv_id, "owner")
    )
    assert changed_window.turns == ()

    # Hop state revocation and incomplete participant/provenance closure.
    await RelationshipRepository(db_session).set_status(
        relationship_id, RelationshipStatus.pending
    )
    hop_window = await service._revalidate_window(
        await service._load_turn_window(verified_conv_id, "owner")
    )
    assert hop_window.turns == ()

    await RelationshipRepository(db_session).set_status(
        relationship_id, RelationshipStatus.verified
    )
    await db_session.execute(
        update(Fact).where(Fact.id == fact_id).values(status=FactStatus.verified)
    )
    await db_session.commit()
    db_session.expire_all()
    incomplete_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        incomplete_conv.id,
        user_text="u",
        assistant_text="incomplete hop",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", target_id, "subject"),
            ResponseSourceRef("relationship", relationship_id, "verified_fact"),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    incomplete_window = await service._revalidate_window(
        await service._load_turn_window(incomplete_conv.id, "owner")
    )
    assert incomplete_window.turns == ()


async def test_candidate_revalidation_requires_complete_authorized_set(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    candidate_a = await _add_person(db_session, "Paco García")
    candidate_b = await _add_person(db_session, "Paco Navarro")
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        conversation.id,
        user_text="¿Quién era Paco?",
        assistant_text="¿A cuál te refieres?",
        intent=Intent.person_query,
        sources=[
            ResponseSourceRef("person", candidate_a, "candidate"),
            ResponseSourceRef("person", candidate_b, "candidate"),
        ],
    )
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    window = await service._revalidate_window(
        await service._load_turn_window(conversation.id, "owner")
    )
    assert window.pending_person_candidates() == (candidate_a, candidate_b)

    narrow = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        authorized_person_ids=frozenset({subject_id, candidate_a}),
    )
    narrow_window = await narrow._revalidate_window(
        await narrow._load_turn_window(conversation.id, "owner")
    )
    assert narrow_window.turns == ()
    assert narrow_window.continuity_barrier is True
    assert narrow_window.pending_person_candidates() == ()

    single_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        single_conv.id,
        user_text="u",
        assistant_text="single candidate",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", candidate_a, "candidate")],
    )
    single_window = await service._revalidate_window(
        await service._load_turn_window(single_conv.id, "owner")
    )
    assert single_window.turns == ()

    mixed_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        mixed_conv.id,
        user_text="u",
        assistant_text="mixed candidate",
        intent=Intent.person_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("person", candidate_a, "candidate"),
            ResponseSourceRef("person", candidate_b, "candidate"),
        ],
    )
    mixed_window = await service._revalidate_window(
        await service._load_turn_window(mixed_conv.id, "owner")
    )
    assert mixed_window.turns == ()


async def test_accepted_offer_strict_immediate_complete_and_no_partial(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    friend_id = await _add_person(db_session, "Ana")
    source_id = await _source(db_session)
    memory_one = await MemoryRepository(db_session).create(
        MemoryCreate(
            title="Pesca",
            narrative="Elena y Ana pescaban los domingos.",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[
                MemoryPersonCreate(person_id=subject_id, role="friend"),
                MemoryPersonCreate(person_id=friend_id, role="friend"),
            ],
        )
    )
    memory_two = await MemoryRepository(db_session).create(
        MemoryCreate(
            title="Costura",
            narrative="Elena cosía con Ana.",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[
                MemoryPersonCreate(person_id=subject_id, role="friend"),
                MemoryPersonCreate(person_id=friend_id, role="friend"),
            ],
        )
    )
    fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    repository = ConversationRepository(db_session)
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )

    # Complete memory offer succeeds.
    memory_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        memory_conv.id,
        user_text="Háblame de Elena",
        assistant_text="¿Quieres que te cuente un recuerdo?",
        intent=Intent.memory_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("person", friend_id, "related"),
            ResponseSourceRef("memory", memory_one.id, "memory"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    memory_result = await service.handle_user_message(
        "Sí", conversation_id=memory_conv.id, owner_session_id="owner"
    )
    assert "pescaban" in memory_result.answer
    assert memory_result.sources
    assert memory_result.sources[0].usage_type == "related"
    assert any(source.entity_type == "memory" for source in memory_result.sources)

    # Two cited memories; one revoked => no partial memory fragments.
    partial_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        partial_conv.id,
        user_text="Háblame de Elena",
        assistant_text="¿Quieres que te cuente un recuerdo?",
        intent=Intent.memory_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("person", friend_id, "related"),
            ResponseSourceRef("memory", memory_one.id, "memory"),
            ResponseSourceRef("memory", memory_two.id, "memory"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    await MemoryRepository(db_session).set_memory_status(
        memory_two.id, MemoryStatus.candidate
    )
    partial_result = await service.handle_user_message(
        "Sí", conversation_id=partial_conv.id, owner_session_id="owner"
    )
    assert partial_result.sources == []
    assert "pescaban" not in partial_result.answer
    assert "cosía" not in partial_result.answer

    # Incomplete dependency closure (missing provenance/person source) fails.
    incomplete_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        incomplete_conv.id,
        user_text="Háblame de Elena",
        assistant_text="¿Quieres que te cuente un recuerdo?",
        intent=Intent.memory_query,
        sources=[
            ResponseSourceRef("memory", memory_one.id, "memory"),
        ],
    )
    incomplete_result = await service.handle_user_message(
        "Sí", conversation_id=incomplete_conv.id, owner_session_id="owner"
    )
    assert incomplete_result.sources == []
    assert "pescaban" not in incomplete_result.answer

    # Complete fact offer succeeds.
    fact_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        fact_conv.id,
        user_text="¿Qué aficiones tiene Elena?",
        assistant_text="¿Quieres saber más sobre sus aficiones?",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("fact", fact.id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    fact_result = await service.handle_user_message(
        "Cuéntame", conversation_id=fact_conv.id, owner_session_id="owner"
    )
    assert "coser" in fact_result.answer
    assert fact_result.sources

    # Fact offer with revoked fact and mixed subjects fails without fragments.
    other_id = await _add_person(db_session, "Rosa")
    other_fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=other_id,
            fact_type="hobby",
            value_text="pintar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    mixed_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        mixed_conv.id,
        user_text="¿Qué aficiones tiene Elena?",
        assistant_text="¿Quieres saber más?",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("fact", fact.id, "verified_fact"),
            ResponseSourceRef("fact", other_fact.id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    mixed_result = await service.handle_user_message(
        "Cuéntame", conversation_id=mixed_conv.id, owner_session_id="owner"
    )
    assert mixed_result.sources == []
    assert "coser" not in mixed_result.answer
    assert "pintar" not in mixed_result.answer

    # Related-only person source is not a personal subject substitute.
    related_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        related_conv.id,
        user_text="Háblame de Elena",
        assistant_text="¿Quieres saber más?",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", friend_id, "related")],
    )
    related_result = await service.handle_user_message(
        "Cuéntame", conversation_id=related_conv.id, owner_session_id="owner"
    )
    assert related_result.sources == []
    assert "Ana" not in related_result.answer

    # Offer is not immediate (trailing user turn) -> no continuation.
    trailing_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        trailing_conv.id,
        user_text="Háblame de Elena",
        assistant_text="¿Quieres que te cuente un recuerdo?",
        intent=Intent.memory_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("person", friend_id, "related"),
            ResponseSourceRef("memory", memory_one.id, "memory"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    await repository.add_message(
        trailing_conv.id,
        speaker="user",
        text="mensaje intermedio",
        intent=Intent.general_chat.value,
    )
    trailing_window = await service._revalidate_window(
        await service._load_turn_window(trailing_conv.id, "owner")
    )
    assert await service._accepted_offer_continuation("Sí", trailing_window, ()) is None


async def test_person_offer_uses_subject_overview_not_related(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    friend_id = await _add_person(db_session, "Ana")
    source_id = await _source(db_session)
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(None, owner_session_id="owner")
    # Contract-shaped subject-only prior answer offering more overview data.
    await _persist_turn(
        repository,
        conversation.id,
        user_text="Háblame de Elena",
        assistant_text="¿Quieres saber más sobre Elena?",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", subject_id, "subject")],
    )
    existing = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=friend_id,
            fact_type="hobby",
            value_text="oculta",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    result = await service.handle_user_message(
        "Cuéntame", conversation_id=conversation.id, owner_session_id="owner"
    )
    assert "coser" in result.answer
    assert "oculta" not in result.answer
    assert {
        source.entity_id
        for source in result.sources
        if source.entity_type == "person" and source.usage_type == "subject"
    } == {subject_id}
    assert all(
        not (source.entity_type == "fact" and source.entity_id == existing.id)
        for source in result.sources
    )


async def test_positive_topic_guard_contract_grounding_and_zero_continuity(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(
        db_session, positive_topics=["la costura"]
    )
    source_id = await _source(db_session)
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    await MemoryRepository(db_session).create(
        MemoryCreate(
            title="Costura",
            narrative="Elena cosía en la costura del pueblo.",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[MemoryPersonCreate(person_id=subject_id, role="friend")],
        )
    )
    calls = _spy_builder(monkeypatch)
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    original_fallback = conversation_module.render_with_fallback

    def offered_render(contract: AnswerContract) -> ContractResponse:
        return ContractResponse(
            text="¿Te apetece hablar de la costura?",
            sources=contract.source_refs,
        )

    monkeypatch.setattr(conversation_module, "render_with_fallback", offered_render)
    result = await service.handle_user_message("Háblame de Elena")
    _build_input, context, contract = calls[-1]
    assert contract.decision is AnswerDecision.grounded
    assert any("costura" in memory.narrative for memory in context.memories)
    assert [unit.claim_text for unit in contract.units] == ["coser"]
    assert result.answer == SPONTANEOUS_SUPPRESSION_REPLY
    assert result.sources == []
    assert await _persisted_sources(db_session, result.conversation_id) == []

    # Suppressed output leaves no subject continuity for the next turn.
    monkeypatch.setattr(conversation_module, "render_with_fallback", original_fallback)
    next_turn = await service.handle_user_message(
        "¿Y de comer?", conversation_id=result.conversation_id
    )
    assert next_turn.sources == []
    assert "coser" not in next_turn.answer
    assert "Elena" not in next_turn.answer

    # Eligible contract evidence still grounds the topic mention.
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="costura",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    monkeypatch.setattr(conversation_module, "render_with_fallback", offered_render)
    allowed = await service.handle_user_message("Háblame de Elena")
    assert allowed.answer != SPONTANEOUS_SUPPRESSION_REPLY
    assert allowed.sources
    assert any(source.entity_type == "fact" for source in allowed.sources)


async def test_sensitive_turn_breaks_carry_and_persists_zero_sources(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(
        db_session,
        sensitive_topics=[
            {
                "topic": "la muerte de Antonio",
                "handling": "No iniciar.",
                "triggers": ["hospital", "muerte", "fallecimiento"],
            }
        ],
    )
    source_id = await _source(db_session)
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    first = await service.handle_user_message("Háblame de Elena")
    assert first.sources
    sensitive = await service.handle_user_message(
        "¿Te acuerdas del hospital?", conversation_id=first.conversation_id
    )
    assert sensitive.sources == []
    assert "hospital" not in sensitive.answer.lower()
    assert await _persisted_sources(db_session, first.conversation_id) == []

    follow = await service.handle_user_message(
        "¿Y ella?", conversation_id=first.conversation_id
    )
    assert follow.sources == []
    assert "coser" not in follow.answer


async def test_state_confidence_legacy_and_incomplete_sources_fail_closed(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    source_id = await _source(db_session)
    fact_record = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=subject_id,
            fact_type="hobby",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    fact_id = fact_record.id
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        conversation.id,
        user_text="u",
        assistant_text="legacy usage",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, None),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    window = await service._revalidate_window(
        await service._load_turn_window(conversation.id, "owner")
    )
    assert window.turns == ()

    # Relationship/fact source with rejected state fails closed.
    await db_session.execute(
        update(Fact).where(Fact.id == fact_id).values(status=FactStatus.rejected)
    )
    await db_session.commit()
    db_session.expire_all()
    rejected_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        rejected_conv.id,
        user_text="u",
        assistant_text="rejected",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("fact", fact_id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    rejected_window = await service._revalidate_window(
        await service._load_turn_window(rejected_conv.id, "owner")
    )
    assert rejected_window.turns == ()

    # Broken relationship endpoint/provenance closure is incomplete and fails.
    relationship = await RelationshipRepository(db_session).create(
        RelationshipCreate(
            person_a_id=subject_id,
            person_b_id=await _add_person(db_session, "Ana"),
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    incomplete_conv = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        incomplete_conv.id,
        user_text="u",
        assistant_text="incomplete",
        intent=Intent.person_query,
        sources=[
            ResponseSourceRef("person", subject_id, "subject"),
            ResponseSourceRef("relationship", relationship.id, "verified_fact"),
        ],
    )
    incomplete_window = await service._revalidate_window(
        await service._load_turn_window(incomplete_conv.id, "owner")
    )
    assert incomplete_window.turns == ()


async def test_sequential_barrier_cuts_older_epoch_and_keeps_newer_valid_turn(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, _ = await _ready_subject(db_session)
    first_person = await _add_person(db_session, "Carmen")
    revoked_person = await _add_person(db_session, "María")
    newer_person = await _add_person(db_session, "Rosa")
    source_id = await _source(db_session)
    fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=revoked_person,
            fact_type="hobby",
            value_text="maestra",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
        )
    )
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(None, owner_session_id="owner")
    await _persist_turn(
        repository,
        conversation.id,
        user_text="u1",
        assistant_text="respuesta Carmen",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", first_person, "subject")],
    )
    await _persist_turn(
        repository,
        conversation.id,
        user_text="u2",
        assistant_text="respuesta María",
        intent=Intent.fact_query,
        sources=[
            ResponseSourceRef("person", revoked_person, "subject"),
            ResponseSourceRef("fact", fact.id, "verified_fact"),
            ResponseSourceRef("source", source_id, "provenance"),
        ],
    )
    await _persist_turn(
        repository,
        conversation.id,
        user_text="u3",
        assistant_text="respuesta Rosa",
        intent=Intent.person_query,
        sources=[ResponseSourceRef("person", newer_person, "subject")],
    )
    service = await _protected_service(
        db_session,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
    )
    await FactRepository(db_session).set_sensitivity_level(fact.id, None)
    window = await service._revalidate_window(
        await service._load_turn_window(conversation.id, "owner")
    )
    assert window.continuity_barrier is False
    assert [turn.text for turn in window.turns] == ["u3", "respuesta Rosa"]
    assert window.last_resolved_person() == newer_person

    follow = await service.handle_user_message(
        "¿Quién es ella?", conversation_id=conversation.id, owner_session_id="owner"
    )
    assert "Carmen" not in follow.answer
    assert "María" not in follow.answer
    assert {
        source.entity_id
        for source in follow.sources
        if source.entity_type == "person" and source.usage_type == "subject"
    } == {newer_person}


async def test_per_unit_attribution_metadata_missing_fails_closed_atomically(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    universe = await seed_natural_demo(db_session)
    second_fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=universe.person_ids["maria"],
            fact_type="oficio",
            value_text="profesora",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        )
    )
    calls = _spy_builder(monkeypatch)
    service = await _demo_service(db_session)
    result = await service.handle_user_message("¿A qué se dedica la hija de Carmen?")

    assert result.intent is Intent.fact_query
    _build_input, _context, contract = calls[-1]
    assert contract.decision is AnswerDecision.grounded
    expected_fact_ids = {
        universe.fact_ids["maria_occupation"],
        second_fact.id,
    }
    assert {unit.entity_id for unit in contract.units} == expected_fact_ids
    assert len(contract.identification_dependencies) == 1
    assert (
        set(contract.identification_dependencies[0].dependent_unit_ids)
        == expected_fact_ids
    )
    # The contract knows which unit depended on the identification hop, but the
    # schema persists only one flat turn-level source set.
    persisted = await _persisted_sources(db_session, result.conversation_id)
    assert ("fact", universe.fact_ids["maria_occupation"], "verified_fact") in persisted
    assert ("fact", second_fact.id, "verified_fact") in persisted
    assert (
        "relationship",
        universe.relationship_ids["maria_carmen"],
        "verified_fact",
    ) in persisted

    await FactRepository(db_session).set_sensitivity_level(second_fact.id, None)
    window = await service._revalidate_window(
        await service._load_turn_window(result.conversation_id, None)
    )
    assert window.turns == ()
    assert window.continuity_barrier is True
    assert window.last_fact_subject() is None

    # Restore the fact and revoke the identification hop: without per-unit
    # attribution the whole turn is invalidated atomically (never a partial
    # fallback to the still-authorizable sibling unit).
    await FactRepository(db_session).set_sensitivity_level(
        second_fact.id, SensitivityLevel.low
    )
    await RelationshipRepository(db_session).set_status(
        universe.relationship_ids["maria_carmen"], RelationshipStatus.pending
    )
    window = await service._revalidate_window(
        await service._load_turn_window(result.conversation_id, None)
    )
    assert window.turns == ()
    assert window.continuity_barrier is True
    assert window.last_fact_subject() is None

    follow = await service.handle_user_message(
        "¿Y de qué trabaja?", conversation_id=result.conversation_id
    )
    assert follow.sources == []
    assert "maestra" not in follow.answer
    assert "profesora" not in follow.answer


async def test_chained_multiturn_revocation_cuts_chain_without_fallback(
    db_session: AsyncSession,
) -> None:
    universe = await seed_natural_demo(db_session)
    service = await _demo_service(db_session)
    first = await service.handle_user_message("¿A qué se dedica la hija de Carmen?")
    assert "maestra" in first.answer
    assert any(
        source.entity_type == "fact"
        and source.entity_id == universe.fact_ids["maria_occupation"]
        for source in first.sources
    )
    conversation_id = first.conversation_id

    second = await service.handle_user_message(
        "Háblame sobre su infancia.", conversation_id=conversation_id
    )
    assert second.intent is Intent.fact_query
    assert second.sources
    assert all(
        source.entity_type == "person" and source.usage_type == "subject"
        for source in second.sources
    )

    third = await service.handle_user_message(
        "¿Y de qué trabaja?", conversation_id=conversation_id
    )
    assert "maestra" in third.answer
    assert any(
        source.entity_type == "fact"
        and source.entity_id == universe.fact_ids["maria_occupation"]
        for source in third.sources
    )

    # Revoke the original dependency cited by the first turn and propagated
    # into the latest chained turn: the whole chain is dropped and no older
    # subject/offer/text fallback survives.
    await FactRepository(db_session).set_sensitivity_level(
        universe.fact_ids["maria_occupation"], None
    )
    window = await service._revalidate_window(
        await service._load_turn_window(conversation_id, None)
    )
    assert window.turns == ()
    assert window.continuity_barrier is True
    assert window.last_resolved_person() is None
    assert window.last_fact_subject() is None

    follow = await service.handle_user_message(
        "¿Y de comer?", conversation_id=conversation_id
    )
    assert follow.sources == []
    assert "maestra" not in follow.answer
    pronoun = await service.handle_user_message(
        "¿Y ella?", conversation_id=conversation_id
    )
    assert pronoun.sources == []
    assert "maestra" not in pronoun.answer
    assert "María" not in pronoun.answer


async def test_cross_turn_ancestry_limits_cannot_recover_revoked_data_or_scope(
    db_session: AsyncSession,
) -> None:
    universe = await seed_natural_demo(db_session)
    service = await _demo_service(db_session)
    first = await service.handle_user_message("¿A qué se dedica la hija de Carmen?")
    conversation_id = first.conversation_id
    second = await service.handle_user_message(
        "Háblame sobre su infancia.", conversation_id=conversation_id
    )
    assert second.sources
    assert all(
        source.entity_type == "person" and source.usage_type == "subject"
        for source in second.sources
    )

    # Revoke the original fact dependency while the latest persisted turn is
    # the independently valid source-only subject turn.
    await FactRepository(db_session).set_sensitivity_level(
        universe.fact_ids["maria_occupation"], None
    )
    window = await service._revalidate_window(
        await service._load_turn_window(conversation_id, None)
    )
    # The schema cannot prove the second turn descended from the revoked first
    # turn, but its own source set persists only the authorized subject.
    assert window.continuity_barrier is False
    assert [turn.text for turn in window.turns] == [
        "Háblame sobre su infancia.",
        "No sé nada de la infancia de María todavía.",
    ]
    assert window.last_resolved_person() == universe.person_ids["maria"]

    follow = await service.handle_user_message(
        "¿Y de qué trabaja?", conversation_id=conversation_id
    )
    assert "maestra" not in follow.answer
    assert follow.sources
    assert {
        (source.entity_type, source.entity_id, source.usage_type)
        for source in follow.sources
    } == {("person", universe.person_ids["maria"], "subject")}

    # Continuity is fail-closed if that carried subject is no longer authorized:
    # the whole window is invalidated rather than falling back to older turns.
    resolution = await InstanceIdentityService(db_session).resolve()
    assert resolution.identity is not None
    narrow_service = await _protected_service(
        db_session,
        subject_id=resolution.subject_person.id,
        profile_id=resolution.profile.id,
        instance_id=resolution.identity.instance_id,
        authorized_person_ids=frozenset({resolution.subject_person.id}),
    )
    narrow_window = await narrow_service._revalidate_window(
        await narrow_service._load_turn_window(conversation_id, None)
    )
    assert narrow_window.turns == ()
    assert narrow_window.continuity_barrier is True
    assert narrow_window.last_resolved_person() is None


async def test_missing_response_sources_cannot_establish_continuity_or_recover_data(
    db_session: AsyncSession,
) -> None:
    await seed_natural_demo(db_session)
    service = await _demo_service(db_session)
    first = await service.handle_user_message("¿Qué aficiones tiene Carmen?")
    assert "coser" in first.answer
    assert first.sources
    messages = await ConversationRepository(db_session).list_messages(
        first.conversation_id
    )
    assistant = [message for message in messages if message.speaker == "assistant"][-1]
    await db_session.execute(
        delete(ResponseSource).where(ResponseSource.message_id == assistant.id)
    )
    await db_session.commit()
    db_session.expire_all()

    window = await service._revalidate_window(
        await service._load_turn_window(first.conversation_id, None)
    )
    # Removing all response_sources rows is indistinguishable from an
    # originally source-free turn, so the bounded text remains, but it carries
    # no candidate/subject/offer metadata and no evidence.
    assert window.continuity_barrier is False
    assert any(turn.text == first.answer for turn in window.turns)
    assert window.last_resolved_person() is None
    assert window.last_fact_subject() is None
    assert window.pending_person_candidates() == ()

    follow = await service.handle_user_message(
        "¿Y de comer?", conversation_id=first.conversation_id
    )
    assert follow.sources == []
    assert "coser" not in follow.answer
    pronoun = await service.handle_user_message(
        "¿Y ella?", conversation_id=first.conversation_id
    )
    assert pronoun.sources == []
    assert "coser" not in pronoun.answer
