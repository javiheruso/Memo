"""Productive, fail-closed ``AuthorizedScope`` construction (S3.2).

The factory accepts only an already-ready S3.1 :class:`InstanceResolution` and
a typed :class:`ValidatedChatSession`. It exposes no laboratory flags, target
constraints, HTTP parameters, raw cookie, ``Request`` or bare session-id string.
On every build it re-resolves the current persisted instance identity and
requires the supplied resolution to match it strictly; caller objects are never
trusted without that comparison.

Each build performs a fresh read of the current database's person-id universe
through :meth:`PersonRepository.list_ids`; there is no process cache. The
result is a fixed, server-owned safe scope: an explicit non-empty
``authorized_person_ids`` frozenset, ``max_sensitivity=low``, every diagnostic
or unclassified laboratory flag disabled and explicit non-empty allowlists.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    EventStatus,
    MemoryStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.models import ConversationProfile, InstanceIdentity, Person
from app.relational.connections import ConnectionKind
from app.relational.retriever import AuthorizedScope
from app.repositories.person import PersonRepository
from app.services.chat_session import (
    ValidatedChatSession,
    verify_chat_session_proof,
)
from app.services.instance_identity import (
    InstanceIdentityService,
    InstanceReadiness,
    InstanceResolution,
)

AUTHORIZED_SCOPE_MAX_SENSITIVITY = SensitivityLevel.low
AUTHORIZED_SCOPE_KINDS: frozenset[ConnectionKind] = frozenset(ConnectionKind)
AUTHORIZED_SCOPE_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    relationship_type.value
    for relationship_type in RelationshipType
    if relationship_type is not RelationshipType.other
)
AUTHORIZED_SCOPE_MEMORY_STATUSES: frozenset[str] = frozenset(
    {
        MemoryStatus.consolidated.value,
        MemoryStatus.recurring.value,
    }
)
AUTHORIZED_SCOPE_EVENT_STATUSES: frozenset[str] = frozenset(
    {
        EventStatus.planned.value,
        EventStatus.confirmed.value,
        EventStatus.completed.value,
    }
)
# Canonical participant-role vocabulary from the current product data shapes.
# Unknown or future roles stay denied until reviewed and added here.
CURRENT_SERVICE_SEED_ROLES: frozenset[str] = frozenset(
    {
        "attendant",
        "celebrant",
        "daughter",
        "friend",
        "guest",
        "host",
        "husband",
        "partner",
        "patient",
        "wife",
    }
)
CURRENT_DEMO_NATURAL_ROLES: frozenset[str] = frozenset(
    {
        "amigo",
        "anfitriona",
        "asistente",
        "hija",
        "homenajeado",
        "invitada",
        "madre",
        "marido",
        "nieto",
        "paciente",
        "panadero",
    }
)
CURRENT_OTHER_KNOWN_ROLES: frozenset[str] = frozenset(
    {
        "participante",
        "protagonista",
    }
)
CURRENT_PARTICIPANT_ROLES: frozenset[str] = (
    CURRENT_SERVICE_SEED_ROLES | CURRENT_DEMO_NATURAL_ROLES | CURRENT_OTHER_KNOWN_ROLES
)
AUTHORIZED_SCOPE_ROLES: frozenset[str] = CURRENT_PARTICIPANT_ROLES

_SENTINEL_INSTANCE_ID = uuid.UUID(int=0)


class AuthorizedScopeError(Exception):
    """Base class for every fail-closed S3.2 authorization error."""


class InvalidResolutionError(AuthorizedScopeError):
    """Raised when the authorization input is not an S3.1 resolution."""


class InstanceNotReadyError(AuthorizedScopeError):
    """Raised for any S3.1 readiness state other than ``ready``."""

    def __init__(self, state: InstanceReadiness) -> None:
        super().__init__(f"Instance is not ready for productive scope: {state.value}")
        self.state = state


class IncoherentResolutionError(AuthorizedScopeError):
    """Raised when a ``ready`` resolution is internally inconsistent."""


class InvalidChatSessionError(AuthorizedScopeError):
    """Raised when the session input is not a typed validated session."""


class ChatSessionInstanceMismatchError(AuthorizedScopeError):
    """Raised when the validated session belongs to another instance."""


class EmptyPersonUniverseError(AuthorizedScopeError):
    """Raised when the current database has no person ids to authorize."""


class SubjectOutsidePersonUniverseError(AuthorizedScopeError):
    """Raised when the resolved subject is not among the current person ids."""


class AuthorizedScopeBuilder:
    """Build a productive ``AuthorizedScope`` once per operation, without cache."""

    def __init__(self, session: AsyncSession) -> None:
        self._persons = PersonRepository(session)
        self._identities = InstanceIdentityService(session)

    async def build(
        self,
        resolution: InstanceResolution,
        chat_session: ValidatedChatSession,
    ) -> AuthorizedScope:
        if not isinstance(resolution, InstanceResolution):
            raise InvalidResolutionError(
                "Authorized scope requires an S3.1 InstanceResolution"
            )

        # Always re-resolve the persisted identity from this database before
        # trusting any caller-supplied resolution object.
        persisted = await self._identities.resolve()
        if not isinstance(persisted.state, InstanceReadiness):
            raise InvalidResolutionError(
                "InstanceResolution state must be a valid InstanceReadiness"
            )
        if not persisted.is_ready or persisted.state is not InstanceReadiness.ready:
            raise InstanceNotReadyError(persisted.state)
        persisted_identity, persisted_subject, persisted_profile = (
            _validate_ready_resolution(persisted)
        )
        identity, subject, profile = _validate_ready_resolution(resolution)
        _validate_matches_persisted(
            (identity, subject, profile),
            (persisted_identity, persisted_subject, persisted_profile),
        )
        _validate_chat_session(chat_session, persisted_identity.instance_id)

        # Fresh per-operation snapshot from the current database. The method is
        # a read-only PK scan; it caches nothing between calls.
        person_ids = await self._persons.list_ids()
        if not person_ids:
            raise EmptyPersonUniverseError(
                "Cannot build a productive scope from an empty person universe"
            )
        if persisted_subject.id not in person_ids:
            raise SubjectOutsidePersonUniverseError(
                "Resolved subject person is outside the current person universe"
            )

        return _build_scope(person_ids)


async def build_authorized_scope(
    session: AsyncSession,
    resolution: InstanceResolution,
    chat_session: ValidatedChatSession,
) -> AuthorizedScope:
    """Convenience wrapper around one fresh :class:`AuthorizedScopeBuilder`."""
    return await AuthorizedScopeBuilder(session).build(resolution, chat_session)


def _validate_ready_resolution(
    resolution: InstanceResolution,
) -> tuple[InstanceIdentity, Person, ConversationProfile]:
    if not isinstance(resolution, InstanceResolution):
        raise InvalidResolutionError(
            "Authorized scope requires an S3.1 InstanceResolution"
        )
    state = resolution.state
    if not isinstance(state, InstanceReadiness):
        raise InvalidResolutionError(
            "InstanceResolution state must be a valid InstanceReadiness"
        )
    if state is not InstanceReadiness.ready or not resolution.is_ready:
        raise InstanceNotReadyError(state)

    identity = resolution.identity
    subject = resolution.subject_person
    profile = resolution.profile
    if identity is None or subject is None or profile is None:
        missing = [
            name
            for name, value in (
                ("identity", identity),
                ("subject_person", subject),
                ("profile", profile),
            )
            if value is None
        ]
        raise IncoherentResolutionError(
            f"Ready resolution is missing required objects: {', '.join(missing)}"
        )

    if not _strict_singleton_key(identity):
        raise IncoherentResolutionError(
            "Instance identity row is not the singleton identity"
        )
    instance_id = getattr(identity, "instance_id", None)
    identity_subject_id = getattr(identity, "subject_person_id", None)
    subject_id = getattr(subject, "id", None)
    profile_id = getattr(profile, "id", None)
    profile_subject_id = getattr(profile, "person_id", None)
    if not isinstance(instance_id, uuid.UUID) or instance_id == _SENTINEL_INSTANCE_ID:
        raise IncoherentResolutionError("Instance identity has an invalid instance id")
    if not isinstance(identity_subject_id, uuid.UUID):
        raise IncoherentResolutionError(
            "Instance identity has an invalid subject person id"
        )
    if not isinstance(subject_id, uuid.UUID):
        raise IncoherentResolutionError("Subject person has an invalid id")
    if not isinstance(profile_id, uuid.UUID):
        raise IncoherentResolutionError("Conversation profile has an invalid id")
    if identity_subject_id != subject_id:
        raise IncoherentResolutionError(
            "Instance identity subject does not match the resolved person"
        )
    if profile_subject_id != subject_id:
        raise IncoherentResolutionError(
            "Conversation profile does not belong to the resolved subject"
        )
    if getattr(profile, "is_active", None) is not True:
        raise IncoherentResolutionError("Ready resolution profile is not active")
    return identity, subject, profile


def _strict_singleton_key(identity: InstanceIdentity) -> bool:
    value = getattr(identity, "singleton_key", None)
    return type(value) is int and value == 1


def _validate_matches_persisted(
    provided: tuple[InstanceIdentity, Person, ConversationProfile],
    persisted: tuple[InstanceIdentity, Person, ConversationProfile],
) -> None:
    provided_identity, provided_subject, provided_profile = provided
    persisted_identity, persisted_subject, persisted_profile = persisted
    if (
        provided_identity.instance_id != persisted_identity.instance_id
        or provided_identity.subject_person_id != persisted_identity.subject_person_id
        or provided_subject.id != persisted_subject.id
        or provided_profile.id != persisted_profile.id
        or provided_profile.person_id != persisted_profile.person_id
        or provided_profile.is_active is not persisted_profile.is_active
    ):
        raise IncoherentResolutionError(
            "Provided resolution does not match the persisted instance resolution"
        )


def _validate_chat_session(
    chat_session: ValidatedChatSession,
    expected_instance_id: uuid.UUID,
) -> None:
    if not isinstance(chat_session, ValidatedChatSession):
        raise InvalidChatSessionError(
            "Authorized scope requires a ValidatedChatSession"
        )
    if not isinstance(chat_session.instance_id, uuid.UUID):
        raise InvalidChatSessionError("Validated session instance id is invalid")
    if not isinstance(chat_session.session_id, uuid.UUID):
        raise InvalidChatSessionError("Validated session id is invalid")
    key_id = getattr(chat_session, "key_id", None)
    if (
        not isinstance(key_id, str)
        or not key_id
        or key_id != key_id.strip()
        or "." in key_id
    ):
        raise InvalidChatSessionError("Validated session key id is invalid")
    if not verify_chat_session_proof(chat_session):
        raise InvalidChatSessionError("Validated session proof is invalid")
    if chat_session.instance_id != expected_instance_id:
        raise ChatSessionInstanceMismatchError(
            "Validated chat session belongs to another instance"
        )


def _build_scope(person_ids: frozenset[uuid.UUID]) -> AuthorizedScope:
    if not isinstance(person_ids, frozenset) or not person_ids:
        raise EmptyPersonUniverseError(
            "Productive scope requires an explicit non-empty person id set"
        )
    if any(not isinstance(person_id, uuid.UUID) for person_id in person_ids):
        raise IncoherentResolutionError("Person universe contains a non-UUID person id")
    if (
        not AUTHORIZED_SCOPE_KINDS
        or not AUTHORIZED_SCOPE_RELATIONSHIP_TYPES
        or RelationshipType.other.value in AUTHORIZED_SCOPE_RELATIONSHIP_TYPES
        or not AUTHORIZED_SCOPE_MEMORY_STATUSES
        or not AUTHORIZED_SCOPE_EVENT_STATUSES
        or not AUTHORIZED_SCOPE_ROLES
    ):
        raise IncoherentResolutionError(
            "Productive scope allowlists must be explicit, non-empty and safe"
        )
    return AuthorizedScope(
        allowed_kinds=AUTHORIZED_SCOPE_KINDS,
        allowed_relationship_types=AUTHORIZED_SCOPE_RELATIONSHIP_TYPES,
        max_sensitivity=AUTHORIZED_SCOPE_MAX_SENSITIVITY,
        allow_unclassified=False,
        require_verified=False,
        allowed_memory_statuses=AUTHORIZED_SCOPE_MEMORY_STATUSES,
        allowed_event_statuses=AUTHORIZED_SCOPE_EVENT_STATUSES,
        allowed_roles=AUTHORIZED_SCOPE_ROLES,
        authorized_person_ids=person_ids,
        explore_withheld=False,
        explore_above_threshold=False,
        authorized_diagnostics=False,
    )


__all__ = [
    "AUTHORIZED_SCOPE_EVENT_STATUSES",
    "AUTHORIZED_SCOPE_KINDS",
    "AUTHORIZED_SCOPE_MAX_SENSITIVITY",
    "AUTHORIZED_SCOPE_MEMORY_STATUSES",
    "AUTHORIZED_SCOPE_RELATIONSHIP_TYPES",
    "AUTHORIZED_SCOPE_ROLES",
    "CURRENT_DEMO_NATURAL_ROLES",
    "CURRENT_OTHER_KNOWN_ROLES",
    "CURRENT_PARTICIPANT_ROLES",
    "CURRENT_SERVICE_SEED_ROLES",
    "AuthorizedScopeBuilder",
    "AuthorizedScopeError",
    "ChatSessionInstanceMismatchError",
    "EmptyPersonUniverseError",
    "IncoherentResolutionError",
    "InstanceNotReadyError",
    "InvalidChatSessionError",
    "InvalidResolutionError",
    "SubjectOutsidePersonUniverseError",
    "build_authorized_scope",
]
