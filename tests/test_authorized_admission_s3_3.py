"""S3.3 tests: protected chat boundary, fail-closed admission and continuity."""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import instance_guard
from app.core.config import Settings, settings
from app.domain.conversation_context import ConversationTurn
from app.domain.enums import (
    EventStatus,
    FactStatus,
    Intent,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.embeddings.base import Embedder
from app.embeddings.deterministic import DeterministicEmbedder
from app.llm.base import Response
from app.llm.deterministic import DeterministicResponder
from app.llm.prompt_builder import build_prompt
from app.main import app
from app.models import (
    Conversation,
    Memory,
    Message,
)
from app.models.memory import EMBEDDING_DIMENSIONS
from app.relational.retriever import AuthorizedScope
from app.repositories.conversation import ConversationRepository, ResponseSourceRef
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.media import MediaRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.retrieval.context_builder import AnswerContext
from app.retrieval.semantic_retriever import SemanticRetriever
from app.schemas.event import EventCreate, EventPersonCreate
from app.schemas.fact import FactCreate
from app.schemas.media import MediaCreate, MediaPersonCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.profile import ConversationProfileCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from app.security import (
    CHAT_SESSION_COOKIE_NAME,
    issue_chat_session_cookie,
    read_chat_session_id,
)
from app.services.admission import AdmissionUnavailableError, EvidenceAdmission
from app.services.answer_contract_builder import AnswerContractBuilder
from app.services.authorized_scope import build_authorized_scope
from app.services.chat_session import validate_chat_session_cookie
from app.services.conversation import ConversationService
from app.services.instance_identity import InstanceIdentityService
from app.voice.provider import get_speech_to_text
from app.voice.service import VoiceService

pytestmark = pytest.mark.protected_chat

API = "/api/v1/chat"
VOICE = "/api/v1/chat/voice"
UI = "/chat"


@pytest.fixture(autouse=True)
def _protected_development(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "admin_password", "")
    monkeypatch.setattr(settings, "chat_session_secret", "")
    monkeypatch.setattr(settings, "chat_session_key_id", "v1")
    monkeypatch.setattr(settings, "chat_session_previous_keys", {})
    monkeypatch.setattr(settings, "chat_legacy_lab", False)


async def _person(session: AsyncSession, name: str) -> uuid.UUID:
    person = await PersonRepository(session).create(PersonCreate(first_name=name))
    return person.id


async def _profile(session: AsyncSession, person_id: uuid.UUID) -> uuid.UUID:
    profile = await ConversationProfileRepository(session).create(
        ConversationProfileCreate(
            person_id=person_id,
            preferred_name="Elena",
            conversational_style="Cercano.",
            positive_topics=["costura"],
            is_active=True,
        )
    )
    return profile.id


async def _source(session: AsyncSession) -> uuid.UUID:
    source = await SourceRepository(session).create(
        SourceCreate(source_type=SourceType.family_member)
    )
    return source.id


async def _ready_instance(
    session: AsyncSession, name: str = "Elena"
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, object]:
    subject_id = await _person(session, name)
    profile_id = await _profile(session, subject_id)
    identity = await InstanceIdentityService(session).bind(subject_id)
    resolution = await InstanceIdentityService(session).resolve()
    assert resolution.is_ready is True
    return subject_id, profile_id, identity.instance_id, resolution


async def _protected_service(
    session: AsyncSession,
    responder=None,
    *,
    subject_id: uuid.UUID,
    profile_id: uuid.UUID,
    instance_id: uuid.UUID,
    resolution,
) -> ConversationService:
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    assert validated is not None
    scope = await build_authorized_scope(session, resolution, validated)
    return ConversationService(
        session,
        responder or DeterministicResponder(),
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=subject_id,
        authorized_profile_id=profile_id,
    )


async def _relationship(
    session: AsyncSession,
    source_id: uuid.UUID | None,
    left: uuid.UUID,
    right: uuid.UUID,
    *,
    relationship_type: RelationshipType = RelationshipType.friend_of,
    status: RelationshipStatus = RelationshipStatus.verified,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
) -> uuid.UUID:
    relationship = await RelationshipRepository(session).create(
        RelationshipCreate(
            person_a_id=left,
            person_b_id=right,
            relationship_type=relationship_type,
            status=status,
            sensitivity_level=sensitivity,
            source_id=source_id,
        )
    )
    return relationship.id


async def _fact(
    session: AsyncSession,
    source_id: uuid.UUID,
    subject_id: uuid.UUID,
    *,
    value_text: str,
    fact_type: str = "hobby",
    status: FactStatus = FactStatus.verified,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    related_person_id: uuid.UUID | None = None,
) -> uuid.UUID:
    fact = await FactRepository(session).create(
        FactCreate(
            subject_person_id=subject_id,
            related_person_id=related_person_id,
            fact_type=fact_type,
            value_text=value_text,
            status=status,
            sensitivity_level=sensitivity,
            source_id=source_id,
        )
    )
    return fact.id


async def _memory(
    session: AsyncSession,
    source_id: uuid.UUID,
    *,
    narrative: str,
    people: list[tuple[uuid.UUID, str | None]],
    status: MemoryStatus = MemoryStatus.consolidated,
    sensitivity: SensitivityLevel = SensitivityLevel.low,
    title: str | None = None,
) -> uuid.UUID:
    memory = await MemoryRepository(session).create(
        MemoryCreate(
            title=title or narrative[:40],
            narrative=narrative,
            memory_status=status,
            sensitivity_level=sensitivity,
            source_id=source_id,
            people=[
                MemoryPersonCreate(person_id=person_id, role=role)
                for person_id, role in people
            ],
        )
    )
    return memory.id


async def _event(
    session: AsyncSession,
    source_id: uuid.UUID,
    *,
    title: str,
    people: list[tuple[uuid.UUID, str | None]],
    status: EventStatus = EventStatus.planned,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
) -> uuid.UUID:
    event = await EventRepository(session).create(
        EventCreate(
            title=title,
            start_at=datetime.now(UTC) + timedelta(days=2),
            status=status,
            sensitivity_level=sensitivity,
            source_id=source_id,
            people=[
                EventPersonCreate(person_id=person_id, role=role)
                for person_id, role in people
            ],
        )
    )
    return event.id


async def _media(
    session: AsyncSession,
    source_id: uuid.UUID,
    *,
    title: str,
    person_ids: list[uuid.UUID],
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
) -> uuid.UUID:
    media = await MediaRepository(session).create(
        MediaCreate(
            media_type="photo",
            storage_path=f"tests/{title}.jpg",
            title=title,
            sensitivity_level=sensitivity,
            source_id=source_id,
            people=[MediaPersonCreate(person_id=person_id) for person_id in person_ids],
        )
    )
    return media.id


async def _count(session: AsyncSession, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


class _CapturingResponder:
    def __init__(self, inner=None) -> None:
        self._inner = inner or DeterministicResponder()
        self.contexts: list[AnswerContext] = []
        self.histories: list[tuple[ConversationTurn, ...]] = []
        self.messages: list[str | None] = []

    async def respond(self, context, *, message=None, history=(), style=None):
        self.contexts.append(context)
        self.histories.append(tuple(history))
        self.messages.append(message)
        return await self._inner.respond(
            context, message=message, history=history, style=style
        )


def _capture_builder_contexts(monkeypatch: pytest.MonkeyPatch) -> list:
    contexts = []
    original = AnswerContractBuilder.build

    def spy(self, build_input):
        contexts.append(build_input.context)
        return original(self, build_input)

    monkeypatch.setattr(AnswerContractBuilder, "build", spy)
    return contexts


class _FixedEmbedder(Embedder):
    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = vectors

    async def embed(self, text: str) -> list[float]:
        folded = text.casefold()
        for marker, vector in self._vectors.items():
            if marker in folded:
                return vector
        return [0.0, 1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 2)


# ---------------------------------------------------------------------------
# Protected boundary: ready including dev, bootstrap, invalid cookie, legacy
# ---------------------------------------------------------------------------


async def test_protected_dev_unbound_fails_closed_on_all_surfaces(
    app_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    api = await app_client.post(API, json={"message": "Hola"})
    assert api.status_code == 503
    voice = await app_client.post(VOICE, data={"text": "Hola"})
    assert voice.status_code == 503
    page = await app_client.get(UI)
    assert page.status_code == 503
    posted = await app_client.post(UI, data={"message": "Hola"})
    assert posted.status_code == 503

    assert app_client.cookies.get(CHAT_SESSION_COOKIE_NAME) is None
    assert await _count(db_session, Conversation) == 0
    assert await _count(db_session, Message) == 0


async def test_first_session_bootstraps_v2_cookie_and_fresh_scope_per_request(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject_id, _, instance_id, _ = await _ready_instance(db_session)
    original = instance_guard.build_authorized_scope
    scopes: list[AuthorizedScope] = []

    async def recording_builder(session, resolution, chat_session):
        scope = await original(session, resolution, chat_session)
        scopes.append(scope)
        return scope

    monkeypatch.setattr(instance_guard, "build_authorized_scope", recording_builder)

    first = await app_client.post(API, json={"message": "Hola"})
    assert first.status_code == 200
    cookie = app_client.cookies.get(CHAT_SESSION_COOKIE_NAME)
    assert cookie is not None
    assert len(cookie.split(".")) == 4
    parsed_session = read_chat_session_id(cookie, instance_id)
    assert parsed_session is not None

    second = await app_client.post(API, json={"message": "Hola de nuevo"})
    assert second.status_code == 200
    assert app_client.cookies.get(CHAT_SESSION_COOKIE_NAME) == cookie
    assert len(scopes) == 2
    assert scopes[0] is not scopes[1]
    assert all(subject_id in scope.authorized_person_ids for scope in scopes)
    assert all(scope.max_sensitivity is SensitivityLevel.low for scope in scopes)
    assert all(scope.allow_unclassified is False for scope in scopes)


async def test_invalid_cookie_fails_closed_without_legacy_fallback(
    app_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await _ready_instance(db_session)
    response = await app_client.post(
        API,
        json={"message": "Hola"},
        headers={"Cookie": f"{CHAT_SESSION_COOKIE_NAME}=v1.bad.cookie"},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "Conversation service unavailable"
    assert await _count(db_session, Conversation) == 0
    assert await _count(db_session, Message) == 0


async def test_explicit_lab_legacy_is_server_side_dev_only(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError, match="MEMO_CHAT_LEGACY_LAB"):
        Settings(
            environment="production",
            admin_password="admin",
            chat_session_secret="chat-secret",
            chat_legacy_lab=True,
        )

    monkeypatch.setattr(settings, "chat_legacy_lab", True)
    legacy = await app_client.post(API, json={"message": "Hola"})
    assert legacy.status_code == 200
    cookie = legacy.headers.get("set-cookie", "")
    assert CHAT_SESSION_COOKIE_NAME in cookie
    conversations_after_legacy = await _count(db_session, Conversation)

    # Production ignores the lab switch entirely and stays protected.
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_password", "admin-password")
    monkeypatch.setattr(settings, "chat_session_secret", "chat-secret")
    production = await app_client.post(API, json={"message": "Hola"})
    assert production.status_code == 503
    assert await _count(db_session, Conversation) == conversations_after_legacy


# ---------------------------------------------------------------------------
# Admission pre-AnswerContext matrix
# ---------------------------------------------------------------------------


async def test_admission_filters_all_evidence_before_answer_context(
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    other_id = await _person(db_session, "Ana")
    source_id = await _source(db_session)

    allowed_relationship = await _relationship(
        db_session, source_id, subject_id, other_id
    )
    blocked_relationships: list[uuid.UUID] = [
        await _relationship(
            db_session,
            source_id,
            subject_id,
            other_id,
            relationship_type=RelationshipType.other,
        ),
        await _relationship(
            db_session,
            source_id,
            subject_id,
            other_id,
            status=RelationshipStatus.pending,
        ),
        await _relationship(
            db_session,
            source_id,
            subject_id,
            other_id,
            status=RelationshipStatus.rejected,
        ),
        await _relationship(
            db_session, source_id, subject_id, other_id, sensitivity=None
        ),
        await _relationship(
            db_session,
            source_id,
            subject_id,
            other_id,
            sensitivity=SensitivityLevel.medium,
        ),
        await _relationship(
            db_session,
            source_id,
            subject_id,
            other_id,
            sensitivity=SensitivityLevel.high,
        ),
    ]

    allowed_facts = [
        await _fact(db_session, source_id, subject_id, value_text="Pesca permitida"),
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Panadería probable permitida",
            status=FactStatus.probable,
        ),
    ]
    blocked_facts: list[uuid.UUID] = [
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Hecho pendiente bloqueado",
            status=FactStatus.pending,
        ),
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Hecho rechazado bloqueado",
            status=FactStatus.rejected,
        ),
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Hecho sin clasificar bloqueado",
            sensitivity=None,
        ),
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Hecho medio bloqueado",
            sensitivity=SensitivityLevel.medium,
        ),
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Hecho alto bloqueado",
            sensitivity=SensitivityLevel.high,
        ),
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Hecho other bloqueado",
            fact_type="other",
        ),
    ]

    allowed_memories = [
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo permitido en el faro",
            people=[(subject_id, "friend"), (other_id, "friend")],
        ),
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo recurrente permitido",
            people=[(subject_id, "friend")],
            status=MemoryStatus.recurring,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo permitido sin rol de onboarding",
            people=[(subject_id, None)],
        ),
    ]
    blocked_memories: list[uuid.UUID] = [
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo candidato bloqueado",
            people=[(subject_id, "friend")],
            status=MemoryStatus.candidate,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo archivado bloqueado",
            people=[(subject_id, "friend")],
            status=MemoryStatus.archived,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo medio bloqueado",
            people=[(subject_id, "friend")],
            sensitivity=SensitivityLevel.medium,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo alto bloqueado",
            people=[(subject_id, "friend")],
            sensitivity=SensitivityLevel.high,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo rol desconocido bloqueado",
            people=[(subject_id, "rol_desconocido")],
        ),
    ]

    allowed_events = [
        await _event(
            db_session,
            source_id,
            title="Evento planificado permitido",
            people=[(subject_id, "host"), (other_id, "guest")],
            status=EventStatus.planned,
        ),
        await _event(
            db_session,
            source_id,
            title="Evento completado permitido",
            people=[(subject_id, "host")],
            status=EventStatus.completed,
        ),
    ]
    blocked_events: list[uuid.UUID] = [
        await _event(
            db_session,
            source_id,
            title="Evento cancelado bloqueado",
            people=[(subject_id, "host")],
            status=EventStatus.cancelled,
        ),
        await _event(
            db_session,
            source_id,
            title="Evento sin clasificar bloqueado",
            people=[(subject_id, "host")],
            sensitivity=None,
        ),
        await _event(
            db_session,
            source_id,
            title="Evento medio bloqueado",
            people=[(subject_id, "host")],
            sensitivity=SensitivityLevel.medium,
        ),
        await _event(
            db_session,
            source_id,
            title="Evento alto bloqueado",
            people=[(subject_id, "host")],
            sensitivity=SensitivityLevel.high,
        ),
        await _event(
            db_session,
            source_id,
            title="Evento rol desconocido bloqueado",
            people=[(subject_id, "rol_desconocido")],
        ),
    ]

    allowed_media = [
        await _media(
            db_session,
            source_id,
            title="Foto permitida",
            person_ids=[subject_id],
        )
    ]
    blocked_media: list[uuid.UUID] = [
        await _media(
            db_session,
            source_id,
            title="Foto sin clasificar bloqueada",
            person_ids=[subject_id],
            sensitivity=None,
        ),
        await _media(
            db_session,
            source_id,
            title="Foto medio bloqueada",
            person_ids=[subject_id],
            sensitivity=SensitivityLevel.medium,
        ),
        await _media(
            db_session,
            source_id,
            title="Foto alto bloqueada",
            person_ids=[subject_id],
            sensitivity=SensitivityLevel.high,
        ),
    ]

    contexts = _capture_builder_contexts(monkeypatch)
    responder = _CapturingResponder()
    service = await _protected_service(
        db_session,
        responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    result = await service.handle_user_message("Háblame de Elena")
    assert result.intent is Intent.person_query
    context = contexts[-1]

    assert [item.entity_id for item in context.verified_relations] == [
        allowed_relationship
    ]
    assert {item.entity_id for item in context.facts} == set(allowed_facts)
    assert {item.entity_id for item in context.memories} == set(allowed_memories)
    assert {item.entity_id for item in context.events} == set(allowed_events)
    assert {item.entity_id for item in context.media} == set(allowed_media)

    all_context_text = repr(context)
    for blocked_id in (
        *blocked_relationships,
        *blocked_facts,
        *blocked_memories,
        *blocked_events,
        *blocked_media,
    ):
        assert str(blocked_id) not in all_context_text
    for marker in (
        "bloqueado",
        "sin clasificar",
        "Hecho other",
        "Evento cancelado",
    ):
        assert marker not in all_context_text

    source_ids = {str(source.entity_id) for source in result.sources}
    assert source_ids.isdisjoint(
        {
            str(blocked_id)
            for blocked_id in (
                *blocked_relationships,
                *blocked_facts,
                *blocked_memories,
                *blocked_events,
                *blocked_media,
            )
        }
    )
    assert "bloqueado" not in result.answer

    with caplog.at_level(logging.WARNING):
        assert "Recuerdo permitido en el faro" not in caplog.text


async def test_admission_rejects_null_and_wide_sensitivity_even_with_lab_scope(
    db_session: AsyncSession,
) -> None:
    subject_id, _profile_id, instance_id, resolution = await _ready_instance(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    scope = await build_authorized_scope(db_session, resolution, validated)
    lab_like_scope = AuthorizedScope(
        allowed_kinds=scope.allowed_kinds,
        allowed_relationship_types=scope.allowed_relationship_types,
        max_sensitivity=SensitivityLevel.high,
        allow_unclassified=True,
        require_verified=scope.require_verified,
        allowed_memory_statuses=scope.allowed_memory_statuses,
        allowed_event_statuses=scope.allowed_event_statuses,
        allowed_roles=scope.allowed_roles,
        authorized_person_ids=scope.authorized_person_ids,
    )
    admission = EvidenceAdmission(lab_like_scope)
    source_id = await _source(db_session)
    other = await _person(db_session, "Ana")
    null_relationship = await _relationship(
        db_session, source_id, subject_id, other, sensitivity=None
    )
    relation = await RelationshipRepository(db_session).get(null_relationship)
    assert admission.admit_relationship(relation) is False
    # Explicitly authorizing unclassified in a non-product scope still fails
    # closed in the reusable admission gate.


async def test_products_scope_has_no_unclassified_or_wide_flags(
    db_session: AsyncSession,
) -> None:
    _, _, instance_id, resolution = await _ready_instance(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    scope = await build_authorized_scope(db_session, resolution, validated)
    assert scope.allow_unclassified is False
    assert scope.max_sensitivity is SensitivityLevel.low
    assert scope.explore_withheld is False
    assert scope.explore_above_threshold is False
    assert scope.authorized_diagnostics is False
    assert "other" not in scope.allowed_relationship_types
    assert "candidate" not in scope.allowed_memory_statuses
    assert "archived" not in scope.allowed_memory_statuses
    assert "cancelled" not in scope.allowed_event_statuses


# ---------------------------------------------------------------------------
# Semantic PG + SQLite filters before rank limits
# ---------------------------------------------------------------------------


async def test_semantic_visibility_filters_run_before_rank_limit(
    db_session: AsyncSession,
) -> None:
    subject_id, _, _, _ = await _ready_instance(db_session)
    other_id = await _person(db_session, "Ana")
    source_id = await _source(db_session)

    allowed = await _memory(
        db_session,
        source_id,
        narrative="recall this allowed memory",
        title="allowed",
        people=[(subject_id, "friend")],
    )
    allowed_unassigned = await _memory(
        db_session,
        source_id,
        narrative="onboarding allowed memory without role",
        title="onboarding",
        people=[(subject_id, None)],
    )
    blocked = [
        await _memory(
            db_session,
            source_id,
            narrative="recall this high memory",
            title="high",
            people=[(subject_id, "friend")],
            sensitivity=SensitivityLevel.high,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="recall this candidate memory",
            title="candidate",
            people=[(subject_id, "friend")],
            status=MemoryStatus.candidate,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="recall this archived memory",
            title="archived",
            people=[(subject_id, "friend")],
            status=MemoryStatus.archived,
        ),
        await _memory(
            db_session,
            source_id,
            narrative="recall this unknown role memory",
            title="role",
            people=[(subject_id, "unknown_role")],
        ),
        await _memory(
            db_session,
            source_id,
            narrative="recall this outside person memory",
            title="outside",
            people=[(other_id, "friend")],
        ),
        await _memory(
            db_session,
            source_id,
            narrative="recall this mixed participant memory",
            title="mixed",
            people=[(subject_id, "friend"), (other_id, "friend")],
        ),
    ]
    zero_tail = [0.0] * (EMBEDDING_DIMENSIONS - 2)
    embedder = _FixedEmbedder(
        {
            "recall": [1.0, 0.0, *zero_tail],
            "allowed": [0.9, 0.1, *zero_tail],
        }
    )
    retriever = SemanticRetriever(
        embedder=embedder, memory_repo=MemoryRepository(db_session)
    )
    result = await retriever.search(
        "recall",
        limit=2,
        memory_statuses=("consolidated", "recurring"),
        authorized_person_ids=frozenset({subject_id}),
        allowed_roles=frozenset({"friend"}),
    )
    assert {hit.memory.id for hit in result.hits} == {allowed, allowed_unassigned}
    assert not any(hit.memory.id in blocked for hit in result.hits)

    repo = MemoryRepository(db_session)
    admissible = await repo.list_admissible(
        limit=10,
        memory_statuses=("consolidated", "recurring"),
        sensitivity_levels=(SensitivityLevel.low,),
        authorized_person_ids=frozenset({subject_id}),
        allowed_roles=frozenset({"friend"}),
    )
    assert {memory.id for memory in admissible} == {allowed, allowed_unassigned}


async def test_onboarding_role_none_memory_is_admitted_only_by_direct_retrieval(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.relational.retriever import (
        ParticipantDomain,
        RelationalRetriever,
        RetrievalOperation,
        RetrievalTarget,
        StructuredQuery,
        TargetResolution,
    )
    from app.schemas.onboarding import OnboardingDraft
    from app.services.onboarding import OnboardingService

    package = {
        "identity": {
            "first_name": "Elena",
            "preferred_name": "Elena",
            "language": "es-ES",
        },
        "reviewer": {"name": "Javi", "relationship": "hijo"},
        "contributors": [{"name": "Javi", "relationship": "hijo"}],
        "sources": [
            {
                "key": "family",
                "source_type": "family_member",
                "description": "Family",
            }
        ],
        "people": [
            {
                "key": "miguel",
                "first_name": "Miguel",
                "relationship_type": "spouse_of",
                "certainty": "pending",
                "sensitivity_level": "low",
                "source_key": "family",
            }
        ],
        "sensitive_topics": [
            {"topic": "fallecimiento", "handling": "Redirect gently."}
        ],
        "facts": [],
        "memories": [
            {
                "title": "Tardes de costura",
                "narrative": "Elena cosía con Miguel los domingos.",
                "sensitivity_level": "low",
                "memory_status": "consolidated",
                "source_key": "family",
                "people_keys": ["subject", "miguel"],
            }
        ],
        "preferences": {
            "positive_topics": ["costura"],
            "never_do": [],
            "conversational_style": "Cercano.",
        },
    }
    onboarding = OnboardingService(db_session, embedder=DeterministicEmbedder())
    row = await onboarding.create(OnboardingDraft.model_validate(package))
    await onboarding.record_consent(
        row.id, confirmed_by="Javi", scope="Activate profile"
    )
    activated = await onboarding.activate(row.id)
    assert activated.subject_person_id is not None
    assert activated.profile_id is not None
    subject_id = activated.subject_person_id
    profile_id = activated.profile_id

    resolution = await InstanceIdentityService(db_session).resolve()
    assert resolution.is_ready is True
    assert resolution.identity is not None
    memories = (await db_session.execute(select(Memory))).scalars().all()
    assert len(memories) == 1
    memory = await MemoryRepository(db_session).get(memories[0].id)
    assert memory is not None
    assert memory.memory_status is MemoryStatus.consolidated
    assert memory.sensitivity_level is SensitivityLevel.low
    assert memory.source is not None and memory.source.person_id is None
    assert len(memory.people) == 2
    assert all(participant.role is None for participant in memory.people)

    cookie = issue_chat_session_cookie(uuid.uuid4(), resolution.identity.instance_id)
    validated = validate_chat_session_cookie(cookie, resolution.identity.instance_id)
    scope = await build_authorized_scope(db_session, resolution, validated)
    admission = EvidenceAdmission(scope, subject_person_id=subject_id)
    assert admission.admit_memory(memory) is True

    contexts = _capture_builder_contexts(monkeypatch)
    responder = _CapturingResponder()
    service = ConversationService(
        db_session,
        responder,
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=subject_id,
        authorized_profile_id=profile_id,
    )
    result = await service.handle_user_message("Háblame de Elena")
    assert any(item.entity_id == memory.id for item in contexts[-1].memories)
    # R2.1 overview never renders a memory by person association alone.
    assert not any(
        source.entity_type == "memory" and source.entity_id == memory.id
        for source in result.sources
    )
    assert responder.contexts == []

    memory_filter = admission.memory_filter()
    semantic = await SemanticRetriever(
        embedder=DeterministicEmbedder(), memory_repo=MemoryRepository(db_session)
    ).search(
        "Tardes de costura Elena cosía con Miguel los domingos",
        limit=5,
        max_level=SensitivityLevel.low,
        memory_statuses=tuple(memory_filter.memory_statuses),
        authorized_person_ids=memory_filter.authorized_person_ids,
        allowed_roles=memory_filter.allowed_roles,
    )
    assert any(hit.memory.id == memory.id for hit in semantic.hits)

    b2_query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(subject_id,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.memory),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(b2_query)
    assert report.evidence_authorized == ()
    assert report.target_resolution is TargetResolution.not_found


# ---------------------------------------------------------------------------
# Continuity, offers, sources and history revalidation
# ---------------------------------------------------------------------------


async def test_revoked_source_drops_history_and_never_reaches_responder(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    source_id = await _source(db_session)
    fact_id = await _fact(
        db_session,
        source_id,
        subject_id,
        value_text="Fishing permitido",
        fact_type="hobby",
    )
    contexts = _capture_builder_contexts(monkeypatch)
    responder = _CapturingResponder()
    service = await _protected_service(
        db_session,
        responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    first = await service.handle_user_message("¿Qué aficiones tiene Elena?")
    assert "Fishing permitido" in first.answer
    assert any(source.entity_id == fact_id for source in first.sources)

    await FactRepository(db_session).set_sensitivity_level(fact_id, None)

    second = await service.handle_user_message(
        "¿Y de comer?", conversation_id=first.conversation_id
    )
    assert "Fishing permitido" not in second.answer
    assert all(source.entity_id != fact_id for source in second.sources)
    window = await service._revalidate_window(
        await service._load_turn_window(first.conversation_id, None)
    )
    assert all("Fishing permitido" not in turn.text for turn in window.turns)
    assert all("aficiones" not in turn.text for turn in window.turns)
    assert "Fishing permitido" not in repr(contexts[-1])
    assert responder.contexts == []


async def test_offer_continuation_revalidates_sources_before_use(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    source_id = await _source(db_session)
    memory_id = await _memory(
        db_session,
        source_id,
        narrative="Tardes de pesca permitidas",
        title="pesca",
        people=[(subject_id, "friend")],
    )
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(None, owner_session_id="offer-owner")
    await repository.add_message(
        conversation.id,
        speaker="user",
        text="Háblame de Elena",
    )
    offer = await repository.add_message(
        conversation.id,
        speaker="assistant",
        text="¿Quieres que te cuente un recuerdo?",
        intent=Intent.person_query.value,
    )
    await repository.add_response_sources(
        offer.id,
        [ResponseSourceRef("memory", memory_id, "memory")],
    )

    responder = _CapturingResponder()
    service = await _protected_service(
        db_session,
        responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    await MemoryRepository(db_session).set_memory_status(
        memory_id, MemoryStatus.candidate
    )
    second = await service.handle_user_message(
        "Sí",
        conversation_id=conversation.id,
        owner_session_id="offer-owner",
    )
    assert "Tardes de pesca permitidas" not in second.answer
    assert all(source.entity_id != memory_id for source in second.sources)
    assert responder.contexts == []


async def test_continuation_with_blocked_memory_returns_safe_no_data(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    source_id = await _source(db_session)
    memory_id = await _memory(
        db_session,
        source_id,
        narrative="Recuerdo revocado que nunca debe salir",
        title="revocado",
        people=[(subject_id, "friend")],
    )
    repository = ConversationRepository(db_session)
    conversation = await repository.get_or_create(
        None, owner_session_id="blocked-owner"
    )
    await repository.add_message(
        conversation.id,
        speaker="user",
        text="Háblame de Elena",
    )
    offer = await repository.add_message(
        conversation.id,
        speaker="assistant",
        text="¿Quieres que te cuente un recuerdo?",
        intent=Intent.person_query.value,
    )
    await repository.add_response_sources(
        offer.id,
        [ResponseSourceRef("memory", memory_id, "memory")],
    )
    responder = _CapturingResponder()
    service = await _protected_service(
        db_session,
        responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    conversation_id = conversation.id
    await db_session.execute(
        Memory.__table__.update()
        .where(Memory.id == memory_id)
        .values(sensitivity_level=SensitivityLevel.high)
    )
    await db_session.commit()
    db_session.expire_all()
    second = await service.handle_user_message(
        "Cuéntame",
        conversation_id=conversation_id,
        owner_session_id="blocked-owner",
    )
    assert "Recuerdo revocado" not in second.answer
    assert all(source.entity_id != memory_id for source in second.sources)
    assert responder.contexts == []


# ---------------------------------------------------------------------------
# Provider, prompt, source and log isolation
# ---------------------------------------------------------------------------


async def test_blocked_evidence_never_reaches_prompt_provider_or_sources(
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    source_id = await _source(db_session)

    class MaliciousResponder:
        async def respond(self, context, *, message=None, history=(), style=None):
            return Response(
                text="FILTRACION BLOQUEADA",
                sources=[ResponseSourceRef("memory", blocked_memory_id, "memory")],
            )

    await _relationship(
        db_session, source_id, subject_id, await _person(db_session, "Ana")
    )
    blocked_memory_id = await _memory(
        db_session,
        source_id,
        narrative="NARRATIVA SECRETA BLOQUEADA",
        title="secreta",
        people=[(subject_id, "unknown_role")],
    )
    contexts = _capture_builder_contexts(monkeypatch)
    responder = MaliciousResponder()
    service = await _protected_service(
        db_session,
        responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    with caplog.at_level(logging.WARNING):
        result = await service.handle_user_message("Háblame de Elena")
    assert "FILTRACION BLOQUEADA" not in result.answer
    assert all(source.entity_id != blocked_memory_id for source in result.sources)
    assert "NARRATIVA SECRETA" not in result.answer
    assert "NARRATIVA SECRETA" not in caplog.text
    assert str(blocked_memory_id) not in caplog.text

    # The context/builder input used by the protected contract never contains
    # blocked evidence, and no legacy provider prompt is built.
    context = contexts[-1]
    prompt = build_prompt(
        context,
        message="Háblame de Elena",
        history=(),
    )
    combined = prompt.system + prompt.user
    assert "NARRATIVA SECRETA" not in combined
    assert str(blocked_memory_id) not in combined
    assert "NARRATIVA SECRETA" not in repr(context)
    assert str(blocked_memory_id) not in repr(context)


async def test_invalid_profile_authorization_fails_closed_without_writes_or_provider(
    db_session: AsyncSession,
) -> None:
    subject_id, _profile_id, instance_id, resolution = await _ready_instance(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    scope = await build_authorized_scope(db_session, resolution, validated)
    responder = _CapturingResponder()
    service = ConversationService(
        db_session,
        responder,
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=subject_id,
        authorized_profile_id=uuid.uuid4(),
    )
    with pytest.raises(AdmissionUnavailableError):
        await service.handle_user_message("Hola")
    assert responder.contexts == []
    assert await _count(db_session, Conversation) == 0
    assert await _count(db_session, Message) == 0


async def test_natural_demo_dataset_runs_under_protected_flow(
    app_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    from demo.natural_conversation.scenarios import build_scenarios
    from demo.natural_conversation.seed import seed_natural_demo

    universe = await seed_natural_demo(db_session)
    conversation_id: str | None = None
    for expectation in build_scenarios(universe):
        payload: dict[str, str] = {"message": expectation.message}
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        response = await app_client.post(API, json=payload)
        assert response.status_code == 200, (expectation.message, response.text)
        body = response.json()
        conversation_id = body["conversation_id"]
        for forbidden in expectation.forbidden_source_ids:
            assert str(forbidden) not in {
                source["entity_id"] for source in body["sources"]
            }
        if expectation.message == "¿Viene María el domingo?":
            # VF1-P0: the closed temporal rule rejects unsupported weekday
            # qualifiers instead of substituting the stored future event.
            assert not any(
                source["entity_type"] == "event" for source in body["sources"]
            )
            continue
        for required in expectation.required_source_ids:
            assert str(required) in {source["entity_id"] for source in body["sources"]}
    assert app_client.cookies.get(CHAT_SESSION_COOKIE_NAME) is not None


async def test_protected_web_and_voice_bootstrap_v2_session(
    app_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, instance_id, _ = await _ready_instance(db_session)

    web = await app_client.post(UI, data={"message": "Hola"})
    assert web.status_code == 303
    web_cookie = app_client.cookies.get(CHAT_SESSION_COOKIE_NAME)
    assert web_cookie is not None
    assert read_chat_session_id(web_cookie, instance_id) is not None

    page = await app_client.get(UI)
    assert page.status_code == 200
    assert (
        read_chat_session_id(
            app_client.cookies.get(CHAT_SESSION_COOKIE_NAME), instance_id
        )
        is not None
    )

    voice = await app_client.post(VOICE, data={"text": "Hola"})
    assert voice.status_code == 200
    assert (
        read_chat_session_id(
            app_client.cookies.get(CHAT_SESSION_COOKIE_NAME), instance_id
        )
        is not None
    )
    assert await _count(db_session, Conversation) == 2


async def test_scope_failure_projects_safe_unavailable_without_persistence(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.authorized_scope import IncoherentResolutionError

    await _ready_instance(db_session)

    async def failing_scope(*_args, **_kwargs):
        raise IncoherentResolutionError("scope unavailable")

    monkeypatch.setattr(instance_guard, "build_authorized_scope", failing_scope)
    response = await app_client.post(API, json={"message": "Hola"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Conversation service unavailable"
    assert app_client.cookies.get(CHAT_SESSION_COOKIE_NAME) is None
    assert await _count(db_session, Conversation) == 0


async def test_admission_denies_out_of_scope_people_in_every_evidence_kind(
    db_session: AsyncSession,
) -> None:
    subject_id, _, instance_id, resolution = await _ready_instance(db_session)
    outsider_id = await _person(db_session, "Ajena")
    source_id = await _source(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    product_scope = await build_authorized_scope(db_session, resolution, validated)
    narrow_scope = replace(
        product_scope,
        authorized_person_ids=frozenset({subject_id}),
    )
    admission = EvidenceAdmission(narrow_scope)

    relationship = await RelationshipRepository(db_session).get(
        await _relationship(db_session, source_id, subject_id, outsider_id)
    )
    fact = await FactRepository(db_session).get(
        await _fact(
            db_session,
            source_id,
            subject_id,
            value_text="Dato con persona fuera de alcance",
            related_person_id=outsider_id,
        )
    )
    memory = await MemoryRepository(db_session).get(
        await _memory(
            db_session,
            source_id,
            narrative="Recuerdo con persona fuera de alcance",
            people=[(subject_id, "friend"), (outsider_id, "friend")],
        )
    )
    event = await EventRepository(db_session).get(
        await _event(
            db_session,
            source_id,
            title="Evento con persona fuera de alcance",
            people=[(subject_id, "host"), (outsider_id, "guest")],
        )
    )
    media = await MediaRepository(db_session).get(
        await _media(
            db_session,
            source_id,
            title="foto fuera de alcance",
            person_ids=[subject_id, outsider_id],
        )
    )
    assert admission.admit_relationship(relationship) is False
    assert admission.admit_fact(fact) is False
    assert admission.admit_memory(memory) is False
    assert admission.admit_event(event) is False
    assert admission.admit_media(media) is False


async def test_evidence_provenance_source_requires_authorized_owner(
    db_session: AsyncSession,
) -> None:
    subject_id, _profile_id, instance_id, resolution = await _ready_instance(db_session)
    friend_id = await _person(db_session, "Ana")
    outsider_id = await _person(db_session, "Ajena")
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    product_scope = await build_authorized_scope(db_session, resolution, validated)
    narrow_scope = replace(
        product_scope,
        authorized_person_ids=frozenset({subject_id, friend_id}),
    )
    admission = EvidenceAdmission(narrow_scope, subject_person_id=subject_id)

    source_repo = SourceRepository(db_session)
    valid_source_id = (
        await source_repo.create(
            SourceCreate(
                source_type=SourceType.family_member,
                person_id=subject_id,
            )
        )
    ).id
    unowned_source_id = (
        await source_repo.create(SourceCreate(source_type=SourceType.family_member))
    ).id
    foreign_source_id = (
        await source_repo.create(
            SourceCreate(
                source_type=SourceType.family_member,
                person_id=outsider_id,
            )
        )
    ).id

    valid_source = await source_repo.get(valid_source_id)
    foreign_source = await source_repo.get(foreign_source_id)
    assert admission.admit_source_record(valid_source) is True
    assert admission.admit_source_record(foreign_source) is False

    valid_relationship = await RelationshipRepository(db_session).get(
        await _relationship(db_session, valid_source_id, subject_id, friend_id)
    )
    foreign_relationship = await RelationshipRepository(db_session).get(
        await _relationship(db_session, foreign_source_id, subject_id, friend_id)
    )
    missing_source_relationship = await RelationshipRepository(db_session).get(
        await _relationship(db_session, None, subject_id, friend_id)
    )
    assert admission.admit_relationship(valid_relationship) is True
    assert admission.admit_relationship(foreign_relationship) is False
    assert admission.admit_relationship(missing_source_relationship) is False

    valid_fact = await FactRepository(db_session).get(
        await _fact(db_session, valid_source_id, subject_id, value_text="Dato válido")
    )
    unowned_fact = await FactRepository(db_session).get(
        await _fact(db_session, unowned_source_id, subject_id, value_text="Sin dueño")
    )
    foreign_fact = await FactRepository(db_session).get(
        await _fact(
            db_session,
            foreign_source_id,
            subject_id,
            value_text="Dato con fuente ajena",
        )
    )
    assert admission.admit_fact(valid_fact) is True
    assert admission.admit_fact(unowned_fact) is True
    assert admission.admit_fact(foreign_fact) is False

    valid_memory = await MemoryRepository(db_session).get(
        await _memory(
            db_session,
            valid_source_id,
            narrative="Recuerdo válido",
            people=[(subject_id, "friend")],
        )
    )
    foreign_memory = await MemoryRepository(db_session).get(
        await _memory(
            db_session,
            foreign_source_id,
            narrative="Recuerdo con fuente ajena",
            people=[(subject_id, "friend")],
        )
    )
    assert admission.admit_memory(valid_memory) is True
    assert admission.admit_memory(foreign_memory) is False

    valid_event = await EventRepository(db_session).get(
        await _event(
            db_session,
            valid_source_id,
            title="Evento válido",
            people=[(subject_id, "host")],
        )
    )
    foreign_event = await EventRepository(db_session).get(
        await _event(
            db_session,
            foreign_source_id,
            title="Evento con fuente ajena",
            people=[(subject_id, "host")],
        )
    )
    assert admission.admit_event(valid_event) is True
    assert admission.admit_event(foreign_event) is False

    valid_media = await MediaRepository(db_session).get(
        await _media(
            db_session,
            valid_source_id,
            title="Foto válida",
            person_ids=[subject_id],
        )
    )
    foreign_media = await MediaRepository(db_session).get(
        await _media(
            db_session,
            foreign_source_id,
            title="Foto con fuente ajena",
            person_ids=[subject_id],
        )
    )
    assert admission.admit_media(valid_media) is True
    assert admission.admit_media(foreign_media) is False


async def test_unlinked_media_reauth_and_subject_primary_binding(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    friend_id = await _person(db_session, "Ana")
    source_id = await _source(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    product_scope = await build_authorized_scope(db_session, resolution, validated)
    narrow_scope = replace(
        product_scope,
        authorized_person_ids=frozenset({subject_id, friend_id}),
    )
    admission = EvidenceAdmission(narrow_scope, subject_person_id=subject_id)

    media_id = await _media(
        db_session,
        source_id,
        title="Sin enlace",
        person_ids=[],
    )
    media = await MediaRepository(db_session).get(media_id)
    assert admission.admit_media(media) is False
    assert admission.admit_media(media, allow_unlinked=True) is False
    assert (
        admission.admit_media(
            media,
            subject_person_id=friend_id,
            primary_media_id=media.id,
        )
        is False
    )
    assert (
        admission.admit_media(
            media,
            subject_person_id=subject_id,
            primary_media_id=media.id,
        )
        is True
    )

    repository = ConversationRepository(db_session)
    blocked_conversation = await repository.get_or_create(
        None, owner_session_id="owner"
    )
    await repository.add_message(
        blocked_conversation.id,
        speaker="user",
        text="Pregunta sobre foto no primaria",
    )
    blocked_assistant = await repository.add_message(
        blocked_conversation.id,
        speaker="assistant",
        text="FOTO NO AUTORIZADA",
        intent=Intent.person_query.value,
    )
    await repository.add_response_sources(
        blocked_assistant.id,
        [ResponseSourceRef("media", media_id, "media")],
    )
    responder = _CapturingResponder()
    service = await _protected_service(
        db_session,
        responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    await service.handle_user_message(
        "Hola",
        conversation_id=blocked_conversation.id,
        owner_session_id="owner",
    )
    blocked_window = await service._revalidate_window(
        await repository.load_window(blocked_conversation.id, owner_session_id="owner")
    )
    assert all("FOTO NO AUTORIZADA" not in turn.text for turn in blocked_window.turns)
    assert all(
        "Pregunta sobre foto no primaria" not in turn.text
        for turn in blocked_window.turns
    )

    await PersonRepository(db_session).set_primary_media(subject_id, media_id)
    allowed_conversation = await repository.get_or_create(
        None, owner_session_id="allowed-owner"
    )
    await repository.add_message(
        allowed_conversation.id,
        speaker="user",
        text="Pregunta sobre foto principal",
    )
    allowed_assistant = await repository.add_message(
        allowed_conversation.id,
        speaker="assistant",
        text="FOTO PRINCIPAL PERMITIDA",
        intent=Intent.person_query.value,
    )
    await repository.add_response_sources(
        allowed_assistant.id,
        [ResponseSourceRef("media", media_id, "media")],
    )
    allowed_responder = _CapturingResponder()
    allowed_service = await _protected_service(
        db_session,
        allowed_responder,
        subject_id=subject_id,
        profile_id=profile_id,
        instance_id=instance_id,
        resolution=resolution,
    )
    await allowed_service.handle_user_message(
        "Hola",
        conversation_id=allowed_conversation.id,
        owner_session_id="allowed-owner",
    )
    allowed_window = await allowed_service._revalidate_window(
        await repository.load_window(
            allowed_conversation.id, owner_session_id="allowed-owner"
        )
    )
    # R3.4: the unlinked primary-media fallback remains an admission-level
    # compatibility path, but a persisted media-only turn without
    # MediaPerson participants/provenance is not contract-derived and fails
    # closed during continuity revalidation.
    assert all(
        "FOTO PRINCIPAL PERMITIDA" not in turn.text for turn in allowed_window.turns
    )
    assert allowed_responder.contexts == []
    assert responder.contexts == []


async def test_get_chat_projects_revoked_assistant_history_unavailable(
    app_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    subject_id, _profile_id, _instance_id, _resolution = await _ready_instance(
        db_session
    )
    source_id = await _source(db_session)
    fact_id = await _fact(
        db_session,
        source_id,
        subject_id,
        value_text="Afición revocada secreta",
        fact_type="hobby",
    )
    sent = await app_client.post(UI, data={"message": "¿Qué aficiones tiene Elena?"})
    assert sent.status_code == 303
    page = await app_client.get(UI)
    assert page.status_code == 200
    assert "Afición revocada secreta" in page.text

    await FactRepository(db_session).set_sensitivity_level(fact_id, None)
    revoked_page = await app_client.get(UI)
    assert revoked_page.status_code == 200
    assert "Afición revocada secreta" not in revoked_page.text
    assert "No tengo información sobre eso." in revoked_page.text


async def test_low_only_admission_policy_holds_under_wide_lab_scope(
    db_session: AsyncSession,
) -> None:
    subject_id, _profile_id, instance_id, resolution = await _ready_instance(db_session)
    other_id = await _person(db_session, "Ana")
    source_id = await _source(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    product_scope = await build_authorized_scope(db_session, resolution, validated)
    lab_like_scope = AuthorizedScope(
        allowed_kinds=product_scope.allowed_kinds,
        allowed_relationship_types=product_scope.allowed_relationship_types,
        max_sensitivity=SensitivityLevel.high,
        allow_unclassified=True,
        require_verified=product_scope.require_verified,
        allowed_memory_statuses=product_scope.allowed_memory_statuses,
        allowed_event_statuses=product_scope.allowed_event_statuses,
        allowed_roles=product_scope.allowed_roles,
        authorized_person_ids=product_scope.authorized_person_ids,
    )
    admission = EvidenceAdmission(lab_like_scope, subject_person_id=subject_id)
    assert admission.memory_filter().sensitivity_levels == (SensitivityLevel.low,)

    for level in (SensitivityLevel.medium, SensitivityLevel.high):
        relationship = await RelationshipRepository(db_session).get(
            await _relationship(
                db_session,
                source_id,
                subject_id,
                other_id,
                sensitivity=level,
            )
        )
        fact = await FactRepository(db_session).get(
            await _fact(
                db_session,
                source_id,
                subject_id,
                value_text=f"Dato {level.value}",
                sensitivity=level,
            )
        )
        memory = await MemoryRepository(db_session).get(
            await _memory(
                db_session,
                source_id,
                narrative=f"Recuerdo {level.value}",
                people=[(subject_id, "friend")],
                sensitivity=level,
            )
        )
        event = await EventRepository(db_session).get(
            await _event(
                db_session,
                source_id,
                title=f"Evento {level.value}",
                people=[(subject_id, "host")],
                sensitivity=level,
            )
        )
        media = await MediaRepository(db_session).get(
            await _media(
                db_session,
                source_id,
                title=f"Foto {level.value}",
                person_ids=[subject_id],
                sensitivity=level,
            )
        )
        assert admission.admit_relationship(relationship) is False
        assert admission.admit_fact(fact) is False
        assert admission.admit_memory(memory) is False
        assert admission.admit_event(event) is False
        assert admission.admit_media(media) is False

    low_relationship = await RelationshipRepository(db_session).get(
        await _relationship(db_session, source_id, subject_id, other_id)
    )
    assert admission.admit_relationship(low_relationship) is True


async def test_admission_construction_failure_maps_to_unavailable(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _ready_instance(db_session)
    original_builder = instance_guard.build_authorized_scope

    async def malformed_builder(session, resolution, chat_session):
        scope = await original_builder(session, resolution, chat_session)
        return replace(scope, allowed_roles=frozenset())

    monkeypatch.setattr(instance_guard, "build_authorized_scope", malformed_builder)

    class RecordingSTT:
        def __init__(self) -> None:
            self.calls = 0

        async def transcribe(self, audio: bytes, *, content_type=None) -> str:
            self.calls += 1
            return "Hola"

    stt = RecordingSTT()
    app.dependency_overrides[get_speech_to_text] = lambda: stt
    try:
        api = await app_client.post(API, json={"message": "Hola"})
        assert api.status_code == 503
        assert api.json()["detail"] == "Conversation service unavailable"

        voice = await app_client.post(VOICE, data={"text": "Hola"})
        assert voice.status_code == 503
        assert voice.json()["detail"] == "Conversation service unavailable"

        page = await app_client.get(UI)
        assert page.status_code == 503

        posted = await app_client.post(UI, data={"message": "Hola"})
        assert posted.status_code == 503
    finally:
        app.dependency_overrides.pop(get_speech_to_text, None)

    assert stt.calls == 0
    assert await _count(db_session, Conversation) == 0
    assert await _count(db_session, Message) == 0


async def test_voice_revoked_profile_blocks_before_stt_call(
    db_session: AsyncSession,
) -> None:
    subject_id, profile_id, instance_id, resolution = await _ready_instance(db_session)
    cookie = issue_chat_session_cookie(uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    scope = await build_authorized_scope(db_session, resolution, validated)

    profile = await ConversationProfileRepository(db_session).get(profile_id)
    assert profile is not None
    profile.is_active = False
    await db_session.commit()

    class RecordingSTT:
        def __init__(self) -> None:
            self.calls = 0

        async def transcribe(self, audio: bytes, *, content_type=None) -> str:
            self.calls += 1
            return "Hola"

    stt = RecordingSTT()
    service = VoiceService(
        db_session,
        DeterministicResponder(),
        embedder=DeterministicEmbedder(),
        stt=stt,
        authorized_scope=scope,
        authorized_subject_id=subject_id,
        authorized_profile_id=profile_id,
    )
    with pytest.raises(AdmissionUnavailableError):
        await service.persist_turn(
            audio=b"\x00wav",
            audio_content_type="audio/wav",
        )
    assert stt.calls == 0
    assert await _count(db_session, Conversation) == 0
    assert await _count(db_session, Message) == 0
