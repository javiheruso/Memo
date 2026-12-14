"""S3.1: instance identity, strict readiness resolution and admin binding."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import CheckConstraint, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.api.instance_guard import DEVELOPMENT_UNBOUND_INSTANCE_ID
from app.core.config import settings
from app.db.base import Base
from app.main import app
from app.models import (
    Conversation,
    ConversationProfile,
    InstanceIdentity,
    Message,
    Person,
)
from app.models.instance_identity import (
    INSTANCE_IDENTITY_SINGLETON_KEY,
    InstanceIdentityImmutableError,
)
from app.repositories.instance_identity import (
    InstanceAlreadyBoundError,
    InstanceIdentityRepository,
)
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.schemas.person import PersonCreate
from app.schemas.profile import ConversationProfileCreate
from app.security import (
    CHAT_SESSION_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    issue_chat_session_cookie,
    issue_session_cookie,
    read_chat_session_id,
)
from app.services.instance_identity import (
    InstanceIdentityService,
    InstanceReadiness,
    SubjectPersonNotFoundError,
)
from app.voice.provider import get_speech_to_text, get_text_to_speech

API = "/api/v1/admin"
UI = "/admin"


@pytest.fixture
def open_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "admin_password", "")
    monkeypatch.setattr(settings, "chat_session_secret", "")
    monkeypatch.setattr(settings, "chat_session_key_id", "v1")
    monkeypatch.setattr(settings, "chat_session_previous_keys", {})


async def _person(session: AsyncSession, name: str = "Elena") -> Person:
    return await PersonRepository(session).create(PersonCreate(first_name=name))


async def _profile(
    session: AsyncSession,
    person_id: uuid.UUID,
    *,
    active: bool = False,
    entity_id: uuid.UUID | None = None,
) -> ConversationProfile:
    return await ConversationProfileRepository(session).create(
        ConversationProfileCreate(person_id=person_id, is_active=active),
        entity_id=entity_id,
    )


async def _count(session: AsyncSession, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


class _NeverCalledSTT:
    async def transcribe(self, audio: bytes, *, content_type=None) -> str:
        raise AssertionError("STT must not be called when the instance is not ready")


class _NeverCalledTTS:
    async def synthesize(self, text: str) -> bytes:
        raise AssertionError("TTS must not be called when the instance is not ready")


# --------------------------------------------------------------------------
# Model and constraints
# --------------------------------------------------------------------------


def test_instance_identity_model_shape_and_constraints() -> None:
    table = InstanceIdentity.__table__
    assert InstanceIdentity.__tablename__ == "instance_identity"
    assert [column.name for column in table.columns] == [
        "singleton_key",
        "instance_id",
        "subject_person_id",
        "created_at",
    ]
    assert table.c.singleton_key.primary_key is True
    assert table.c.instance_id.unique is True
    assert table.c.subject_person_id.nullable is False
    assert [fk.target_fullname for fk in table.c.subject_person_id.foreign_keys] == [
        "persons.id"
    ]
    checks = [
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    assert len(checks) == 1
    assert str(checks[0].sqltext) == "singleton_key = 1"


async def test_singleton_check_and_single_row_constraints(
    db_session: AsyncSession,
) -> None:
    person = await _person(db_session)
    person_id = person.id
    invalid_key = InstanceIdentity(
        singleton_key=2,
        instance_id=uuid.uuid4(),
        subject_person_id=person_id,
    )
    db_session.add(invalid_key)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    first = InstanceIdentity(
        singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
        instance_id=uuid.uuid4(),
        subject_person_id=person_id,
    )
    db_session.add(first)
    await db_session.commit()
    db_session.expunge(first)

    second = InstanceIdentity(
        singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
        instance_id=uuid.uuid4(),
        subject_person_id=person_id,
    )
    db_session.add(second)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
    assert await _count(db_session, InstanceIdentity) == 1


async def test_subject_person_fk_is_enforced(db_session: AsyncSession) -> None:
    identity = InstanceIdentity(
        singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
        instance_id=uuid.uuid4(),
        subject_person_id=uuid.uuid4(),
    )
    db_session.add(identity)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
    assert await _count(db_session, InstanceIdentity) == 0


async def test_instance_identity_is_immutable(db_session: AsyncSession) -> None:
    first = await _person(db_session, "Elena")
    other = await _person(db_session, "Carmen")
    first_id = first.id
    identity = await InstanceIdentityService(db_session).bind(first_id)

    identity.subject_person_id = other.id
    with pytest.raises(InstanceIdentityImmutableError):
        await db_session.commit()
    await db_session.rollback()

    stored = (
        await db_session.execute(
            select(InstanceIdentity).where(
                InstanceIdentity.singleton_key == INSTANCE_IDENTITY_SINGLETON_KEY
            )
        )
    ).scalar_one()
    assert stored.subject_person_id == first_id

    await db_session.delete(stored)
    with pytest.raises(InstanceIdentityImmutableError):
        await db_session.commit()
    await db_session.rollback()
    assert await _count(db_session, InstanceIdentity) == 1


# --------------------------------------------------------------------------
# Repository, bind create-once and race handling
# --------------------------------------------------------------------------


async def test_bind_validates_subject_and_creates_only_once(
    db_session: AsyncSession,
) -> None:
    service = InstanceIdentityService(db_session)
    with pytest.raises(SubjectPersonNotFoundError):
        await service.bind(uuid.uuid4())
    assert await _count(db_session, InstanceIdentity) == 0

    person = await _person(db_session, "Elena")
    other = await _person(db_session, "Carmen")
    identity = await service.bind(person.id)

    assert identity.singleton_key == 1
    assert identity.subject_person_id == person.id
    assert identity.created_at is not None
    assert identity.instance_id != person.id

    with pytest.raises(InstanceAlreadyBoundError):
        await InstanceIdentityService(db_session).bind(person.id)
    with pytest.raises(InstanceAlreadyBoundError):
        await InstanceIdentityService(db_session).bind(other.id)

    stored = await InstanceIdentityRepository(db_session).get_identity()
    assert stored is not None
    assert stored.instance_id == identity.instance_id
    assert stored.subject_person_id == person.id


async def test_losing_race_receives_already_bound_and_keeps_session_usable(
    tmp_path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as setup:
            first = await _person(setup, "Elena")
            second = await _person(setup, "Carmen")
            first_id, second_id = first.id, second.id

        async with factory() as winner, factory() as loser:
            assert await InstanceIdentityRepository(loser).get_identity() is None
            # The loser observed an unbound instance before the winner wrote.
            await loser.rollback()

            bound = await InstanceIdentityService(winner).bind(first_id)

            with pytest.raises(InstanceAlreadyBoundError):
                await InstanceIdentityRepository(loser).create_once(second_id)

            # The savepoint contained the IntegrityError; the losing session
            # can still read and the winning row is untouched.
            still_there = await InstanceIdentityRepository(loser).get_identity()
            assert still_there is not None
            assert still_there.instance_id == bound.instance_id
            assert still_there.subject_person_id == first_id
            assert await PersonRepository(loser).get(second_id) is not None
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------
# Strict resolver
# --------------------------------------------------------------------------


async def test_resolver_unbound_profile_missing_inactive_and_ready(
    db_session: AsyncSession,
) -> None:
    service = InstanceIdentityService(db_session)
    assert (await service.resolve()).state is InstanceReadiness.unbound

    person = await _person(db_session, "Elena")
    await service.bind(person.id)
    resolution = await service.resolve()
    assert resolution.state is InstanceReadiness.profile_missing
    assert resolution.subject_person is not None
    assert resolution.profile is None

    profile = await _profile(db_session, person.id, active=False)
    resolution = await service.resolve()
    assert resolution.state is InstanceReadiness.profile_inactive
    assert resolution.profile is not None
    assert resolution.profile.id == profile.id

    await ConversationProfileRepository(db_session).activate(profile.id)
    resolution = await service.resolve()
    assert resolution.state is InstanceReadiness.ready
    assert resolution.is_ready is True
    assert resolution.profile is not None
    assert resolution.profile.id == profile.id


async def test_resolver_profile_conflict_when_active_profile_is_foreign(
    db_session: AsyncSession,
) -> None:
    subject = await _person(db_session, "Elena")
    other = await _person(db_session, "Carmen")
    await InstanceIdentityService(db_session).bind(subject.id)
    await _profile(db_session, other.id, active=True)

    resolution = await InstanceIdentityService(db_session).resolve()
    assert resolution.state is InstanceReadiness.profile_conflict
    assert resolution.profile is None


async def test_resolver_profile_conflict_with_multiple_active_profiles(
    db_session: AsyncSession,
) -> None:
    subject = await _person(db_session, "Elena")
    other = await _person(db_session, "Carmen")
    await InstanceIdentityService(db_session).bind(subject.id)
    subject_profile = await _profile(db_session, subject.id, active=True)
    other_profile = await _profile(db_session, other.id, active=False)
    await db_session.execute(
        update(ConversationProfile)
        .where(ConversationProfile.id == other_profile.id)
        .values(is_active=True)
    )
    await db_session.commit()

    resolution = await InstanceIdentityService(db_session).resolve()
    assert resolution.state is InstanceReadiness.profile_conflict
    assert subject_profile.id != other_profile.id


async def test_resolver_reports_identity_corrupt_for_missing_subject(
    tmp_path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'corrupt.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            # SQLite foreign keys are deliberately off in this isolated DB to
            # represent a corrupt/legacy row whose subject no longer exists.
            session.add(
                InstanceIdentity(
                    singleton_key=1,
                    instance_id=uuid.uuid4(),
                    subject_person_id=uuid.uuid4(),
                )
            )
            await session.commit()

        async with factory() as session:
            resolution = await InstanceIdentityService(session).resolve()
            assert resolution.state is InstanceReadiness.identity_corrupt
            assert resolution.identity is not None
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------
# Admin API and UI
# --------------------------------------------------------------------------


async def test_admin_identity_api_get_and_bind_create_once(
    app_client: AsyncClient,
    open_admin,
) -> None:
    initial = await app_client.get(f"{API}/identity")
    assert initial.status_code == 200
    assert initial.json() == {
        "state": "unbound",
        "instance_id": None,
        "subject_person_id": None,
        "created_at": None,
    }

    person = (
        await app_client.post(f"{API}/persons", json={"first_name": "Elena"})
    ).json()
    other = (
        await app_client.post(f"{API}/persons", json={"first_name": "Carmen"})
    ).json()

    bound = await app_client.post(
        f"{API}/identity", json={"subject_person_id": person["id"]}
    )
    assert bound.status_code == 201
    body = bound.json()
    assert body["state"] == "profile_missing"
    assert body["subject_person_id"] == person["id"]
    assert uuid.UUID(body["instance_id"]) is not None
    assert body["created_at"] is not None

    fetched = await app_client.get(f"{API}/identity")
    assert fetched.status_code == 200
    assert fetched.json() == body

    duplicate = await app_client.post(
        f"{API}/identity", json={"subject_person_id": other["id"]}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Instance identity is already bound"
    assert (await app_client.get(f"{API}/identity")).json() == body


async def test_admin_identity_api_rejects_missing_person(
    app_client: AsyncClient,
    open_admin,
) -> None:
    response = await app_client.post(
        f"{API}/identity", json={"subject_person_id": str(uuid.uuid4())}
    )
    assert response.status_code == 404
    assert (await app_client.get(f"{API}/identity")).json()["state"] == "unbound"


async def test_admin_identity_api_and_ui_require_existing_admin_auth(
    app_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "admin_password", "admin-password")

    assert (await app_client.get(f"{API}/identity")).status_code == 401
    assert (
        await app_client.post(
            f"{API}/identity",
            json={"subject_person_id": str(uuid.uuid4())},
        )
    ).status_code == 401

    ui = await app_client.get(f"{UI}/identity")
    assert ui.status_code == 303
    assert ui.headers["location"] == f"{UI}/login"
    bind_page = await app_client.get(f"{UI}/identity/bind")
    assert bind_page.status_code == 303
    assert bind_page.headers["location"] == f"{UI}/login"
    post = await app_client.post(
        f"{UI}/identity/bind",
        data={"subject_person_id": str(uuid.uuid4()), "confirm": "1"},
    )
    assert post.status_code == 303
    assert post.headers["location"] == f"{UI}/login"

    authorized = await app_client.get(
        f"{API}/identity",
        headers={"Authorization": "Bearer admin-password"},
    )
    assert authorized.status_code == 200
    assert authorized.json()["state"] == "unbound"

    login = await app_client.post(f"{UI}/login", data={"password": "admin-password"})
    assert login.status_code == 303
    assert SESSION_COOKIE_NAME in login.cookies
    page = await app_client.get(f"{UI}/identity")
    assert page.status_code == 200
    assert "Identidad de la instancia" in page.text


async def test_admin_identity_ui_bind_requires_explicit_irreversible_confirmation(
    app_client: AsyncClient,
    open_admin,
) -> None:
    person = (
        await app_client.post(f"{API}/persons", json={"first_name": "Elena"})
    ).json()

    status = await app_client.get(f"{UI}/identity")
    assert status.status_code == 200
    assert "Sin vincular" in status.text
    assert f'href="{UI}/identity/bind"' in status.text

    bind_page = await app_client.get(f"{UI}/identity/bind")
    assert bind_page.status_code == 200
    assert "Confirmación de irreversibilidad" in bind_page.text
    assert "permanente e irreversible" in bind_page.text
    assert 'name="confirm"' in bind_page.text
    assert "Vincular definitivamente" in bind_page.text
    assert "Elena" in bind_page.text

    no_confirm = await app_client.post(
        f"{UI}/identity/bind",
        data={"subject_person_id": person["id"]},
        follow_redirects=True,
    )
    assert no_confirm.status_code == 200
    assert "Debes confirmar" in no_confirm.text
    assert (await app_client.get(f"{API}/identity")).json()["state"] == "unbound"

    bound = await app_client.post(
        f"{UI}/identity/bind",
        data={"subject_person_id": person["id"], "confirm": "1"},
        follow_redirects=True,
    )
    assert bound.status_code == 200
    assert "vinculado a la persona asistida" in bound.text
    assert "Falta el perfil conversacional" in bound.text
    api_body = (await app_client.get(f"{API}/identity")).json()
    assert api_body["subject_person_id"] == person["id"]

    already_bound_page = await app_client.get(f"{UI}/identity/bind")
    assert already_bound_page.status_code == 200
    assert "ya está vinculada" in already_bound_page.text
    assert 'name="confirm"' not in already_bound_page.text

    second = await app_client.post(
        f"{UI}/identity/bind",
        data={"subject_person_id": person["id"], "confirm": "1"},
        follow_redirects=True,
    )
    assert second.status_code == 200
    assert "ya está vinculada" in second.text
    assert (await app_client.get(f"{API}/identity")).json() == api_body


# --------------------------------------------------------------------------
# Cookie v2 bound to the instance
# --------------------------------------------------------------------------


async def test_ready_identity_binds_chat_cookie_to_instance(
    app_client: AsyncClient,
    db_session: AsyncSession,
    open_admin,
) -> None:
    person = await _person(db_session, "Elena")
    await _profile(db_session, person.id, active=True)
    identity = await InstanceIdentityService(db_session).bind(person.id)

    response = await app_client.post(
        "/api/v1/chat", json={"message": "Me encanta la tortilla de patatas"}
    )
    assert response.status_code == 200
    cookie = app_client.cookies.get(CHAT_SESSION_COOKIE_NAME)
    assert cookie is not None
    key_id, raw_instance, raw_session, signature = cookie.split(".")
    assert key_id == "development"
    assert raw_instance == str(identity.instance_id)
    assert signature
    assert read_chat_session_id(cookie, identity.instance_id) == uuid.UUID(raw_session)

    voice = await app_client.post("/api/v1/chat/voice", data={"text": "Hola"})
    assert voice.status_code == 200
    voice_cookie = app_client.cookies.get(CHAT_SESSION_COOKIE_NAME)
    assert voice_cookie is not None
    assert voice_cookie.split(".")[1] == str(identity.instance_id)

    page = await app_client.get("/chat")
    assert page.status_code == 200
    posted = await app_client.post("/chat", data={"message": "Hola"})
    assert posted.status_code == 303
    assert posted.cookies.get(CHAT_SESSION_COOKIE_NAME) is not None


async def test_development_unbound_fallback_is_v2_sentinel_and_never_reuses_v1(
    app_client: AsyncClient,
    db_session: AsyncSession,
    open_admin,
) -> None:
    stale_session = uuid.uuid4()
    response = await app_client.post(
        "/api/v1/chat",
        json={"message": "Me encanta la tortilla de patatas"},
        headers={"Cookie": f"{CHAT_SESSION_COOKIE_NAME}=v1.{stale_session}.deadbeef"},
    )
    assert response.status_code == 200
    cookie = response.cookies.get(CHAT_SESSION_COOKIE_NAME)
    assert cookie is not None
    parts = cookie.split(".")
    assert len(parts) == 4
    assert parts[1] == str(DEVELOPMENT_UNBOUND_INSTANCE_ID)
    assert parts[2] != str(stale_session)
    assert await _count(db_session, InstanceIdentity) == 0


async def test_two_fictitious_databases_with_coincident_ids_stay_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_password", "admin-secret")
    monkeypatch.setattr(settings, "chat_session_secret", "shared-chat-secret")
    monkeypatch.setattr(settings, "chat_session_key_id", "v2")
    monkeypatch.setattr(settings, "chat_session_previous_keys", {})

    person_id = uuid.uuid4()
    profile_id = uuid.uuid4()
    session_id = uuid.uuid4()

    async def setup_instance() -> tuple:
        engine = create_async_engine(
            "sqlite+aiosqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            person = await PersonRepository(session).create(
                PersonCreate(first_name="Elena"), entity_id=person_id
            )
            await ConversationProfileRepository(session).create(
                ConversationProfileCreate(person_id=person.id, is_active=True),
                entity_id=profile_id,
            )
            identity = await InstanceIdentityService(session).bind(person.id)
            resolution = await InstanceIdentityService(session).resolve()
            assert resolution.is_ready is True
            assert resolution.profile is not None
            assert resolution.profile.id == profile_id
            return engine, identity.instance_id

    engine_a, instance_a = await setup_instance()
    engine_b, instance_b = await setup_instance()
    try:
        assert instance_a != instance_b
        cookie = issue_chat_session_cookie(session_id, instance_a)
        assert read_chat_session_id(cookie, instance_a) == session_id
        assert read_chat_session_id(cookie, instance_b) is None
    finally:
        await engine_a.dispose()
        await engine_b.dispose()


# --------------------------------------------------------------------------
# HTTP guards before conversation/STT/TTS/persistence
# --------------------------------------------------------------------------


async def test_production_unbound_fails_closed_on_all_chat_surfaces(
    app_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_password", "admin-password")
    monkeypatch.setattr(settings, "chat_session_secret", "chat-secret")

    api_response = await app_client.post("/api/v1/chat", json={"message": "Hola"})
    assert api_response.status_code == 503
    assert api_response.json()["detail"] == "Conversation service unavailable"

    voice_response = await app_client.post("/api/v1/chat/voice", data={"text": "Hola"})
    assert voice_response.status_code == 503

    page = await app_client.get("/chat")
    assert page.status_code == 503
    assert "El servicio no está disponible" in page.text
    posted = await app_client.post("/chat", data={"message": "Hola"})
    assert posted.status_code == 503

    assert app_client.cookies.get(CHAT_SESSION_COOKIE_NAME) is None
    assert await _count(db_session, Conversation) == 0
    assert await _count(db_session, Message) == 0
    assert await _count(db_session, InstanceIdentity) == 0


async def test_identity_not_ready_blocks_guard_surfaces_without_stt_tts_or_db(
    app_client: AsyncClient,
    db_session: AsyncSession,
    open_admin,
) -> None:
    app.dependency_overrides[get_speech_to_text] = lambda: _NeverCalledSTT()
    app.dependency_overrides[get_text_to_speech] = lambda: _NeverCalledTTS()
    try:
        person = await _person(db_session, "Elena")
        await InstanceIdentityService(db_session).bind(person.id)

        api_response = await app_client.post("/api/v1/chat", json={"message": "Hola"})
        assert api_response.status_code == 503

        voice_response = await app_client.post(
            "/api/v1/chat/voice",
            files={"audio": ("voice.wav", b"\x00wav", "audio/wav")},
        )
        assert voice_response.status_code == 503

        page = await app_client.get("/chat")
        assert page.status_code == 503
        posted = await app_client.post("/chat", data={"message": "Hola"})
        assert posted.status_code == 503

        assert await _count(db_session, Conversation) == 0
        assert await _count(db_session, Message) == 0
    finally:
        app.dependency_overrides.pop(get_speech_to_text, None)
        app.dependency_overrides.pop(get_text_to_speech, None)


async def test_inactive_and_conflicting_profile_states_block_chat_api(
    app_client: AsyncClient,
    db_session: AsyncSession,
    open_admin,
) -> None:
    person = await _person(db_session, "Elena")
    profile = await _profile(db_session, person.id, active=False)
    await InstanceIdentityService(db_session).bind(person.id)

    assert (
        await app_client.post("/api/v1/chat", json={"message": "Hola"})
    ).status_code == 503

    await ConversationProfileRepository(db_session).activate(profile.id)
    ready = await app_client.post("/api/v1/chat", json={"message": "Hola"})
    assert ready.status_code == 200

    other = await _person(db_session, "Carmen")
    other_profile = await _profile(db_session, other.id, active=False)
    await db_session.execute(
        update(ConversationProfile)
        .where(ConversationProfile.id == other_profile.id)
        .values(is_active=True)
    )
    await db_session.commit()

    conflict = await app_client.post("/api/v1/chat", json={"message": "Hola"})
    assert conflict.status_code == 503


async def test_admin_health_onboarding_and_reset_remain_usable_when_unbound(
    app_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_password", "admin-password")
    monkeypatch.setattr(settings, "chat_session_secret", "chat-secret")

    health = await app_client.get("/api/v1/health")
    assert health.status_code == 200

    api_headers = {"Authorization": "Bearer admin-password"}
    assert (
        await app_client.get(f"{API}/identity", headers=api_headers)
    ).status_code == 200
    assert (
        await app_client.get(f"{API}/onboarding", headers=api_headers)
    ).status_code == 200

    assert (await app_client.get(f"{UI}/login")).status_code == 200
    assert (await app_client.get(f"{UI}/identity")).status_code == 303

    admin_cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={issue_session_cookie()}"}
    assert (
        await app_client.get(f"{UI}/identity", headers=admin_cookie)
    ).status_code == 200
    assert (
        await app_client.get(f"{UI}/onboarding", headers=admin_cookie)
    ).status_code == 200

    reset = await app_client.post("/chat/reset")
    assert reset.status_code == 303
    assert reset.headers["location"] == "/chat"
    assert any(
        "memo_chat_conversation=" in value
        for value in reset.headers.get_list("set-cookie")
    )
