"""Isolated B1 tests for the reusable relational-access primitives.

These tests are separate from the B0 baseline under
``benchmarks/relational_retrieval_baseline/``. They exercise only the read-only
primitives in :mod:`app.relational` against the shared fictional universe
(Carmen, Antonio, María, Francisco Navarro, Paco García, Luisa) plus narrow
in-test rows. No conversation service, router, context builder, responder,
policy, migration, index or real database is touched.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    EventStatus,
    FactStatus,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.relational import (
    ConnectionDirection,
    ConnectionKind,
    ConnectionStateKind,
    RelationalReader,
    group_connections_by_origin,
)
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.schemas.event import EventCreate, EventPersonCreate
from app.schemas.fact import FactCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.services.seed import SeedUniverse


def _reader(db: AsyncSession) -> RelationalReader:
    return RelationalReader(db)


def _engine_for(session: AsyncSession):
    bind = session.get_bind()
    return getattr(bind, "sync_engine", bind)


@contextmanager
def _count_selects(session: AsyncSession):
    """Count SELECT statements issued inside the block (grouped-query proof)."""
    statements: list[str] = []
    engine = _engine_for(session)

    def before_cursor_execute(
        conn, cursor, statement, parameters, context, executemany
    ):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


async def _relationship(
    db: AsyncSession,
    person_a_id: uuid.UUID,
    person_b_id: uuid.UUID,
    relationship_type: RelationshipType,
    *,
    status: RelationshipStatus = RelationshipStatus.verified,
    source_id: uuid.UUID | None = None,
):
    return await RelationshipRepository(db).create(
        RelationshipCreate(
            person_a_id=person_a_id,
            person_b_id=person_b_id,
            relationship_type=relationship_type,
            status=status,
            source_id=source_id,
        )
    )


async def _memory(
    db: AsyncSession,
    *,
    narrative: str,
    source_id: uuid.UUID,
    people: list[tuple[uuid.UUID, str | None]],
    sensitivity: SensitivityLevel = SensitivityLevel.low,
    memory_status: MemoryStatus = MemoryStatus.consolidated,
):
    return await MemoryRepository(db).create(
        MemoryCreate(
            narrative=narrative,
            source_id=source_id,
            sensitivity_level=sensitivity,
            memory_status=memory_status,
            people=[
                MemoryPersonCreate(person_id=person_id, role=role)
                for person_id, role in people
            ],
        )
    )


async def _event(
    db: AsyncSession,
    *,
    title: str,
    people: list[tuple[uuid.UUID, str | None]],
    status: EventStatus = EventStatus.planned,
    source_id: uuid.UUID | None = None,
):
    return await EventRepository(db).create(
        EventCreate(
            title=title,
            start_at=datetime.now(UTC) + timedelta(days=1),
            status=status,
            source_id=source_id,
            people=[
                EventPersonCreate(person_id=person_id, role=role)
                for person_id, role in people
            ],
        )
    )


async def _fact(
    db: AsyncSession,
    *,
    subject_person_id: uuid.UUID,
    fact_type: str,
    source_id: uuid.UUID,
    related_person_id: uuid.UUID | None = None,
    value_text: str | None = None,
    status: FactStatus = FactStatus.verified,
):
    return await FactRepository(db).create(
        FactCreate(
            subject_person_id=subject_person_id,
            fact_type=fact_type,
            related_person_id=related_person_id,
            value_text=value_text,
            status=status,
            source_id=source_id,
        )
    )


# ---------------------------------------------------------------------------
# Direction and semantic kinship inversion
# ---------------------------------------------------------------------------


async def test_relationship_direction_and_semantic_inversion(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    maria_id = seed.person_ids["maria"]
    carmen_id = seed.person_ids["carmen"]

    maria_connections = await reader.relationships_for_persons([maria_id])
    assert len(maria_connections) == 1
    forward = maria_connections[0]
    assert forward.origin_person_id == maria_id
    assert forward.target_person_id == carmen_id
    assert forward.kind is ConnectionKind.relationship
    assert forward.connection_type == RelationshipType.child_of.value
    assert forward.stored_type == RelationshipType.child_of.value
    assert forward.direction is ConnectionDirection.outgoing
    assert forward.state == RelationshipStatus.verified.value
    assert forward.state_kind is ConnectionStateKind.relationship

    carmen_connections = await reader.relationships_for_persons([carmen_id])
    inverses = [
        connection
        for connection in carmen_connections
        if connection.backing_record_id == forward.backing_record_id
    ]
    assert len(inverses) == 1
    inverted = inverses[0]
    assert inverted.origin_person_id == carmen_id
    assert inverted.target_person_id == maria_id
    # Semantic inversion: Carmen is the parent of María even though the stored
    # row says María child_of Carmen.
    assert inverted.connection_type == RelationshipType.parent_of.value
    assert inverted.stored_type == RelationshipType.child_of.value
    assert inverted.direction is ConnectionDirection.incoming


async def test_relationship_sensitivity_is_unclassified_by_contract(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    connection = (
        await _reader(db_session).relationships_for_persons([seed.person_ids["maria"]])
    )[0]
    # Relationships have no sensitivity column. None means unclassified, not low.
    assert connection.sensitivity_level is None
    assert connection.provenance_source_id == seed.source_ids["family_records"]
    assert connection.provenance_source_type == SourceType.family_member.value


# ---------------------------------------------------------------------------
# Trust states: verified / probable / pending / rejected and authorized scope
# ---------------------------------------------------------------------------


async def test_relationship_status_scope_and_state_preservation(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    persons = PersonRepository(db_session)
    teresa = await persons.create(PersonCreate(first_name="Teresa"))
    pending = await _relationship(
        db_session,
        teresa.id,
        seed.person_ids["carmen"],
        RelationshipType.sibling_of,
        status=RelationshipStatus.pending,
        source_id=seed.source_ids["family_records"],
    )
    rejected = await _relationship(
        db_session,
        teresa.id,
        seed.person_ids["antonio"],
        RelationshipType.friend_of,
        status=RelationshipStatus.rejected,
        source_id=seed.source_ids["old_photos"],
    )
    reader = _reader(db_session)

    # Default scope is answerable: pending and rejected are never returned.
    assert await reader.relationships_for_persons([teresa.id]) == []

    pending_scope = await reader.relationships_for_persons(
        [teresa.id], include_statuses=[RelationshipStatus.pending]
    )
    assert len(pending_scope) == 1
    assert pending_scope[0].backing_record_id == pending.id
    assert pending_scope[0].state == RelationshipStatus.pending.value

    audit_scope = await reader.relationships_for_persons(
        [teresa.id],
        include_statuses=[RelationshipStatus.pending, RelationshipStatus.rejected],
    )
    assert {
        connection.backing_record_id: connection.state for connection in audit_scope
    } == {
        pending.id: RelationshipStatus.pending.value,
        rejected.id: RelationshipStatus.rejected.value,
    }

    # Seed states are preserved too: verified and probable stay distinguishable.
    carmen_states = {
        connection.state
        for connection in await reader.relationships_for_persons(
            [seed.person_ids["carmen"]]
        )
    }
    assert RelationshipStatus.verified.value in carmen_states
    assert RelationshipStatus.probable.value in carmen_states


async def test_relationship_type_other_in_both_directions(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    garcia_id = seed.person_ids["paco_garcia"]
    carmen_id = seed.person_ids["carmen"]

    from_garcia = await reader.relationships_for_persons([garcia_id])
    outgoing = next(
        connection
        for connection in from_garcia
        if connection.target_person_id == carmen_id
    )
    assert outgoing.connection_type == RelationshipType.other.value
    assert outgoing.stored_type == RelationshipType.other.value
    assert outgoing.direction is ConnectionDirection.outgoing
    assert outgoing.state == RelationshipStatus.probable.value

    from_carmen = await reader.relationships_for_persons([carmen_id])
    incoming = next(
        connection
        for connection in from_carmen
        if connection.backing_record_id == outgoing.backing_record_id
    )
    # ``other`` is symmetric, so the inverse is still ``other``.
    assert incoming.connection_type == RelationshipType.other.value
    assert incoming.direction is ConnectionDirection.incoming
    assert incoming.state == RelationshipStatus.probable.value


# ---------------------------------------------------------------------------
# Memory and event participants with roles
# ---------------------------------------------------------------------------


async def test_memory_participants_and_roles(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    antonio_id = seed.person_ids["antonio"]
    paco_navarro_id = seed.person_ids["paco_navarro"]

    connections = await reader.memory_participants_for_persons([antonio_id])
    paco_connections = [
        connection
        for connection in connections
        if connection.target_person_id == paco_navarro_id
    ]
    assert len(paco_connections) == 1
    connection = paco_connections[0]
    assert connection.kind is ConnectionKind.memory_participant
    assert connection.connection_type == "participant"
    assert connection.stored_type is None
    assert connection.role == "friend"
    assert connection.state == MemoryStatus.consolidated.value
    assert connection.state_kind is ConnectionStateKind.memory
    assert connection.sensitivity_level is SensitivityLevel.low
    assert connection.provenance_source_id == seed.source_ids["shared_by_carmen"]
    assert connection.provenance_source_type == SourceType.user.value

    reverse = await reader.memory_participants_for_persons([paco_navarro_id])
    antonio_from_paco = [
        connection
        for connection in reverse
        if connection.target_person_id == antonio_id
    ]
    assert len(antonio_from_paco) == 1
    assert antonio_from_paco[0].role == "husband"


async def test_event_participants_and_roles(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    antonio_id = seed.person_ids["antonio"]
    carmen_id = seed.person_ids["carmen"]
    paco_navarro_id = seed.person_ids["paco_navarro"]

    connections = await reader.event_participants_for_persons([antonio_id])
    assert len(connections) == 3
    assert all(
        connection.kind is ConnectionKind.event_participant
        for connection in connections
    )
    assert all(
        connection.state_kind is ConnectionStateKind.event for connection in connections
    )

    by_record_and_target = {
        (connection.backing_record_id, connection.target_person_id): connection
        for connection in connections
    }
    birthday = by_record_and_target[(seed.event_ids["antonio_birthday"], carmen_id)]
    assert birthday.role == "host"
    assert birthday.state == EventStatus.planned.value

    fishing = by_record_and_target[(seed.event_ids["fishing_trip"], paco_navarro_id)]
    assert fishing.role == "friend"
    assert fishing.state == EventStatus.planned.value

    dance = by_record_and_target[(seed.event_ids["saturday_dance"], carmen_id)]
    assert dance.role == "attendant"
    assert dance.state == EventStatus.completed.value
    assert dance.provenance_source_id == seed.source_ids["shared_by_carmen"]


async def test_event_status_filter_preserves_state(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    completed = await reader.event_participants_for_persons(
        [seed.person_ids["antonio"]],
        include_event_statuses=[EventStatus.completed],
    )
    assert len(completed) == 1
    assert completed[0].state == EventStatus.completed.value
    assert completed[0].backing_record_id == seed.event_ids["saturday_dance"]


# ---------------------------------------------------------------------------
# Facts: only relational types, own fact state, provenance
# ---------------------------------------------------------------------------


async def test_related_facts_semantic_filter_and_state(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    carmen_id = seed.person_ids["carmen"]
    maria_id = seed.person_ids["maria"]
    source_id = seed.source_ids["family_records"]

    relational = await _fact(
        db_session,
        subject_person_id=carmen_id,
        fact_type="parent_of",
        related_person_id=maria_id,
        source_id=source_id,
    )
    non_relational_type = await _fact(
        db_session,
        subject_person_id=carmen_id,
        fact_type="hobby",
        related_person_id=maria_id,
        source_id=source_id,
    )
    no_related_person = await _fact(
        db_session,
        subject_person_id=carmen_id,
        fact_type="residence",
        value_text="Santa Pola",
        related_person_id=None,
        source_id=source_id,
    )
    pending = await _fact(
        db_session,
        subject_person_id=carmen_id,
        fact_type="guardian_of",
        related_person_id=maria_id,
        status=FactStatus.pending,
        source_id=source_id,
    )
    rejected = await _fact(
        db_session,
        subject_person_id=carmen_id,
        fact_type="guardian_of",
        related_person_id=maria_id,
        status=FactStatus.rejected,
        source_id=source_id,
    )

    default = await reader.relational_facts_for_persons([carmen_id])
    default_ids = {connection.backing_record_id for connection in default}
    assert relational.id in default_ids
    assert non_relational_type.id not in default_ids
    assert no_related_person.id not in default_ids
    assert pending.id not in default_ids
    assert rejected.id not in default_ids

    connection = next(
        connection
        for connection in default
        if connection.backing_record_id == relational.id
    )
    assert connection.kind is ConnectionKind.related_fact
    assert connection.connection_type == "parent_of"
    assert connection.stored_type == "parent_of"
    assert connection.direction is ConnectionDirection.outgoing
    assert connection.state == FactStatus.verified.value
    assert connection.state_kind is ConnectionStateKind.fact
    assert connection.provenance_source_id == source_id
    assert connection.provenance_source_type == SourceType.family_member.value
    assert connection.sensitivity_level is None

    explicit_type = await reader.relational_facts_for_persons(
        [carmen_id], fact_types=["hobby"]
    )
    assert [connection.backing_record_id for connection in explicit_type] == [
        non_relational_type.id
    ]

    audit = await reader.relational_facts_for_persons(
        [carmen_id],
        include_statuses=[FactStatus.pending, FactStatus.rejected],
    )
    assert {connection.backing_record_id: connection.state for connection in audit} == {
        pending.id: FactStatus.pending.value,
        rejected.id: FactStatus.rejected.value,
    }


# ---------------------------------------------------------------------------
# No connections, ambiguous aliases, missing provenance
# ---------------------------------------------------------------------------


async def test_luisa_has_no_connections(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    luisa_id = seed.person_ids["luisa"]

    assert await reader.relationships_for_persons([luisa_id]) == []
    assert await reader.memory_participants_for_persons([luisa_id]) == []
    assert await reader.event_participants_for_persons([luisa_id]) == []
    assert await reader.relational_facts_for_persons([luisa_id]) == []
    assert await reader.connections_for_persons([luisa_id]) == []


async def test_ambiguous_paco_alias_keeps_ids_separate(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    # The primitive never resolves aliases itself; the caller passes ids. Two
    # people sharing the alias "Paco" must stay distinct, never merged.
    matches = await PersonRepository(db_session).search_by_name("paco")
    match_ids = {person.id for person in matches}
    assert match_ids == {
        seed.person_ids["paco_navarro"],
        seed.person_ids["paco_garcia"],
    }

    connections = await _reader(db_session).relationships_for_persons(
        [seed.person_ids["paco_navarro"], seed.person_ids["paco_garcia"]]
    )
    grouped = group_connections_by_origin(connections)
    assert set(grouped) == match_ids

    navarro = grouped[seed.person_ids["paco_navarro"]]
    assert any(
        connection.target_person_id == seed.person_ids["antonio"]
        and connection.connection_type == RelationshipType.friend_of.value
        and connection.state == RelationshipStatus.verified.value
        for connection in navarro
    )
    garcia = grouped[seed.person_ids["paco_garcia"]]
    assert any(
        connection.target_person_id == seed.person_ids["carmen"]
        and connection.connection_type == RelationshipType.other.value
        and connection.state == RelationshipStatus.probable.value
        for connection in garcia
    )
    # No cross-merge: the Navarro origin never gains the García relation.
    assert all(
        not (
            connection.origin_person_id == seed.person_ids["paco_navarro"]
            and connection.target_person_id == seed.person_ids["carmen"]
        )
        for connection in connections
    )


async def test_missing_provenance_is_surfaced_not_invented(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    carmen_id = seed.person_ids["carmen"]
    luisa_id = seed.person_ids["luisa"]

    relationship = await _relationship(
        db_session,
        carmen_id,
        luisa_id,
        RelationshipType.friend_of,
        status=RelationshipStatus.verified,
        source_id=None,
    )
    relationship_connection = next(
        connection
        for connection in await reader.relationships_for_persons([carmen_id])
        if connection.backing_record_id == relationship.id
    )
    assert relationship_connection.provenance_source_id is None
    assert relationship_connection.provenance_source_type is None

    event = await _event(
        db_session,
        title="Sin procedencia",
        people=[(carmen_id, "guest"), (luisa_id, "host")],
        status=EventStatus.confirmed,
        source_id=None,
    )
    event_connection = next(
        connection
        for connection in await reader.event_participants_for_persons([carmen_id])
        if connection.backing_record_id == event.id
    )
    assert event_connection.provenance_source_id is None
    assert event_connection.provenance_source_type is None


# ---------------------------------------------------------------------------
# Sensitivity scope
# ---------------------------------------------------------------------------


async def test_memory_sensitivity_scope_filters_before_answer(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    antonio_id = seed.person_ids["antonio"]
    paco_navarro_id = seed.person_ids["paco_navarro"]

    high_memory = await _memory(
        db_session,
        narrative="A high-sensitivity shared memory.",
        source_id=seed.source_ids["family_records"],
        people=[(antonio_id, "husband"), (paco_navarro_id, "friend")],
        sensitivity=SensitivityLevel.high,
    )

    default = await reader.memory_participants_for_persons([antonio_id])
    assert high_memory.id not in {
        connection.backing_record_id for connection in default
    }

    allowed = await reader.memory_participants_for_persons(
        [antonio_id], max_sensitivity=SensitivityLevel.high
    )
    high_connections = [
        connection
        for connection in allowed
        if connection.backing_record_id == high_memory.id
    ]
    assert len(high_connections) == 1
    assert high_connections[0].sensitivity_level is SensitivityLevel.high
    assert high_connections[0].target_person_id == paco_navarro_id


async def test_memory_status_filter_preserves_memory_state(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    antonio_id = seed.person_ids["antonio"]
    paco_navarro_id = seed.person_ids["paco_navarro"]
    candidate = await _memory(
        db_session,
        narrative="A candidate memory.",
        source_id=seed.source_ids["recorded_conversation"],
        people=[(antonio_id, "friend"), (paco_navarro_id, "friend")],
        sensitivity=SensitivityLevel.low,
        memory_status=MemoryStatus.candidate,
    )

    connections = await reader.memory_participants_for_persons(
        [antonio_id], include_memory_statuses=[MemoryStatus.candidate]
    )
    assert connections
    assert all(
        connection.state == MemoryStatus.candidate.value for connection in connections
    )
    assert all(
        connection.state_kind is ConnectionStateKind.memory
        for connection in connections
    )
    assert any(
        connection.backing_record_id == candidate.id for connection in connections
    )


# ---------------------------------------------------------------------------
# Grouped queries, dedupe, one-hop limit
# ---------------------------------------------------------------------------


async def test_grouped_queries_are_batched_and_deduped(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    carmen_id = seed.person_ids["carmen"]
    antonio_id = seed.person_ids["antonio"]

    with _count_selects(db_session) as selects:
        connections = await reader.connections_for_persons(
            [carmen_id, antonio_id, carmen_id]
        )
    # One grouped SELECT per primitive family, regardless of how many people.
    assert len(selects) == 4
    assert {connection.origin_person_id for connection in connections} <= {
        carmen_id,
        antonio_id,
    }

    identities = [connection.identity for connection in connections]
    assert len(identities) == len(set(identities))

    duplicated = await reader.connections_for_persons([carmen_id, carmen_id])
    single = await reader.connections_for_persons([carmen_id])
    assert [connection.identity for connection in duplicated] == [
        connection.identity for connection in single
    ]


async def test_connections_are_one_hop_only(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    connections = await _reader(db_session).connections_for_persons(
        [seed.person_ids["carmen"]]
    )
    targets = {connection.target_person_id for connection in connections}
    # Direct neighbours only: spouse Antonio, child María, grandchild Javi and
    # the probable 'other' Paco García (plus event participants among them).
    assert targets == {
        seed.person_ids["antonio"],
        seed.person_ids["maria"],
        seed.person_ids["javi"],
        seed.person_ids["paco_garcia"],
    }
    # Two hops away: Paco Navarro is Antonio's friend; Luisa is not connected.
    assert seed.person_ids["paco_navarro"] not in targets
    assert seed.person_ids["luisa"] not in targets


async def test_each_connection_keeps_its_own_state_kind(
    db_session: AsyncSession, seed: SeedUniverse
) -> None:
    reader = _reader(db_session)
    carmen_id = seed.person_ids["carmen"]
    antonio_id = seed.person_ids["antonio"]
    maria_id = seed.person_ids["maria"]

    relationship = (await reader.relationships_for_persons([maria_id]))[0]
    memory = next(
        connection
        for connection in await reader.memory_participants_for_persons([antonio_id])
        if connection.target_person_id == seed.person_ids["paco_navarro"]
    )
    event = next(
        connection
        for connection in await reader.event_participants_for_persons([antonio_id])
        if connection.backing_record_id == seed.event_ids["antonio_birthday"]
    )
    fact = await _fact(
        db_session,
        subject_person_id=carmen_id,
        fact_type="parent_of",
        related_person_id=maria_id,
        source_id=seed.source_ids["family_records"],
    )
    fact_connection = next(
        connection
        for connection in await reader.relational_facts_for_persons([carmen_id])
        if connection.backing_record_id == fact.id
    )

    assert relationship.state_kind is ConnectionStateKind.relationship
    assert relationship.state in {status.value for status in RelationshipStatus}
    assert memory.state_kind is ConnectionStateKind.memory
    assert memory.state in {status.value for status in MemoryStatus}
    assert event.state_kind is ConnectionStateKind.event
    assert event.state in {status.value for status in EventStatus}
    assert fact_connection.state_kind is ConnectionStateKind.fact
    assert fact_connection.state in {status.value for status in FactStatus}
