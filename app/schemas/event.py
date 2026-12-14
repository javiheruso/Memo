import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import EventStatus, SensitivityLevel


class EventPersonCreate(BaseModel):
    person_id: uuid.UUID
    role: str | None = Field(default=None, max_length=50)


class EventCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    start_at: datetime
    end_at: datetime | None = None
    status: EventStatus = EventStatus.planned
    sensitivity_level: SensitivityLevel | None = None
    source_id: uuid.UUID | None = None
    people: list[EventPersonCreate] = Field(default_factory=list)


class EventSensitivityUpdate(BaseModel):
    """Change only an event's sensitivity classification.

    The field is **required but nullable**: omitting it fails validation,
    ``null`` revokes the classification back to *unclassified* (``NULL``) and
    ``low``/``medium``/``high`` set that exact level. Extra fields are rejected
    so title, dates, status, people and provenance cannot be changed here.
    """

    model_config = ConfigDict(extra="forbid")

    sensitivity_level: SensitivityLevel | None


class EventPersonRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    person_id: uuid.UUID
    role: str | None


class EventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    description: str | None
    start_at: datetime
    end_at: datetime | None
    status: EventStatus
    sensitivity_level: SensitivityLevel | None
    source_id: uuid.UUID | None
    created_at: datetime
    people: list[EventPersonRead] = Field(default_factory=list)
