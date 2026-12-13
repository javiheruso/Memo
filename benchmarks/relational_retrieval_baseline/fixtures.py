"""Narrow probe fixtures for the isolated baseline database.

The baseline reuses the fictional seed universe. A few trust/ambiguity paths
cannot be measured with that universe alone, so this module adds controlled
probe rows in the isolated in-memory database only:

- ``teresa``: pending and rejected relationships/facts;
- ``rosa``: a known person with no details at all;
- ``role_ambiguity``: an active person with two verified spouse rows.

Nothing here changes production behavior or any tracked seed. Each probe is
created only for the case that requests it, so unrelated cases still see the
original fictional universe unchanged.
"""

from __future__ import annotations

from app.domain.enums import (
    FactStatus,
    RelationshipStatus,
    RelationshipType,
    SourceType,
)
from app.repositories.fact import FactRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.fact import FactCreate
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from app.services.seed import SeedUniverse
from benchmarks.relational_retrieval_baseline.cases import (
    PROBE_ROLE_AMBIGUITY,
    PROBE_ROSA,
    PROBE_TERESA,
)


async def create_probe(
    session,
    seed: SeedUniverse,
    probe: str,
) -> dict[str, object]:
    """Create one probe fixture and return the ids needed by the checks."""
    if probe == PROBE_TERESA:
        return await _create_teresa(session, seed)
    if probe == PROBE_ROSA:
        return await _create_rosa(session)
    if probe == PROBE_ROLE_AMBIGUITY:
        return await _create_role_ambiguity(session)
    raise ValueError(f"unknown probe fixture: {probe}")


async def _create_teresa(session, seed: SeedUniverse) -> dict[str, object]:
    """Teresa has only pending/rejected rows and no answerable data."""
    persons = PersonRepository(session)
    teresa = await persons.create(PersonCreate(first_name="Teresa"))

    relationships = RelationshipRepository(session)
    pending_relationship = await relationships.create(
        RelationshipCreate(
            person_a_id=teresa.id,
            person_b_id=seed.person_ids["carmen"],
            relationship_type=RelationshipType.sibling_of,
            status=RelationshipStatus.pending,
            source_id=seed.source_ids["family_records"],
        )
    )
    rejected_relationship = await relationships.create(
        RelationshipCreate(
            person_a_id=teresa.id,
            person_b_id=seed.person_ids["antonio"],
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.rejected,
            source_id=seed.source_ids["old_photos"],
        )
    )

    facts = FactRepository(session)
    pending_fact = await facts.create(
        FactCreate(
            subject_person_id=teresa.id,
            fact_type="hobby",
            value_text="Ceramics",
            status=FactStatus.pending,
            source_id=seed.source_ids["recorded_conversation"],
        )
    )
    rejected_fact = await facts.create(
        FactCreate(
            subject_person_id=teresa.id,
            fact_type="residence",
            value_text="Elche",
            status=FactStatus.rejected,
            source_id=seed.source_ids["family_records"],
        )
    )
    return {
        "person_id": teresa.id,
        "pending_relationship_id": pending_relationship.id,
        "rejected_relationship_id": rejected_relationship.id,
        "pending_fact_id": pending_fact.id,
        "rejected_fact_id": rejected_fact.id,
    }


async def _create_rosa(session) -> dict[str, object]:
    """Rosa is a stored person with no relations, facts or memories."""
    rosa = await PersonRepository(session).create(PersonCreate(first_name="Rosa"))
    return {"person_id": rosa.id}


async def _create_role_ambiguity(session) -> dict[str, object]:
    """Elena has two verified spouse rows, so a role answer must not pick one."""
    persons = PersonRepository(session)
    elena = await persons.create(PersonCreate(first_name="Elena"))
    miguel = await persons.create(PersonCreate(first_name="Miguel"))
    pedro = await persons.create(PersonCreate(first_name="Pedro"))
    source = await SourceRepository(session).create(
        SourceCreate(
            source_type=SourceType.family_member,
            person_id=elena.id,
            description="Probe family records",
        )
    )
    relationships = RelationshipRepository(session)
    relationship_ids = []
    for other in (miguel, pedro):
        relationship = await relationships.create(
            RelationshipCreate(
                person_a_id=elena.id,
                person_b_id=other.id,
                relationship_type=RelationshipType.spouse_of,
                status=RelationshipStatus.verified,
                source_id=source.id,
            )
        )
        relationship_ids.append(relationship.id)
    return {
        "person_id": elena.id,
        "related_person_ids": (miguel.id, pedro.id),
        "relationship_ids": tuple(relationship_ids),
        "source_id": source.id,
    }


__all__ = ["create_probe"]
