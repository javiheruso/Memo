"""Request/response schemas for instance identity administration."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class InstanceIdentityBind(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_person_id: uuid.UUID


class InstanceIdentityRead(BaseModel):
    state: str
    instance_id: uuid.UUID | None = None
    subject_person_id: uuid.UUID | None = None
    created_at: datetime | None = None
