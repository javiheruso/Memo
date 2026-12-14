"""Schemas for the authenticated admin sensitivity surface (S4.2).

Pagination, pending counts and batch evaluation are deterministic previews.
The batch evaluation schema only describes a read-only preview: no schema or
service exposes a batch writer in this slice.
"""

import uuid
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.enums import SensitivityLevel


class SensitivityKind(str, Enum):
    relationship = "relationship"
    fact = "fact"
    event = "event"
    media = "media"


_KIND_ALIASES: dict[str, SensitivityKind] = {
    "relationship": SensitivityKind.relationship,
    "relationships": SensitivityKind.relationship,
    "fact": SensitivityKind.fact,
    "facts": SensitivityKind.fact,
    "event": SensitivityKind.event,
    "events": SensitivityKind.event,
    "media": SensitivityKind.media,
}


def normalize_sensitivity_kind(value: str | SensitivityKind) -> SensitivityKind:
    """Return the canonical kind, accepting singular and plural lowercase forms."""
    if isinstance(value, SensitivityKind):
        return value
    key = str(value).strip().lower()
    kind = _KIND_ALIASES.get(key)
    if kind is None:
        raise ValueError(
            "kind must be one of: relationship, fact, event, media "
            "(or their plural forms)"
        )
    return kind


def _parse_kind(value):
    if value is None:
        return None
    return normalize_sensitivity_kind(value)


class PendingSensitivityItem(BaseModel):
    kind: SensitivityKind
    id: uuid.UUID
    created_at: datetime | None
    sensitivity_level: SensitivityLevel | None
    summary: str


class PendingSensitivityTotals(BaseModel):
    relationship: int = 0
    fact: int = 0
    event: int = 0
    media: int = 0
    total: int = 0


class PendingSensitivityList(BaseModel):
    items: list[PendingSensitivityItem]
    kind: SensitivityKind | None
    limit: int
    offset: int
    total: int
    totals: PendingSensitivityTotals


class SensitivityEvaluationItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: SensitivityKind
    id: uuid.UUID
    sensitivity_level: SensitivityLevel | None

    _normalize_kind = field_validator("kind", mode="before")(_parse_kind)


class SensitivityBatchEvaluateRequest(BaseModel):
    """Preview an explicit sensitivity change without writing anything.

    Two strict shapes are accepted:

    - flat batch: ``{"kind": ..., "ids": [...], "sensitivity_level": ...}``;
    - per-item list: ``{"items": [{"kind": ..., "id": ..., "sensitivity_level": ...}]}``.

    In both shapes ``sensitivity_level`` is required but nullable: omitting it
    is a validation error, while explicit ``null`` previews a revocation.
    Extra fields are rejected.
    """

    model_config = ConfigDict(extra="forbid")

    kind: SensitivityKind | None = None
    ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    sensitivity_level: SensitivityLevel | None = None
    items: list[SensitivityEvaluationItemRequest] | None = Field(
        default=None, min_length=1, max_length=100
    )

    _normalize_kind = field_validator("kind", mode="before")(_parse_kind)

    @model_validator(mode="after")
    def _validate_shape(self) -> "SensitivityBatchEvaluateRequest":
        flat_fields = {"kind", "ids", "sensitivity_level"}
        flat_given = bool(flat_fields.intersection(self.model_fields_set))
        items_given = self.items is not None
        if flat_given and items_given:
            raise ValueError("use either kind/ids/sensitivity_level or items, not both")
        if items_given:
            return self
        if self.kind is None:
            raise ValueError("kind is required")
        if self.ids is None or not self.ids:
            raise ValueError("ids must contain at least one id")
        if "sensitivity_level" not in self.model_fields_set:
            raise ValueError("sensitivity_level is required")
        return self

    def expanded_items(self) -> list[SensitivityEvaluationItemRequest]:
        if self.items is not None:
            return list(self.items)
        assert self.kind is not None
        assert self.ids is not None
        return [
            SensitivityEvaluationItemRequest(
                kind=self.kind,
                id=entity_id,
                sensitivity_level=self.sensitivity_level,
            )
            for entity_id in self.ids
        ]


class SensitivityEvaluationPreviewItem(BaseModel):
    kind: SensitivityKind
    id: uuid.UUID
    current_sensitivity_level: SensitivityLevel | None
    proposed_sensitivity_level: SensitivityLevel | None
    would_change: bool
    applied: bool = False


class SensitivityEvaluationPreview(BaseModel):
    """Read-only preview for a batch; ``applied`` is always ``False``."""

    items: list[SensitivityEvaluationPreviewItem]
    total: int
    would_change: int
    applied: bool = False
