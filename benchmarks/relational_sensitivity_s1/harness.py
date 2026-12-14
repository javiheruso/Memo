"""Runs the fictional S1 profile through the real B2 retriever.

The harness seeds two disjoint fictional families in the caller's session: one
with every relationship left unclassified (the B2 baseline behaviour) and one
with explicit ``low``/``medium``/``high``/``NULL`` classifications. It then asks
the same read-only retriever the same typed questions under increasing
sensitivity thresholds and reports what was authorized and why the rest was
blocked.

Nothing here writes to the conversational pipeline, and the original B0/B1/B2
cases are never imported or modified.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.enums import RelationshipType, SensitivityLevel, SourceType
from app.relational.retriever import (
    BlockReason,
    RelationalRetriever,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    default_scope,
)
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from benchmarks.relational_sensitivity_s1.cases import (
    BASELINE_PROFILE,
    CLASSIFIED_PROFILE,
    RELATIONSHIP_TYPE_ORDER,
    ProfileRelationship,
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
    authorized: tuple[str, ...]
    blocked_unclassified: int
    blocked_above_threshold: int


async def _seed_profile(
    session,
    label: str,
    relationships: tuple[ProfileRelationship, ...],
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    people = PersonRepository(session)
    source = await SourceRepository(session).create(
        SourceCreate(source_type=SourceType.system)
    )
    anchor = await people.create(PersonCreate(first_name=f"{label} anchor"))

    ids: dict[str, uuid.UUID] = {}
    for item in relationships:
        person = await people.create(PersonCreate(first_name=f"{label} {item.key}"))
        await RelationshipRepository(session).create(
            RelationshipCreate(
                person_a_id=anchor.id,
                person_b_id=person.id,
                relationship_type=item.relationship_type,
                sensitivity_level=item.sensitivity_level,
                source_id=source.id,
            )
        )
        ids[item.key] = person.id
    return anchor.id, ids


async def _evaluate_type(
    session,
    anchor_id: uuid.UUID,
    target_ids: dict[str, uuid.UUID],
    relationship_type: RelationshipType,
    max_sensitivity: SensitivityLevel,
    allow_unclassified: bool,
) -> tuple[tuple[str, ...], int, int]:
    query = StructuredQuery(
        operation=RetrievalOperation.relation_person,
        anchors=(anchor_id,),
        target=RetrievalTarget(relationship_types=frozenset({relationship_type.value})),
        scope=default_scope(
            allowed_relationship_types=[relationship_type.value],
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
    for profile_name, relationships in (
        ("b2_unclassified_baseline", BASELINE_PROFILE),
        ("s1_classified", CLASSIFIED_PROFILE),
    ):
        anchor_id, ids = await _seed_profile(session, profile_name, relationships)
        targets_by_type: dict[RelationshipType, dict[str, uuid.UUID]] = {}
        for item in relationships:
            targets_by_type.setdefault(item.relationship_type, {})[item.key] = ids[
                item.key
            ]

        for max_sensitivity in _SCOPES:
            for allow_unclassified in (False, True):
                authorized: list[str] = []
                blocked_unclassified = 0
                blocked_above_threshold = 0
                for relationship_type in RELATIONSHIP_TYPE_ORDER:
                    target_ids = targets_by_type.get(relationship_type)
                    if not target_ids:
                        continue
                    (
                        type_authorized,
                        type_unclassified,
                        type_above,
                    ) = await _evaluate_type(
                        session,
                        anchor_id,
                        target_ids,
                        relationship_type,
                        max_sensitivity,
                        allow_unclassified,
                    )
                    authorized.extend(type_authorized)
                    blocked_unclassified += type_unclassified
                    blocked_above_threshold += type_above
                rows.append(
                    ProfileRow(
                        profile=profile_name,
                        max_sensitivity=max_sensitivity,
                        allow_unclassified=allow_unclassified,
                        authorized=tuple(sorted(authorized)),
                        blocked_unclassified=blocked_unclassified,
                        blocked_above_threshold=blocked_above_threshold,
                    )
                )
    return rows


def format_rows(rows: list[ProfileRow]) -> str:
    header = (
        "profile | max_sensitivity | allow_unclassified | authorized | "
        "blocked_unclassified | blocked_above_threshold"
    )
    lines = [header, "-" * len(header)]
    for row in rows:
        lines.append(
            f"{row.profile} | {row.max_sensitivity.value} | "
            f"{row.allow_unclassified} | {','.join(row.authorized) or '-'} | "
            f"{row.blocked_unclassified} | {row.blocked_above_threshold}"
        )
    return "\n".join(lines)


__all__ = [
    "ProfileRow",
    "format_rows",
    "run_profile_matrix",
]
