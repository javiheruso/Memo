"""Fictional fact-and-relationship profiles for the S2 evaluation.

The people, relationships, facts and levels are invented. They never touch the
shared seed universe or the original B0/B1/B2 case definitions. The only names
reused are the *symbolic* anchor ``Carmen`` and her daughter, so the objective
question ("Dónde vive la hija de Carmen") maps to an explicit ``related_fact``
query.

Three profiles over the same fictional family are compared:

- ``b2_original``: relationships and facts are unclassified (``NULL``). This
  reproduces the pre-S1/pre-S2 lab behaviour where neither column existed.
- ``s1_classified_relations``: relationships are classified, facts stay
  ``NULL``. This is the S1 state.
- ``s2_classified_relations_facts``: relationships and facts are both
  classified. This is the S2 state.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import FactStatus, RelationshipType, SensitivityLevel


@dataclass(frozen=True, slots=True)
class ProfileRelationship:
    key: str
    relationship_type: RelationshipType
    sensitivity_level: SensitivityLevel | None


@dataclass(frozen=True, slots=True)
class ProfileFact:
    subject_key: str
    fact_type: str
    value_text: str
    status: FactStatus
    sensitivity_level: SensitivityLevel | None


@dataclass(frozen=True, slots=True)
class ProfileSpec:
    name: str
    relationships: tuple[ProfileRelationship, ...]
    facts: tuple[ProfileFact, ...]


# The classified shape. The anchor is Carmen; Lucía is her only child so the
# ``parent_of`` path resolves exactly one target (no ambiguity).
CLASSIFIED_RELATIONSHIPS: tuple[ProfileRelationship, ...] = (
    ProfileRelationship("Lucia", RelationshipType.parent_of, SensitivityLevel.low),
    ProfileRelationship("Nora", RelationshipType.sibling_of, SensitivityLevel.medium),
    ProfileRelationship("Tomas", RelationshipType.friend_of, SensitivityLevel.high),
    ProfileRelationship("Bruno", RelationshipType.partner_of, None),
)

CLASSIFIED_FACTS: tuple[ProfileFact, ...] = (
    ProfileFact(
        "Lucia", "residence", "Villamar", FactStatus.verified, SensitivityLevel.low
    ),
    ProfileFact(
        "Nora", "residence", "Sierra Alta", FactStatus.verified, SensitivityLevel.medium
    ),
    ProfileFact(
        "Tomas", "residence", "Puerto Claro", FactStatus.verified, SensitivityLevel.high
    ),
    ProfileFact("Bruno", "residence", "Valle Oscuro", FactStatus.verified, None),
)


def _unclassified_relationships() -> tuple[ProfileRelationship, ...]:
    return tuple(
        ProfileRelationship(item.key, item.relationship_type, None)
        for item in CLASSIFIED_RELATIONSHIPS
    )


def _unclassified_facts() -> tuple[ProfileFact, ...]:
    return tuple(
        ProfileFact(
            item.subject_key,
            item.fact_type,
            item.value_text,
            item.status,
            None,
        )
        for item in CLASSIFIED_FACTS
    )


B2_ORIGINAL_PROFILE = ProfileSpec(
    name="b2_original",
    relationships=_unclassified_relationships(),
    facts=_unclassified_facts(),
)

S1_CLASSIFIED_RELATIONS_PROFILE = ProfileSpec(
    name="s1_classified_relations",
    relationships=CLASSIFIED_RELATIONSHIPS,
    facts=_unclassified_facts(),
)

S2_CLASSIFIED_PROFILE = ProfileSpec(
    name="s2_classified_relations_facts",
    relationships=CLASSIFIED_RELATIONSHIPS,
    facts=CLASSIFIED_FACTS,
)

PROFILES: tuple[ProfileSpec, ...] = (
    B2_ORIGINAL_PROFILE,
    S1_CLASSIFIED_RELATIONS_PROFILE,
    S2_CLASSIFIED_PROFILE,
)

RELATIONSHIP_TYPE_ORDER: tuple[RelationshipType, ...] = (
    RelationshipType.parent_of,
    RelationshipType.sibling_of,
    RelationshipType.friend_of,
    RelationshipType.partner_of,
)

# Objective: "Dónde vive la hija de Carmen". One ``parent_of`` hop resolves the
# daughter, then her ``residence`` fact is the answer.
OBJECTIVE_RELATIONSHIP_TYPE = RelationshipType.parent_of
OBJECTIVE_FACT_TYPE = "residence"
OBJECTIVE_TARGET_KEY = "Lucia"
OBJECTIVE_EXPECTED_FACT = "Villamar"


__all__ = [
    "B2_ORIGINAL_PROFILE",
    "CLASSIFIED_FACTS",
    "CLASSIFIED_RELATIONSHIPS",
    "OBJECTIVE_EXPECTED_FACT",
    "OBJECTIVE_FACT_TYPE",
    "OBJECTIVE_RELATIONSHIP_TYPE",
    "OBJECTIVE_TARGET_KEY",
    "PROFILES",
    "RELATIONSHIP_TYPE_ORDER",
    "S1_CLASSIFIED_RELATIONS_PROFILE",
    "S2_CLASSIFIED_PROFILE",
    "ProfileFact",
    "ProfileRelationship",
    "ProfileSpec",
]
