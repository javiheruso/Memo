import uuid

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.domain.enums import FactStatus, SensitivityLevel
from app.models import Fact
from app.repositories.base import SQLRepository
from app.schemas.fact import FactCreate


class FactRepository(SQLRepository[Fact]):
    model = Fact
    load_options = (joinedload(Fact.source), joinedload(Fact.related_person))

    async def create(
        self,
        data: FactCreate,
        *,
        entity_id: uuid.UUID | None = None,
        commit: bool = True,
    ) -> Fact:
        id_kwargs = {"id": entity_id} if entity_id is not None else {}
        return await self._create(
            lambda: Fact(
                **id_kwargs,
                subject_person_id=data.subject_person_id,
                fact_type=data.fact_type,
                value_text=data.value_text,
                value_date=data.value_date,
                value_number=data.value_number,
                related_person_id=data.related_person_id,
                place_text=data.place_text,
                valid_from=data.valid_from,
                valid_to=data.valid_to,
                status=data.status,
                sensitivity_level=data.sensitivity_level,
                source_id=data.source_id,
                notes=data.notes,
            ),
            commit=commit,
        )

    async def set_sensitivity_level(
        self,
        fact_id: uuid.UUID,
        sensitivity_level: SensitivityLevel | None,
    ) -> Fact | None:
        """Update only the sensitivity classification of a fact.

        This is the internal modification primitive; no HTTP endpoint calls it.

        ``sensitivity_level`` is a required positional argument on purpose: the
        caller must choose a value explicitly. Passing ``None`` is an explicit
        *revoke* that stores ``NULL`` (unclassified); it is never inferred from
        an omitted argument. Omitting the argument is a ``TypeError``, not a
        silent write, which mirrors the required-but-nullable update schema.

        Every other domain attribute — trust status, fact type, value columns,
        subject/related person, place, validity dates, provenance
        (``source_id``), notes and ``created_at`` — is preserved. ``updated_at``
        is the single exception: its ``onupdate`` refreshes it on every write.
        Returns ``None`` when the id does not exist.
        """
        fact = await self.get(fact_id)
        if fact is None:
            return None
        fact.sensitivity_level = sensitivity_level
        await self._session.commit()
        return await self.get(fact_id)

    async def for_subject_person(self, person_id: uuid.UUID) -> list[Fact]:
        """Facts about one person that may still reach an answer.

        Rejected facts are excluded at the query boundary so they never enter
        retrieval, context building, or a response. Pending facts are left in
        place for the context layer to withhold and report explicitly.
        """
        stmt = (
            select(Fact)
            .where(
                Fact.subject_person_id == person_id,
                Fact.status != FactStatus.rejected,
            )
            .options(joinedload(Fact.source), joinedload(Fact.related_person))
            .order_by(Fact.created_at)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())

    async def list_verified(self) -> list[Fact]:
        """All verified facts, the only authority a contradiction signal may
        reference. Lower-status facts (probable/pending/rejected) are not
        authoritative and are never compared against claims."""
        stmt = (
            select(Fact)
            .where(Fact.status == FactStatus.verified)
            .order_by(Fact.created_at, Fact.id)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())
