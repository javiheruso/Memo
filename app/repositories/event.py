import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from app.domain.enums import EventStatus, SensitivityLevel
from app.models import Event, EventPerson
from app.repositories.base import SQLRepository
from app.schemas.event import EventCreate


class EventRepository(SQLRepository[Event]):
    model = Event
    load_options = (
        selectinload(Event.people).selectinload(EventPerson.person),
        joinedload(Event.source),
    )

    async def create(self, data: EventCreate) -> Event:
        return await self._create(
            lambda: Event(
                title=data.title,
                description=data.description,
                start_at=data.start_at,
                end_at=data.end_at,
                status=data.status,
                sensitivity_level=data.sensitivity_level,
                source_id=data.source_id,
                people=[
                    EventPerson(person_id=person.person_id, role=person.role)
                    for person in data.people
                ],
            )
        )

    async def set_sensitivity_level(
        self,
        event_id: uuid.UUID,
        sensitivity_level: SensitivityLevel | None,
    ) -> Event | None:
        """Update only the sensitivity classification of an event.

        This is the internal modification primitive; no HTTP endpoint calls it.
        ``sensitivity_level`` is a required positional argument: omitting it is
        a ``TypeError``, while passing ``None`` is the explicit *revoke* that
        stores ``NULL`` (unclassified).

        Every other attribute — title, description, start/end, status, source,
        people links, row identity and ``created_at`` — is preserved.
        ``updated_at`` is the single exception: its ``onupdate`` refreshes it on
        every write. Returns ``None`` when the id does not exist.
        """
        event = await self.get(event_id)
        if event is None:
            return None
        event.sensitivity_level = sensitivity_level
        await self._session.commit()
        return await self.get(event_id)

    async def for_person(self, person_id: uuid.UUID) -> list[Event]:
        stmt = (
            select(Event)
            .join(EventPerson, EventPerson.event_id == Event.id)
            .where(EventPerson.person_id == person_id)
            .options(*self.load_options)
            .order_by(Event.start_at)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())

    async def upcoming_for_person(
        self, person_id: uuid.UUID, *, now: datetime | None = None
    ) -> list[Event]:
        moment = now or datetime.now(UTC)
        stmt = (
            select(Event)
            .join(EventPerson, EventPerson.event_id == Event.id)
            .where(
                EventPerson.person_id == person_id,
                Event.start_at >= moment,
                Event.status.in_([EventStatus.planned, EventStatus.confirmed]),
            )
            .options(*self.load_options)
            .order_by(Event.start_at)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())
