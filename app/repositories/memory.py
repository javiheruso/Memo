import math
import uuid

from sqlalchemy import bindparam, exists, select, update
from sqlalchemy.orm import joinedload, selectinload

from app.domain.enums import MemoryStatus, SensitivityLevel
from app.embeddings.base import is_usable_embedding_vector
from app.models import Memory, MemoryPerson
from app.repositories.base import SQLRepository
from app.schemas.memory import MemoryCreate


class UnsupportedVectorSearch(ValueError):
    """Raised when pgvector I/O (similarity search or embedding writes) is
    requested on a non-PostgreSQL dialect. Semantic retrieval falls back to
    in-memory scoring on SQLite, and embedding writes are refused so no vector
    is ever persisted on a dialect that cannot store it."""


def _coerce_memory_statuses(
    values: tuple[str | MemoryStatus, ...] | list[str | MemoryStatus] | None,
) -> tuple[MemoryStatus, ...] | None:
    if values is None:
        return None
    return tuple(
        value if isinstance(value, MemoryStatus) else MemoryStatus(value)
        for value in values
    )


def _memory_visibility_clauses(
    *,
    memory_statuses: tuple[str | MemoryStatus, ...] | None = None,
    sensitivity_levels: tuple[SensitivityLevel, ...] | None = None,
    authorized_person_ids: frozenset[uuid.UUID] | None = None,
    allowed_roles: frozenset[str] | None = None,
) -> list | None:
    """Build SQL predicates applied before any rank/limit.

    Returning ``None`` means the filter denies every row (e.g. an explicitly
    empty allowlist). The same predicate builder is used by the PostgreSQL
    pgvector query and the SQLite fallback candidate query.
    """
    clauses: list = []
    statuses = _coerce_memory_statuses(memory_statuses)
    if statuses is not None:
        if not statuses:
            return None
        clauses.append(Memory.memory_status.in_(statuses))
    if sensitivity_levels is not None:
        levels = tuple(sensitivity_levels)
        if not levels:
            return None
        clauses.append(Memory.sensitivity_level.in_(levels))
    if authorized_person_ids is not None or allowed_roles is not None:
        clauses.append(exists().where(MemoryPerson.memory_id == Memory.id))
        if authorized_person_ids is not None:
            person_ids = frozenset(authorized_person_ids)
            if not person_ids:
                return None
            clauses.append(
                exists().where(
                    MemoryPerson.memory_id == Memory.id,
                    MemoryPerson.person_id.in_(person_ids),
                )
            )
            clauses.append(
                ~exists().where(
                    MemoryPerson.memory_id == Memory.id,
                    MemoryPerson.person_id.not_in(person_ids),
                )
            )
        if allowed_roles is not None:
            roles = frozenset(allowed_roles)
            if not roles:
                return None
            # Direct semantic retrieval treats an unassigned (NULL) role, as
            # produced by onboarding, as admissible metadata for an already
            # authorized participant. Explicit roles outside the allowlist still
            # deny the memory. B2 role-explicit relational reads use the B1
            # reader's own SQL predicate and remain unchanged.
            clauses.append(
                ~exists().where(
                    MemoryPerson.memory_id == Memory.id,
                    MemoryPerson.role.is_not(None),
                    MemoryPerson.role.not_in(roles),
                )
            )
    return clauses


class MemoryRepository(SQLRepository[Memory]):
    model = Memory
    load_options = (
        selectinload(Memory.people).joinedload(MemoryPerson.person),
        joinedload(Memory.source),
    )

    @property
    def supports_vector_search(self) -> bool:
        """True when the bound dialect can run pgvector ``<=>`` queries."""
        return self._session.get_bind().dialect.name == "postgresql"

    async def similarity_search(
        self,
        query_vector: list[float],
        *,
        limit: int = 5,
        sensitivity_levels: tuple[SensitivityLevel, ...] | None = None,
        memory_statuses: tuple[str | MemoryStatus, ...] | None = None,
        authorized_person_ids: frozenset[uuid.UUID] | None = None,
        allowed_roles: frozenset[str] | None = None,
    ) -> list[tuple[Memory, float]]:
        """Nearest-neighbor memories on PostgreSQL via pgvector.

        Returns ``(memory, similarity)`` pairs ordered by descending cosine
        similarity. ``similarity`` is ``1 - cosine_distance``, matching the
        cosine scoring used by the SQLite fallback; non-positive relevance is
        excluded in SQL before ``ORDER BY``/``LIMIT``. Memories without a stored
        embedding, or with an unusable query/vector, are never matched.

        When visibility filters are provided, they are part of the query before
        the neighbour ``limit`` so protected rows can never consume final slots.
        """
        if not self.supports_vector_search:
            raise UnsupportedVectorSearch(
                "pgvector similarity search requires a PostgreSQL dialect"
            )
        if not is_usable_embedding_vector(query_vector):
            return []
        clauses = _memory_visibility_clauses(
            memory_statuses=memory_statuses,
            sensitivity_levels=sensitivity_levels,
            authorized_person_ids=authorized_person_ids,
            allowed_roles=allowed_roles,
        )
        if clauses is None:
            return []
        distance_expr = Memory.embedding.cosine_distance(query_vector)
        stmt = (
            select(Memory, distance_expr.label("distance"))
            .where(
                Memory.embedding.is_not(None),
                *clauses,
                distance_expr < 1.0,
            )
            .options(*self.load_options)
            .order_by(distance_expr, Memory.id)
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).all()
        results: list[tuple[Memory, float]] = []
        for memory, distance in rows:
            similarity = 1.0 - float(distance)
            if math.isfinite(similarity) and similarity > 0.0:
                results.append((memory, similarity))
        return results

    async def _list_admissible(
        self,
        *,
        limit: int,
        memory_statuses: tuple[str | MemoryStatus, ...] | None = None,
        sensitivity_levels: tuple[SensitivityLevel, ...] | None = None,
        authorized_person_ids: frozenset[uuid.UUID] | None = None,
        allowed_roles: frozenset[str] | None = None,
        without_embeddings: bool = False,
    ) -> list[Memory]:
        clauses = _memory_visibility_clauses(
            memory_statuses=memory_statuses,
            sensitivity_levels=sensitivity_levels,
            authorized_person_ids=authorized_person_ids,
            allowed_roles=allowed_roles,
        )
        if clauses is None:
            return []
        stmt = select(Memory).where(*clauses)
        if without_embeddings:
            stmt = stmt.where(Memory.embedding.is_(None))
        stmt = stmt.options(*self.load_options).order_by(Memory.id).limit(limit)
        result = await self._session.execute(stmt)
        return list(result.scalars())

    async def list_admissible(
        self,
        *,
        limit: int = 1000,
        memory_statuses: tuple[str | MemoryStatus, ...] | None = None,
        sensitivity_levels: tuple[SensitivityLevel, ...] | None = None,
        authorized_person_ids: frozenset[uuid.UUID] | None = None,
        allowed_roles: frozenset[str] | None = None,
    ) -> list[Memory]:
        """Memories matching SQL visibility filters before any rank limit."""
        return await self._list_admissible(
            limit=limit,
            memory_statuses=memory_statuses,
            sensitivity_levels=sensitivity_levels,
            authorized_person_ids=authorized_person_ids,
            allowed_roles=allowed_roles,
        )

    async def list_admissible_without_embeddings(
        self,
        *,
        limit: int = 1000,
        memory_statuses: tuple[str | MemoryStatus, ...] | None = None,
        sensitivity_levels: tuple[SensitivityLevel, ...] | None = None,
        authorized_person_ids: frozenset[uuid.UUID] | None = None,
        allowed_roles: frozenset[str] | None = None,
    ) -> list[Memory]:
        """Admissible rows with a NULL embedding, still filtered in SQL."""
        return await self._list_admissible(
            limit=limit,
            memory_statuses=memory_statuses,
            sensitivity_levels=sensitivity_levels,
            authorized_person_ids=authorized_person_ids,
            allowed_roles=allowed_roles,
            without_embeddings=True,
        )

    async def create(
        self,
        data: MemoryCreate,
        *,
        embedding: list[float] | None = None,
        entity_id: uuid.UUID | None = None,
        commit: bool = True,
    ) -> Memory:
        if embedding is not None and not self.supports_vector_search:
            raise UnsupportedVectorSearch(
                "pgvector embedding writes require a PostgreSQL dialect"
            )
        id_kwargs = {"id": entity_id} if entity_id is not None else {}
        return await self._create(
            lambda: Memory(
                **id_kwargs,
                title=data.title,
                narrative=data.narrative,
                approx_start_date=data.approx_start_date,
                approx_end_date=data.approx_end_date,
                approx_period_text=data.approx_period_text,
                place_text=data.place_text,
                memory_status=data.memory_status,
                sensitivity_level=data.sensitivity_level,
                source_id=data.source_id,
                embedding=embedding,
                people=[
                    MemoryPerson(person_id=person.person_id, role=person.role)
                    for person in data.people
                ],
            ),
            commit=commit,
        )

    async def set_memory_status(
        self,
        memory_id: uuid.UUID,
        status: MemoryStatus,
    ) -> Memory | None:
        """Explicit human review transition of a memory's own status.

        ``status`` is a required positional argument; there is no automatic
        promotion. Only ``memory_status`` changes: narrative, dates, people,
        provenance, embeddings and especially ``sensitivity_level`` (the
        non-nullable memory classification) are preserved. Returns ``None``
        when the id does not exist.
        """
        memory = await self.get(memory_id)
        if memory is None:
            return None
        memory.memory_status = status
        await self._session.commit()
        return await self.get(memory_id)

    async def list_without_embeddings(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[Memory]:
        """Rows whose ``embedding`` is ``NULL``, for backfill and monitoring."""
        stmt = (
            select(Memory)
            .where(Memory.embedding.is_(None))
            .options(*self.load_options)
            .order_by(Memory.created_at)
            .limit(limit)
            .offset(offset)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())

    async def update_embeddings(self, vectors: dict[uuid.UUID, list[float]]) -> int:
        """Persist embeddings for the given memory ids in one batched statement.

        Returns the number of rows updated. Refuses to run on a dialect that
        cannot store pgvector values (the SQLite test path).

        The statement targets the core ``Memory.__table__`` rather than the ORM
        entity: an ORM ``update(Memory)`` with a WHERE on the primary key is
        interpreted by SQLAlchemy as a per-row "bulk update by primary key",
        which requires the primary-key value under the column key and rejects a
        named ``bindparam``. A core update sidesteps that machinery entirely.
        """
        if not vectors:
            return 0
        if not self.supports_vector_search:
            raise UnsupportedVectorSearch(
                "pgvector embedding writes require a PostgreSQL dialect"
            )
        table = Memory.__table__
        stmt = (
            update(table)
            .where(table.c.id == bindparam("memory_id"))
            .values(embedding=bindparam("embedding"))
        )
        result = await self._session.execute(
            stmt,
            [
                {"memory_id": memory_id, "embedding": vector}
                for memory_id, vector in vectors.items()
            ],
        )
        rowcount = result.rowcount or 0
        await self._session.commit()
        return rowcount

    async def for_person(self, person_id: uuid.UUID) -> list[Memory]:
        stmt = (
            select(Memory)
            .join(MemoryPerson, MemoryPerson.memory_id == Memory.id)
            .where(MemoryPerson.person_id == person_id)
            .options(*self.load_options)
            .order_by(Memory.created_at)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars())
