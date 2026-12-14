"""Grouped, read-only relational access primitives (B1).

This module is the single owner of relational *reads*. It never writes, never
resolves names or aliases, never routes intents and never expands recursively.
Callers pass explicit person ids that their own layer already authorized; the
reader returns one typed hop for those anchors.

Relationships, relational facts and events now carry a nullable
``sensitivity_level``. A stored ``NULL`` is *unclassified* and is never coerced
to ``low``. The reader propagates the stored level onto every projected
:class:`Connection` and can filter it in SQL before ``limit``; unclassified rows
are only included on an explicit request.

All queries are plain SQLAlchemy ``select`` statements built from the existing
models, so they run unchanged on SQLite (tests) and PostgreSQL. The only
policy code reused is :mod:`app.policies.trust`, which stays untouched.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.domain.enums import (
    EventStatus,
    FactStatus,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    invert_relationship_type,
)
from app.models import (
    Event,
    EventPerson,
    Fact,
    Memory,
    MemoryPerson,
    Relationship,
    Source,
)
from app.policies.trust import (
    is_answerable_fact_status,
    is_answerable_relationship_status,
    sensitivity_levels_at_or_below,
)
from app.relational.connections import (
    Connection,
    ConnectionDirection,
    ConnectionKind,
    ConnectionStateKind,
    dedupe_connections,
)

# Fact types that carry participant/relational semantics. A fact is treated as
# a connection only when it also has a non-null ``related_person_id``. Callers
# may pass an explicit set to narrow or widen this without changing the model.
#
# ``other`` is deliberately excluded: it carries no falsifiable personal
# meaning and is only available through an explicit audit ``fact_types`` set.
DEFAULT_RELATIONAL_FACT_TYPES: frozenset[str] = frozenset(
    {
        relationship_type.value
        for relationship_type in RelationshipType
        if relationship_type is not RelationshipType.other
    }
    | {
        "guardian_of",
        "caregiver_of",
        "related_to",
        "relationship",
        "married_to",
        "divorced_from",
        "cousin_of",
        "aunt_of",
        "uncle_of",
        "niece_of",
        "nephew_of",
    }
)

_PARTICIPANT_CONNECTION_TYPE = "participant"


def _answerable_relationship_statuses() -> tuple[RelationshipStatus, ...]:
    return tuple(
        status
        for status in RelationshipStatus
        if is_answerable_relationship_status(status)
    )


def _answerable_fact_statuses() -> tuple[FactStatus, ...]:
    return tuple(status for status in FactStatus if is_answerable_fact_status(status))


def _unique_person_ids(person_ids: Iterable[uuid.UUID]) -> tuple[uuid.UUID, ...]:
    """Deduplicate ids while preserving caller order."""
    seen: set[uuid.UUID] = set()
    ordered: list[uuid.UUID] = []
    for person_id in person_ids:
        if person_id in seen:
            continue
        seen.add(person_id)
        ordered.append(person_id)
    return tuple(ordered)


def _source_type(value) -> str | None:
    return value.value if value is not None else None


@dataclass(frozen=True, slots=True)
class RelationalReader:
    """Read-only, single-hop access to the stored relational graph.

    The reader is intentionally stateless apart from the session. One instance
    per request/session is enough; it holds no cache and performs no writes.
    """

    session: AsyncSession

    async def relationships_for_persons(
        self,
        person_ids: Iterable[uuid.UUID],
        *,
        include_statuses: Collection[RelationshipStatus] | None = None,
        relationship_types: Collection[RelationshipType | str] | None = None,
        sensitivity_levels: Collection[SensitivityLevel] | None = None,
        include_unclassified: bool = False,
        target_person_ids: Collection[uuid.UUID] | None = None,
        limit: int | None = None,
    ) -> list[Connection]:
        """Relationships touching the given people, oriented per origin.

        By default only answerable statuses (``verified``/``probable``) are
        returned, matching the trust policy. Passing ``include_statuses`` is an
        explicit audit scope; the stored state is always preserved, never
        re-labelled. ``relationship_types`` is an optional typed filter applied
        in SQL **before** ``limit`` so irrelevant rows never consume a slot.
        ``target_person_ids`` is an optional caller-authorized endpoint filter,
        also applied before ``limit``; ``None`` means no target restriction.

        ``sensitivity_levels`` is an optional allowlist of classified levels,
        also applied in SQL **before** ``limit``. A row with stored ``NULL``
        sensitivity is *unclassified*, never ``low``: it is excluded unless
        ``include_unclassified`` is explicitly ``True``. When
        ``sensitivity_levels`` is ``None`` no level restriction is applied and
        unclassified rows are returned as-is. Each ``Connection`` carries the
        stored level (or ``None``) in ``sensitivity_level``.

        Each stored row can project to two connections when both endpoints are
        requested: outgoing for ``person_a`` and incoming for ``person_b``. The
        incoming type is semantically inverted (``child_of`` -> ``parent_of``)
        while ``stored_type`` keeps the raw value.
        """
        ids = _unique_person_ids(person_ids)
        if not ids:
            return []
        statuses = (
            tuple(include_statuses)
            if include_statuses is not None
            else _answerable_relationship_statuses()
        )
        if not statuses:
            return []
        if relationship_types is not None:
            # The filter is expressed in *oriented* terms. A stored row can
            # project to its inverse when the anchor is ``person_b``, so the SQL
            # filter must include both the requested types and their inverses;
            # the caller re-checks the oriented ``connection_type`` afterwards.
            stored_types: set[RelationshipType] = set()
            for value in relationship_types:
                relationship_type = (
                    RelationshipType(value) if isinstance(value, str) else value
                )
                stored_types.add(relationship_type)
                stored_types.add(invert_relationship_type(relationship_type))
            types = tuple(stored_types)
            if not types:
                return []
        else:
            types = None

        stmt = (
            select(
                Relationship.id,
                Relationship.person_a_id,
                Relationship.person_b_id,
                Relationship.relationship_type,
                Relationship.status,
                Relationship.sensitivity_level,
                Relationship.source_id,
                Source.source_type,
            )
            .outerjoin(Source, Source.id == Relationship.source_id)
            .where(
                or_(
                    Relationship.person_a_id.in_(ids),
                    Relationship.person_b_id.in_(ids),
                ),
                Relationship.status.in_(statuses),
            )
            .order_by(Relationship.created_at, Relationship.id)
        )
        if types is not None:
            stmt = stmt.where(Relationship.relationship_type.in_(types))
        if sensitivity_levels is not None:
            allowed_levels = tuple(sensitivity_levels)
            level_predicate = Relationship.sensitivity_level.in_(allowed_levels)
            if include_unclassified:
                level_predicate = or_(
                    level_predicate,
                    Relationship.sensitivity_level.is_(None),
                )
            # Applied before ``limit`` so excluded rows never consume a slot.
            stmt = stmt.where(level_predicate)
        if target_person_ids is not None:
            targets = _unique_person_ids(target_person_ids)
            if not targets:
                return []
            # Only keep rows where the *other* endpoint is authorized too.
            stmt = stmt.where(
                or_(
                    and_(
                        Relationship.person_a_id.in_(ids),
                        Relationship.person_b_id.in_(targets),
                    ),
                    and_(
                        Relationship.person_b_id.in_(ids),
                        Relationship.person_a_id.in_(targets),
                    ),
                )
            )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self.session.execute(stmt)).all()

        id_set = set(ids)
        connections: list[Connection] = []
        for row in rows:
            stored_type = row.relationship_type
            provenance = _source_type(row.source_type)
            if row.person_a_id in id_set:
                connections.append(
                    Connection(
                        origin_person_id=row.person_a_id,
                        target_person_id=row.person_b_id,
                        kind=ConnectionKind.relationship,
                        connection_type=stored_type.value,
                        stored_type=stored_type.value,
                        direction=ConnectionDirection.outgoing,
                        role=None,
                        state=row.status.value,
                        state_kind=ConnectionStateKind.relationship,
                        backing_record_id=row.id,
                        provenance_source_id=row.source_id,
                        provenance_source_type=provenance,
                        sensitivity_level=row.sensitivity_level,
                    )
                )
            if row.person_b_id in id_set:
                inverted = invert_relationship_type(stored_type)
                connections.append(
                    Connection(
                        origin_person_id=row.person_b_id,
                        target_person_id=row.person_a_id,
                        kind=ConnectionKind.relationship,
                        connection_type=inverted.value,
                        stored_type=stored_type.value,
                        direction=ConnectionDirection.incoming,
                        role=None,
                        state=row.status.value,
                        state_kind=ConnectionStateKind.relationship,
                        backing_record_id=row.id,
                        provenance_source_id=row.source_id,
                        provenance_source_type=provenance,
                        sensitivity_level=row.sensitivity_level,
                    )
                )
        return dedupe_connections(connections)

    async def memory_participants_for_persons(
        self,
        person_ids: Iterable[uuid.UUID],
        *,
        max_sensitivity: SensitivityLevel = SensitivityLevel.low,
        include_memory_statuses: Collection[MemoryStatus] | None = None,
        roles: Collection[str] | None = None,
        target_person_ids: Collection[uuid.UUID] | None = None,
        limit: int | None = None,
    ) -> list[Connection]:
        """Other participants of every memory that includes each anchor.

        Sensitivity is filtered in the SQL query and *before* ``limit``, so a
        protected memory can never consume a slot. The default maximum is
        ``low`` and reuses :func:`app.policies.trust.sensitivity_levels_at_or_below`.
        Memory lifecycle state is preserved as-is; it is never mapped to a fact
        trust state. ``roles`` filters ``MemoryPerson.role`` in SQL before
        ``limit``.
        """
        ids = _unique_person_ids(person_ids)
        if not ids:
            return []
        allowed_levels = sensitivity_levels_at_or_below(max_sensitivity)
        if not allowed_levels:
            return []
        if include_memory_statuses is not None:
            statuses = tuple(include_memory_statuses)
            if not statuses:
                return []
        else:
            statuses = None
        if roles is not None:
            role_filter = frozenset(roles)
            if not role_filter:
                return []
        else:
            role_filter = None
        if target_person_ids is not None:
            target_filter = _unique_person_ids(target_person_ids)
            if not target_filter:
                return []
        else:
            target_filter = None

        anchor = aliased(MemoryPerson)
        other = aliased(MemoryPerson)
        stmt = (
            select(
                anchor.person_id.label("origin_person_id"),
                other.person_id.label("target_person_id"),
                other.role.label("role"),
                Memory.id,
                Memory.memory_status,
                Memory.sensitivity_level,
                Memory.source_id,
                Source.source_type,
            )
            .join(anchor, anchor.memory_id == Memory.id)
            .join(
                other,
                and_(
                    other.memory_id == Memory.id,
                    other.person_id != anchor.person_id,
                ),
            )
            .outerjoin(Source, Source.id == Memory.source_id)
            .where(
                anchor.person_id.in_(ids),
                Memory.sensitivity_level.in_(allowed_levels),
            )
            .order_by(Memory.created_at, Memory.id, other.person_id)
        )
        if statuses is not None:
            stmt = stmt.where(Memory.memory_status.in_(statuses))
        if role_filter is not None:
            stmt = stmt.where(other.role.in_(role_filter))
        if target_filter is not None:
            stmt = stmt.where(other.person_id.in_(target_filter))
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self.session.execute(stmt)).all()

        connections = [
            Connection(
                origin_person_id=row.origin_person_id,
                target_person_id=row.target_person_id,
                kind=ConnectionKind.memory_participant,
                connection_type=_PARTICIPANT_CONNECTION_TYPE,
                stored_type=None,
                direction=ConnectionDirection.outgoing,
                role=row.role,
                state=row.memory_status.value,
                state_kind=ConnectionStateKind.memory,
                backing_record_id=row.id,
                provenance_source_id=row.source_id,
                provenance_source_type=_source_type(row.source_type),
                sensitivity_level=row.sensitivity_level,
            )
            for row in rows
        ]
        return dedupe_connections(connections)

    async def event_participants_for_persons(
        self,
        person_ids: Iterable[uuid.UUID],
        *,
        include_event_statuses: Collection[EventStatus] | None = None,
        sensitivity_levels: Collection[SensitivityLevel] | None = None,
        include_unclassified: bool = False,
        roles: Collection[str] | None = None,
        target_person_ids: Collection[uuid.UUID] | None = None,
        limit: int | None = None,
    ) -> list[Connection]:
        """Other participants of every event that includes each anchor.

        Event lifecycle state is preserved as-is and every ``Connection``
        carries the stored ``Event.sensitivity_level`` (or ``None`` when
        unclassified).

        ``sensitivity_levels`` is an optional allowlist of classified levels,
        applied in SQL **before** ``limit`` so an excluded row never consumes a
        slot. A stored ``NULL`` is *unclassified*, never ``low``: it is excluded
        unless ``include_unclassified`` is explicitly ``True``. When
        ``sensitivity_levels`` is ``None`` no level restriction is applied and
        unclassified rows are returned as-is. ``roles`` filters
        ``EventPerson.role`` in SQL before ``limit``.
        """
        ids = _unique_person_ids(person_ids)
        if not ids:
            return []
        if include_event_statuses is not None:
            statuses = tuple(include_event_statuses)
            if not statuses:
                return []
        else:
            statuses = None
        if roles is not None:
            role_filter = frozenset(roles)
            if not role_filter:
                return []
        else:
            role_filter = None
        if target_person_ids is not None:
            target_filter = _unique_person_ids(target_person_ids)
            if not target_filter:
                return []
        else:
            target_filter = None

        anchor = aliased(EventPerson)
        other = aliased(EventPerson)
        stmt = (
            select(
                anchor.person_id.label("origin_person_id"),
                other.person_id.label("target_person_id"),
                other.role.label("role"),
                Event.id,
                Event.status,
                Event.sensitivity_level,
                Event.source_id,
                Source.source_type,
            )
            .join(anchor, anchor.event_id == Event.id)
            .join(
                other,
                and_(
                    other.event_id == Event.id,
                    other.person_id != anchor.person_id,
                ),
            )
            .outerjoin(Source, Source.id == Event.source_id)
            .where(anchor.person_id.in_(ids))
            .order_by(Event.start_at, Event.id, other.person_id)
        )
        if statuses is not None:
            stmt = stmt.where(Event.status.in_(statuses))
        if sensitivity_levels is not None:
            allowed_levels = tuple(sensitivity_levels)
            level_predicate = Event.sensitivity_level.in_(allowed_levels)
            if include_unclassified:
                level_predicate = or_(
                    level_predicate,
                    Event.sensitivity_level.is_(None),
                )
            # Applied before ``limit`` so excluded rows never consume a slot.
            stmt = stmt.where(level_predicate)
        if role_filter is not None:
            stmt = stmt.where(other.role.in_(role_filter))
        if target_filter is not None:
            stmt = stmt.where(other.person_id.in_(target_filter))
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self.session.execute(stmt)).all()

        connections = [
            Connection(
                origin_person_id=row.origin_person_id,
                target_person_id=row.target_person_id,
                kind=ConnectionKind.event_participant,
                connection_type=_PARTICIPANT_CONNECTION_TYPE,
                stored_type=None,
                direction=ConnectionDirection.outgoing,
                role=row.role,
                state=row.status.value,
                state_kind=ConnectionStateKind.event,
                backing_record_id=row.id,
                provenance_source_id=row.source_id,
                provenance_source_type=_source_type(row.source_type),
                sensitivity_level=row.sensitivity_level,
            )
            for row in rows
        ]
        return dedupe_connections(connections)

    async def relational_facts_for_persons(
        self,
        person_ids: Iterable[uuid.UUID],
        *,
        fact_types: Collection[str] | None = None,
        include_statuses: Collection[FactStatus] | None = None,
        sensitivity_levels: Collection[SensitivityLevel] | None = None,
        include_unclassified: bool = False,
        target_person_ids: Collection[uuid.UUID] | None = None,
        limit: int | None = None,
    ) -> list[Connection]:
        """Facts with ``related_person_id`` whose type is relational.

        A fact is only a connection when it stores both a related person and a
        semantically relational ``fact_type``. By default only answerable
        statuses (``verified``/``probable``) are returned; the stored state is
        preserved. Each ``Connection`` carries the stored fact
        ``sensitivity_level`` (or ``None`` when unclassified).

        ``sensitivity_levels`` is an optional allowlist of classified levels,
        applied in SQL **before** ``limit``, so an excluded row never consumes a
        slot. A fact with stored ``NULL`` sensitivity is *unclassified*, never
        ``low``: it is excluded unless ``include_unclassified`` is explicitly
        ``True``. When ``sensitivity_levels`` is ``None`` no level restriction is
        applied and unclassified rows are returned as-is.
        """
        ids = _unique_person_ids(person_ids)
        if not ids:
            return []
        types = (
            frozenset(fact_types)
            if fact_types is not None
            else DEFAULT_RELATIONAL_FACT_TYPES
        )
        if not types:
            return []
        statuses = (
            tuple(include_statuses)
            if include_statuses is not None
            else _answerable_fact_statuses()
        )
        if not statuses:
            return []

        stmt = (
            select(
                Fact.id,
                Fact.subject_person_id,
                Fact.related_person_id,
                Fact.fact_type,
                Fact.status,
                Fact.sensitivity_level,
                Fact.source_id,
                Source.source_type,
            )
            .outerjoin(Source, Source.id == Fact.source_id)
            .where(
                Fact.subject_person_id.in_(ids),
                Fact.related_person_id.is_not(None),
                Fact.fact_type.in_(types),
                Fact.status.in_(statuses),
            )
            .order_by(Fact.created_at, Fact.id)
        )
        if sensitivity_levels is not None:
            allowed_levels = tuple(sensitivity_levels)
            level_predicate = Fact.sensitivity_level.in_(allowed_levels)
            if include_unclassified:
                level_predicate = or_(
                    level_predicate,
                    Fact.sensitivity_level.is_(None),
                )
            # Applied before ``limit`` so excluded rows never consume a slot.
            stmt = stmt.where(level_predicate)
        if target_person_ids is not None:
            targets = _unique_person_ids(target_person_ids)
            if not targets:
                return []
            stmt = stmt.where(Fact.related_person_id.in_(targets))
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self.session.execute(stmt)).all()

        connections = [
            Connection(
                origin_person_id=row.subject_person_id,
                target_person_id=row.related_person_id,
                kind=ConnectionKind.related_fact,
                connection_type=row.fact_type,
                stored_type=row.fact_type,
                direction=ConnectionDirection.outgoing,
                role=None,
                state=row.status.value,
                state_kind=ConnectionStateKind.fact,
                backing_record_id=row.id,
                provenance_source_id=row.source_id,
                provenance_source_type=_source_type(row.source_type),
                sensitivity_level=row.sensitivity_level,
            )
            for row in rows
        ]
        return dedupe_connections(connections)

    async def connections_for_persons(
        self,
        person_ids: Iterable[uuid.UUID],
        *,
        relationship_statuses: Collection[RelationshipStatus] | None = None,
        relationship_types: Collection[RelationshipType | str] | None = None,
        relationship_sensitivity_levels: Collection[SensitivityLevel] | None = None,
        relationship_include_unclassified: bool = False,
        memory_max_sensitivity: SensitivityLevel = SensitivityLevel.low,
        memory_statuses: Collection[MemoryStatus] | None = None,
        event_statuses: Collection[EventStatus] | None = None,
        event_sensitivity_levels: Collection[SensitivityLevel] | None = None,
        event_include_unclassified: bool = False,
        roles: Collection[str] | None = None,
        target_person_ids: Collection[uuid.UUID] | None = None,
        relational_fact_types: Collection[str] | None = None,
        fact_statuses: Collection[FactStatus] | None = None,
        fact_sensitivity_levels: Collection[SensitivityLevel] | None = None,
        fact_include_unclassified: bool = False,
    ) -> list[Connection]:
        """All one-hop connections for explicit anchors, grouped and deduped.

        This is still a *single hop*: the reader only queries the anchors it is
        given and never feeds a target back in as a new anchor. The defaults
        enforce the same trust/sensitivity scope as the individual methods.
        """
        ids = _unique_person_ids(person_ids)
        if not ids:
            return []
        connections: list[Connection] = []
        connections.extend(
            await self.relationships_for_persons(
                ids,
                include_statuses=relationship_statuses,
                relationship_types=relationship_types,
                sensitivity_levels=relationship_sensitivity_levels,
                include_unclassified=relationship_include_unclassified,
                target_person_ids=target_person_ids,
            )
        )
        connections.extend(
            await self.memory_participants_for_persons(
                ids,
                max_sensitivity=memory_max_sensitivity,
                include_memory_statuses=memory_statuses,
                roles=roles,
                target_person_ids=target_person_ids,
            )
        )
        connections.extend(
            await self.event_participants_for_persons(
                ids,
                include_event_statuses=event_statuses,
                sensitivity_levels=event_sensitivity_levels,
                include_unclassified=event_include_unclassified,
                roles=roles,
                target_person_ids=target_person_ids,
            )
        )
        connections.extend(
            await self.relational_facts_for_persons(
                ids,
                fact_types=relational_fact_types,
                include_statuses=fact_statuses,
                sensitivity_levels=fact_sensitivity_levels,
                include_unclassified=fact_include_unclassified,
                target_person_ids=target_person_ids,
            )
        )
        return dedupe_connections(connections)


__all__ = [
    "DEFAULT_RELATIONAL_FACT_TYPES",
    "RelationalReader",
]
