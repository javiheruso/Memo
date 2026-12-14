"""S1 tests: explicit, nullable relationship sensitivity.

These tests pin the narrow S1 contract only:

- ORM/schema/repository create, read and update of ``low``/``medium``/``high``
  and ``NULL`` (unclassified), with an explicit revoke through ``NULL``;
- omitted-vs-explicit-NULL update semantics;
- preservation of every non-sensitivity attribute;
- reader propagation and SQL filtering before result limits;
- retriever authorization with classified, unclassified and mixed evidence.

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
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.models import Relationship
from app.relational import (
    ConnectionDirection,
    ConnectionKind,
    RelationalReader,
    SensitivityProfile,
    combine_sensitivity,
)
from app.relational.retriever import (
    AmbiguityKind,
    BlockReason,
    EvidenceDisposition,
    RelationalRetriever,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    TargetResolution,
    default_scope,
)
from app.repositories.fact import FactRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.fact import FactCreate
from app.schemas.person import PersonCreate
from app.schemas.relationship import (
    RelationshipCreate,
    RelationshipRead,
    RelationshipSensitivityUpdate,
)
from app.schemas.source import SourceCreate


async def _two_persons(db: AsyncSession):
    people = PersonRepository(db)
    anchor = await people.create(PersonCreate(first_name="S1 Anchor"))
    target = await people.create(PersonCreate(first_name="S1 Target"))
    return anchor, target


async def _source(db: AsyncSession):
    return await SourceRepository(db).create(
        SourceCreate(source_type=SourceType.family_member)
    )


async def _relationship(
    db: AsyncSession,
    person_a_id: uuid.UUID,
    person_b_id: uuid.UUID,
    *,
    relationship_type: RelationshipType = RelationshipType.parent_of,
    status: RelationshipStatus = RelationshipStatus.verified,
    sensitivity_level: SensitivityLevel | None = None,
    source_id: uuid.UUID | None = None,
    valid_from: date | None = None,
    valid_to: date | None = None,
) -> Relationship:
    return await RelationshipRepository(db).create(
        RelationshipCreate(
            person_a_id=person_a_id,
            person_b_id=person_b_id,
            relationship_type=relationship_type,
            status=status,
            sensitivity_level=sensitivity_level,
            source_id=source_id,
            valid_from=valid_from,
            valid_to=valid_to,
        )
    )


async def _set_created_at(db: AsyncSession, relationship_id: uuid.UUID, value) -> None:
    await db.execute(
        update(Relationship)
        .where(Relationship.id == relationship_id)
        .values(created_at=value)
    )
    await db.commit()


async def _set_timestamps(
    db: AsyncSession,
    relationship_id: uuid.UUID,
    *,
    created_at: datetime,
    updated_at: datetime,
) -> None:
    """Seed both timestamps so an ``onupdate`` refresh is observable."""
    await db.execute(
        update(Relationship)
        .where(Relationship.id == relationship_id)
        .values(created_at=created_at, updated_at=updated_at)
    )
    await db.commit()


# ---------------------------------------------------------------------------
# Create / read: historical NULL, no class, and the three levels
# ---------------------------------------------------------------------------


async def test_create_without_classification_stores_null(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _relationship(db_session, anchor.id, target.id)

    assert created.sensitivity_level is None
    stored = (
        await db_session.execute(
            select(Relationship).where(Relationship.id == created.id)
        )
    ).scalar_one()
    assert stored.sensitivity_level is None
    # Historical rows keep NULL, and the read schema surfaces it as null.
    assert RelationshipRead.model_validate(stored).sensitivity_level is None


@pytest.mark.parametrize(
    "level",
    [SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.high],
)
async def test_create_and_read_each_level(
    db_session: AsyncSession, level: SensitivityLevel
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _relationship(
        db_session, anchor.id, target.id, sensitivity_level=level
    )

    assert created.sensitivity_level is level
    read = RelationshipRead.model_validate(created)
    assert read.sensitivity_level is level


@pytest.mark.parametrize("value", ["critical", "unclassified", "", "LOW"])
async def test_create_rejects_unknown_or_fourth_level(
    db_session: AsyncSession, value: str
) -> None:
    anchor, target = await _two_persons(db_session)
    with pytest.raises(ValidationError):
        RelationshipCreate(
            person_a_id=anchor.id,
            person_b_id=target.id,
            relationship_type=RelationshipType.parent_of,
            sensitivity_level=value,
        )


# ---------------------------------------------------------------------------
# Update as an internal primitive: levels, revoke, omitted vs explicit NULL
# ---------------------------------------------------------------------------


def test_update_schema_distinguishes_omitted_from_explicit_null() -> None:
    # Explicit NULL is valid: it is the revoke.
    assert (
        RelationshipSensitivityUpdate(sensitivity_level=None).sensitivity_level is None
    )
    assert (
        RelationshipSensitivityUpdate(
            sensitivity_level=SensitivityLevel.medium
        ).sensitivity_level
        is SensitivityLevel.medium
    )
    # Omitted is not silently accepted as NULL.
    with pytest.raises(ValidationError):
        RelationshipSensitivityUpdate()
    # Unknown/fourth values and extra fields are rejected.
    with pytest.raises(ValidationError):
        RelationshipSensitivityUpdate(sensitivity_level="unclassified")
    with pytest.raises(ValidationError):
        RelationshipSensitivityUpdate(sensitivity_level=None, status="verified")


@pytest.mark.parametrize(
    "status",
    [
        RelationshipStatus.verified,
        RelationshipStatus.probable,
        RelationshipStatus.pending,
        RelationshipStatus.rejected,
    ],
)
async def test_update_only_sensitivity_and_revoke_preserves_other_attributes(
    db_session: AsyncSession, status: RelationshipStatus
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _relationship(
        db_session,
        anchor.id,
        target.id,
        relationship_type=RelationshipType.child_of,
        status=status,
        source_id=source.id,
        valid_from=date(1980, 1, 1),
        valid_to=date(1990, 12, 31),
    )
    repo = RelationshipRepository(db_session)

    # Seed both timestamps far in the past so the ``updated_at`` refresh is
    # observable instead of depending on wall-clock resolution.
    seeded_created_at = datetime(2000, 1, 1, tzinfo=UTC)
    seeded_updated_at = datetime(2000, 1, 2, tzinfo=UTC)
    await _set_timestamps(
        db_session,
        created.id,
        created_at=seeded_created_at,
        updated_at=seeded_updated_at,
    )

    for level in (
        SensitivityLevel.low,
        SensitivityLevel.medium,
        SensitivityLevel.high,
        None,  # explicit revoke back to unclassified
    ):
        updated = await repo.set_sensitivity_level(created.id, level)
        assert updated is not None
        assert updated.id == created.id
        assert updated.sensitivity_level is level
        # Trust state, endpoints, type/direction, provenance and dates survive.
        assert updated.status is status
        assert updated.person_a_id == anchor.id
        assert updated.person_b_id == target.id
        assert updated.relationship_type is RelationshipType.child_of
        assert updated.source_id == source.id
        assert updated.valid_from == date(1980, 1, 1)
        assert updated.valid_to == date(1990, 12, 31)
        # ``created_at`` is immutable here; only ``updated_at`` is refreshed by
        # its ``onupdate``.
        assert updated.created_at == seeded_created_at
        assert updated.updated_at > seeded_updated_at

    # And the row count never changes: updates are in place.
    rows = (
        await db_session.execute(
            select(Relationship).where(Relationship.id == created.id)
        )
    ).all()
    assert len(rows) == 1


async def test_repository_update_requires_an_explicit_value(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _relationship(db_session, anchor.id, target.id)
    repo = RelationshipRepository(db_session)

    # Omitting the argument is a TypeError, not an implicit NULL write.
    with pytest.raises(TypeError):
        repo.set_sensitivity_level(created.id)

    assert await repo.set_sensitivity_level(uuid.uuid4(), None) is None


async def test_status_update_does_not_clear_sensitivity(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _relationship(
        db_session,
        anchor.id,
        target.id,
        status=RelationshipStatus.probable,
        sensitivity_level=SensitivityLevel.high,
    )
    updated = await RelationshipRepository(db_session).set_status(
        created.id, RelationshipStatus.verified
    )
    assert updated is not None
    assert updated.status is RelationshipStatus.verified
    assert updated.sensitivity_level is SensitivityLevel.high


# ---------------------------------------------------------------------------
# Reader: propagation and filtering before result limits
# ---------------------------------------------------------------------------


async def test_reader_propagates_stored_sensitivity_to_connection(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    repo = RelationshipRepository(db_session)
    levels = [
        SensitivityLevel.low,
        SensitivityLevel.medium,
        SensitivityLevel.high,
        None,
    ]
    created = []
    for level in levels:
        person = await PersonRepository(db_session).create(
            PersonCreate(first_name=f"S1 target {level}")
        )
        created.append(
            await repo.create(
                RelationshipCreate(
                    person_a_id=anchor.id,
                    person_b_id=person.id,
                    relationship_type=RelationshipType.parent_of,
                    sensitivity_level=level,
                )
            )
        )

    connections = await RelationalReader(db_session).relationships_for_persons(
        [anchor.id]
    )
    by_record = {connection.backing_record_id: connection for connection in connections}
    for relationship, level in zip(created, levels, strict=True):
        connection = by_record[relationship.id]
        assert connection.kind is ConnectionKind.relationship
        assert connection.sensitivity_level is level


async def test_reader_propagates_stored_sensitivity_to_incoming_connection(
    db_session: AsyncSession,
) -> None:
    """The incoming projection (anchor is ``person_b``) keeps the stored level.

    ``relationships_for_persons`` derives a semantically inverted connection
    when the anchor is the stored ``person_b``. That second projection must
    carry the same stored ``sensitivity_level`` rather than silently dropping
    it to unclassified.
    """
    anchor, other = await _two_persons(db_session)
    repository = RelationshipRepository(db_session)
    stored = await repository.create(
        RelationshipCreate(
            person_a_id=other.id,
            person_b_id=anchor.id,
            relationship_type=RelationshipType.parent_of,
            sensitivity_level=SensitivityLevel.high,
        )
    )

    connections = await RelationalReader(db_session).relationships_for_persons(
        [anchor.id]
    )
    incoming = next(
        connection
        for connection in connections
        if connection.backing_record_id == stored.id
    )
    assert incoming.direction is ConnectionDirection.incoming
    assert incoming.origin_person_id == anchor.id
    assert incoming.target_person_id == other.id
    assert incoming.connection_type == RelationshipType.child_of.value
    assert incoming.stored_type == RelationshipType.parent_of.value
    assert incoming.sensitivity_level is SensitivityLevel.high


async def test_reader_filters_sensitivity_before_limit(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    repo = RelationshipRepository(db_session)
    people = PersonRepository(db_session)

    high_ids = []
    for index in range(5):
        person = await people.create(PersonCreate(first_name=f"High {index}"))
        relationship = await repo.create(
            RelationshipCreate(
                person_a_id=anchor.id,
                person_b_id=person.id,
                relationship_type=RelationshipType.parent_of,
                sensitivity_level=SensitivityLevel.high,
            )
        )
        # Guarantee the protected rows sort before the allowed rows.
        await _set_created_at(
            db_session,
            relationship.id,
            datetime(2020, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
        )
        high_ids.append(relationship.id)

    low = await repo.create(
        RelationshipCreate(
            person_a_id=anchor.id,
            person_b_id=(await people.create(PersonCreate(first_name="Low"))).id,
            relationship_type=RelationshipType.parent_of,
            sensitivity_level=SensitivityLevel.low,
        )
    )
    await _set_created_at(db_session, low.id, datetime(2030, 1, 1, tzinfo=UTC))

    reader = RelationalReader(db_session)
    # Filtering in SQL before ``limit`` means protected rows cannot consume the
    # single allowed slot.
    filtered = await reader.relationships_for_persons(
        [anchor.id], sensitivity_levels=[SensitivityLevel.low], limit=1
    )
    assert [connection.backing_record_id for connection in filtered] == [low.id]
    assert all(
        connection.sensitivity_level is SensitivityLevel.low for connection in filtered
    )

    # Without the filter the same limit returns a protected row, proving the
    # limit alone is not what excluded it.
    unfiltered = await reader.relationships_for_persons([anchor.id], limit=1)
    assert unfiltered[0].backing_record_id in high_ids


async def test_reader_unclassified_is_null_never_low(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    created = await _relationship(db_session, anchor.id, target.id)
    reader = RelationalReader(db_session)

    default = await reader.relationships_for_persons([anchor.id])
    assert default[0].sensitivity_level is None
    assert default[0].sensitivity_level is not SensitivityLevel.low

    excluded = await reader.relationships_for_persons(
        [anchor.id], sensitivity_levels=[SensitivityLevel.low]
    )
    assert excluded == []

    included = await reader.relationships_for_persons(
        [anchor.id],
        sensitivity_levels=[SensitivityLevel.low],
        include_unclassified=True,
    )
    assert [connection.backing_record_id for connection in included] == [created.id]
    assert included[0].sensitivity_level is None


# ---------------------------------------------------------------------------
# Pure combine contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "levels,expected_max,expected_unclassified,expected_fully_classified",
    [
        ([], None, False, False),
        ([None], None, True, False),
        ([SensitivityLevel.low], SensitivityLevel.low, False, True),
        (
            [SensitivityLevel.high, SensitivityLevel.low],
            SensitivityLevel.high,
            False,
            True,
        ),
        ([SensitivityLevel.high, None], SensitivityLevel.high, True, False),
        (
            [SensitivityLevel.medium, None, SensitivityLevel.low],
            SensitivityLevel.medium,
            True,
            False,
        ),
    ],
)
def test_combine_sensitivity_preserves_max_and_unclassified(
    levels,
    expected_max,
    expected_unclassified,
    expected_fully_classified,
) -> None:
    profile = combine_sensitivity(levels)
    assert profile == SensitivityProfile(
        max_classified=expected_max,
        has_unclassified=expected_unclassified,
    )
    assert profile.fully_classified is expected_fully_classified


# ---------------------------------------------------------------------------
# Retriever: classified levels, unclassified default, mixed evidence
# ---------------------------------------------------------------------------


def _relation_query(
    anchor_id, *, max_sensitivity, allow_unclassified, diagnostics=True
):
    return StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(anchor_id,),
        target=RetrievalTarget(relationship_types=frozenset({"parent_of"})),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            max_sensitivity=max_sensitivity,
            allow_unclassified=allow_unclassified,
            authorized_diagnostics=diagnostics,
        ),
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
        (SensitivityLevel.low, SensitivityLevel.low, True),
        (SensitivityLevel.medium, SensitivityLevel.low, False),
        (SensitivityLevel.medium, SensitivityLevel.medium, True),
        (SensitivityLevel.high, SensitivityLevel.medium, False),
        (SensitivityLevel.high, SensitivityLevel.high, True),
    ],
)
async def test_retriever_authorizes_classified_levels_at_or_below_threshold(
    db_session: AsyncSession, level, max_sensitivity, authorized
) -> None:
    anchor, target = await _two_persons(db_session)
    await _relationship(db_session, anchor.id, target.id, sensitivity_level=level)
    report = await RelationalRetriever(db_session).retrieve(
        _relation_query(
            anchor.id,
            max_sensitivity=max_sensitivity,
            allow_unclassified=False,
        )
    )
    if authorized:
        assert report.evidence_authorized
        result = report.evidence_authorized[0]
        assert result.sensitivity is level
        assert result.sensitivity_classified is True
    else:
        assert report.evidence_authorized == ()
        assert BlockReason.sensitivity_above_threshold in _diagnostic_reasons(report)


async def test_retriever_unclassified_blocks_by_default_and_lab_opt_in(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    await _relationship(db_session, anchor.id, target.id)
    retriever = RelationalRetriever(db_session)

    blocked = await retriever.retrieve(
        _relation_query(
            anchor.id, max_sensitivity=SensitivityLevel.low, allow_unclassified=False
        )
    )
    assert blocked.evidence_authorized == ()
    assert BlockReason.unclassified_sensitivity in _diagnostic_reasons(blocked)

    opted_in = await retriever.retrieve(
        _relation_query(
            anchor.id, max_sensitivity=SensitivityLevel.low, allow_unclassified=True
        )
    )
    assert opted_in.evidence_authorized
    result = opted_in.evidence_authorized[0]
    assert result.sensitivity is None
    assert result.sensitivity_classified is False


async def test_retriever_mixed_high_and_unclassified_evidence_is_not_promoted(
    db_session: AsyncSession,
) -> None:
    """A classified hop must not promote a required unclassified fact.

    The related-fact path requires both the relationship hop and the fact
    evidence. The hop is ``high`` (inside the threshold) and the fact is
    unclassified (facts still have no sensitivity column). The path stays
    blocked, and the combined profile preserves ``max_classified=high`` plus
    ``has_unclassified=True`` for diagnostics.
    """
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.high,
        source_id=source.id,
    )
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=target.id,
            fact_type="residence",
            value_text="Mixed profile town",
            status="verified",
            source_id=source.id,
        )
    )

    query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(anchor.id,),
        target=RetrievalTarget(
            relationship_types=frozenset({"parent_of"}),
            fact_types=frozenset({"residence"}),
        ),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            max_sensitivity=SensitivityLevel.high,
            allow_unclassified=False,
            authorized_diagnostics=True,
        ),
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.evidence_authorized == ()
    blocked = _diagnostic_blocked(report)
    assert blocked
    mixed = blocked[0]
    assert mixed.disposition is EvidenceDisposition.blocked
    assert mixed.sensitivity is SensitivityLevel.high
    assert mixed.sensitivity_classified is False
    assert BlockReason.unclassified_sensitivity in mixed.block_reasons
    assert report.target_resolution is not TargetResolution.resolved


async def test_related_fact_preserves_hop_unclassified_without_fact_rows(
    db_session: AsyncSession,
) -> None:
    """The hop's ``has_unclassified`` survives the fact combination.

    Two relationship rows reach the same target: one ``high`` and one ``NULL``
    (unclassified). With ``allow_unclassified=True`` both hops are authorized
    and form one path whose combined profile is ``max_classified=high`` plus
    ``has_unclassified=True``. The fact read returns no rows, so combining only
    ``hop_result.sensitivity`` would drop the unclassified flag and misreport
    the result as fully classified ``high``.
    """
    anchor, target = await _two_persons(db_session)
    await _relationship(
        db_session, anchor.id, target.id, sensitivity_level=SensitivityLevel.high
    )
    await _relationship(db_session, anchor.id, target.id, sensitivity_level=None)

    query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(anchor.id,),
        target=RetrievalTarget(
            relationship_types=frozenset({"parent_of"}),
            fact_types=frozenset({"residence"}),
        ),
        scope=default_scope(
            allowed_relationship_types=["parent_of"],
            max_sensitivity=SensitivityLevel.high,
            allow_unclassified=True,
            authorized_diagnostics=True,
        ),
    )
    report = await RelationalRetriever(db_session).retrieve(query)

    assert report.target_resolution is TargetResolution.not_found
    assert report.diagnostics is not None
    result = report.diagnostics.results[0]
    assert result.disposition is EvidenceDisposition.blocked
    assert BlockReason.no_data in result.block_reasons
    # Both relationship hops form the path, and the combined profile keeps the
    # highest classified level *and* the unclassified hop it shares the path
    # with, even though there are zero fact rows.
    assert len(result.path) == 2
    assert result.sensitivity is SensitivityLevel.high
    assert result.sensitivity_classified is False


async def test_retriever_ambiguity_is_preserved_with_classified_relationships(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    people = PersonRepository(db_session)
    second = await people.create(PersonCreate(first_name="S1 Second target"))
    repo = RelationshipRepository(db_session)
    for person in (target, second):
        await repo.create(
            RelationshipCreate(
                person_a_id=anchor.id,
                person_b_id=person.id,
                relationship_type=RelationshipType.parent_of,
                sensitivity_level=SensitivityLevel.low,
            )
        )

    report = await RelationalRetriever(db_session).retrieve(
        _relation_query(
            anchor.id,
            max_sensitivity=SensitivityLevel.low,
            allow_unclassified=False,
        )
    )
    assert report.ambiguity.kind is AmbiguityKind.ambiguous_relation
    assert len(report.evidence_authorized) == 2
    assert {result.sensitivity for result in report.evidence_authorized} == {
        SensitivityLevel.low
    }


async def test_retriever_truncation_is_not_not_found_with_classified_relationships(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
    )
    query = _relation_query(
        anchor.id,
        max_sensitivity=SensitivityLevel.low,
        allow_unclassified=False,
    )
    query = replace(
        query,
        budget=replace(query.budget, max_relationship_rows=0),
    )
    report = await RelationalRetriever(db_session).retrieve(query)
    assert report.evidence_authorized == ()
    assert report.truncated is True
    assert BlockReason.budget_exceeded in report.exclusions
    assert report.target_resolution.value != "not_found"
