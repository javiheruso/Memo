"""S2 tests: explicit, nullable fact sensitivity.

These tests pin the narrow S2 contract only:

- ORM/schema/repository create, read and update of ``low``/``medium``/``high``
  and ``NULL`` (unclassified), with an explicit revoke through ``NULL``;
- omitted-vs-explicit-NULL update semantics;
- preservation of every non-sensitivity attribute;
- reader propagation and SQL filtering before result limits;
- retriever authorization with classified, unclassified and mixed relationship
  plus fact evidence, including the related-fact path;
- withheld states and probable no-promotion;
- ambiguity and truncation preservation.

No conversational integration, router, context builder, responder, policy,
RBAC, public endpoint, index or real database is touched.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    FactStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.models import Fact
from app.relational import (
    ConnectionKind,
    RelationalReader,
    combine_sensitivity,
)
from app.relational.retriever import (
    AmbiguityKind,
    BlockReason,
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
from app.schemas.fact import FactCreate, FactRead, FactSensitivityUpdate
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate


async def _two_persons(db: AsyncSession):
    people = PersonRepository(db)
    anchor = await people.create(PersonCreate(first_name="S2 Anchor"))
    target = await people.create(PersonCreate(first_name="S2 Target"))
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
):
    return await RelationshipRepository(db).create(
        RelationshipCreate(
            person_a_id=person_a_id,
            person_b_id=person_b_id,
            relationship_type=relationship_type,
            status=status,
            sensitivity_level=sensitivity_level,
            source_id=source_id,
        )
    )


async def _fact(
    db: AsyncSession,
    subject_person_id: uuid.UUID,
    *,
    fact_type: str = "residence",
    value_text: str | None = "Villamar",
    value_date: date | None = None,
    value_number: Decimal | None = None,
    related_person_id: uuid.UUID | None = None,
    place_text: str | None = None,
    valid_from: date | None = None,
    valid_to: date | None = None,
    status: FactStatus = FactStatus.verified,
    sensitivity_level: SensitivityLevel | None = None,
    source_id: uuid.UUID | None = None,
    notes: str | None = None,
):
    return await FactRepository(db).create(
        FactCreate(
            subject_person_id=subject_person_id,
            fact_type=fact_type,
            value_text=value_text,
            value_date=value_date,
            value_number=value_number,
            related_person_id=related_person_id,
            place_text=place_text,
            valid_from=valid_from,
            valid_to=valid_to,
            status=status,
            sensitivity_level=sensitivity_level,
            source_id=source_id,
            notes=notes,
        )
    )


async def _set_fact_timestamps(
    db: AsyncSession,
    fact_id: uuid.UUID,
    *,
    created_at: datetime,
    updated_at: datetime,
) -> None:
    await db.execute(
        update(Fact)
        .where(Fact.id == fact_id)
        .values(created_at=created_at, updated_at=updated_at)
    )
    await db.commit()


# ---------------------------------------------------------------------------
# Create / read: historical NULL, no class, and the three levels
# ---------------------------------------------------------------------------


async def test_create_without_classification_stores_null(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _fact(db_session, anchor.id, source_id=source.id)

    assert created.sensitivity_level is None
    stored = (
        await db_session.execute(select(Fact).where(Fact.id == created.id))
    ).scalar_one()
    assert stored.sensitivity_level is None
    # Historical rows keep NULL, and the read schema surfaces it as null.
    assert FactRead.model_validate(stored).sensitivity_level is None


@pytest.mark.parametrize(
    "level",
    [SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.high],
)
async def test_create_and_read_each_level(
    db_session: AsyncSession, level: SensitivityLevel
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _fact(
        db_session, anchor.id, sensitivity_level=level, source_id=source.id
    )

    assert created.sensitivity_level is level
    read = FactRead.model_validate(created)
    assert read.sensitivity_level is level


@pytest.mark.parametrize("value", ["critical", "unclassified", "", "LOW"])
async def test_create_rejects_unknown_or_fourth_level(
    db_session: AsyncSession, value: str
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    with pytest.raises(ValidationError):
        FactCreate(
            subject_person_id=anchor.id,
            fact_type="residence",
            sensitivity_level=value,
            source_id=source.id,
        )


# ---------------------------------------------------------------------------
# Update as an internal primitive: levels, revoke, omitted vs explicit NULL
# ---------------------------------------------------------------------------


def test_update_schema_distinguishes_omitted_from_explicit_null() -> None:
    # Explicit NULL is valid: it is the revoke.
    assert FactSensitivityUpdate(sensitivity_level=None).sensitivity_level is None
    assert (
        FactSensitivityUpdate(
            sensitivity_level=SensitivityLevel.medium
        ).sensitivity_level
        is SensitivityLevel.medium
    )
    # Omitted is not silently accepted as NULL.
    with pytest.raises(ValidationError):
        FactSensitivityUpdate()
    # Unknown/fourth values and extra fields are rejected.
    with pytest.raises(ValidationError):
        FactSensitivityUpdate(sensitivity_level="unclassified")
    with pytest.raises(ValidationError):
        FactSensitivityUpdate(sensitivity_level=None, status="verified")


@pytest.mark.parametrize(
    "status",
    [
        FactStatus.verified,
        FactStatus.probable,
        FactStatus.pending,
        FactStatus.rejected,
    ],
)
async def test_update_only_sensitivity_and_revoke_preserves_other_attributes(
    db_session: AsyncSession, status: FactStatus
) -> None:
    anchor, related = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _fact(
        db_session,
        anchor.id,
        fact_type="residence",
        value_text=None,
        value_date=date(1985, 1, 1),
        value_number=Decimal("42.5"),
        related_person_id=related.id,
        place_text="Old Harbour",
        valid_from=date(1980, 1, 1),
        valid_to=date(1990, 12, 31),
        status=status,
        source_id=source.id,
        notes="preserve me",
    )
    repo = FactRepository(db_session)

    # Seed both timestamps far in the past so the ``updated_at`` refresh is
    # observable instead of depending on wall-clock resolution.
    seeded_created_at = datetime(2000, 1, 1, tzinfo=UTC)
    seeded_updated_at = datetime(2000, 1, 2, tzinfo=UTC)
    await _set_fact_timestamps(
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
        # Every non-sensitivity attribute survives.
        assert updated.status is status
        assert updated.subject_person_id == anchor.id
        assert updated.fact_type == "residence"
        assert updated.value_text is None
        assert updated.value_date == date(1985, 1, 1)
        assert updated.value_number == Decimal("42.5")
        assert updated.related_person_id == related.id
        assert updated.place_text == "Old Harbour"
        assert updated.valid_from == date(1980, 1, 1)
        assert updated.valid_to == date(1990, 12, 31)
        assert updated.source_id == source.id
        assert updated.notes == "preserve me"
        # ``created_at`` is immutable here; only ``updated_at`` is refreshed by
        # its ``onupdate``.
        assert updated.created_at == seeded_created_at
        assert updated.updated_at > seeded_updated_at

    rows = (await db_session.execute(select(Fact).where(Fact.id == created.id))).all()
    assert len(rows) == 1


async def test_repository_update_requires_an_explicit_value(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _fact(db_session, anchor.id, source_id=source.id)
    repo = FactRepository(db_session)

    # Omitting the argument is a TypeError, not an implicit NULL write.
    with pytest.raises(TypeError):
        repo.set_sensitivity_level(created.id)

    assert await repo.set_sensitivity_level(uuid.uuid4(), None) is None


# ---------------------------------------------------------------------------
# Reader: propagation and filtering before result limits
# ---------------------------------------------------------------------------


async def _relational_fact(
    db: AsyncSession,
    subject_person_id: uuid.UUID,
    related_person_id: uuid.UUID,
    *,
    sensitivity_level: SensitivityLevel | None,
    fact_type: str = "parent_of",
    source_id: uuid.UUID | None = None,
):
    return await _fact(
        db,
        subject_person_id,
        fact_type=fact_type,
        value_text=None,
        related_person_id=related_person_id,
        sensitivity_level=sensitivity_level,
        source_id=source_id,
    )


async def test_reader_propagates_stored_sensitivity_to_related_fact_connection(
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
    for level in levels:
        related = await people.create(PersonCreate(first_name=f"S2 related {level}"))
        created.append(
            await _relational_fact(
                db_session,
                anchor.id,
                related.id,
                sensitivity_level=level,
                source_id=source.id,
            )
        )

    connections = await RelationalReader(db_session).relational_facts_for_persons(
        [anchor.id]
    )
    by_record = {connection.backing_record_id: connection for connection in connections}
    for fact, level in zip(created, levels, strict=True):
        connection = by_record[fact.id]
        assert connection.kind is ConnectionKind.related_fact
        assert connection.sensitivity_level is level


async def test_reader_filters_fact_sensitivity_before_limit(
    db_session: AsyncSession,
) -> None:
    anchor, _ = await _two_persons(db_session)
    source = await _source(db_session)
    people = PersonRepository(db_session)

    high_ids = []
    for index in range(5):
        related = await people.create(PersonCreate(first_name=f"S2 High {index}"))
        fact = await _relational_fact(
            db_session,
            anchor.id,
            related.id,
            sensitivity_level=SensitivityLevel.high,
            source_id=source.id,
        )
        await _set_fact_timestamps(
            db_session,
            fact.id,
            created_at=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
            updated_at=datetime(2020, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
        )
        high_ids.append(fact.id)

    low_related = await people.create(PersonCreate(first_name="S2 Low"))
    low = await _relational_fact(
        db_session,
        anchor.id,
        low_related.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    await _set_fact_timestamps(
        db_session,
        low.id,
        created_at=datetime(2030, 1, 1, tzinfo=UTC),
        updated_at=datetime(2030, 1, 1, tzinfo=UTC),
    )

    reader = RelationalReader(db_session)
    # Filtering in SQL before ``limit`` means protected rows cannot consume the
    # single allowed slot.
    filtered = await reader.relational_facts_for_persons(
        [anchor.id], sensitivity_levels=[SensitivityLevel.low], limit=1
    )
    assert [connection.backing_record_id for connection in filtered] == [low.id]
    assert all(
        connection.sensitivity_level is SensitivityLevel.low for connection in filtered
    )

    # Without the filter the same limit returns a protected row, proving the
    # limit alone is not what excluded it.
    unfiltered = await reader.relational_facts_for_persons([anchor.id], limit=1)
    assert unfiltered[0].backing_record_id in high_ids


async def test_reader_fact_unclassified_is_null_never_low(
    db_session: AsyncSession,
) -> None:
    anchor, related = await _two_persons(db_session)
    source = await _source(db_session)
    created = await _relational_fact(
        db_session,
        anchor.id,
        related.id,
        sensitivity_level=None,
        source_id=source.id,
    )
    reader = RelationalReader(db_session)

    default = await reader.relational_facts_for_persons([anchor.id])
    assert default[0].sensitivity_level is None
    assert default[0].sensitivity_level is not SensitivityLevel.low

    excluded = await reader.relational_facts_for_persons(
        [anchor.id], sensitivity_levels=[SensitivityLevel.low]
    )
    assert excluded == []

    included = await reader.relational_facts_for_persons(
        [anchor.id],
        sensitivity_levels=[SensitivityLevel.low],
        include_unclassified=True,
    )
    assert [connection.backing_record_id for connection in included] == [created.id]
    assert included[0].sensitivity_level is None


# ---------------------------------------------------------------------------
# Retriever: FactEvidence propagation and path combination
# ---------------------------------------------------------------------------


def _related_fact_query(
    anchor_id: uuid.UUID,
    *,
    max_sensitivity: SensitivityLevel,
    allow_unclassified: bool = False,
    require_verified: bool = False,
    explore_withheld: bool = False,
    fact_types: frozenset[str] = frozenset({"residence"}),
    relationship_types: frozenset[str] = frozenset({"parent_of"}),
) -> StructuredQuery:
    return StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(anchor_id,),
        target=RetrievalTarget(
            relationship_types=relationship_types,
            fact_types=fact_types,
        ),
        scope=default_scope(
            allowed_relationship_types=sorted(relationship_types),
            max_sensitivity=max_sensitivity,
            allow_unclassified=allow_unclassified,
            require_verified=require_verified,
            explore_withheld=explore_withheld,
            authorized_diagnostics=True,
        ),
    )


def _diagnostic_results(report):
    return report.diagnostics.results if report.diagnostics is not None else ()


def _diagnostic_blocked(report):
    return report.diagnostics.blocked if report.diagnostics is not None else ()


def _diagnostic_reasons(report) -> set[BlockReason]:
    return {
        reason
        for result in _diagnostic_blocked(report)
        for reason in result.block_reasons
    }


async def test_retriever_propagates_fact_sensitivity_to_fact_evidence(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        value_text="Villamar",
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    )
    assert report.evidence_authorized
    result = report.evidence_authorized[0]
    assert result.fact_evidence
    fact_evidence = result.fact_evidence[0]
    assert fact_evidence.text == "Villamar"
    assert fact_evidence.sensitivity is SensitivityLevel.low
    # Path combines relationship + fact evidence.
    assert result.sensitivity is SensitivityLevel.low
    assert result.sensitivity_classified is True


@pytest.mark.parametrize(
    "relationship_level,fact_level,max_sensitivity,authorized",
    [
        (SensitivityLevel.low, SensitivityLevel.low, SensitivityLevel.low, True),
        (SensitivityLevel.low, SensitivityLevel.high, SensitivityLevel.low, False),
        (SensitivityLevel.low, SensitivityLevel.medium, SensitivityLevel.low, False),
        (
            SensitivityLevel.medium,
            SensitivityLevel.medium,
            SensitivityLevel.medium,
            True,
        ),
        (SensitivityLevel.high, SensitivityLevel.high, SensitivityLevel.high, True),
        (SensitivityLevel.high, SensitivityLevel.low, SensitivityLevel.low, False),
    ],
)
async def test_retriever_requires_both_relationship_and_fact_to_pass(
    db_session: AsyncSession,
    relationship_level,
    fact_level,
    max_sensitivity,
    authorized,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=relationship_level,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        sensitivity_level=fact_level,
        source_id=source.id,
    )

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=max_sensitivity)
    )
    if authorized:
        assert report.evidence_authorized
        result = report.evidence_authorized[0]
        assert result.sensitivity_classified is True
        assert (
            result.sensitivity
            is combine_sensitivity([relationship_level, fact_level]).max_classified
        )
    else:
        assert report.evidence_authorized == ()
        # A relationship that passes never authorizes a fact above threshold.
        reasons = _diagnostic_reasons(report)
        assert (
            BlockReason.sensitivity_above_threshold in reasons
            or BlockReason.unclassified_sensitivity in reasons
        )


async def test_relationship_low_never_authorizes_fact_high(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        sensitivity_level=SensitivityLevel.high,
        source_id=source.id,
    )

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    )
    assert report.evidence_authorized == ()
    blocked = _diagnostic_blocked(report)
    assert blocked
    # The combined profile keeps the highest classified level on the path.
    assert blocked[0].sensitivity is SensitivityLevel.high
    assert blocked[0].sensitivity_classified is True
    assert BlockReason.sensitivity_above_threshold in blocked[0].block_reasons


async def test_high_plus_unclassified_preserves_max_and_flag(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.high,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        sensitivity_level=None,  # unclassified, never low
        source_id=source.id,
    )

    # Safe default: the unclassified required fact blocks the path.
    blocked_report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.high)
    )
    assert blocked_report.evidence_authorized == ()
    blocked = _diagnostic_blocked(blocked_report)[0]
    assert blocked.sensitivity is SensitivityLevel.high
    assert blocked.sensitivity_classified is False
    assert BlockReason.unclassified_sensitivity in blocked.block_reasons

    # Lab opt-in authorizes both, but the result stays explicitly unclassified.
    opted_in = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(
            anchor.id,
            max_sensitivity=SensitivityLevel.high,
            allow_unclassified=True,
        )
    )
    assert opted_in.evidence_authorized
    result = opted_in.evidence_authorized[0]
    assert result.sensitivity is SensitivityLevel.high
    assert result.sensitivity_classified is False


@pytest.mark.parametrize(
    "status,withheld,blocked_reason",
    [
        (FactStatus.pending, True, BlockReason.state_withheld),
        (FactStatus.rejected, True, BlockReason.state_withheld),
    ],
)
async def test_pending_and_rejected_facts_are_withheld(
    db_session: AsyncSession, status, withheld, blocked_reason
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        status=status,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(
            anchor.id,
            max_sensitivity=SensitivityLevel.low,
            explore_withheld=withheld,
        )
    )
    assert report.evidence_authorized == ()
    assert blocked_reason in _diagnostic_reasons(report)


async def test_probable_fact_never_promoted_to_verified(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        status=FactStatus.probable,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    )
    assert report.evidence_authorized
    result = report.evidence_authorized[0]
    assert result.trust == "probable"
    assert result.trust != "verified"

    # Requiring verified evidence withholds the probable fact instead of
    # promoting it.
    strict = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(
            anchor.id,
            max_sensitivity=SensitivityLevel.low,
            require_verified=True,
        )
    )
    assert strict.evidence_authorized == ()
    assert BlockReason.probable_not_verified in _diagnostic_reasons(strict)


async def test_ambiguity_is_preserved_with_classified_facts(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    second = await PersonRepository(db_session).create(
        PersonCreate(first_name="S2 Second child")
    )
    for person in (target, second):
        await _relationship(
            db_session,
            anchor.id,
            person.id,
            sensitivity_level=SensitivityLevel.low,
            source_id=source.id,
        )
        await _fact(
            db_session,
            person.id,
            sensitivity_level=SensitivityLevel.low,
            source_id=source.id,
        )

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    )
    assert report.ambiguity.kind is AmbiguityKind.ambiguous_relation
    # Facts are never read when the relationship target is ambiguous.
    assert all(not result.fact_evidence for result in _diagnostic_results(report))


async def test_fact_truncation_is_not_not_found(
    db_session: AsyncSession,
) -> None:
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(
        db_session,
        anchor.id,
        target.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    await _fact(
        db_session,
        target.id,
        sensitivity_level=SensitivityLevel.low,
        source_id=source.id,
    )
    query = _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.low)
    query = replace(query, budget=replace(query.budget, max_fact_rows=0))

    report = await RelationalRetriever(db_session).retrieve(query)
    assert report.evidence_authorized == ()
    assert report.truncated is True
    assert BlockReason.budget_exceeded in report.exclusions
    assert report.target_resolution is not TargetResolution.not_found


async def test_unclassified_relationship_and_fact_block_by_default(
    db_session: AsyncSession,
) -> None:
    """The pre-S2 state still blocks the objective by default."""
    anchor, target = await _two_persons(db_session)
    source = await _source(db_session)
    await _relationship(db_session, anchor.id, target.id, source_id=source.id)
    await _fact(db_session, target.id, source_id=source.id)

    report = await RelationalRetriever(db_session).retrieve(
        _related_fact_query(anchor.id, max_sensitivity=SensitivityLevel.high)
    )
    assert report.evidence_authorized == ()
    assert BlockReason.unclassified_sensitivity in _diagnostic_reasons(report)
