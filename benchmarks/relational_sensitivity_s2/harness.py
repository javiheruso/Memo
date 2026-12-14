"""Runs the fictional S2 profiles through the real B2 retriever.

For each profile the harness seeds an isolated fictional family and asks the
same read-only retriever the same typed questions under increasing sensitivity
thresholds. It reports:

- which relationships are authorized per level (the S1 behaviour);
- the objective ``related_fact`` question (Carmen -> daughter -> residence),
  including whether it was authorized and the combined path sensitivity.

Nothing here writes to the conversational pipeline, and the original B0/B1/B2
case definitions are never imported or modified.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.enums import (
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.relational.retriever import (
    BlockReason,
    EvidenceDisposition,
    RelationalRetriever,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    default_scope,
)
from app.repositories.fact import FactRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.fact import FactCreate
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from benchmarks.relational_sensitivity_s2.cases import (
    OBJECTIVE_FACT_TYPE,
    OBJECTIVE_RELATIONSHIP_TYPE,
    OBJECTIVE_TARGET_KEY,
    PROFILES,
    RELATIONSHIP_TYPE_ORDER,
    ProfileSpec,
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
    authorized_relations: tuple[str, ...]
    blocked_unclassified: int
    blocked_above_threshold: int
    objective_authorized: bool
    objective_fact: str | None
    objective_sensitivity: SensitivityLevel | None
    objective_classified: bool
    objective_resolution: str
    objective_blocked_reasons: tuple[BlockReason, ...]


async def _seed_profile(
    session,
    spec: ProfileSpec,
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    people = PersonRepository(session)
    source = await SourceRepository(session).create(
        SourceCreate(source_type=SourceType.system)
    )
    anchor = await people.create(PersonCreate(first_name=f"{spec.name} Carmen"))

    ids: dict[str, uuid.UUID] = {}
    for item in spec.relationships:
        person = await people.create(PersonCreate(first_name=f"{spec.name} {item.key}"))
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

    for fact in spec.facts:
        await FactRepository(session).create(
            FactCreate(
                subject_person_id=ids[fact.subject_key],
                fact_type=fact.fact_type,
                value_text=fact.value_text,
                status=fact.status,
                sensitivity_level=fact.sensitivity_level,
                source_id=source.id,
            )
        )
    return anchor.id, ids


async def _evaluate_relationship_type(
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


async def _evaluate_objective(
    session,
    anchor_id: uuid.UUID,
    target_id: uuid.UUID,
    max_sensitivity: SensitivityLevel,
    allow_unclassified: bool,
) -> tuple[
    bool,
    str | None,
    SensitivityLevel | None,
    bool,
    str,
    tuple[BlockReason, ...],
]:
    query = StructuredQuery(
        operation=RetrievalOperation.related_fact,
        anchors=(anchor_id,),
        target=RetrievalTarget(
            relationship_types=frozenset({OBJECTIVE_RELATIONSHIP_TYPE.value}),
            fact_types=frozenset({OBJECTIVE_FACT_TYPE}),
        ),
        scope=default_scope(
            allowed_relationship_types=[OBJECTIVE_RELATIONSHIP_TYPE.value],
            max_sensitivity=max_sensitivity,
            allow_unclassified=allow_unclassified,
            authorized_diagnostics=True,
        ),
    )
    report = await RelationalRetriever(session).retrieve(query)
    results = report.diagnostics.results if report.diagnostics is not None else ()
    observed = next(
        (result for result in results if result.target_person_id == target_id),
        None,
    )
    authorized_result = next(
        (
            result
            for result in results
            if result.target_person_id == target_id
            and result.disposition is EvidenceDisposition.authorized
        ),
        None,
    )
    fact_text = None
    if observed is not None and observed.fact_evidence:
        fact_text = observed.fact_evidence[0].text
    return (
        authorized_result is not None,
        fact_text,
        observed.sensitivity if observed is not None else None,
        observed.sensitivity_classified if observed is not None else False,
        report.target_resolution.value,
        observed.block_reasons if observed is not None else (),
    )


async def run_profile_matrix(session) -> list[ProfileRow]:
    """Seed every profile and return one row per (profile, scope) pair."""
    rows: list[ProfileRow] = []
    for spec in PROFILES:
        anchor_id, ids = await _seed_profile(session, spec)
        targets_by_type: dict[RelationshipType, dict[str, uuid.UUID]] = {}
        for item in spec.relationships:
            targets_by_type.setdefault(item.relationship_type, {})[item.key] = ids[
                item.key
            ]
        objective_target_id = ids[OBJECTIVE_TARGET_KEY]

        for max_sensitivity in _SCOPES:
            for allow_unclassified in (False, True):
                authorized_relations: list[str] = []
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
                    ) = await _evaluate_relationship_type(
                        session,
                        anchor_id,
                        target_ids,
                        relationship_type,
                        max_sensitivity,
                        allow_unclassified,
                    )
                    authorized_relations.extend(type_authorized)
                    blocked_unclassified += type_unclassified
                    blocked_above_threshold += type_above
                (
                    objective_authorized,
                    objective_fact,
                    objective_sensitivity,
                    objective_classified,
                    objective_resolution,
                    objective_blocked_reasons,
                ) = await _evaluate_objective(
                    session,
                    anchor_id,
                    objective_target_id,
                    max_sensitivity,
                    allow_unclassified,
                )
                rows.append(
                    ProfileRow(
                        profile=spec.name,
                        max_sensitivity=max_sensitivity,
                        allow_unclassified=allow_unclassified,
                        authorized_relations=tuple(sorted(authorized_relations)),
                        blocked_unclassified=blocked_unclassified,
                        blocked_above_threshold=blocked_above_threshold,
                        objective_authorized=objective_authorized,
                        objective_fact=objective_fact,
                        objective_sensitivity=objective_sensitivity,
                        objective_classified=objective_classified,
                        objective_resolution=objective_resolution,
                        objective_blocked_reasons=objective_blocked_reasons,
                    )
                )
    return rows


def format_rows(rows: list[ProfileRow]) -> str:
    header = (
        "profile | max_sensitivity | allow_unclassified | authorized_relations | "
        "blocked_unclassified | blocked_above_threshold | objective_authorized | "
        "objective_fact | objective_sensitivity | objective_classified | "
        "objective_resolution"
    )
    lines = [header, "-" * len(header)]
    for row in rows:
        lines.append(
            f"{row.profile} | {row.max_sensitivity.value} | "
            f"{row.allow_unclassified} | "
            f"{','.join(row.authorized_relations) or '-'} | "
            f"{row.blocked_unclassified} | {row.blocked_above_threshold} | "
            f"{row.objective_authorized} | {row.objective_fact or '-'} | "
            f"{row.objective_sensitivity.value if row.objective_sensitivity else '-'} | "
            f"{row.objective_classified} | {row.objective_resolution}"
        )
    return "\n".join(lines)


__all__ = [
    "ProfileRow",
    "format_rows",
    "run_profile_matrix",
]
