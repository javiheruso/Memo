"""Read-only admin queries for pending sensitivity and memory candidates.

Only nullable-sensitivity entities are included in the pending queue
(``relationship``, ``fact``, ``event``, ``media``); ``memory`` keeps its
non-nullable sensitivity contract and is never part of pending classification.

All listings use a deterministic ``(created_at, kind, id)`` order when multiple
kinds are combined (per-kind listings use ``(created_at, id)``), so limit/offset
pagination and totals are stable across requests.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.domain.enums import MemoryStatus
from app.models import Event, Fact, Media, Memory, Relationship
from app.repositories.relationship import RelationshipRepository
from app.schemas.admin_sensitivity import (
    PendingSensitivityTotals,
    SensitivityKind,
)

_MODEL_BY_KIND = {
    SensitivityKind.relationship: Relationship,
    SensitivityKind.fact: Fact,
    SensitivityKind.event: Event,
    SensitivityKind.media: Media,
}

_LOAD_OPTIONS_BY_KIND = {
    SensitivityKind.relationship: RelationshipRepository.load_options,
    SensitivityKind.fact: (),
    SensitivityKind.event: (),
    SensitivityKind.media: (),
}

_KIND_ORDER = (
    SensitivityKind.relationship,
    SensitivityKind.fact,
    SensitivityKind.event,
    SensitivityKind.media,
)


class AdminSensitivityRepository:
    def __init__(self, session) -> None:
        self._session = session

    @staticmethod
    def _apply_state_filter(stmt, model, state: str | None):
        if state == "pending":
            return stmt.where(model.sensitivity_level.is_(None))
        if state == "classified":
            return stmt.where(model.sensitivity_level.is_not(None))
        return stmt

    async def count_entities(
        self, kind: SensitivityKind, *, state: str | None = None
    ) -> int:
        model = _MODEL_BY_KIND[kind]
        stmt = select(func.count()).select_from(model)
        stmt = self._apply_state_filter(stmt, model, state)
        return int((await self._session.execute(stmt)).scalar_one())

    async def count_pending(self, kind: SensitivityKind) -> int:
        return await self.count_entities(kind, state="pending")

    async def pending_counts(self) -> PendingSensitivityTotals:
        counts = {kind.value: await self.count_pending(kind) for kind in _KIND_ORDER}
        return PendingSensitivityTotals(
            **counts,
            total=sum(counts.values()),
        )

    async def _list_kind(
        self,
        kind: SensitivityKind,
        *,
        limit: int,
        offset: int,
        state: str | None = "pending",
    ) -> list:
        model = _MODEL_BY_KIND[kind]
        stmt = select(model).options(*_LOAD_OPTIONS_BY_KIND[kind])
        stmt = self._apply_state_filter(stmt, model, state)
        stmt = stmt.order_by(model.created_at, model.id).limit(limit).offset(offset)
        result = await self._session.execute(stmt)
        return list(result.scalars())

    async def list_entities(
        self,
        kind: SensitivityKind | None,
        *,
        limit: int,
        offset: int,
        state: str | None = None,
    ) -> list[tuple[SensitivityKind, object]]:
        if kind is not None:
            rows = await self._list_kind(kind, limit=limit, offset=offset, state=state)
            return [(kind, row) for row in rows]

        fetch_limit = offset + limit
        combined: list[tuple[SensitivityKind, object]] = []
        for candidate_kind in _KIND_ORDER:
            rows = await self._list_kind(
                candidate_kind,
                limit=fetch_limit,
                offset=0,
                state=state,
            )
            combined.extend((candidate_kind, row) for row in rows)
        combined.sort(
            key=lambda pair: (
                pair[1].created_at,
                pair[0].value,
                str(pair[1].id),
            )
        )
        return combined[offset : offset + limit]

    async def list_pending(
        self,
        kind: SensitivityKind | None,
        *,
        limit: int,
        offset: int,
    ) -> list[tuple[SensitivityKind, object]]:
        return await self.list_entities(
            kind, limit=limit, offset=offset, state="pending"
        )

    async def get_many(
        self, kind: SensitivityKind, ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, object]:
        if not ids:
            return {}
        model = _MODEL_BY_KIND[kind]
        stmt = (
            select(model).where(model.id.in_(ids)).options(*_LOAD_OPTIONS_BY_KIND[kind])
        )
        rows = (await self._session.execute(stmt)).scalars()
        return {row.id: row for row in rows}

    async def count_memory_candidates(self) -> int:
        stmt = (
            select(func.count())
            .select_from(Memory)
            .where(Memory.memory_status == MemoryStatus.candidate)
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def list_memory_candidates(self, *, limit: int, offset: int) -> list[Memory]:
        stmt = (
            select(Memory)
            .where(Memory.memory_status == MemoryStatus.candidate)
            .options(selectinload(Memory.people))
            .order_by(Memory.created_at, Memory.id)
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())
