"""S3.2 tests: productive AuthorizedScope and typed chat-session validation.

These tests are isolated to the S3.2 services module and the additive session
validator. They use the real S3.1 resolver, the existing B2 retriever as a
read-only consumer of the built scope, and isolated SQLite databases only. No
conversation pipeline, HTTP endpoint, router, context builder, migration,
index, dependency or real database is touched.
"""

from __future__ import annotations

import hashlib
import hmac
import inspect
import re
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from starlette.requests import Request

from app.api.instance_guard import (
    DEVELOPMENT_UNBOUND_INSTANCE_ID,
    ChatInstanceNotReadyError,
    require_chat_instance,
)
from app.core.config import settings
from app.db.base import Base
from app.domain.enums import (
    EventStatus,
    FactStatus,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.models import InstanceIdentity, Person
from app.models.instance_identity import INSTANCE_IDENTITY_SINGLETON_KEY
from app.relational.connections import ConnectionKind
from app.relational.retriever import (
    BlockReason,
    RelationalRetriever,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
)
from app.repositories.fact import FactRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.fact import FactCreate
from app.schemas.person import PersonAliasCreate, PersonCreate
from app.schemas.profile import ConversationProfileCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from app.security import (
    CHAT_SESSION_COOKIE_NAME,
    issue_chat_session_cookie,
    resolve_chat_session_id,
)
from app.services.authorized_scope import (
    AUTHORIZED_SCOPE_EVENT_STATUSES,
    AUTHORIZED_SCOPE_MEMORY_STATUSES,
    AUTHORIZED_SCOPE_RELATIONSHIP_TYPES,
    AUTHORIZED_SCOPE_ROLES,
    CURRENT_DEMO_NATURAL_ROLES,
    CURRENT_PARTICIPANT_ROLES,
    CURRENT_SERVICE_SEED_ROLES,
    AuthorizedScopeBuilder,
    ChatSessionInstanceMismatchError,
    EmptyPersonUniverseError,
    IncoherentResolutionError,
    InstanceNotReadyError,
    InvalidChatSessionError,
    InvalidResolutionError,
    SubjectOutsidePersonUniverseError,
    build_authorized_scope,
)
from app.services.chat_session import (
    ValidatedChatSession,
    validate_chat_session_cookie,
)
from app.services.instance_identity import (
    InstanceIdentityService,
    InstanceReadiness,
    InstanceResolution,
)


def _configure_chat_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    key_id: str = "v2",
    secret: str = "chat-only-secret",
    previous_keys: dict[str, str] | None = None,
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_password", "admin-only-secret")
    monkeypatch.setattr(settings, "chat_session_secret", secret)
    monkeypatch.setattr(settings, "chat_session_key_id", key_id)
    monkeypatch.setattr(settings, "chat_session_previous_keys", previous_keys or {})


def _signed_cookie(
    key_id: str,
    instance_id: uuid.UUID,
    session_id: uuid.UUID,
    secret: str,
    *,
    domain: str = "memo-chat-session|v2",
) -> str:
    payload = f"{domain}|{key_id}|{instance_id}|{session_id}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{key_id}.{instance_id}.{session_id}.{signature}"


def _legacy_v1_cookie(key_id: str, session_id: uuid.UUID, secret: str) -> str:
    payload = f"memo-chat-session|{key_id}|{session_id}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{key_id}.{session_id}.{signature}"


def _request_with_chat_cookie(value: str | None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if value is not None:
        headers.append(
            (b"cookie", f"{CHAT_SESSION_COOKIE_NAME}={value}".encode("ascii"))
        )
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "path": "/chat",
            "raw_path": b"/chat",
            "query_string": b"",
            "headers": headers,
            "client": ("test", 12345),
            "server": ("test", 80),
            "scheme": "http",
        }
    )


@contextmanager
def _capture_selects(session: AsyncSession):
    statements: list[str] = []
    bind = session.get_bind()
    engine = getattr(bind, "sync_engine", bind)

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


async def _person(
    session: AsyncSession,
    name: str = "Elena",
    *,
    entity_id: uuid.UUID | None = None,
    aliases: list[PersonAliasCreate] | None = None,
) -> Person:
    return await PersonRepository(session).create(
        PersonCreate(first_name=name, aliases=aliases or []),
        entity_id=entity_id,
    )


async def _profile(
    session: AsyncSession,
    person_id: uuid.UUID,
    *,
    active: bool = False,
    entity_id: uuid.UUID | None = None,
):
    return await ConversationProfileRepository(session).create(
        ConversationProfileCreate(person_id=person_id, is_active=active),
        entity_id=entity_id,
    )


async def _ready_instance(
    session: AsyncSession,
    *,
    name: str = "Elena",
):
    subject = await _person(session, name)
    profile = await _profile(session, subject.id, active=True)
    identity = await InstanceIdentityService(session).bind(subject.id)
    resolution = await InstanceIdentityService(session).resolve()
    assert resolution.state is InstanceReadiness.ready
    assert identity.instance_id is not None
    assert resolution.identity is not None
    assert resolution.subject_person is not None
    assert resolution.profile is not None
    return subject, profile, identity, resolution


def _typed_session(
    instance_id: uuid.UUID,
    *,
    session_id: uuid.UUID | None = None,
    key_id: str = "v2",
) -> ValidatedChatSession:
    # Deliberately fabricated without a server proof; tests that reach the
    # session boundary must use ``_validated_session`` instead.
    return ValidatedChatSession(
        instance_id=instance_id,
        session_id=session_id or uuid.uuid4(),
        key_id=key_id,
    )


def _validated_session(
    instance_id: uuid.UUID,
    *,
    session_id: uuid.UUID | None = None,
) -> ValidatedChatSession:
    cookie = issue_chat_session_cookie(session_id or uuid.uuid4(), instance_id)
    validated = validate_chat_session_cookie(cookie, instance_id)
    assert validated is not None
    return validated


async def _build_scope(
    session: AsyncSession,
    resolution: InstanceResolution,
    monkeypatch: pytest.MonkeyPatch,
):
    _configure_chat_session(monkeypatch)
    assert resolution.identity is not None
    cookie = issue_chat_session_cookie(
        uuid.uuid4(),
        resolution.identity.instance_id,
    )
    validated = validate_chat_session_cookie(
        cookie,
        resolution.identity.instance_id,
    )
    assert validated is not None
    return await build_authorized_scope(session, resolution, validated)


async def _source(session: AsyncSession):
    return await SourceRepository(session).create(
        SourceCreate(source_type=SourceType.family_member)
    )


async def _relationship(
    session: AsyncSession,
    person_a_id: uuid.UUID,
    person_b_id: uuid.UUID,
    *,
    relationship_type: RelationshipType = RelationshipType.parent_of,
    status: RelationshipStatus = RelationshipStatus.verified,
    sensitivity_level: SensitivityLevel | None = SensitivityLevel.low,
):
    return await RelationshipRepository(session).create(
        RelationshipCreate(
            person_a_id=person_a_id,
            person_b_id=person_b_id,
            relationship_type=relationship_type,
            status=status,
            sensitivity_level=sensitivity_level,
        )
    )


async def _fact(
    session: AsyncSession,
    subject_person_id: uuid.UUID,
    source_id: uuid.UUID,
    *,
    fact_type: str = "residence",
    value_text: str = "Villamar",
    status: FactStatus = FactStatus.verified,
    sensitivity_level: SensitivityLevel | None = SensitivityLevel.low,
):
    return await FactRepository(session).create(
        FactCreate(
            subject_person_id=subject_person_id,
            fact_type=fact_type,
            value_text=value_text,
            status=status,
            sensitivity_level=sensitivity_level,
            source_id=source_id,
        )
    )


def _ghost_resolution(
    *,
    subject_id: uuid.UUID | None = None,
    instance_id: uuid.UUID | None = None,
) -> InstanceResolution:
    subject_id = subject_id or uuid.uuid4()
    instance_id = instance_id or uuid.uuid4()
    subject = Person(
        id=subject_id,
        first_name="Ghost",
        display_name="Ghost",
    )
    from app.models import ConversationProfile

    profile = ConversationProfile(person_id=subject_id, is_active=True)
    identity = InstanceIdentity(
        singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
        instance_id=instance_id,
        subject_person_id=subject_id,
    )
    return InstanceResolution(
        state=InstanceReadiness.ready,
        identity=identity,
        subject_person=subject,
        profile=profile,
    )


# ---------------------------------------------------------------------------
# Person universe repository
# ---------------------------------------------------------------------------


async def test_person_repository_list_ids_is_immutable_ids_only_without_aliases(
    db_session: AsyncSession,
) -> None:
    first = await _person(
        db_session,
        "Elena",
        aliases=[PersonAliasCreate(alias="Eli", alias_type="nickname")],
    )
    second = await _person(db_session, "Carmen")
    repository = PersonRepository(db_session)

    with _capture_selects(db_session) as statements:
        ids = await repository.list_ids()

    assert isinstance(ids, frozenset)
    assert ids == frozenset({first.id, second.id})
    assert len(statements) == 1
    statement = statements[0].lower()
    assert "persons.id" in statement
    assert "person_aliases" not in statement
    assert "persons.display_name" not in statement
    with pytest.raises(AttributeError):
        ids.add(uuid.uuid4())  # type: ignore[attr-defined]


async def test_person_repository_list_ids_returns_empty_frozenset(
    db_session: AsyncSession,
) -> None:
    ids = await PersonRepository(db_session).list_ids()
    assert isinstance(ids, frozenset)
    assert ids == frozenset()


# ---------------------------------------------------------------------------
# Typed signed chat-session validation
# ---------------------------------------------------------------------------


def test_valid_v2_cookie_produces_typed_session_with_key_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(monkeypatch, key_id="v2", secret="chat-secret")
    instance_id = uuid.uuid4()
    session_id = uuid.uuid4()

    value = issue_chat_session_cookie(session_id, instance_id)
    validated = validate_chat_session_cookie(value, instance_id)

    assert validated is not None
    assert validated.instance_id == instance_id
    assert validated.session_id == session_id
    assert validated.key_id == "v2"
    assert validated.proof
    assert "chat-secret" not in repr(validated)
    assert "chat-secret" not in str(validated)
    assert validated == replace(validated)


def test_invalid_legacy_tampered_unknown_other_instance_cookies_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(monkeypatch, key_id="v2", secret="chat-secret")
    instance_id = uuid.uuid4()
    other_instance_id = uuid.uuid4()
    session_id = uuid.uuid4()
    valid = issue_chat_session_cookie(session_id, instance_id)
    key_id, raw_instance, raw_session, signature = valid.split(".")

    legacy = _legacy_v1_cookie("v2", session_id, "chat-secret")
    wrong_domain = _signed_cookie(
        "v2",
        instance_id,
        session_id,
        "chat-secret",
        domain="memo-chat-session|v1",
    )
    tampered = (
        f"{key_id}.{raw_instance}.{raw_session}."
        f"{'0' if signature[0] != '0' else '1'}{signature[1:]}"
    )
    unknown_key = _signed_cookie("retired", instance_id, session_id, "chat-secret")
    bad_instance = f"{key_id}.not-a-uuid.{raw_session}.{signature}"
    bad_session = f"{key_id}.{raw_instance}.not-a-uuid.{signature}"
    extra_part = f"{valid}.extra"
    empty_key = f".{raw_instance}.{raw_session}.{signature}"

    for candidate in (
        None,
        "",
        "   ",
        "not-a-cookie",
        legacy,
        wrong_domain,
        tampered,
        unknown_key,
        bad_instance,
        bad_session,
        extra_part,
        empty_key,
    ):
        assert validate_chat_session_cookie(candidate, instance_id) is None

    assert validate_chat_session_cookie(valid, other_instance_id) is None
    assert validate_chat_session_cookie(123, instance_id) is None  # type: ignore[arg-type]
    assert (
        validate_chat_session_cookie(valid, "not-an-instance") is None  # type: ignore[arg-type]
    )
    assert validate_chat_session_cookie(valid, instance_id) is not None


def test_key_rotation_reuses_v2_validation_and_retires_old_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance_id = uuid.uuid4()
    session_id = uuid.uuid4()

    _configure_chat_session(monkeypatch, key_id="v1", secret="first-secret")
    old_cookie = issue_chat_session_cookie(session_id, instance_id)

    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
        previous_keys={"v1": "first-secret"},
    )
    old_validated = validate_chat_session_cookie(old_cookie, instance_id)
    assert old_validated is not None
    assert old_validated.key_id == "v1"
    assert old_validated.session_id == session_id

    new_cookie = issue_chat_session_cookie(session_id, instance_id)
    new_validated = validate_chat_session_cookie(new_cookie, instance_id)
    assert new_validated is not None
    assert new_validated.key_id == "v2"

    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
        previous_keys={},
    )
    assert validate_chat_session_cookie(old_cookie, instance_id) is None
    retired_signed = _signed_cookie("v1", instance_id, session_id, "first-secret")
    assert validate_chat_session_cookie(retired_signed, instance_id) is None
    assert validate_chat_session_cookie(new_cookie, instance_id) == new_validated


# ---------------------------------------------------------------------------
# Productive AuthorizedScope construction
# ---------------------------------------------------------------------------


async def test_builder_returns_fixed_safe_scope_for_ready_instance(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject, _, identity, resolution = await _ready_instance(db_session)
    other = await _person(db_session, "Carmen")
    scope = await _build_scope(db_session, resolution, monkeypatch)
    universe = await PersonRepository(db_session).list_ids()

    assert scope.authorized_person_ids == universe
    assert scope.authorized_person_ids == frozenset({subject.id, other.id})
    assert isinstance(scope.authorized_person_ids, frozenset)
    assert scope.authorized_person_ids
    assert scope.max_sensitivity is SensitivityLevel.low
    assert scope.allow_unclassified is False
    assert scope.authorized_diagnostics is False
    assert scope.explore_withheld is False
    assert scope.explore_above_threshold is False
    assert scope.require_verified is False
    assert scope.allowed_kinds == frozenset(ConnectionKind)
    assert scope.allowed_kinds
    assert scope.allowed_relationship_types == AUTHORIZED_SCOPE_RELATIONSHIP_TYPES
    assert scope.allowed_relationship_types
    assert RelationshipType.other.value not in scope.allowed_relationship_types
    assert scope.allowed_memory_statuses == AUTHORIZED_SCOPE_MEMORY_STATUSES
    assert scope.allowed_memory_statuses
    assert scope.allowed_event_statuses == AUTHORIZED_SCOPE_EVENT_STATUSES
    assert scope.allowed_event_statuses
    assert scope.allowed_roles == AUTHORIZED_SCOPE_ROLES
    assert scope.allowed_roles
    assert "intruder" not in scope.allowed_roles
    assert scope.authorized_for_person(subject.id) is True
    assert scope.authorized_for_person(uuid.uuid4()) is False
    assert identity.instance_id is not None


async def test_builder_api_exposes_no_lab_flags_raw_or_http_inputs() -> None:
    build_parameters = list(inspect.signature(AuthorizedScopeBuilder.build).parameters)
    assert build_parameters == ["self", "resolution", "chat_session"]
    factory_parameters = list(inspect.signature(build_authorized_scope).parameters)
    assert factory_parameters == ["session", "resolution", "chat_session"]
    forbidden = {
        "allow_unclassified",
        "authorized_diagnostics",
        "explore_withheld",
        "explore_above_threshold",
        "target",
        "request",
        "cookie",
        "session_id",
    }
    assert forbidden.isdisjoint(build_parameters)
    assert forbidden.isdisjoint(factory_parameters)


async def test_builder_builds_fresh_scope_per_operation_without_cache(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, identity, resolution = await _ready_instance(db_session)
    _configure_chat_session(monkeypatch)
    validated = _validated_session(identity.instance_id)
    builder = AuthorizedScopeBuilder(db_session)

    first = await builder.build(resolution, validated)
    added = await _person(db_session, "Late arrival")
    second = await builder.build(resolution, validated)

    assert first is not second
    assert added.id not in first.authorized_person_ids
    assert added.id in second.authorized_person_ids
    assert second.authorized_person_ids != first.authorized_person_ids


async def test_builder_rejects_all_non_ready_resolver_states(
    db_session: AsyncSession,
) -> None:
    service = InstanceIdentityService(db_session)
    builder = AuthorizedScopeBuilder(db_session)
    session = _typed_session(uuid.uuid4())

    unbound = await service.resolve()
    assert unbound.state is InstanceReadiness.unbound
    with pytest.raises(InstanceNotReadyError) as unbound_error:
        await builder.build(unbound, session)
    assert unbound_error.value.state is InstanceReadiness.unbound

    subject = await _person(db_session, "Elena")
    identity = await service.bind(subject.id)
    session = _typed_session(identity.instance_id)

    missing = await service.resolve()
    assert missing.state is InstanceReadiness.profile_missing
    with pytest.raises(InstanceNotReadyError) as missing_error:
        await builder.build(missing, session)
    assert missing_error.value.state is InstanceReadiness.profile_missing

    await _profile(db_session, subject.id, active=False)
    inactive = await service.resolve()
    assert inactive.state is InstanceReadiness.profile_inactive
    with pytest.raises(InstanceNotReadyError) as inactive_error:
        await builder.build(inactive, session)
    assert inactive_error.value.state is InstanceReadiness.profile_inactive

    other = await _person(db_session, "Carmen")
    await _profile(db_session, other.id, active=True)
    conflict = await service.resolve()
    assert conflict.state is InstanceReadiness.profile_conflict
    with pytest.raises(InstanceNotReadyError) as conflict_error:
        await builder.build(conflict, session)
    assert conflict_error.value.state is InstanceReadiness.profile_conflict


async def test_builder_rejects_identity_corrupt_state(
    tmp_path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'corrupt.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            instance_id = uuid.uuid4()
            session.add(
                InstanceIdentity(
                    singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
                    instance_id=instance_id,
                    subject_person_id=uuid.uuid4(),
                )
            )
            await session.commit()
            resolution = await InstanceIdentityService(session).resolve()
            assert resolution.state is InstanceReadiness.identity_corrupt
            with pytest.raises(InstanceNotReadyError) as error:
                await AuthorizedScopeBuilder(session).build(
                    resolution,
                    _typed_session(instance_id),
                )
            assert error.value.state is InstanceReadiness.identity_corrupt
    finally:
        await engine.dispose()


async def test_builder_rejects_resolution_with_non_enum_state(
    db_session: AsyncSession,
) -> None:
    _, _, identity, resolution = await _ready_instance(db_session)
    session = _typed_session(identity.instance_id)

    for invalid_state in ("ready", "unbound", None, 1, object()):
        candidate = InstanceResolution(
            state=invalid_state,  # type: ignore[arg-type]
            identity=resolution.identity,
            subject_person=resolution.subject_person,
            profile=resolution.profile,
        )
        with pytest.raises(InvalidResolutionError):
            await AuthorizedScopeBuilder(db_session).build(candidate, session)


async def test_builder_rejects_persisted_resolution_with_non_enum_state(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, identity, resolution = await _ready_instance(db_session)
    session = _typed_session(identity.instance_id)
    persisted = InstanceResolution(
        state="ready",  # type: ignore[arg-type]
        identity=resolution.identity,
        subject_person=resolution.subject_person,
        profile=resolution.profile,
    )

    async def fake_resolve(self: InstanceIdentityService) -> InstanceResolution:
        return persisted

    monkeypatch.setattr(InstanceIdentityService, "resolve", fake_resolve)
    with pytest.raises(InvalidResolutionError) as error:
        await AuthorizedScopeBuilder(db_session).build(resolution, session)
    assert not isinstance(error.value, InstanceNotReadyError)


async def test_builder_rejects_incoherent_ready_resolution_objects(
    db_session: AsyncSession,
) -> None:
    subject, profile, identity, resolution = await _ready_instance(db_session)
    other = await _person(db_session, "Carmen")
    session = _typed_session(identity.instance_id)

    for candidate in (
        InstanceResolution(
            state=InstanceReadiness.ready,
            identity=None,
            subject_person=resolution.subject_person,
            profile=resolution.profile,
        ),
        InstanceResolution(
            state=InstanceReadiness.ready,
            identity=resolution.identity,
            subject_person=None,
            profile=resolution.profile,
        ),
        InstanceResolution(
            state=InstanceReadiness.ready,
            identity=resolution.identity,
            subject_person=resolution.subject_person,
            profile=None,
        ),
    ):
        with pytest.raises(IncoherentResolutionError):
            await AuthorizedScopeBuilder(db_session).build(candidate, session)

    wrong_subject = InstanceResolution(
        state=InstanceReadiness.ready,
        identity=resolution.identity,
        subject_person=other,
        profile=resolution.profile,
    )
    with pytest.raises(IncoherentResolutionError):
        await AuthorizedScopeBuilder(db_session).build(wrong_subject, session)

    from app.models import ConversationProfile

    wrong_profile = InstanceResolution(
        state=InstanceReadiness.ready,
        identity=resolution.identity,
        subject_person=resolution.subject_person,
        profile=ConversationProfile(person_id=other.id, is_active=True),
    )
    with pytest.raises(IncoherentResolutionError):
        await AuthorizedScopeBuilder(db_session).build(wrong_profile, session)

    inactive_profile = InstanceResolution(
        state=InstanceReadiness.ready,
        identity=resolution.identity,
        subject_person=resolution.subject_person,
        profile=ConversationProfile(person_id=subject.id, is_active=False),
    )
    with pytest.raises(IncoherentResolutionError):
        await AuthorizedScopeBuilder(db_session).build(inactive_profile, session)

    for bad_singleton_key in (2, True, 1.0):
        wrong_singleton = InstanceResolution(
            state=InstanceReadiness.ready,
            identity=InstanceIdentity(
                singleton_key=bad_singleton_key,
                instance_id=identity.instance_id,
                subject_person_id=subject.id,
            ),
            subject_person=resolution.subject_person,
            profile=resolution.profile,
        )
        with pytest.raises(IncoherentResolutionError):
            await AuthorizedScopeBuilder(db_session).build(wrong_singleton, session)

    bad_instance_uuid = InstanceResolution(
        state=InstanceReadiness.ready,
        identity=InstanceIdentity(
            singleton_key=1,
            instance_id="not-a-uuid",  # type: ignore[arg-type]
            subject_person_id=subject.id,
        ),
        subject_person=resolution.subject_person,
        profile=resolution.profile,
    )
    with pytest.raises(IncoherentResolutionError):
        await AuthorizedScopeBuilder(db_session).build(bad_instance_uuid, session)

    assert profile.person_id == subject.id


async def test_builder_rejects_raw_string_none_new_uuid_and_wrong_type_session(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, identity, resolution = await _ready_instance(db_session)
    _configure_chat_session(monkeypatch)
    valid_cookie = issue_chat_session_cookie(uuid.uuid4(), identity.instance_id)
    minted_uuid = resolve_chat_session_id(
        _request_with_chat_cookie(None),
        identity.instance_id,
    )
    raw_legacy = _legacy_v1_cookie("v2", uuid.uuid4(), "chat-only-secret")

    with pytest.raises(InvalidChatSessionError):
        await AuthorizedScopeBuilder(db_session).build(resolution, None)  # type: ignore[arg-type]
    with pytest.raises(InvalidChatSessionError):
        await AuthorizedScopeBuilder(db_session).build(resolution, valid_cookie)  # type: ignore[arg-type]
    with pytest.raises(InvalidChatSessionError):
        await AuthorizedScopeBuilder(db_session).build(resolution, raw_legacy)  # type: ignore[arg-type]
    with pytest.raises(InvalidChatSessionError):
        await AuthorizedScopeBuilder(db_session).build(resolution, minted_uuid)  # type: ignore[arg-type]
    with pytest.raises(InvalidChatSessionError):
        await AuthorizedScopeBuilder(db_session).build(resolution, object())  # type: ignore[arg-type]
    with pytest.raises(InvalidChatSessionError):
        await AuthorizedScopeBuilder(db_session).build(resolution, "v2.id.sid.sig")  # type: ignore[arg-type]

    other_instance = _validated_session(uuid.uuid4())
    with pytest.raises(ChatSessionInstanceMismatchError):
        await AuthorizedScopeBuilder(db_session).build(resolution, other_instance)

    with pytest.raises(InvalidResolutionError):
        await AuthorizedScopeBuilder(db_session).build(
            "not-resolution", _typed_session(identity.instance_id)
        )  # type: ignore[arg-type]


async def test_builder_rejects_fabricated_tampered_and_retired_chat_sessions(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, identity, resolution = await _ready_instance(db_session)
    _configure_chat_session(monkeypatch, key_id="v2", secret="chat-only-secret")
    valid = _validated_session(identity.instance_id)
    builder = AuthorizedScopeBuilder(db_session)

    await builder.build(resolution, valid)

    fabricated = ValidatedChatSession(
        instance_id=identity.instance_id,
        session_id=valid.session_id,
        key_id=valid.key_id,
    )
    for candidate in (
        fabricated,
        replace(valid, proof=""),
        replace(valid, proof="0" * 64),
        replace(valid, instance_id=uuid.uuid4()),
        replace(valid, session_id=uuid.uuid4()),
        replace(valid, key_id="unknown"),
        replace(valid, key_id="v1"),
    ):
        with pytest.raises(InvalidChatSessionError):
            await builder.build(resolution, candidate)

    _configure_chat_session(monkeypatch, key_id="v1", secret="old-secret")
    old_valid = _validated_session(identity.instance_id)
    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="new-secret",
        previous_keys={"v1": "old-secret"},
    )
    await builder.build(resolution, old_valid)

    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="new-secret",
        previous_keys={},
    )
    with pytest.raises(InvalidChatSessionError):
        await builder.build(resolution, old_valid)


async def test_authorized_scope_roles_cover_current_seed_and_demo_vocabulary() -> None:
    assert CURRENT_SERVICE_SEED_ROLES <= AUTHORIZED_SCOPE_ROLES
    assert CURRENT_DEMO_NATURAL_ROLES <= AUTHORIZED_SCOPE_ROLES
    assert CURRENT_PARTICIPANT_ROLES == AUTHORIZED_SCOPE_ROLES

    root = Path(__file__).resolve().parents[1]
    for relative_path in (
        "demo/natural_conversation/seed.py",
        "app/services/seed.py",
    ):
        source = (root / relative_path).read_text(encoding="utf-8")
        roles = set(re.findall(r'role="([^"]+)"', source))
        assert roles
        assert roles <= AUTHORIZED_SCOPE_ROLES


async def test_builder_rejects_fabricated_resolution_against_unbound_and_profile_missing_db(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(monkeypatch)
    subject = await _person(db_session, "Elena")
    fabricated = _ghost_resolution(subject_id=subject.id)
    assert fabricated.identity is not None
    session = _validated_session(fabricated.identity.instance_id)

    with pytest.raises(InstanceNotReadyError) as unbound_error:
        await AuthorizedScopeBuilder(db_session).build(fabricated, session)
    assert unbound_error.value.state is InstanceReadiness.unbound

    identity = await InstanceIdentityService(db_session).bind(subject.id)
    fabricated_missing = _ghost_resolution(
        subject_id=subject.id,
        instance_id=identity.instance_id,
    )
    missing_session = _validated_session(identity.instance_id)
    with pytest.raises(InstanceNotReadyError) as missing_error:
        await AuthorizedScopeBuilder(db_session).build(
            fabricated_missing,
            missing_session,
        )
    assert missing_error.value.state is InstanceReadiness.profile_missing


async def test_builder_rejects_sentinel_instance_uuid(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject, _, _, resolution = await _ready_instance(db_session)
    _configure_chat_session(monkeypatch)
    sentinel = uuid.UUID(int=0)
    candidate = InstanceResolution(
        state=InstanceReadiness.ready,
        identity=InstanceIdentity(
            singleton_key=1,
            instance_id=sentinel,
            subject_person_id=subject.id,
        ),
        subject_person=resolution.subject_person,
        profile=resolution.profile,
    )
    with pytest.raises(IncoherentResolutionError):
        await AuthorizedScopeBuilder(db_session).build(
            candidate,
            _validated_session(sentinel),
        )


async def test_builder_rejects_persisted_sentinel_instance_uuid(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(monkeypatch)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sentinel.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            subject = await _person(session, "Elena")
            await _profile(session, subject.id, active=True)
            session.add(
                InstanceIdentity(
                    singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
                    instance_id=uuid.UUID(int=0),
                    subject_person_id=subject.id,
                )
            )
            await session.commit()
            resolution = await InstanceIdentityService(session).resolve()
            assert resolution.state is InstanceReadiness.ready
            assert resolution.identity is not None
            with pytest.raises(IncoherentResolutionError):
                await AuthorizedScopeBuilder(session).build(
                    resolution,
                    _validated_session(uuid.UUID(int=0)),
                )
    finally:
        await engine.dispose()


async def test_builder_rejects_empty_universe_and_missing_subject(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, identity, resolution = await _ready_instance(db_session)
    _configure_chat_session(monkeypatch)
    validated = _validated_session(identity.instance_id)

    async def _empty(_self) -> frozenset[uuid.UUID]:
        return frozenset()

    monkeypatch.setattr(PersonRepository, "list_ids", _empty)
    with pytest.raises(EmptyPersonUniverseError):
        await AuthorizedScopeBuilder(db_session).build(resolution, validated)

    outsider_id = uuid.uuid4()

    async def _missing_subject(_self) -> frozenset[uuid.UUID]:
        return frozenset({outsider_id})

    monkeypatch.setattr(PersonRepository, "list_ids", _missing_subject)
    with pytest.raises(SubjectOutsidePersonUniverseError):
        await AuthorizedScopeBuilder(db_session).build(resolution, validated)


async def test_development_unbound_never_reaches_protected_scope(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "admin_password", "")
    monkeypatch.setattr(settings, "chat_session_secret", "")
    monkeypatch.setattr(settings, "chat_session_key_id", "v1")
    monkeypatch.setattr(settings, "chat_session_previous_keys", {})

    # S3.3 removed the development/unbound fallback from the protected guard.
    with pytest.raises(ChatInstanceNotReadyError) as boundary_error:
        await require_chat_instance(db_session)
    assert boundary_error.value.state is InstanceReadiness.unbound

    resolution = InstanceResolution(state=InstanceReadiness.unbound)
    cookie = issue_chat_session_cookie(
        uuid.uuid4(),
        DEVELOPMENT_UNBOUND_INSTANCE_ID,
    )
    validated = validate_chat_session_cookie(
        cookie,
        DEVELOPMENT_UNBOUND_INSTANCE_ID,
    )
    assert validated is not None
    assert validated.instance_id == DEVELOPMENT_UNBOUND_INSTANCE_ID

    with pytest.raises(InstanceNotReadyError) as error:
        await AuthorizedScopeBuilder(db_session).build(resolution, validated)
    assert error.value.state is InstanceReadiness.unbound


# ---------------------------------------------------------------------------
# Built scope behavior through the read-only B2 retriever
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("level", "authorized"),
    [
        (SensitivityLevel.low, True),
        (SensitivityLevel.medium, False),
        (SensitivityLevel.high, False),
        (None, False),
    ],
)
async def test_server_scope_contract_for_relationship_sensitivity_levels(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    level: SensitivityLevel | None,
    authorized: bool,
) -> None:
    subject, _, _, resolution = await _ready_instance(db_session)
    target = await _person(db_session, "Target")
    await _relationship(db_session, subject.id, target.id, sensitivity_level=level)
    scope = await _build_scope(db_session, resolution, monkeypatch)
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(subject.id,),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.diagnostics is None
    if authorized:
        assert report.authorized_target_ids == (target.id,)
        assert report.evidence_authorized[0].sensitivity is SensitivityLevel.low
        assert report.evidence_authorized[0].sensitivity_classified is True
    else:
        assert report.authorized_target_ids == ()
        assert report.evidence_blocked


@pytest.mark.parametrize(
    ("level", "authorized"),
    [
        (SensitivityLevel.low, True),
        (SensitivityLevel.medium, False),
        (SensitivityLevel.high, False),
        (None, False),
    ],
)
async def test_server_scope_contract_for_fact_sensitivity_levels(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    level: SensitivityLevel | None,
    authorized: bool,
) -> None:
    subject, _, _, resolution = await _ready_instance(db_session)
    target = await _person(db_session, "Target")
    source = await _source(db_session)
    await _relationship(
        db_session,
        subject.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
    )
    await _fact(
        db_session,
        target.id,
        source.id,
        sensitivity_level=level,
    )
    scope = await _build_scope(db_session, resolution, monkeypatch)
    query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(subject.id,),
        target=RetrievalTarget(
            relationship_types=frozenset({"parent_of"}),
            fact_types=frozenset({"residence"}),
        ),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.diagnostics is None
    if authorized:
        assert report.authorized_target_ids == (target.id,)
        assert report.evidence_authorized[0].fact_evidence[0].text == "Villamar"
        assert (
            report.evidence_authorized[0].fact_evidence[0].sensitivity
            is SensitivityLevel.low
        )
    else:
        assert report.authorized_target_ids == ()


@pytest.mark.parametrize(
    ("status", "authorized"),
    [
        (RelationshipStatus.verified, True),
        (RelationshipStatus.probable, True),
        (RelationshipStatus.pending, False),
        (RelationshipStatus.rejected, False),
    ],
)
async def test_server_scope_preserves_relationship_trust_states(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    status: RelationshipStatus,
    authorized: bool,
) -> None:
    subject, _, _, resolution = await _ready_instance(db_session)
    target = await _person(db_session, "Target")
    await _relationship(
        db_session,
        subject.id,
        target.id,
        status=status,
        sensitivity_level=SensitivityLevel.low,
    )
    scope = await _build_scope(db_session, resolution, monkeypatch)
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(subject.id,),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    if authorized:
        assert report.authorized_target_ids == (target.id,)
        result = report.evidence_authorized[0]
        assert result.trust == status.value
    else:
        assert report.authorized_target_ids == ()
        assert report.evidence_authorized == ()


@pytest.mark.parametrize(
    ("status", "authorized"),
    [
        (FactStatus.verified, True),
        (FactStatus.probable, True),
        (FactStatus.pending, False),
        (FactStatus.rejected, False),
    ],
)
async def test_server_scope_preserves_fact_trust_states(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    status: FactStatus,
    authorized: bool,
) -> None:
    subject, _, _, resolution = await _ready_instance(db_session)
    target = await _person(db_session, "Target")
    source = await _source(db_session)
    await _relationship(
        db_session,
        subject.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
    )
    await _fact(
        db_session,
        target.id,
        source.id,
        status=status,
        sensitivity_level=SensitivityLevel.low,
    )
    scope = await _build_scope(db_session, resolution, monkeypatch)
    query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(subject.id,),
        target=RetrievalTarget(
            relationship_types=frozenset({"parent_of"}),
            fact_types=frozenset({"residence"}),
        ),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    if authorized:
        assert report.authorized_target_ids == (target.id,)
        assert report.evidence_authorized[0].trust == status.value
    else:
        assert report.authorized_target_ids == ()
        assert report.evidence_authorized == ()


async def test_server_scope_excludes_other_relationship_type(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject, _, _, resolution = await _ready_instance(db_session)
    target = await _person(db_session, "Target")
    await _relationship(
        db_session,
        subject.id,
        target.id,
        relationship_type=RelationshipType.other,
        sensitivity_level=SensitivityLevel.low,
    )
    scope = await _build_scope(db_session, resolution, monkeypatch)
    assert RelationshipType.other.value not in scope.allowed_relationship_types

    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(subject.id,),
        target=RetrievalTarget(relationship_types=frozenset({"other"})),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.authorized_target_ids == ()
    assert report.evidence_authorized == ()
    assert BlockReason.scope_denied in report.exclusions


async def test_server_scope_blocks_anchor_outside_current_person_universe(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, resolution = await _ready_instance(db_session)
    scope = await _build_scope(db_session, resolution, monkeypatch)
    outsider = uuid.uuid4()
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(outsider,),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=scope,
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.authorized_target_ids == ()
    assert report.evidence_authorized == ()
    assert BlockReason.scope_denied in report.exclusions


# ---------------------------------------------------------------------------
# Two fictitious installations with coincident ids
# ---------------------------------------------------------------------------


async def test_two_fictitious_installations_with_coincident_ids_are_separate(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(monkeypatch, key_id="v2", secret="shared-secret")
    subject_id = uuid.uuid4()
    profile_id = uuid.uuid4()
    shared_session_id = uuid.uuid4()

    async def _setup(name: str):
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as setup_session:
            subject = await _person(
                setup_session,
                "Elena",
                entity_id=subject_id,
            )
            await _profile(
                setup_session,
                subject.id,
                active=True,
                entity_id=profile_id,
            )
            identity = await InstanceIdentityService(setup_session).bind(subject.id)
        return engine, factory, identity.instance_id

    engine_a, factory_a, instance_a = await _setup("installation_a.db")
    engine_b, factory_b, instance_b = await _setup("installation_b.db")
    try:
        assert instance_a != instance_b
        cookie_a = issue_chat_session_cookie(shared_session_id, instance_a)
        cookie_b = issue_chat_session_cookie(shared_session_id, instance_b)
        assert validate_chat_session_cookie(cookie_a, instance_b) is None
        assert validate_chat_session_cookie(cookie_b, instance_a) is None
        session_a = validate_chat_session_cookie(cookie_a, instance_a)
        session_b = validate_chat_session_cookie(cookie_b, instance_b)
        assert session_a is not None
        assert session_b is not None
        assert session_a.session_id == session_b.session_id == shared_session_id

        async with factory_a() as db_a, factory_b() as db_b:
            resolution_a = await InstanceIdentityService(db_a).resolve()
            resolution_b = await InstanceIdentityService(db_b).resolve()
            assert resolution_a.subject_person is not None
            assert resolution_b.subject_person is not None
            assert resolution_a.subject_person.id == subject_id
            assert resolution_b.subject_person.id == subject_id
            assert resolution_a.identity is not None
            assert resolution_b.identity is not None
            assert resolution_a.identity.instance_id == instance_a
            assert resolution_b.identity.instance_id == instance_b

            scope_a = await AuthorizedScopeBuilder(db_a).build(
                resolution_a,
                session_a,
            )
            with pytest.raises(ChatSessionInstanceMismatchError):
                await AuthorizedScopeBuilder(db_a).build(resolution_a, session_b)
            with pytest.raises(IncoherentResolutionError):
                await AuthorizedScopeBuilder(db_a).build(resolution_b, session_b)
            with pytest.raises(IncoherentResolutionError):
                await AuthorizedScopeBuilder(db_a).build(resolution_b, session_a)
            assert scope_a.authorized_person_ids == frozenset({subject_id})
            extra = await _person(db_a, "Only A")
            refreshed_a = await AuthorizedScopeBuilder(db_a).build(
                resolution_a,
                session_a,
            )
            assert refreshed_a.authorized_person_ids == frozenset(
                {subject_id, extra.id}
            )

            scope_b = await AuthorizedScopeBuilder(db_b).build(
                resolution_b,
                session_b,
            )
            with pytest.raises(ChatSessionInstanceMismatchError):
                await AuthorizedScopeBuilder(db_b).build(resolution_b, session_a)
            with pytest.raises(IncoherentResolutionError):
                await AuthorizedScopeBuilder(db_b).build(resolution_a, session_a)
            assert scope_b.authorized_person_ids == frozenset({subject_id})
    finally:
        await engine_a.dispose()
        await engine_b.dispose()


async def test_ready_scope_keeps_existing_memory_and_event_status_allowlists(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, resolution = await _ready_instance(db_session)
    scope = await _build_scope(db_session, resolution, monkeypatch)

    assert scope.allowed_memory_statuses == frozenset(
        {MemoryStatus.consolidated.value, MemoryStatus.recurring.value}
    )
    assert scope.allowed_event_statuses == frozenset(
        {
            EventStatus.planned.value,
            EventStatus.confirmed.value,
            EventStatus.completed.value,
        }
    )
    assert MemoryStatus.candidate.value not in scope.allowed_memory_statuses
    assert MemoryStatus.archived.value not in scope.allowed_memory_statuses
    assert EventStatus.cancelled.value not in scope.allowed_event_statuses
