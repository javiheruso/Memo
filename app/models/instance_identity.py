"""Persistent, database-local identity of one Memo instance.

One deployment database serves exactly one assisted person. The singleton row
anchors that relationship so a binding cannot be silently replaced or have
multiple competing values: a fixed singleton primary key plus a check
constraint make the single-row invariant effective on SQLite and PostgreSQL.
The row stores no secrets, credentials or connection URLs.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Integer,
    Uuid,
    event,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime

INSTANCE_IDENTITY_SINGLETON_KEY = 1


class InstanceIdentityImmutableError(ValueError):
    """Raised when code attempts to update or delete the identity row."""


class InstanceIdentity(Base):
    __tablename__ = "instance_identity"
    __table_args__ = (
        CheckConstraint(
            "singleton_key = 1",
            name="singleton_key_is_one",
        ),
    )

    singleton_key: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=False,
        default=INSTANCE_IDENTITY_SINGLETON_KEY,
    )
    instance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        unique=True,
        nullable=False,
        default=uuid.uuid4,
    )
    subject_person_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("persons.id"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=func.now()
    )


@event.listens_for(InstanceIdentity, "before_update")
def _reject_instance_identity_update(mapper, connection, target) -> None:
    raise InstanceIdentityImmutableError("InstanceIdentity rows are immutable")


@event.listens_for(InstanceIdentity, "before_delete")
def _reject_instance_identity_delete(mapper, connection, target) -> None:
    raise InstanceIdentityImmutableError("InstanceIdentity rows are immutable")
