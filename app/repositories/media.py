import uuid

from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from app.domain.enums import MediaType, SensitivityLevel
from app.models import Media, MediaPerson
from app.repositories.base import SQLRepository
from app.schemas.media import MediaCreate


class MediaRepository(SQLRepository[Media]):
    model = Media
    load_options = (
        selectinload(Media.people).joinedload(MediaPerson.person),
        joinedload(Media.source),
    )

    async def create(self, data: MediaCreate) -> Media:
        media_type = (
            data.media_type.value
            if isinstance(data.media_type, MediaType)
            else str(data.media_type)
        )
        return await self._create(
            lambda: Media(
                media_type=media_type,
                storage_path=data.storage_path,
                title=data.title,
                description=data.description,
                approx_date=data.approx_date,
                place_text=data.place_text,
                sensitivity_level=data.sensitivity_level,
                source_id=data.source_id,
                people=[
                    MediaPerson(
                        person_id=person.person_id,
                        is_primary=person.is_primary,
                        notes=person.notes,
                    )
                    for person in data.people
                ],
            )
        )

    async def set_sensitivity_level(
        self,
        media_id: uuid.UUID,
        sensitivity_level: SensitivityLevel | None,
    ) -> Media | None:
        """Update only the sensitivity classification of a media row.

        This is the internal modification primitive; no HTTP endpoint calls it.
        ``sensitivity_level`` is a required positional argument: omitting it is
        a ``TypeError``, while passing ``None`` is the explicit *revoke* that
        stores ``NULL`` (unclassified).

        Every other attribute — media type, storage path, title, description,
        approx date, place text, source, people links, row identity and
        ``created_at`` — is preserved. Media has no ``updated_at`` column.
        Returns ``None`` when the id does not exist.
        """
        media = await self.get(media_id)
        if media is None:
            return None
        media.sensitivity_level = sensitivity_level
        await self._session.commit()
        return await self.get(media_id)

    async def for_person(self, person_id: uuid.UUID) -> list[Media]:
        stmt = (
            select(Media)
            .join(MediaPerson, MediaPerson.media_id == Media.id)
            .where(MediaPerson.person_id == person_id)
            .options(*self.load_options)
            .order_by(MediaPerson.is_primary.desc(), Media.created_at)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())
