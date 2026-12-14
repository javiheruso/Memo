"""Runs the fictional S4.1 event profiles through the real B2 retriever.

For each profile the harness seeds an isolated fictional family and asks the
read-only B2 ``participants`` operation (event domain) under increasing
sensitivity thresholds. It reports which event participants were authorized and
how many were blocked as unclassified or above threshold.

Nothing here writes to the conversational pipeline, touches media or changes the
original B0/B1/B2/S1/S2 cases.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.domain.enums import EventStatus, SensitivityLevel, SourceType
from app.relational.retriever import (
    BlockReason,
    ParticipantDomain,
    RelationalRetriever,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    default_scope,
)
from app.repositories.event import EventRepository
from app.repositories.person import PersonRepository
from app.repositories.source import SourceRepository
from app.schemas.event import EventCreate, EventPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.source import SourceCreate
from benchmarks.relational_sensitivity_s4_1.cases import (
    BASELINE_EVENTS,
    CLASSIFIED_EVENTS,
    ProfileEvent,
)

_SCOPES: tuple[SensitivityLevel, ...] = (
    SensitivityLevel.low,
    SensitivityLevel.medium,
    SensitivityLevel.high,
)


@dataclass(frozen=True, slots=True)
class ProfileRow:
    profile: str
    max_sensitivity: SensitivityLevel
    allow_unclassified: bool
    authorized_events: tuple[str, ...]
    blocked_unclassified: int
    blocked_above_threshold: int


async def _seed_profile(
    session,
    label: str,
    events: tuple[ProfileEvent, ...],
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    people = PersonRepository(session)
    source = await SourceRepository(session).create(
        SourceCreate(source_type=SourceType.system)
    )
    anchor = await people.create(PersonCreate(first_name=f"{label} anchor"))
    base_start = datetime(2030, 1, 1, tzinfo=UTC)
    ids: dict[str, uuid.UUID] = {}
    for index, item in enumerate(events):
        target = await people.create(PersonCreate(first_name=f"{label} {item.key}"))
        await EventRepository(session).create(
            EventCreate(
                title=f"{label} {item.key} event",
                start_at=base_start + timedelta(minutes=index),
                status=item.status if item.status else EventStatus.planned,
                sensitivity_level=item.sensitivity_level,
                source_id=source.id,
                people=[
                    EventPersonCreate(person_id=anchor.id, role="host"),
                    EventPersonCreate(person_id=target.id, role="guest"),
                ],
            )
        )
        ids[item.key] = target.id
    return anchor.id, ids


async def _evaluate_events(
    session,
    anchor_id: uuid.UUID,
    target_ids: dict[str, uuid.UUID],
    max_sensitivity: SensitivityLevel,
    allow_unclassified: bool,
) -> tuple[tuple[str, ...], int, int]:
    query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(anchor_id,),
        target=RetrievalTarget(participant_domain=ParticipantDomain.event),
        scope=default_scope(
            max_sensitivity=max_sensitivity,
            allow_unclassified=allow_unclassified,
            authorized_diagnostics=True,
        ),
    )
    report = await RelationalRetriever(session).retrieve(query)
    authorized = tuple(
        key
        for key, person_id in target_ids.items()
        if person_id in report.authorized_target_ids
    )
    blocked = report.diagnostics.blocked if report.diagnostics is not None else ()
    blocked_unclassified = sum(
        1
        for result in blocked
        if BlockReason.unclassified_sensitivity in result.block_reasons
    )
    blocked_above_threshold = sum(
        1
        for result in blocked
        if BlockReason.sensitivity_above_threshold in result.block_reasons
    )
    return authorized, blocked_unclassified, blocked_above_threshold


async def run_profile_matrix(session) -> list[ProfileRow]:
    """Seed both profiles and return one row per (profile, scope) pair."""
    rows: list[ProfileRow] = []
    for profile_name, events in (
        ("b2_unclassified_events", BASELINE_EVENTS),
        ("s4_1_classified_events", CLASSIFIED_EVENTS),
    ):
        anchor_id, ids = await _seed_profile(session, profile_name, events)
        for max_sensitivity in _SCOPES:
            for allow_unclassified in (False, True):
                (
                    authorized,
                    blocked_unclassified,
                    blocked_above_threshold,
                ) = await _evaluate_events(
                    session,
                    anchor_id,
                    ids,
                    max_sensitivity,
                    allow_unclassified,
                )
                rows.append(
                    ProfileRow(
                        profile=profile_name,
                        max_sensitivity=max_sensitivity,
                        allow_unclassified=allow_unclassified,
                        authorized_events=tuple(sorted(authorized)),
                        blocked_unclassified=blocked_unclassified,
                        blocked_above_threshold=blocked_above_threshold,
                    )
                )
    return rows


def format_rows(rows: list[ProfileRow]) -> str:
    header = (
        "profile | max_sensitivity | allow_unclassified | authorized_events | "
        "blocked_unclassified | blocked_above_threshold"
    )
    lines = [header, "-" * len(header)]
    for row in rows:
        lines.append(
            f"{row.profile} | {row.max_sensitivity.value} | "
            f"{row.allow_unclassified} | "
            f"{','.join(row.authorized_events) or '-'} | "
            f"{row.blocked_unclassified} | {row.blocked_above_threshold}"
        )
    return "\n".join(lines)


__all__ = [
    "ProfileRow",
    "format_rows",
    "run_profile_matrix",
]
