"""Pure data types shared by the isolated retrieval experiment."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.enums import MemoryStatus, SensitivityLevel
from app.embeddings.memory_text import memory_search_text
from app.policies.sensitive_topics import SensitiveTopic

# Stable namespace so a fixture id maps to a deterministic UUID without a DB.
_MEMORY_NAMESPACE = uuid.UUID("5d1c9f0b-3f91-4a4d-9b2e-0f6b7a8c9d10")


@dataclass(frozen=True)
class MemoryRecord:
    id: str
    title: str
    narrative: str
    memory_status: MemoryStatus
    sensitivity_level: SensitivityLevel
    topic_markers: tuple[str, ...]
    provenance: dict[str, str]
    people: tuple[str, ...] = ()
    approx_period_text: str | None = None
    place_text: str | None = None

    @property
    def search_text(self) -> str:
        """Exactly the text format used by production semantic retrieval."""
        return memory_search_text(title=self.title, narrative=self.narrative)

    @property
    def entity_id(self) -> uuid.UUID:
        return uuid.uuid5(_MEMORY_NAMESPACE, self.id)


@dataclass(frozen=True)
class QueryRecord:
    id: str
    split: str
    category: str
    text: str
    expected_relevant_ids: tuple[str, ...]
    no_target: bool
    note: str = ""


@dataclass(frozen=True)
class ProfileRecord:
    profile_id: str
    display_name: str
    sensitive_topics: tuple[SensitiveTopic, ...]
    positive_topics: tuple[str, ...]
    is_fictional: bool


@dataclass(frozen=True)
class FixtureBundle:
    memories: tuple[MemoryRecord, ...]
    queries: tuple[QueryRecord, ...]
    profile: ProfileRecord
    labels_locked_before_scoring: bool
    fictional: bool

    @property
    def memories_by_id(self) -> dict[str, MemoryRecord]:
        return {memory.id: memory for memory in self.memories}
