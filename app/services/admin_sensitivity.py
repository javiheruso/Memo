"""Admin sensitivity orchestration: pending reads, dispatch and previews.

Individual sensitivity writes dispatch through the existing repository
``set_sensitivity_level`` primitives. Batch evaluation is strictly read-only:
it returns a preview for explicit ids/kind/sensitivity and never mutates or
commits anything. A batch writer is intentionally postponed.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import SensitivityLevel
from app.models import Event, Fact, Media, Memory, Relationship
from app.repositories.admin_sensitivity import AdminSensitivityRepository
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.media import MediaRepository
from app.repositories.relationship import RelationshipRepository
from app.schemas.admin_sensitivity import (
    PendingSensitivityItem,
    PendingSensitivityList,
    SensitivityBatchEvaluateRequest,
    SensitivityEvaluationPreview,
    SensitivityEvaluationPreviewItem,
    SensitivityKind,
    normalize_sensitivity_kind,
)


class AdminSensitivityError(Exception):
    """Base error for the admin sensitivity service."""


class InvalidSensitivityKindError(AdminSensitivityError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class UnknownSensitivityEntityError(AdminSensitivityError):
    def __init__(self, kind: SensitivityKind, entity_id: uuid.UUID) -> None:
        self.kind = kind
        self.entity_id = entity_id
        super().__init__(f"{kind.value} not found: {entity_id}")


def _normalize_kind(value: str | SensitivityKind | None) -> SensitivityKind | None:
    if value is None:
        return None
    try:
        return normalize_sensitivity_kind(value)
    except ValueError as exc:
        raise InvalidSensitivityKindError(str(exc)) from exc


def _summary(kind: SensitivityKind, row: object) -> str:
    if kind is SensitivityKind.relationship and isinstance(row, Relationship):
        return (
            f"{row.person_a.display_name} → {row.person_b.display_name} "
            f"({row.relationship_type.value})"
        )
    if kind is SensitivityKind.fact and isinstance(row, Fact):
        value = (
            row.value_text
            or row.place_text
            or (row.value_date.isoformat() if row.value_date else None)
            or (str(row.value_number) if row.value_number is not None else None)
            or "—"
        )
        return f"{row.fact_type}: {value}"
    if kind is SensitivityKind.event and isinstance(row, Event):
        return f"{row.title} ({row.status.value})"
    if kind is SensitivityKind.media and isinstance(row, Media):
        return f"{row.media_type}: {row.title or row.storage_path}"
    return str(row)


class AdminSensitivityService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repo = AdminSensitivityRepository(session)

    async def list_pending(
        self,
        *,
        kind: str | SensitivityKind | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> PendingSensitivityList:
        normalized = _normalize_kind(kind)
        totals = await self._repo.pending_counts()
        total = (
            totals.total if normalized is None else getattr(totals, normalized.value)
        )
        rows = await self._repo.list_pending(normalized, limit=limit, offset=offset)
        items = [
            PendingSensitivityItem(
                kind=row_kind,
                id=row.id,
                created_at=row.created_at,
                sensitivity_level=row.sensitivity_level,
                summary=_summary(row_kind, row),
            )
            for row_kind, row in rows
        ]
        return PendingSensitivityList(
            items=items,
            kind=normalized,
            limit=limit,
            offset=offset,
            total=total,
            totals=totals,
        )

    async def list_classification_items(
        self,
        *,
        kind: str | SensitivityKind | None = None,
        state: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[PendingSensitivityItem], int]:
        """List entities for the admin UI across pending and classified states."""
        normalized = _normalize_kind(kind)
        if normalized is not None:
            total = await self._repo.count_entities(normalized, state=state)
        else:
            total = sum(
                [
                    await self._repo.count_entities(candidate, state=state)
                    for candidate in SensitivityKind
                ]
            )
        rows = await self._repo.list_entities(
            normalized, limit=limit, offset=offset, state=state
        )
        items = [
            PendingSensitivityItem(
                kind=row_kind,
                id=row.id,
                created_at=row.created_at,
                sensitivity_level=row.sensitivity_level,
                summary=_summary(row_kind, row),
            )
            for row_kind, row in rows
        ]
        return items, total

    async def update_sensitivity(
        self,
        kind: str | SensitivityKind,
        entity_id: uuid.UUID,
        sensitivity_level: SensitivityLevel | None,
    ) -> Relationship | Fact | Event | Media | None:
        normalized = _normalize_kind(kind)
        assert normalized is not None
        repositories = {
            SensitivityKind.relationship: RelationshipRepository,
            SensitivityKind.fact: FactRepository,
            SensitivityKind.event: EventRepository,
            SensitivityKind.media: MediaRepository,
        }
        repository = repositories[normalized](self._session)
        return await repository.set_sensitivity_level(entity_id, sensitivity_level)

    async def evaluate_batch(
        self, request: SensitivityBatchEvaluateRequest
    ) -> SensitivityEvaluationPreview:
        entries = request.expanded_items()
        grouped: dict[SensitivityKind, list[uuid.UUID]] = {}
        for entry in entries:
            grouped.setdefault(entry.kind, []).append(entry.id)

        rows_by_kind: dict[SensitivityKind, dict[uuid.UUID, object]] = {}
        for kind, ids in grouped.items():
            rows_by_kind[kind] = await self._repo.get_many(kind, ids)

        preview_items: list[SensitivityEvaluationPreviewItem] = []
        for entry in entries:
            row = rows_by_kind.get(entry.kind, {}).get(entry.id)
            if row is None:
                raise UnknownSensitivityEntityError(entry.kind, entry.id)
            current = row.sensitivity_level
            preview_items.append(
                SensitivityEvaluationPreviewItem(
                    kind=entry.kind,
                    id=entry.id,
                    current_sensitivity_level=current,
                    proposed_sensitivity_level=entry.sensitivity_level,
                    would_change=current != entry.sensitivity_level,
                    applied=False,
                )
            )
        return SensitivityEvaluationPreview(
            items=preview_items,
            total=len(preview_items),
            would_change=sum(1 for item in preview_items if item.would_change),
            applied=False,
        )

    async def list_memory_candidates(
        self, *, limit: int = 50, offset: int = 0
    ) -> tuple[list[Memory], int]:
        total = await self._repo.count_memory_candidates()
        rows = await self._repo.list_memory_candidates(limit=limit, offset=offset)
        return rows, total
