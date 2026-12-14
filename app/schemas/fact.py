import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import FactStatus, SensitivityLevel


class FactCreate(BaseModel):
    """Create a fact.

    ``sensitivity_level`` is optional. Omitting it (or passing ``null``) stores
    ``NULL``, which means *unclassified* and never *low*. Only the existing
    ``SensitivityLevel`` values (``low``/``medium``/``high``) are accepted; there
    is no fourth enum value.
    """

    subject_person_id: uuid.UUID
    fact_type: str = Field(max_length=50)
    value_text: str | None = None
    value_date: date | None = None
    value_number: Decimal | None = None
    related_person_id: uuid.UUID | None = None
    place_text: str | None = Field(default=None, max_length=500)
    valid_from: date | None = None
    valid_to: date | None = None
    status: FactStatus = FactStatus.pending
    sensitivity_level: SensitivityLevel | None = None
    source_id: uuid.UUID
    notes: str | None = None


class FactSensitivityUpdate(BaseModel):
    """Change only a fact's sensitivity classification.

    The field is **required but nullable**, which is what distinguishes an
    omitted update from an explicit revoke:

    - omitting ``sensitivity_level`` fails validation (it is not silently
      treated as "no change" or as ``null``);
    - ``{"sensitivity_level": null}`` is explicit and clears the classification
      back to *unclassified* (``NULL``), i.e. a revoke;
    - ``low``/``medium``/``high`` set that exact level.

    Extra fields are rejected so status, type, values, subject/related person,
    provenance, validity and metadata can never be changed through this internal
    primitive.
    """

    model_config = ConfigDict(extra="forbid")

    sensitivity_level: SensitivityLevel | None


class FactRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subject_person_id: uuid.UUID
    fact_type: str
    value_text: str | None
    value_date: date | None
    value_number: Decimal | None
    related_person_id: uuid.UUID | None
    place_text: str | None
    valid_from: date | None
    valid_to: date | None
    status: FactStatus
    sensitivity_level: SensitivityLevel | None
    source_id: uuid.UUID
    notes: str | None
    created_at: datetime
