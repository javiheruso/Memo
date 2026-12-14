"""Fictional relationship profiles for the S1 classification evaluation.

The people, relationships and levels are invented. They never touch the shared
seed universe or the B0/B1/B2 case definitions.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import RelationshipType, SensitivityLevel


@dataclass(frozen=True, slots=True)
class ProfileRelationship:
    key: str
    relationship_type: RelationshipType
    sensitivity_level: SensitivityLevel | None


# The S1 profile exercises every classified level plus a historical NULL row
# for each relationship family. ``NULL`` means unclassified, never ``low``.
CLASSIFIED_PROFILE: tuple[ProfileRelationship, ...] = (
    ProfileRelationship("Bruno", RelationshipType.parent_of, SensitivityLevel.low),
    ProfileRelationship("Carla", RelationshipType.parent_of, SensitivityLevel.medium),
    ProfileRelationship("Diego", RelationshipType.parent_of, SensitivityLevel.high),
    ProfileRelationship("Elena", RelationshipType.parent_of, None),
    ProfileRelationship("Fabio", RelationshipType.sibling_of, SensitivityLevel.low),
    ProfileRelationship("Gala", RelationshipType.sibling_of, None),
)

# The same shape with every relationship left unclassified. This reproduces the
# B2 lab's pre-S1 situation, where relationships had no sensitivity column at
# all, so it is the comparison baseline.
BASELINE_PROFILE: tuple[ProfileRelationship, ...] = tuple(
    ProfileRelationship(item.key, item.relationship_type, None)
    for item in CLASSIFIED_PROFILE
)

RELATIONSHIP_TYPE_ORDER: tuple[RelationshipType, ...] = (
    RelationshipType.parent_of,
    RelationshipType.sibling_of,
)


__all__ = [
    "BASELINE_PROFILE",
    "CLASSIFIED_PROFILE",
    "RELATIONSHIP_TYPE_ORDER",
    "ProfileRelationship",
]
