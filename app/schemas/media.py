import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import MediaType, SensitivityLevel


class MediaPersonCreate(BaseModel):
    person_id: uuid.UUID
    is_primary: bool = False
    notes: str | None = Field(default=None, max_length=500)


class MediaCreate(BaseModel):
    """Metadata-only media input. No upload, no image bytes, no visual data.

    ``description`` is free-text caption metadata the family may have written;
    it is never treated as an authoritative description of the image content.
    """

    media_type: MediaType
    storage_path: str = Field(min_length=1, max_length=500)
    title: str | None = Field(default=None, max_length=255)
    description: str | None = None
    approx_date: date | None = None
    place_text: str | None = Field(default=None, max_length=500)
    sensitivity_level: SensitivityLevel | None = None
    source_id: uuid.UUID | None = None
    people: list[MediaPersonCreate] = Field(default_factory=list)


class MediaSensitivityUpdate(BaseModel):
    """Change only a media row's sensitivity classification.

    The field is **required but nullable**: omitting it fails validation,
    ``null`` revokes the classification back to *unclassified* (``NULL``) and
    ``low``/``medium``/``high`` set that exact level. Extra fields are rejected
    so media metadata, storage path, dates, people and provenance are preserved.
    """

    model_config = ConfigDict(extra="forbid")

    sensitivity_level: SensitivityLevel | None


class MediaPersonRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    person_id: uuid.UUID
    is_primary: bool
    notes: str | None


class MediaRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    media_type: str
    storage_path: str
    title: str | None
    description: str | None
    approx_date: date | None
    place_text: str | None
    sensitivity_level: SensitivityLevel | None
    source_id: uuid.UUID | None
    created_at: datetime
    people: list[MediaPersonRead] = Field(default_factory=list)
