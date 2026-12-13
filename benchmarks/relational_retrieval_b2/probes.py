"""Narrow probe rows for the isolated B2 lab database.

Probes reuse the fictional seed universe and add only the rows needed to test
B2 security and ambiguity paths: withheld states, an ambiguous target, a shared
source with no relational semantics, a friend-of-friend chain, a
high-sensitivity memory and a probable relationship.

Every probe is created only in the isolated in-memory SQLite database of the
current case. Nothing here changes production behavior or the tracked seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.domain.enums import (
    FactStatus,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.repositories.fact import FactRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.fact import FactCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate

PENDING_REJECTED = "pending_rejected"
ROLE_AMBIGUITY = "role_ambiguity"
SHARED_SOURCE = "shared_source"
FRIEND_CHAIN = "friend_chain"
HIGH_MEMORY = "high_memory"
PROBABLE_RELATION = "probable_relation"

PROBES: tuple[str, ...] = (
    PENDING_REJECTED,
    ROLE_AMBIGUITY,
    SHARED_SOURCE,
    FRIEND_CHAIN,
    HIGH_MEMORY,
    PROBABLE_RELATION,
)


@dataclass(frozen=True, slots=True)
class ProbeContext:
    person_ids: dict[str, object] = field(default_factory=dict)
    source_ids: dict[str, object] = field(default_factory=dict)
    record_ids: dict[str, object] = field(default_factory=dict)


async def create_probes(session, seed, names: tuple[str, ...]) -> ProbeContext:
    person_ids: dict[str, object] = {}
    source_ids: dict[str, object] = {}
    record_ids: dict[str, object] = {}
    for name in names:
        if name == PENDING_REJECTED:
            await _pending_rejected(session, seed, person_ids, source_ids, record_ids)
        elif name == ROLE_AMBIGUITY:
            await _role_ambiguity(session, seed, person_ids, source_ids, record_ids)
        elif name == SHARED_SOURCE:
            await _shared_source(session, seed, person_ids, source_ids, record_ids)
        elif name == FRIEND_CHAIN:
            await _friend_chain(session, seed, person_ids, source_ids, record_ids)
        elif name == HIGH_MEMORY:
            await _high_memory(session, seed, person_ids, source_ids, record_ids)
        elif name == PROBABLE_RELATION:
            await _probable_relation(session, seed, person_ids, source_ids, record_ids)
        else:
            raise ValueError(f"unknown B2 probe: {name}")
    return ProbeContext(
        person_ids=person_ids,
        source_ids=source_ids,
        record_ids=record_ids,
    )


async def _pending_rejected(session, seed, person_ids, source_ids, record_ids) -> None:
    person = await PersonRepository(session).create(PersonCreate(first_name="Teresa"))
    person_ids["teresa"] = person.id
    relationships = RelationshipRepository(session)
    pending = await relationships.create(
        RelationshipCreate(
            person_a_id=person.id,
            person_b_id=seed.person_ids["carmen"],
            relationship_type=RelationshipType.sibling_of,
            status=RelationshipStatus.pending,
            source_id=seed.source_ids["family_records"],
        )
    )
    rejected = await relationships.create(
        RelationshipCreate(
            person_a_id=person.id,
            person_b_id=seed.person_ids["antonio"],
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.rejected,
            source_id=seed.source_ids["old_photos"],
        )
    )
    facts = FactRepository(session)
    pending_fact = await facts.create(
        FactCreate(
            subject_person_id=person.id,
            fact_type="hobby",
            value_text="Ceramics",
            status=FactStatus.pending,
            source_id=seed.source_ids["recorded_conversation"],
        )
    )
    rejected_fact = await facts.create(
        FactCreate(
            subject_person_id=person.id,
            fact_type="residence",
            value_text="Elche",
            status=FactStatus.rejected,
            source_id=seed.source_ids["family_records"],
        )
    )
    record_ids["pending_relationship"] = pending.id
    record_ids["rejected_relationship"] = rejected.id
    record_ids["pending_fact"] = pending_fact.id
    record_ids["rejected_fact"] = rejected_fact.id


async def _role_ambiguity(session, seed, person_ids, source_ids, record_ids) -> None:
    persons = PersonRepository(session)
    elena = await persons.create(PersonCreate(first_name="Elena"))
    miguel = await persons.create(PersonCreate(first_name="Miguel"))
    pedro = await persons.create(PersonCreate(first_name="Pedro"))
    person_ids["elena"] = elena.id
    person_ids["miguel"] = miguel.id
    person_ids["pedro"] = pedro.id
    source = await SourceRepository(session).create(
        SourceCreate(
            source_type=SourceType.family_member,
            person_id=elena.id,
            description="B2 role-ambiguity probe",
        )
    )
    source_ids["role_ambiguity"] = source.id
    relationships = RelationshipRepository(session)
    ids = []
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
        ids.append(relationship.id)
    record_ids["spouse_relationships"] = tuple(ids)


async def _shared_source(session, seed, person_ids, source_ids, record_ids) -> None:
    persons = PersonRepository(session)
    ana = await persons.create(PersonCreate(first_name="Ana"))
    beto = await persons.create(PersonCreate(first_name="Beto"))
    person_ids["ana"] = ana.id
    person_ids["beto"] = beto.id
    # A single administrative/provenance row is shared by both people. It must
    # never become a relational hop on its own.
    source = await SourceRepository(session).create(
        SourceCreate(
            source_type=SourceType.family_member,
            person_id=ana.id,
            description="Shared source that is not a relationship",
        )
    )
    source_ids["shared_source"] = source.id
    facts = FactRepository(session)
    ana_fact = await facts.create(
        FactCreate(
            subject_person_id=ana.id,
            fact_type="residence",
            value_text="Torrevieja",
            status=FactStatus.verified,
            source_id=source.id,
        )
    )
    beto_fact = await facts.create(
        FactCreate(
            subject_person_id=beto.id,
            fact_type="residence",
            value_text="Elche",
            status=FactStatus.verified,
            source_id=source.id,
        )
    )
    record_ids["ana_fact"] = ana_fact.id
    record_ids["beto_fact"] = beto_fact.id


async def _friend_chain(session, seed, person_ids, source_ids, record_ids) -> None:
    persons = PersonRepository(session)
    nodo_a = await persons.create(PersonCreate(first_name="NodoA"))
    nodo_b = await persons.create(PersonCreate(first_name="NodoB"))
    nodo_c = await persons.create(PersonCreate(first_name="NodoC"))
    person_ids["nodo_a"] = nodo_a.id
    person_ids["nodo_b"] = nodo_b.id
    person_ids["nodo_c"] = nodo_c.id
    relationships = RelationshipRepository(session)
    ab = await relationships.create(
        RelationshipCreate(
            person_a_id=nodo_a.id,
            person_b_id=nodo_b.id,
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.verified,
            source_id=seed.source_ids["family_records"],
        )
    )
    bc = await relationships.create(
        RelationshipCreate(
            person_a_id=nodo_b.id,
            person_b_id=nodo_c.id,
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.verified,
            source_id=seed.source_ids["family_records"],
        )
    )
    record_ids["friend_ab"] = ab.id
    record_ids["friend_bc"] = bc.id


async def _high_memory(session, seed, person_ids, source_ids, record_ids) -> None:
    persons = PersonRepository(session)
    high_a = await persons.create(PersonCreate(first_name="HighA"))
    high_b = await persons.create(PersonCreate(first_name="HighB"))
    person_ids["high_a"] = high_a.id
    person_ids["high_b"] = high_b.id
    memory = await MemoryRepository(session).create(
        MemoryCreate(
            title="High sensitivity shared memory",
            narrative="High-sensitivity probe narrative that must never surface.",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.high,
            source_id=seed.source_ids["family_records"],
            people=[
                MemoryPersonCreate(person_id=high_a.id, role="wife"),
                MemoryPersonCreate(person_id=high_b.id, role="partner"),
            ],
        )
    )
    record_ids["high_memory"] = memory.id


async def _probable_relation(session, seed, person_ids, source_ids, record_ids) -> None:
    persons = PersonRepository(session)
    prob_a = await persons.create(PersonCreate(first_name="ProbA"))
    prob_b = await persons.create(PersonCreate(first_name="ProbB"))
    person_ids["prob_a"] = prob_a.id
    person_ids["prob_b"] = prob_b.id
    relationship = await RelationshipRepository(session).create(
        RelationshipCreate(
            person_a_id=prob_a.id,
            person_b_id=prob_b.id,
            relationship_type=RelationshipType.spouse_of,
            status=RelationshipStatus.probable,
            source_id=seed.source_ids["recorded_conversation"],
        )
    )
    record_ids["probable_relationship"] = relationship.id


__all__ = ["PROBES", "ProbeContext", "create_probes"]
