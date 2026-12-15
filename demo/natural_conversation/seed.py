"""Disposable, fictional Spanish dataset for the natural-conversation demo.

This module is deliberately separate from :mod:`app.services.seed` (the
historical example-data universe). It only creates the fictional Carmen /
Antonio / María / family universe used by the local demo and never mutates the
ordinary development database.

Safety rules enforced here:

* the database must be an explicit ``*.sqlite3`` file whose name contains
  ``demo``;
* a path inside the repository is only accepted under
  ``demo/natural_conversation/.data/``;
* the application's default PostgreSQL URL can never be targeted.

Use :mod:`demo.natural_conversation.cli` for seeding, resetting and running.
"""

from __future__ import annotations

import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    EventStatus,
    FactStatus,
    MediaType,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)
from app.models import Person
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.media import MediaRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.schemas.event import EventCreate, EventPersonCreate
from app.schemas.fact import FactCreate
from app.schemas.media import MediaCreate, MediaPersonCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.profile import ConversationProfileCreate, SensitiveTopicCreate
from app.schemas.relationship import RelationshipCreate
from app.schemas.source import SourceCreate
from app.services.instance_identity import InstanceIdentityService

DEFAULT_DEMO_DB_PATH = (
    Path(tempfile.gettempdir()) / "memo-natural-conversation" / "memo-demo.sqlite3"
)
_DEMO_DATA_DIR = Path(__file__).resolve().parent / ".data"
_REPO_ROOT = Path(__file__).resolve().parents[2]


class UnsafeDemoDatabase(ValueError):
    """Raised when a path is not an explicit, disposable demo database."""


def ensure_safe_demo_path(path: str | Path) -> Path:
    """Return the resolved path or refuse to touch a non-demo database."""
    resolved = Path(path).expanduser().resolve()
    if resolved.suffix != ".sqlite3":
        raise UnsafeDemoDatabase("The demo database must be an explicit .sqlite3 file.")
    if "demo" not in resolved.name.lower():
        raise UnsafeDemoDatabase("The demo database file name must contain 'demo'.")
    if resolved.name.lower() in {"memo.sqlite3", "memo_test.sqlite3"}:
        raise UnsafeDemoDatabase("Refusing the ordinary application database name.")
    if any(token in resolved.name.lower() for token in ("prod", "dev", "test")):
        raise UnsafeDemoDatabase(
            "Refusing an ambiguous development/production-like database name."
        )
    if _REPO_ROOT in resolved.parents and _DEMO_DATA_DIR not in resolved.parents:
        raise UnsafeDemoDatabase(
            "Inside the repository, only demo/natural_conversation/.data/"
            " may hold the disposable demo database."
        )
    return resolved


@dataclass
class NaturalDemoUniverse:
    """Ids created by the demo seed, for assertions and scripted checks."""

    person_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    source_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    relationship_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    fact_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    memory_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    event_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    media_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    profile_id: uuid.UUID | None = None

    def all_entity_ids(self) -> set[uuid.UUID]:
        ids: set[uuid.UUID] = set(self.person_ids.values())
        ids.update(self.relationship_ids.values())
        ids.update(self.fact_ids.values())
        ids.update(self.memory_ids.values())
        ids.update(self.event_ids.values())
        ids.update(self.media_ids.values())
        return ids


async def has_persons(session: AsyncSession) -> bool:
    result = await session.execute(select(func.count()).select_from(Person))
    return result.scalar_one() > 0


async def seed_natural_demo(session: AsyncSession) -> NaturalDemoUniverse:
    """Create the fictional Spanish demo universe in the given session."""
    universe = NaturalDemoUniverse()

    persons = {
        "carmen": PersonCreate(
            first_name="Carmen",
            last_name="Gómez",
            display_name="Carmen",
            description="Usuaria principal ficticia; vive en Santa Pola.",
        ),
        "antonio": PersonCreate(
            first_name="Antonio",
            last_name="Gómez",
            display_name="Antonio",
            is_deceased=True,
            description="Marido fallecido de Carmen.",
        ),
        "maria": PersonCreate(
            first_name="María",
            last_name="Gómez",
            display_name="María",
            description="Hija de Carmen.",
        ),
        "javi": PersonCreate(
            first_name="Javi",
            last_name="Gómez",
            display_name="Javi",
            description="Nieto de Carmen.",
        ),
        "paco": PersonCreate(
            first_name="Paco",
            last_name="Navarro",
            display_name="Paco Navarro",
            description="Amigo de la juventud de Antonio.",
        ),
    }
    person_repo = PersonRepository(session)
    for key, data in persons.items():
        person = await person_repo.create(data)
        universe.person_ids[key] = person.id

    sources = {
        "family_records": SourceCreate(
            source_type=SourceType.family_member,
            person_id=universe.person_ids["maria"],
            description="Datos familiares aportados por María (ficticio).",
        ),
        "shared_by_carmen": SourceCreate(
            source_type=SourceType.user,
            person_id=universe.person_ids["carmen"],
            description="Contado por la propia Carmen (ficticio).",
        ),
        "recorded_conversation": SourceCreate(
            source_type=SourceType.conversation,
            description="Conversación registrada en la demo (ficticia).",
        ),
        "old_photos": SourceCreate(
            source_type=SourceType.photo,
            description="Álbum de fotos antiguas de la demo (ficticio).",
        ),
        "demo_seed": SourceCreate(
            source_type=SourceType.system,
            description="Datos de ejemplo de la demo local desechable.",
        ),
    }
    source_repo = SourceRepository(session)
    for key, data in sources.items():
        source = await source_repo.create(data)
        universe.source_ids[key] = source.id

    media_repo = MediaRepository(session)
    media = await media_repo.create(
        MediaCreate(
            media_type=MediaType.photo,
            storage_path="demo/carmen-antonio-boda.jpg",
            title="Boda de Carmen y Antonio",
            approx_date=date(1962, 6, 1),
            place_text="Santa Pola",
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["old_photos"],
            people=[
                MediaPersonCreate(
                    person_id=universe.person_ids["carmen"], is_primary=True
                ),
                MediaPersonCreate(person_id=universe.person_ids["antonio"]),
            ],
        )
    )
    universe.media_ids["wedding_photo"] = media.id

    relationship_repo = RelationshipRepository(session)
    relationships = {
        "carmen_antonio": RelationshipCreate(
            person_a_id=universe.person_ids["carmen"],
            person_b_id=universe.person_ids["antonio"],
            relationship_type=RelationshipType.spouse_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        ),
        "maria_carmen": RelationshipCreate(
            person_a_id=universe.person_ids["maria"],
            person_b_id=universe.person_ids["carmen"],
            relationship_type=RelationshipType.child_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        ),
        "javi_carmen": RelationshipCreate(
            person_a_id=universe.person_ids["javi"],
            person_b_id=universe.person_ids["carmen"],
            relationship_type=RelationshipType.grandchild_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        ),
        "paco_antonio": RelationshipCreate(
            person_a_id=universe.person_ids["paco"],
            person_b_id=universe.person_ids["antonio"],
            relationship_type=RelationshipType.friend_of,
            status=RelationshipStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["old_photos"],
        ),
        # Pending friendship: stored but not answerable until reviewed.
        "paco_carmen_pending": RelationshipCreate(
            person_a_id=universe.person_ids["paco"],
            person_b_id=universe.person_ids["carmen"],
            relationship_type=RelationshipType.other,
            status=RelationshipStatus.pending,
            source_id=universe.source_ids["recorded_conversation"],
        ),
    }
    for key, data in relationships.items():
        relationship = await relationship_repo.create(data)
        universe.relationship_ids[key] = relationship.id

    fact_repo = FactRepository(session)
    facts = {
        "antonio_residence": FactCreate(
            subject_person_id=universe.person_ids["antonio"],
            fact_type="residencia",
            value_text="Guardamar de la Safor",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        ),
        "antonio_hobby": FactCreate(
            subject_person_id=universe.person_ids["antonio"],
            fact_type="aficion",
            value_text="pescar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
        ),
        "antonio_occupation": FactCreate(
            subject_person_id=universe.person_ids["antonio"],
            fact_type="oficio",
            value_text="marinero",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
        ),
        "carmen_move": FactCreate(
            subject_person_id=universe.person_ids["carmen"],
            fact_type="residencia",
            value_text="Se mudó a Santa Pola en 1985",
            value_date=date(1985, 1, 1),
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
        ),
        "carmen_preference": FactCreate(
            subject_person_id=universe.person_ids["carmen"],
            fact_type="aficion",
            value_text="coser",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
        ),
        "maria_occupation": FactCreate(
            subject_person_id=universe.person_ids["maria"],
            fact_type="oficio",
            value_text="maestra",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        ),
        # Probable, not confirmed: the responder must phrase it as uncertain.
        "paco_occupation": FactCreate(
            subject_person_id=universe.person_ids["paco"],
            fact_type="oficio",
            value_text="panadero",
            status=FactStatus.probable,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["recorded_conversation"],
        ),
        # Pending opinion: must be withheld from answers until reviewed.
        "antonio_politics_pending": FactCreate(
            subject_person_id=universe.person_ids["antonio"],
            fact_type="opinion",
            value_text="Prefería no hablar de política",
            status=FactStatus.pending,
            source_id=universe.source_ids["recorded_conversation"],
        ),
    }
    for key, data in facts.items():
        fact = await fact_repo.create(data)
        universe.fact_ids[key] = fact.id

    memory_repo = MemoryRepository(session)
    memories = {
        "fishing": MemoryCreate(
            title="Tardes de pesca",
            narrative=(
                "Carmen recuerda las tardes de pesca con Antonio y Paco en Guardamar."
            ),
            approx_period_text="finales de los setenta",
            place_text="Guardamar",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
            people=[
                MemoryPersonCreate(
                    person_id=universe.person_ids["antonio"], role="marido"
                ),
                MemoryPersonCreate(person_id=universe.person_ids["paco"], role="amigo"),
            ],
        ),
        "dancing": MemoryCreate(
            title="Bailes de los sábados",
            narrative=(
                "Carmen y Antonio bailaban juntos en el salón del pueblo los sábados."
            ),
            approx_period_text="años setenta",
            place_text="Santa Pola",
            memory_status=MemoryStatus.recurring,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
            people=[
                MemoryPersonCreate(
                    person_id=universe.person_ids["antonio"], role="marido"
                )
            ],
        ),
        "maria_school": MemoryCreate(
            title="Primer día de colegio de María",
            narrative=(
                "Carmen llevó a María a su primer día de colegio en Santa Pola."
            ),
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
            people=[
                MemoryPersonCreate(person_id=universe.person_ids["maria"], role="hija")
            ],
        ),
        "move": MemoryCreate(
            title="La mudanza",
            narrative=("La familia se mudó de Guardamar a Santa Pola en 1985."),
            approx_period_text="1985",
            place_text="Santa Pola",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
            people=[
                MemoryPersonCreate(
                    person_id=universe.person_ids["carmen"], role="madre"
                ),
                MemoryPersonCreate(person_id=universe.person_ids["maria"], role="hija"),
            ],
        ),
        "summer_javi": MemoryCreate(
            title="Veranos con Javi",
            narrative=(
                "La familia pasaba los veranos en la playa con el pequeño Javi."
            ),
            memory_status=MemoryStatus.candidate,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["old_photos"],
            people=[
                MemoryPersonCreate(person_id=universe.person_ids["javi"], role="nieto")
            ],
        ),
        "bread": MemoryCreate(
            title="El pan de Paco",
            narrative="Carmen compraba el pan en la panadería de Paco.",
            memory_status=MemoryStatus.candidate,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["recorded_conversation"],
            people=[
                MemoryPersonCreate(
                    person_id=universe.person_ids["paco"], role="panadero"
                )
            ],
        ),
        # High sensitivity: never surfaced by semantic recall at the default
        # ``low`` threshold, even when the query matches it.
        "antonio_hospital": MemoryCreate(
            title="La despedida de Antonio",
            narrative=("La familia recuerda la despedida de Antonio en el hospital."),
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.high,
            source_id=universe.source_ids["family_records"],
            people=[
                MemoryPersonCreate(
                    person_id=universe.person_ids["antonio"], role="marido"
                )
            ],
        ),
    }
    for key, data in memories.items():
        memory = await memory_repo.create(data)
        universe.memory_ids[key] = memory.id

    now = datetime.now(UTC)
    event_repo = EventRepository(session)
    events = {
        "maria_visit": EventCreate(
            title="Visita de María el domingo",
            description="María viene a visitar a Carmen.",
            start_at=now + timedelta(days=2),
            end_at=now + timedelta(days=2, hours=4),
            status=EventStatus.confirmed,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
            people=[
                EventPersonCreate(
                    person_id=universe.person_ids["maria"], role="invitada"
                ),
                EventPersonCreate(
                    person_id=universe.person_ids["carmen"], role="anfitriona"
                ),
            ],
        ),
        "antonio_birthday": EventCreate(
            title="Cumpleaños de Antonio",
            start_at=now + timedelta(days=10),
            status=EventStatus.planned,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
            people=[
                EventPersonCreate(
                    person_id=universe.person_ids["antonio"], role="homenajeado"
                )
            ],
        ),
        "saturday_dance": EventCreate(
            title="Baile del sábado",
            start_at=now - timedelta(days=5),
            status=EventStatus.completed,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["shared_by_carmen"],
            people=[
                EventPersonCreate(
                    person_id=universe.person_ids["carmen"], role="asistente"
                )
            ],
        ),
        "doctor_cancelled": EventCreate(
            title="Cita con el médico",
            start_at=now + timedelta(days=1),
            status=EventStatus.cancelled,
            source_id=universe.source_ids["shared_by_carmen"],
            people=[
                EventPersonCreate(
                    person_id=universe.person_ids["carmen"], role="paciente"
                )
            ],
        ),
    }
    for key, data in events.items():
        event = await event_repo.create(data)
        universe.event_ids[key] = event.id

    profile_repo = ConversationProfileRepository(session)
    profile = await profile_repo.create(
        ConversationProfileCreate(
            person_id=universe.person_ids["carmen"],
            preferred_name="Carmen",
            language="es",
            conversational_style="Frases cortas, tono tranquilo y cercano.",
            positive_topics=["la costura", "la playa"],
            sensitive_topics=[
                SensitiveTopicCreate(
                    topic="la muerte de Antonio",
                    handling=(
                        "No iniciar; acompañar sin inventar detalles y "
                        "redirigir con suavidad."
                    ),
                    triggers=["muerte", "fallecimiento", "hospital", "despedida"],
                )
            ],
            source_id=universe.source_ids["demo_seed"],
            is_fictional=True,
            is_active=True,
        )
    )
    universe.profile_id = profile.id
    await InstanceIdentityService(session).bind(universe.person_ids["carmen"])

    return universe


__all__ = [
    "DEFAULT_DEMO_DB_PATH",
    "NaturalDemoUniverse",
    "UnsafeDemoDatabase",
    "ensure_safe_demo_path",
    "has_persons",
    "seed_natural_demo",
]
