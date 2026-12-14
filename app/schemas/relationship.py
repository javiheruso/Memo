import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from app.domain.enums import (
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
)


class RelationshipCreate(BaseModel):
    """Create a relationship.

    ``sensitivity_level`` is optional. Omitting it (or passing ``null``) stores
    ``NULL``, which means *unclassified* and never *low*. Only the existing
    ``SensitivityLevel`` values (``low``/``medium``/``high``) are accepted; there
    is no fourth enum value.
    """

    person_a_id: uuid.UUID
    person_b_id: uuid.UUID
    relationship_type: RelationshipType
    status: RelationshipStatus = RelationshipStatus.verified
    sensitivity_level: SensitivityLevel | None = None
    source_id: uuid.UUID | None = None
    valid_from: date | None = None
    valid_to: date | None = None


class RelationshipStatusUpdate(BaseModel):
    """Change only a relationship's trust status.

    Extra fields are rejected on purpose: provenance (``source_id``), validity
    dates, relationship type and endpoints are immutable through this update.
    The status enum is validated by Pydantic, so an unknown value fails before
    any database write.
    """

    model_config = ConfigDict(extra="forbid")

    status: RelationshipStatus


class RelationshipSensitivityUpdate(BaseModel):
    """Change only a relationship's sensitivity classification.

    The field is **required but nullable**, which is what distinguishes an
    omitted update from an explicit revoke:

    - omitting ``sensitivity_level`` fails validation (it is not silently
      treated as "no change" or as ``null``);
    - ``{"sensitivity_level": null}`` is explicit and clears the classification
      back to *unclassified* (``NULL``), i.e. a revoke;
    - ``low``/``medium``/``high`` set that exact level.

    Extra fields are rejected so trust status, provenance, dates, type and
    endpoints can never be changed through this internal primitive.
    """

    model_config = ConfigDict(extra="forbid")

    sensitivity_level: SensitivityLevel | None


class RelationshipRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    person_a_id: uuid.UUID
    person_b_id: uuid.UUID
    relationship_type: RelationshipType
    status: RelationshipStatus
    sensitivity_level: SensitivityLevel | None
    source_id: uuid.UUID | None
    valid_from: date | None
    valid_to: date | None
    created_at: datetime
