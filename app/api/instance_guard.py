"""HTTP-boundary guards for conversation surfaces.

The protected product path always requires a strictly ``ready`` S3.1 instance
in every environment, including development. It has no development/unbound
fallback. The historical fallback is kept only behind the explicit
server-side development laboratory switch (``MEMO_CHAT_LEGACY_LAB``) and is
never reachable from the protected path or from production.

On the protected path the boundary also resolves the v2 chat-session cookie:
an absent cookie is bootstrapped once, issued and immediately validated; a
present invalid cookie fails closed; and a fresh S3.2 ``AuthorizedScope`` is
built for the operation from the persisted identity.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.relational.retriever import AuthorizedScope
from app.security import (
    CHAT_SESSION_COOKIE_NAME,
    issue_chat_session_cookie,
    read_chat_session_id,
)
from app.services.authorized_scope import (
    AuthorizedScopeError,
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

DEVELOPMENT_UNBOUND_INSTANCE_ID = uuid.UUID(int=0)


class ChatInstanceNotReadyError(Exception):
    """Raised when a chat surface must fail closed with HTTP 503."""

    def __init__(self, state: InstanceReadiness) -> None:
        super().__init__(f"Instance is not ready: {state.value}")
        self.state = state


class ChatSessionInvalidError(Exception):
    """Raised when a presented chat-session cookie is not valid for this instance."""


class ChatAuthorizationUnavailableError(Exception):
    """Raised when a fresh productive scope cannot be built for the operation."""


@dataclass(frozen=True, slots=True)
class ProtectedChatBoundary:
    """Fresh operation boundary for protected chat/web/voice surfaces."""

    resolution: InstanceResolution
    chat_session: ValidatedChatSession
    scope: AuthorizedScope
    session_id: uuid.UUID
    instance_id: uuid.UUID
    subject_person_id: uuid.UUID
    profile_id: uuid.UUID


def legacy_chat_lab_enabled() -> bool:
    """True only for the explicit development laboratory legacy flow."""
    return bool(
        settings.chat_legacy_lab
        and settings.environment.strip().lower() == "development"
    )


async def require_chat_instance(session: AsyncSession) -> InstanceResolution:
    """Protected strict guard: only a ready instance proceeds, in all envs."""
    resolution = await InstanceIdentityService(session).resolve()
    if resolution.is_ready:
        return resolution
    raise ChatInstanceNotReadyError(resolution.state)


def chat_cookie_instance_id(resolution: InstanceResolution) -> uuid.UUID:
    """Return the bound instance id for a ready resolution only."""
    if resolution.is_ready and resolution.identity is not None:
        return resolution.identity.instance_id
    raise ChatInstanceNotReadyError(resolution.state)


async def require_legacy_lab_chat_instance(
    session: AsyncSession,
) -> InstanceResolution:
    """Historical laboratory guard (development-only, explicit selection)."""
    resolution = await InstanceIdentityService(session).resolve()
    if resolution.is_ready:
        return resolution
    if (
        resolution.state is InstanceReadiness.unbound
        and settings.environment.strip().lower() == "development"
    ):
        return resolution
    raise ChatInstanceNotReadyError(resolution.state)


def legacy_lab_cookie_instance_id(resolution: InstanceResolution) -> uuid.UUID:
    if resolution.is_ready and resolution.identity is not None:
        return resolution.identity.instance_id
    if resolution.state is InstanceReadiness.unbound:
        return DEVELOPMENT_UNBOUND_INSTANCE_ID
    raise ChatInstanceNotReadyError(resolution.state)


async def establish_protected_chat_session(
    request: Request,
    session: AsyncSession,
) -> ProtectedChatBoundary:
    """Resolve readiness, validate/bootstrap the v2 session and build scope.

    Every operation receives a new scope. A missing session cookie is the only
    bootstrap case; a present invalid cookie, non-ready instance or scope
    failure raises fail-closed and never falls back to the legacy flow.
    """
    resolution = await require_chat_instance(session)
    identity = resolution.identity
    subject = resolution.subject_person
    profile = resolution.profile
    if identity is None or subject is None or profile is None:
        raise ChatInstanceNotReadyError(resolution.state)
    instance_id = chat_cookie_instance_id(resolution)

    raw_cookie = request.cookies.get(CHAT_SESSION_COOKIE_NAME)
    if raw_cookie is None:
        candidate_session_id = uuid.uuid4()
        raw_cookie = issue_chat_session_cookie(candidate_session_id, instance_id)
    validated = validate_chat_session_cookie(raw_cookie, instance_id)
    if validated is None:
        raise ChatSessionInvalidError()
    if validated.session_id != read_chat_session_id(raw_cookie, instance_id):
        raise ChatSessionInvalidError()

    try:
        scope = await build_authorized_scope(session, resolution, validated)
    except AuthorizedScopeError as exc:
        raise ChatAuthorizationUnavailableError() from exc

    return ProtectedChatBoundary(
        resolution=resolution,
        chat_session=validated,
        scope=scope,
        session_id=validated.session_id,
        instance_id=instance_id,
        subject_person_id=subject.id,
        profile_id=profile.id,
    )


__all__ = [
    "DEVELOPMENT_UNBOUND_INSTANCE_ID",
    "ChatAuthorizationUnavailableError",
    "ChatInstanceNotReadyError",
    "ChatSessionInvalidError",
    "ProtectedChatBoundary",
    "chat_cookie_instance_id",
    "establish_protected_chat_session",
    "legacy_chat_lab_enabled",
    "legacy_lab_cookie_instance_id",
    "require_chat_instance",
    "require_legacy_lab_chat_instance",
]
