"""S4.1 tests: explicit, nullable event and media sensitivity.

These tests pin the narrow S4.1 contract only:

- ORM/schema/repository create, read and update of ``low``/``medium``/``high``
  and ``NULL`` (unclassified), with an explicit revoke through ``NULL``;
- omitted-vs-explicit-NULL update semantics and extra-field rejection;
- preservation of every non-sensitivity attribute;
- reader propagation for events and SQL filtering before result limits;
- B2 event sensitivity gating, lifecycle eligibility and preserved diagnostics;
- S1/S2 compatibility;
- media remains outside the relational/B2 graph.

No conversational integration, router, context builder, responder, policy,
RBAC, public endpoint, index or real database is touched.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    EventStatus,
    FactStatus,
    MediaType,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.models import Event, Media
from app.relational import ConnectionKind, RelationalReader
from app.relational.retriever import (
    BlockReason,
    ParticipantDomain,
    RelationalRetriever,
    RetrievalBudget,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    default_scope,
)
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.media import MediaRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.event import (
    EventCreate,
    EventPersonCreate,
    EventRead,
    EventSensitivityUpdate,
)
from app.schemas.fact import FactCreate
from app.schemas.media import (
    MediaCreate,
    MediaPersonCreate,
    MediaRead,
    MediaSensitivityUpdate,
)
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate


async def _two_persons(db: AsyncSession, *, prefix: str = "S4.1"):
    people = PersonRepository(db)
    anchor = await people.create(PersonCreate(first_name=f"{prefix} Anchor"))
    target = await people.create(PersonCreate(first_name=f"{prefix} Target"))
    return anchor, target


async def _source(db: AsyncSession):
    return await SourceRepository(db).create(
        SourceCreate(source_type=SourceType.family_member)
    )


def _start_at(offset_minutes: int = 0) -> datetime:
    return datetime(2030, 1, 1, tzinfo=UTC) + timedelta(minutes=offset_minutes)


async def _event(
    db: AsyncSession,
    anchor_id: uuid.UUID,
    target_id: uuid.UUID | None,
    *,
    title: str = "S4.1 event",
    description: str | None = "event description",
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    status: EventStatus = EventStatus.planned,
    sensitivity_level: SensitivityLevel | None = None,
    source_id: uuid.UUID | None = None,
    role: str = "guest",
):
    people = [EventPersonCreate(person_id=anchor_id, role="host")]
    if target_id is not None:
        people.append(EventPersonCreate(person_id=target_id, role=role))
    return await EventRepository(db).create(
        EventCreate(
            title=title,
            description=description,
            start_at=start_at or _start_at(),
            end_at=end_at,
            status=status,
            sensitivity_level=sensitivity_level,
            source_id=source_id,
            people=people,
        )
    )


async def _media(
    db: AsyncSession,
    person_id: uuid.UUID,
    *,
    media_type: MediaType = MediaType.photo,
    storage_path: str = "albums/s4_1.jpg",
    title: str | None = "S4.1 media",
    description: str | None = "media description",
    approx_date: date | None = date(1975, 6, 1),
    place_text: str | None = "Guardamar",
    sensitivity_level: SensitivityLevel | None = None,
    source_id: uuid.UUID | None = None,
    is_primary: bool = True,
    notes: str = "portrait",
):
    return await MediaRepository(db).create(
        MediaCreate(
            media_type=media_type,
            storage_path=storage_path,
            title=title,
            description=description,
            approx_date=approx_date,
            place_text=place_text,
            sensitivity_level=sensitivity_level,
            source_id=source_id,
            people=[
                MediaPersonCreate(
                    person_id=person_id,
                    is_primary=is_primary,
                    notes=notes,
                )
            ],
        )
    )


async def _set_event_timestamps(
    db: AsyncSession,
    event_id: uuid.UUID,
    *,
    created_at: datetime,
    updated_at: datetime,
) -> None:
    await db.execute(
        update(Event)
        .where(Event.id == event_id)
        .values(created_at=created_at, updated_at=updated_at)
    )
    await db.commit()


async def _set_media_created_at(
    db: AsyncSession,
    media_id: uuid.UUID,
    *,
    created_at: datetime,
) -> None:
    await db.execute(
        update(Media).where(Media.id == media_id).values(created_at=created_at)
    )
    await db.commit()


# ---------------------------------------------------------------------------
# Create / read: historical NULL, no class, and the three levels
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "level",
    [None, SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.high],
)
async def test_event_create_and_read_sensitivity_level(
    db_session: AsyncSession, level: SensitivityLevel | None
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _event(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=level,
        source_id=source.id,
    )

    assert created.sensitivity_level is level
    stored = await EventRepository(db_session).get(created.id)
    assert stored is not None
    assert stored.sensitivity_level is level
    assert EventRead.model_validate(stored).sensitivity_level is level


@pytest.mark.parametrize(
    "level",
    [None, SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.high],
)
async def test_media_create_and_read_sensitivity_level(
    db_session: AsyncSession, level: SensitivityLevel | None
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _media(
        db_session,
        anchor.id,
        sensitivity_level=level,
        source_id=source.id,
    )

    assert created.sensitivity_level is level
    stored = await MediaRepository(db_session).get(created.id)
    assert stored is not None
    assert stored.sensitivity_level is level
    assert MediaRead.model_validate(stored).sensitivity_level is level


@pytest.mark.parametrize("value", ["critical", "unclassified", "", "LOW"])
async def test_event_create_rejects_unknown_or_fourth_level(
    db_session: AsyncSession, value: str
) -> None:
    with pytest.raises(ValidationError):
        EventCreate(
            title="Invalid event",
            start_at=_start_at(),
            sensitivity_level=value,
        )


@pytest.mark.parametrize("value", ["critical", "unclassified", "", "LOW"])
async def test_media_create_rejects_unknown_or_fourth_level(value: str) -> None:
    with pytest.raises(ValidationError):
        MediaCreate(
            media_type=MediaType.photo,
            storage_path="albums/invalid.jpg",
            sensitivity_level=value,
        )


# ---------------------------------------------------------------------------
# Update as an internal primitive: levels, revoke, omitted vs explicit NULL
# ---------------------------------------------------------------------------


def test_event_update_schema_distinguishes_omitted_from_explicit_null() -> None:
    assert EventSensitivityUpdate(sensitivity_level=None).sensitivity_level is None
    assert (
        EventSensitivityUpdate(
            sensitivity_level=SensitivityLevel.medium
        ).sensitivity_level
        is SensitivityLevel.medium
    )
    with pytest.raises(ValidationError):
        EventSensitivityUpdate()
    with pytest.raises(ValidationError):
        EventSensitivityUpdate(sensitivity_level="unclassified")
    with pytest.raises(ValidationError):
        EventSensitivityUpdate(sensitivity_level=None, status="confirmed")


def test_media_update_schema_distinguishes_omitted_from_explicit_null() -> None:
    assert MediaSensitivityUpdate(sensitivity_level=None).sensitivity_level is None
    assert (
        MediaSensitivityUpdate(
            sensitivity_level=SensitivityLevel.medium
        ).sensitivity_level
        is SensitivityLevel.medium
    )
    with pytest.raises(ValidationError):
        MediaSensitivityUpdate()
    with pytest.raises(ValidationError):
        MediaSensitivityUpdate(sensitivity_level="unclassified")
    with pytest.raises(ValidationError):
        MediaSensitivityUpdate(sensitivity_level=None, title="changed")


@pytest.mark.parametrize(
    "status",
    [
        EventStatus.planned,
        EventStatus.confirmed,
        EventStatus.cancelled,
        EventStatus.completed,
    ],
)
async def test_event_update_only_sensitivity_preserves_other_attributes(
    db_session: AsyncSession, status: EventStatus
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    start = _start_at(10)
    end = _start_at(70)
    created = await _event(
        db_session,
        anchor.id,
        target.id,
        title="Preserved event",
        description="preserve me",
        start_at=start,
        end_at=end,
        status=status,
        source_id=source.id,
        role="patient",
    )
    repo = EventRepository(db_session)

    seeded_created_at = datetime(2000, 1, 1, tzinfo=UTC)
    seeded_updated_at = datetime(2000, 1, 2, tzinfo=UTC)
    await _set_event_timestamps(
        db_session,
        created.id,
        created_at=seeded_created_at,
        updated_at=seeded_updated_at,
    )

    for level in (
        SensitivityLevel.low,
        SensitivityLevel.medium,
        SensitivityLevel.high,
        None,
    ):
        updated = await repo.set_sensitivity_level(created.id, level)
        assert updated is not None
        assert updated.id == created.id
        assert updated.sensitivity_level is level
        assert updated.title == "Preserved event"
        assert updated.description == "preserve me"
        assert updated.start_at == start
        assert updated.end_at == end
        assert updated.status is status
        assert updated.source_id == source.id
        assert [(link.person_id, link.role) for link in updated.people] == [
            (anchor.id, "host"),
            (target.id, "patient"),
        ]
        assert updated.created_at == seeded_created_at
        assert updated.updated_at > seeded_updated_at

    rows = (await db_session.execute(select(Event).where(Event.id == created.id))).all()
    assert len(rows) == 1


async def test_media_update_only_sensitivity_preserves_other_attributes(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _media(
        db_session,
        anchor.id,
        media_type=MediaType.document,
        storage_path="albums/preserved.pdf",
        title="Preserved media",
        description="preserve me",
        approx_date=date(1968, 3, 8),
        place_text="Alicante",
        source_id=source.id,
        is_primary=True,
        notes="preserve notes",
    )
    repo = MediaRepository(db_session)

    seeded_created_at = datetime(2000, 1, 1, tzinfo=UTC)
    await _set_media_created_at(
        db_session,
        created.id,
        created_at=seeded_created_at,
    )

    for level in (
        SensitivityLevel.low,
        SensitivityLevel.medium,
        SensitivityLevel.high,
        None,
    ):
        updated = await repo.set_sensitivity_level(created.id, level)
        assert updated is not None
        assert updated.id == created.id
        assert updated.sensitivity_level is level
        assert updated.media_type == MediaType.document.value
        assert updated.storage_path == "albums/preserved.pdf"
        assert updated.title == "Preserved media"
        assert updated.description == "preserve me"
        assert updated.approx_date == date(1968, 3, 8)
        assert updated.place_text == "Alicante"
        assert updated.source_id == source.id
        assert updated.created_at == seeded_created_at
        assert [
            (link.person_id, link.is_primary, link.notes) for link in updated.people
        ] == [(anchor.id, True, "preserve notes")]

    rows = (await db_session.execute(select(Media).where(Media.id == created.id))).all()
    assert len(rows) == 1


async def test_event_repository_update_requires_an_explicit_value(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _event(db_session, anchor.id, target.id)
    repo = EventRepository(db_session)

    with pytest.raises(TypeError):
        repo.set_sensitivity_level(created.id)

    assert await repo.set_sensitivity_level(uuid.uuid4(), None) is None


async def test_media_repository_update_requires_an_explicit_value(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    created = await _media(db_session, anchor.id)
    repo = MediaRepository(db_session)

    with pytest.raises(TypeError):
        repo.set_sensitivity_level(created.id)

    assert await repo.set_sensitivity_level(uuid.uuid4(), None) is None


# ---------------------------------------------------------------------------
# Reader: event propagation and filtering before result limits
# ---------------------------------------------------------------------------


async def test_reader_propagates_stored_event_sensitivity_to_connection(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    people = PersonRepository(db_session)
    levels = [
        SensitivityLevel.low,
        SensitivityLevel.medium,
        SensitivityLevel.high,
        None,
    ]
    created = []
    for index, level in enumerate(levels):
        target = await people.create(
            PersonCreate(first_name=f"S4.1 event target {index}")
        )
        created.append(
            await _event(
                db_session,
                anchor.id,
                target.id,
                sensitivity_level=level,
                source_id=source.id,
                start_at=_start_at(index),
            )
        )

    connections = await RelationalReader(db_session).event_participants_for_persons(
        [anchor.id]
    )
    by_record = {connection.backing_record_id: connection for connection in connections}
    for event, level in zip(created, levels, strict=True):
        connection = by_record[event.id]
        assert connection.kind is ConnectionKind.event_participant
        assert connection.sensitivity_level is level


async def test_reader_event_filters_sensitivity_before_limit(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    people = PersonRepository(db_session)

    high_ids = []
    for index in range(5):
        target = await people.create(PersonCreate(first_name=f"S4.1 High {index}"))
        high = await _event(
            db_session,
            anchor.id,
            target.id,
            sensitivity_level=SensitivityLevel.high,
            start_at=_start_at(index),
        )
        high_ids.append(high.id)

    low_target = await people.create(PersonCreate(first_name="S4.1 Low"))
    low = await _event(
        db_session,
        anchor.id,
        low_target.id,
        sensitivity_level=SensitivityLevel.low,
        start_at=_start_at(60),
    )

    reader = RelationalReader(db_session)
    filtered = await reader.event_participants_for_persons(
        [anchor.id], sensitivity_levels=[SensitivityLevel.low], limit=1
    )
    assert [connection.backing_record_id for connection in filtered] == [low.id]
    assert all(
        connection.sensitivity_level is SensitivityLevel.low for connection in filtered
    )

    unfiltered = await reader.event_participants_for_persons([anchor.id], limit=1)
    assert unfiltered[0].backing_record_id in high_ids


async def test_reader_event_unclassified_is_null_never_low(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _event(db_session, anchor.id, target.id, sensitivity_level=None)
    reader = RelationalReader(db_session)

    default = await reader.event_participants_for_persons([anchor.id])
    assert default[0].sensitivity_level is None
    assert default[0].sensitivity_level is not SensitivityLevel.low

    excluded = await reader.event_participants_for_persons(
        [anchor.id], sensitivity_levels=[SensitivityLevel.low]
    )
    assert excluded == []

    included = await reader.event_participants_for_persons(
        [anchor.id],
        sensitivity_levels=[SensitivityLevel.low],
        include_unclassified=True,
    )
    assert [connection.backing_record_id for connection in included] == [created.id]
    assert included[0].sensitivity_level is None


async def test_connections_for_persons_forwards_event_sensitivity_filter(
    db_session: AsyncSession,
) -> None:
    anchor, target_low = await _two_persons(db_session)
    target_high = await PersonRepository(db_session).create(
        PersonCreate(first_name="S4.1 Event High")
    )
    target_null = await PersonRepository(db_session).create(
        PersonCreate(first_name="S4.1 Event Null")
    )
    low = await _event(
        db_session,
        anchor.id,
        target_low.id,
        sensitivity_level=SensitivityLevel.low,
        start_at=_start_at(0),
    )
    high = await _event(
        db_session,
        anchor.id,
        target_high.id,
        sensitivity_level=SensitivityLevel.high,
        start_at=_start_at(1),
    )
    unclassified = await _event(
        db_session,
        anchor.id,
        target_null.id,
        sensitivity_level=None,
        start_at=_start_at(2),
    )
    reader = RelationalReader(db_session)

    low_only = await reader.connections_for_persons(
        [anchor.id], event_sensitivity_levels=[SensitivityLevel.low]
    )
    event_ids = {
        connection.backing_record_id
        for connection in low_only
        if connection.kind is ConnectionKind.event_participant
    }
    assert event_ids == {low.id}

    with_unclassified = await reader.connections_for_persons(
        [anchor.id],
        event_sensitivity_levels=[SensitivityLevel.low],
        event_include_unclassified=True,
    )
    event_ids = {
        connection.backing_record_id
        for connection in with_unclassified
        if connection.kind is ConnectionKind.event_participant
    }
    assert event_ids == {low.id, unclassified.id}
    assert high.id not in event_ids


# ---------------------------------------------------------------------------
# B2: event sensitivity propagation, lifecycle and preserved diagnostics
# ---------------------------------------------------------------------------


def _event_query(
    anchor_id: uuid.UUID,
    *,
    max_sensitivity: SensitivityLevel,
    allow_unclassified: bool = False,
    explore_withheld: bool = False,
    authorized_diagnostics: bool = True,
    budget: RetrievalBudget | None = None,
) -> StructuredQuery:
    return StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(anchor_id,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.event),
        scope=default_scope(
            max_sensitivity=max_sensitivity,
            allow_unclassified=allow_unclassified,
            explore_withheld=explore_withheld,
            authorized_diagnostics=authorized_diagnostics,
        ),
        budget=budget or RetrievalBudget(),
    )


def _diagnostic_blocked(report):
    return report.diagnostics.blocked if report.diagnostics is not None else ()


def _diagnostic_reasons(report) -> set[BlockReason]:
    return {
        reason
        for result in _diagnostic_blocked(report)
        for reason in result.block_reasons
    }


@pytest.mark.parametrize(
    "level,max_sensitivity,authorized",
    [
        (None, SensitivityLevel.low, False),
        (None, SensitivityLevel.high, False),
        (SensitivityLevel.low, SensitivityLevel.low, True),
        (SensitivityLevel.medium, SensitivityLevel.low, False),
        (SensitivityLevel.high, SensitivityLevel.low, False),
        (SensitivityLevel.medium, SensitivityLevel.medium, True),
        (SensitivityLevel.high, SensitivityLevel.medium, False),
        (SensitivityLevel.high, SensitivityLevel.high, True),
    ],
)
async def test_b2_event_sensitivity_gate(
    db_session: AsyncSession,
    level: SensitivityLevel | None,
    max_sensitivity: SensitivityLevel,
    authorized: bool,
) -> None:
    anchor, target = await _two_persons(db_session)
    await _event(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=level,
        status=EventStatus.planned,
    )

    report = await RelationalRetriever(db_session).retrieve(
        _event_query(anchor.id, max_sensitivity=max_sensitivity)
    )
    if authorized:
        assert report.evidence_authorized
        result = report.evidence_authorized[0]
        assert result.target_person_id == target.id
        assert result.sensitivity is level
        assert result.sensitivity_classified is True
    else:
        assert report.evidence_authorized == ()
        reasons = _diagnostic_reasons(report)
        if level is None:
            assert BlockReason.unclassified_sensitivity in reasons
        else:
            assert BlockReason.sensitivity_above_threshold in reasons


async def test_b2_event_revocation_blocks_and_opt_in_keeps_unclassified(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _event(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
    )
    retriever = RelationalRetriever(db_session)
    query = _event_query(anchor.id, max_sensitivity=SensitivityLevel.low)

    authorized = await retriever.retrieve(query)
    assert authorized.evidence_authorized
    assert authorized.evidence_authorized[0].sensitivity is SensitivityLevel.low

    revoked = await EventRepository(db_session).set_sensitivity_level(created.id, None)
    assert revoked is not None
    assert revoked.sensitivity_level is None

    blocked = await retriever.retrieve(query)
    assert blocked.evidence_authorized == ()
    assert BlockReason.unclassified_sensitivity in _diagnostic_reasons(blocked)
    blocked_result = _diagnostic_blocked(blocked)[0]
    assert blocked_result.sensitivity is None
    assert blocked_result.sensitivity_classified is False

    opted_in = await retriever.retrieve(
        _event_query(
            anchor.id,
            max_sensitivity=SensitivityLevel.low,
            allow_unclassified=True,
        )
    )
    assert opted_in.evidence_authorized
    result = opted_in.evidence_authorized[0]
    assert result.sensitivity is None
    assert result.sensitivity_classified is False


@pytest.mark.parametrize(
    "status",
    [EventStatus.planned, EventStatus.confirmed, EventStatus.completed],
)
async def test_b2_event_lifecycle_eligible_status_with_low_is_authorized(
    db_session: AsyncSession, status: EventStatus
) -> None:
    anchor, target = await _two_persons(db_session)
    await _event(
        db_session,
        anchor.id,
        target.id,
        status=status,
        sensitivity_level=SensitivityLevel.low,
    )
    report = await RelationalRetriever(db_session).retrieve(
        _event_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    )
    assert report.evidence_authorized
    assert report.evidence_authorized[0].target_person_id == target.id


async def test_b2_cancelled_event_is_withheld_even_when_low(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    await _event(
        db_session,
        anchor.id,
        target.id,
        status=EventStatus.cancelled,
        sensitivity_level=SensitivityLevel.low,
    )
    retriever = RelationalRetriever(db_session)

    default = await retriever.retrieve(
        _event_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    )
    assert default.evidence_authorized == ()

    audit = await retriever.retrieve(
        _event_query(
            anchor.id,
            max_sensitivity=SensitivityLevel.low,
            explore_withheld=True,
        )
    )
    assert audit.evidence_authorized == ()
    blocked = _diagnostic_blocked(audit)
    assert blocked
    assert blocked[0].target_person_id == target.id
    assert BlockReason.state_withheld in blocked[0].block_reasons
    assert blocked[0].sensitivity is SensitivityLevel.low


async def test_b2_event_read_keeps_wider_diagnostics_not_sql_filtered(
    db_session: AsyncSession,
) -> None:
    """B2 classifies event sensitivity in memory, like relationships/facts.

    A high event sorts before a low event and the read budget allows only one
    participant row. If B2 pushed the sensitivity filter into SQL, the low row
    would become the authorized result. Instead B2 intentionally keeps the
    wider read: the high row is fetched, trimmed and retained as a blocked
    diagnostic.
    """
    anchor, high_target = await _two_persons(db_session)
    low_target = await PersonRepository(db_session).create(
        PersonCreate(first_name="S4.1 Low event target")
    )
    high = await _event(
        db_session,
        anchor.id,
        high_target.id,
        sensitivity_level=SensitivityLevel.high,
        start_at=_start_at(0),
    )
    await _event(
        db_session,
        anchor.id,
        low_target.id,
        sensitivity_level=SensitivityLevel.low,
        start_at=_start_at(60),
    )

    query = _event_query(
        anchor.id,
        max_sensitivity=SensitivityLevel.low,
        budget=replace(RetrievalBudget(), max_participant_rows=1),
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.evidence_authorized == ()
    assert report.truncated is True
    blocked = _diagnostic_blocked(report)
    assert blocked
    assert blocked[0].target_person_id == high_target.id
    assert blocked[0].evidence[0].backing_record_id == high.id
    assert BlockReason.sensitivity_above_threshold in blocked[0].block_reasons


# ---------------------------------------------------------------------------
# S1/S2 compatibility and media stays outside the relational/B2 graph
# ---------------------------------------------------------------------------


async def test_event_sensitivity_filter_does_not_change_s1_s2_semantics(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await RelationshipRepository(db_session).create(
        RelationshipCreate(
            person_a_id=anchor.id,
            person_b_id=target.id,
            relationship_type=RelationshipType.parent_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source.id,
        )
    )
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=anchor.id,
            fact_type="parent_of",
            related_person_id=target.id,
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source.id,
        )
    )
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=target.id,
            fact_type="residence",
            value_text="Villamar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=source.id,
        )
    )
    high_event = await _event(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.high,
        source_id=source.id,
    )

    reader = RelationalReader(db_session)
    filtered = await reader.connections_for_persons(
        [anchor.id], event_sensitivity_levels=[SensitivityLevel.low]
    )
    kinds = {connection.kind for connection in filtered}
    assert ConnectionKind.relationship in kinds
    assert ConnectionKind.related_fact in kinds
    assert ConnectionKind.event_participant not in kinds

    unfiltered = await reader.connections_for_persons([anchor.id])
    event_connection = next(
        connection
        for connection in unfiltered
        if connection.backing_record_id == high_event.id
    )
    assert event_connection.sensitivity_level is SensitivityLevel.high
    relationship_connection = next(
        connection
        for connection in unfiltered
        if connection.kind is ConnectionKind.relationship
    )
    fact_connection = next(
        connection
        for connection in unfiltered
        if connection.kind is ConnectionKind.related_fact
    )
    assert relationship_connection.sensitivity_level is SensitivityLevel.low
    assert fact_connection.sensitivity_level is SensitivityLevel.low

    related_fact_query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(anchor.id,),
        target=RetrievalTarget(
            relationship_types=frozenset({RelationshipType.parent_of.value}),
            fact_types=frozenset({"residence"}),
        ),
        scope=default_scope(
            allowed_relationship_types=[RelationshipType.parent_of.value],
            max_sensitivity=SensitivityLevel.low,
            authorized_diagnostics=True,
        ),
    )
    report = await RelationalRetriever(db_session).retrieve(related_fact_query)
    assert report.evidence_authorized
    result = report.evidence_authorized[0]
    assert result.sensitivity is SensitivityLevel.low
    assert result.sensitivity_classified is True


async def test_media_sensitivity_is_not_part_of_relational_graph(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    media = await _media(
        db_session,
        anchor.id,
        sensitivity_level=SensitivityLevel.low,
    )
    await MediaRepository(db_session).create(
        MediaCreate(
            media_type=MediaType.photo,
            storage_path="albums/s4_1_target.jpg",
            sensitivity_level=SensitivityLevel.low,
            people=[MediaPersonCreate(person_id=target.id)],
        )
    )

    connections = await RelationalReader(db_session).connections_for_persons(
        [anchor.id]
    )
    assert all(connection.backing_record_id != media.id for connection in connections)
    assert all(
        connection.kind
        in {
            ConnectionKind.relationship,
            ConnectionKind.memory_participant,
            ConnectionKind.event_participant,
            ConnectionKind.related_fact,
        }
        for connection in connections
    )
