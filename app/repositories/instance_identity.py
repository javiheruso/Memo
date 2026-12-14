"""Create-once persistence for the instance identity singleton."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.instance_identity import (
    INSTANCE_IDENTITY_SINGLETON_KEY,
    InstanceIdentity,
)
from app.repositories.base import SQLRepository


class InstanceAlreadyBoundError(Exception):
    """Raised when the instance already has a subject binding."""


class InstanceIdentityRepository(SQLRepository[InstanceIdentity]):
    model = InstanceIdentity

    async def get_identity(self) -> InstanceIdentity | None:
        stmt = select(InstanceIdentity).where(
            InstanceIdentity.singleton_key == INSTANCE_IDENTITY_SINGLETON_KEY
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create_once(
        self, subject_person_id: uuid.UUID, *, commit: bool = True
    ) -> InstanceIdentity:
        """Insert the only identity row, or report that the instance is bound.

        The database constraints are the source of truth under a race. Each
        insert runs inside a savepoint so an ``IntegrityError`` rolled back by
        the database leaves the caller's session usable, and the losing
        transaction is translated into :class:`InstanceAlreadyBoundError`
        instead of overwriting or updating the winning row.

        ``commit=False`` leaves the insert in the caller's transaction so a
        higher-level workflow (onboarding activation) can bind atomically with
        its own writes and roll the binding back on any later failure.
        """
        identity = InstanceIdentity(
            singleton_key=INSTANCE_IDENTITY_SINGLETON_KEY,
            instance_id=uuid.uuid4(),
            subject_person_id=subject_person_id,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(identity)
                await self._session.flush()
        except IntegrityError as exc:
            raise InstanceAlreadyBoundError(
                "The instance is already bound to a subject person"
            ) from exc
        if commit:
            await self._session.commit()
            await self._session.refresh(identity)
        return identity
