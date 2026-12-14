"""HTTP-boundary guard for conversation surfaces.

Readiness is resolved at the edge before conversation services, speech
providers or persistence run. The only bypass is a development process with no
instance identity at all, keeping the existing local/B0 flows usable without
reusing legacy cookies or allowing production to run unbound.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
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


async def require_chat_instance(session: AsyncSession) -> InstanceResolution:
    resolution = await InstanceIdentityService(session).resolve()
    if resolution.is_ready:
        return resolution
    if (
        resolution.state is InstanceReadiness.unbound
        and settings.environment.strip().lower() == "development"
    ):
        return resolution
    raise ChatInstanceNotReadyError(resolution.state)


def chat_cookie_instance_id(resolution: InstanceResolution) -> uuid.UUID:
    if resolution.is_ready and resolution.identity is not None:
        return resolution.identity.instance_id
    if resolution.state is InstanceReadiness.unbound:
        return DEVELOPMENT_UNBOUND_INSTANCE_ID
    raise ChatInstanceNotReadyError(resolution.state)
