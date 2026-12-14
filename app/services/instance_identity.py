"""Instance binding and strict profile-readiness resolution.

The resolver is read-only and never repairs data. Every ambiguous or
inconsistent database state maps to an explicit non-ready state so HTTP
boundaries can fail closed instead of guessing which profile is authorized.
"""

import uuid
from dataclasses import dataclass
from enum import Enum

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ConversationProfile, InstanceIdentity, Person
from app.repositories.instance_identity import (
    InstanceAlreadyBoundError,
    InstanceIdentityRepository,
)
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository


class SubjectPersonNotFoundError(Exception):
    """Raised when an admin tries to bind a non-existent person."""


class InstanceReadiness(str, Enum):
    unbound = "unbound"
    identity_corrupt = "identity_corrupt"
    profile_missing = "profile_missing"
    profile_inactive = "profile_inactive"
    profile_conflict = "profile_conflict"
    ready = "ready"


@dataclass(frozen=True)
class InstanceResolution:
    state: InstanceReadiness
    identity: InstanceIdentity | None = None
    subject_person: Person | None = None
    profile: ConversationProfile | None = None

    @property
    def is_ready(self) -> bool:
        return self.state is InstanceReadiness.ready


class InstanceIdentityService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._identities = InstanceIdentityRepository(session)
        self._persons = PersonRepository(session)
        self._profiles = ConversationProfileRepository(session)

    async def resolve(self) -> InstanceResolution:
        identity = await self._identities.get_identity()
        if identity is None:
            return InstanceResolution(state=InstanceReadiness.unbound)
        if not _identity_is_well_formed(identity):
            return InstanceResolution(
                state=InstanceReadiness.identity_corrupt,
                identity=identity,
            )

        subject = await self._persons.get(identity.subject_person_id)
        if subject is None:
            return InstanceResolution(
                state=InstanceReadiness.identity_corrupt,
                identity=identity,
            )

        active_profiles = await self._profiles.list_active()
        if len(active_profiles) > 1:
            return InstanceResolution(
                state=InstanceReadiness.profile_conflict,
                identity=identity,
                subject_person=subject,
            )

        if active_profiles:
            active = active_profiles[0]
            if active.person_id != subject.id:
                return InstanceResolution(
                    state=InstanceReadiness.profile_conflict,
                    identity=identity,
                    subject_person=subject,
                )
            return InstanceResolution(
                state=InstanceReadiness.ready,
                identity=identity,
                subject_person=subject,
                profile=active,
            )

        subject_profile = await self._profiles.get_by_person(subject.id)
        if subject_profile is None:
            return InstanceResolution(
                state=InstanceReadiness.profile_missing,
                identity=identity,
                subject_person=subject,
            )
        return InstanceResolution(
            state=InstanceReadiness.profile_inactive,
            identity=identity,
            subject_person=subject,
            profile=subject_profile,
        )

    async def bind(self, subject_person_id: uuid.UUID) -> InstanceIdentity:
        if await self._persons.get(subject_person_id) is None:
            raise SubjectPersonNotFoundError(
                f"Person {subject_person_id} does not exist"
            )
        if await self._identities.get_identity() is not None:
            raise InstanceAlreadyBoundError(
                "The instance is already bound to a subject person"
            )
        return await self._identities.create_once(subject_person_id)


def _identity_is_well_formed(identity: InstanceIdentity) -> bool:
    return (
        identity.singleton_key == 1
        and isinstance(identity.instance_id, uuid.UUID)
        and isinstance(identity.subject_person_id, uuid.UUID)
    )
