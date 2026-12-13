"""Minimal, dialect-neutral representation of one relational hop.

B1 exposes reusable read primitives, not a conversational feature. Every
primitive returns :class:`Connection` values so a future consumer (B2) can work
with one shape regardless of where the connection came from. The shape is
deliberately small:

- ``origin_person_id`` / ``target_person_id``: the two people involved;
- ``kind``: which stored entity produced the hop (relationship, memory/event
  participant, related fact);
- ``connection_type``: the type oriented from the origin's perspective;
- ``stored_type``: the raw stored type, kept so the original orientation is
  never lost after a semantic inversion;
- ``direction``: whether the origin is the stored ``person_a`` (outgoing) or
  ``person_b`` (incoming);
- ``role``: optional participant role;
- ``state`` / ``state_kind``: the record's own lifecycle/trust state, kept
  separate so a memory or event state is never compared with a fact state;
- ``backing_record_id``: the single stored row this hop points at;
- ``provenance_source_id`` / ``provenance_source_type``: available evidence,
  ``None`` when the stored row has no source;
- ``sensitivity_level``: the stored sensitivity when the record has one;
  ``None`` means *unclassified*, never "low".

The representation does not duplicate the ORM models. It is a projection built
from the existing rows and is read-only by design.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from app.domain.enums import SensitivityLevel


class ConnectionKind(str, Enum):
    """The stored entity family that produced a connection."""

    relationship = "relationship"
    memory_participant = "memory_participant"
    event_participant = "event_participant"
    related_fact = "related_fact"


class ConnectionStateKind(str, Enum):
    """Which state machine a connection's ``state`` belongs to.

    Keeping the kind next to the value prevents accidental comparisons between
    unrelated enumerations (for example, treating a consolidated memory as a
    verified fact).
    """

    relationship = "relationship"
    memory = "memory"
    event = "event"
    fact = "fact"


class ConnectionDirection(str, Enum):
    """Orientation of a connection relative to its origin person.

    ``outgoing`` means the origin is the stored ``person_a`` for a relationship
    (or the subject for a related fact) and the stored type describes it
    directly. ``incoming`` means the origin is the stored ``person_b`` and the
    type was semantically inverted (for example ``child_of`` -> ``parent_of``).
    Participant hops always originate at the anchor person and are
    ``outgoing``.
    """

    outgoing = "outgoing"
    incoming = "incoming"


@dataclass(frozen=True, slots=True)
class Connection:
    """One read-only, single-hop connection between two people."""

    origin_person_id: uuid.UUID
    target_person_id: uuid.UUID
    kind: ConnectionKind
    connection_type: str
    stored_type: str | None
    direction: ConnectionDirection
    role: str | None
    state: str
    state_kind: ConnectionStateKind
    backing_record_id: uuid.UUID
    provenance_source_id: uuid.UUID | None
    provenance_source_type: str | None
    sensitivity_level: SensitivityLevel | None

    @property
    def identity(self) -> tuple[object, ...]:
        """Stable key used to deduplicate connections within one call.

        Two projections are the same connection when they share the origin,
        target, kind, oriented type, direction, role and backing record. The
        state and provenance are properties of that backing record, so the
        record id already identifies them.
        """
        return (
            self.origin_person_id,
            self.target_person_id,
            self.kind,
            self.connection_type,
            self.stored_type,
            self.direction,
            self.role,
            self.backing_record_id,
        )


def dedupe_connections(connections: Iterable[Connection]) -> list[Connection]:
    """Return connections in first-seen order, dropping repeated identities.

    The primitive queries already deduplicate input ids, but the same person can
    appear in several caller inputs and a relationship row can project to two
    origins. This keeps every distinct hop exactly once and is stable.
    """
    seen: set[tuple[object, ...]] = set()
    unique: list[Connection] = []
    for connection in connections:
        key = connection.identity
        if key in seen:
            continue
        seen.add(key)
        unique.append(connection)
    return unique


def group_connections_by_origin(
    connections: Iterable[Connection],
) -> dict[uuid.UUID, list[Connection]]:
    """Group connections under their origin person, preserving input order."""
    grouped: dict[uuid.UUID, list[Connection]] = {}
    for connection in connections:
        grouped.setdefault(connection.origin_person_id, []).append(connection)
    return grouped


__all__ = [
    "Connection",
    "ConnectionDirection",
    "ConnectionKind",
    "ConnectionStateKind",
    "dedupe_connections",
    "group_connections_by_origin",
]
