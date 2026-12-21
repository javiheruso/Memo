"""B3.0 tests: PostgreSQL/SQLite semantic cosine relevance parity."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.enums import MemoryStatus, SensitivityLevel, SourceType
from app.embeddings.base import (
    Embedder,
    cosine_similarity,
    is_usable_embedding_vector,
)
from app.embeddings.deterministic import DeterministicEmbedder
from app.embeddings.memory_text import memory_search_text
from app.models import Memory, MemoryPerson
from app.models.memory import EMBEDDING_DIMENSIONS
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.source import SourceRepository
from app.retrieval.semantic_retriever import SemanticRetriever
from app.schemas.person import PersonCreate
from app.schemas.source import SourceCreate
from demo.natural_conversation.scenarios import API
from demo.natural_conversation.seed import seed_natural_demo

pytestmark = pytest.mark.protected_chat


@pytest.fixture(autouse=True)
def _protected_development(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "admin_password", "")
    monkeypatch.setattr(settings, "chat_session_secret", "")
    monkeypatch.setattr(settings, "chat_session_key_id", "v1")
    monkeypatch.setattr(settings, "chat_session_previous_keys", {})
    monkeypatch.setattr(settings, "chat_legacy_lab", False)


class _FixedEmbedder(Embedder):
    def __init__(self, vector: list[float]) -> None:
        self._vector = vector

    async def embed(self, text: str) -> list[float]:
        return list(self._vector)


class _TrackingEmbedder(Embedder):
    def __init__(self, vector: list[float]) -> None:
        self._vector = vector
        self.calls = 0

    async def embed(self, text: str) -> list[float]:
        self.calls += 1
        return list(self._vector)


class _SequenceEmbedder(Embedder):
    def __init__(self, vectors: list[list[float]]) -> None:
        self._vectors = vectors
        self.calls = 0

    async def embed(self, text: str) -> list[float]:
        index = min(self.calls, len(self._vectors) - 1)
        self.calls += 1
        return list(self._vectors[index])


async def _source(session: AsyncSession) -> uuid.UUID:
    source = await SourceRepository(session).create(
        SourceCreate(source_type=SourceType.family_member)
    )
    return source.id


async def _person(session: AsyncSession, name: str) -> uuid.UUID:
    person = await PersonRepository(session).create(PersonCreate(first_name=name))
    return person.id


async def _add_memory(
    session: AsyncSession,
    source_id: uuid.UUID,
    *,
    title: str,
    narrative: str | None = None,
    embedding: list[float] | None = None,
    people: list[tuple[uuid.UUID, str | None]] | None = None,
    memory_id: uuid.UUID | None = None,
    status: MemoryStatus = MemoryStatus.consolidated,
    sensitivity: SensitivityLevel = SensitivityLevel.low,
) -> Memory:
    memory = Memory(
        id=memory_id or uuid.uuid4(),
        title=title,
        narrative=narrative if narrative is not None else title,
        memory_status=status,
        sensitivity_level=sensitivity,
        source_id=source_id,
        embedding=embedding,
        people=[
            MemoryPerson(person_id=person_id, role=role)
            for person_id, role in (people or [])
        ],
    )
    session.add(memory)
    await session.commit()
    return memory


async def _store_demo_embeddings(
    session: AsyncSession, embedder: DeterministicEmbedder
) -> None:
    memories = list((await session.execute(select(Memory))).scalars())
    for memory in memories:
        memory.embedding = await embedder.embed(
            memory_search_text(title=memory.title, narrative=memory.narrative)
        )
    await session.commit()


async def test_natural_demo_corpus_cosine_relevance_parity(
    db_session: AsyncSession,
) -> None:
    universe = await seed_natural_demo(db_session)
    embedder = DeterministicEmbedder()
    await _store_demo_embeddings(db_session, embedder)
    retriever = SemanticRetriever(
        embedder=embedder,
        memory_repo=MemoryRepository(db_session),
    )

    cruise = await retriever.search("¿Recuerdas aquel crucero?")
    assert cruise.hits == []
    assert cruise.filtered_count == 0

    dancing_query = "¿Te acuerdas de cuando bailaban en el salón del pueblo?"
    dancing = await retriever.search(dancing_query)
    assert [hit.memory.id for hit in dancing.hits] == [universe.memory_ids["dancing"]]
    query_vector = await embedder.embed(dancing_query)
    dancing_memory = await db_session.get(Memory, universe.memory_ids["dancing"])
    assert dancing_memory is not None
    assert dancing_memory.embedding is not None
    assert dancing.hits[0].score == pytest.approx(
        cosine_similarity(query_vector, dancing_memory.embedding)
    )

    fishing = await retriever.search("¿Te acuerdas de las tardes de pesca con Antonio?")
    assert fishing.hits
    assert fishing.hits[0].memory.id == universe.memory_ids["fishing"]


async def test_nonpositive_and_unusable_vectors_are_excluded(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session)
    embedder = DeterministicEmbedder()
    query = "lighthouse keeper"
    query_vector = await embedder.embed(query)
    await _add_memory(
        db_session,
        source_id,
        title="Lighthouse keeper",
        embedding=query_vector,
    )
    await _add_memory(
        db_session,
        source_id,
        title="Bakery",
        narrative="panadería del pueblo",
        embedding=await embedder.embed("panadería del pueblo"),
    )
    await _add_memory(
        db_session,
        source_id,
        title="Zero vector",
        embedding=[0.0] * 1536,
    )
    await _add_memory(
        db_session,
        source_id,
        title="Opposite vector",
        embedding=[-value for value in query_vector],
    )

    retriever = SemanticRetriever(
        embedder=embedder,
        memory_repo=MemoryRepository(db_session),
    )
    result = await retriever.search(query, limit=1)
    assert [hit.memory.title for hit in result.hits] == ["Lighthouse keeper"]

    for vector in (
        [],
        [0.0] * 1536,
        [float("nan"), 0.0],
        [float("inf"), 0.0],
        [1.0, 0.0],
    ):
        invalid = await SemanticRetriever(
            embedder=_FixedEmbedder(vector),
            memory_repo=MemoryRepository(db_session),
        ).search(query)
        assert invalid.hits == []
        assert invalid.filtered_count == 0


async def test_wrong_dimension_query_does_not_match_admissible_null_candidate(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session)
    subject_id = await _person(db_session, "Elena")
    await _add_memory(
        db_session,
        source_id,
        title="Tardes de pesca en el faro",
        narrative="Tardes de pesca en el faro",
        embedding=None,
        people=[(subject_id, "friend")],
    )
    embedder = _TrackingEmbedder([1.0, 0.0])
    retriever = SemanticRetriever(
        embedder=embedder,
        memory_repo=MemoryRepository(db_session),
    )
    result = await retriever.search(
        "pesca faro",
        limit=5,
        memory_statuses=(MemoryStatus.consolidated,),
        authorized_person_ids=frozenset({subject_id}),
        allowed_roles=frozenset({"friend"}),
    )
    assert result.hits == []
    assert result.filtered_count == 0
    assert embedder.calls == 1


async def test_overflow_and_nonfinite_query_vectors_are_rejected(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session)
    await _add_memory(
        db_session,
        source_id,
        title="Lighthouse keeper",
        narrative="Lighthouse keeper",
        embedding=None,
    )
    zero_tail = [0.0] * (EMBEDDING_DIMENSIONS - 1)
    invalid_vectors = [
        [10**400, *zero_tail],
        [1e39, *zero_tail],
        [-1e39, *zero_tail],
        [3.5e38, *zero_tail],
        [1e-50, *zero_tail],
        [float("nan"), *zero_tail],
        [float("inf"), *zero_tail],
        [float("-inf"), *zero_tail],
        [1.0] * (EMBEDDING_DIMENSIONS - 1),
    ]
    for vector in invalid_vectors:
        embedder = _TrackingEmbedder(vector)
        result = await SemanticRetriever(
            embedder=embedder,
            memory_repo=MemoryRepository(db_session),
        ).search(
            "Lighthouse keeper",
            memory_statuses=(MemoryStatus.consolidated,),
        )
        assert result.hits == []
        assert result.filtered_count == 0
        assert embedder.calls == 1


def test_usable_embedding_vector_enforces_float32_bounds() -> None:
    zero_tail = [0.0] * (EMBEDDING_DIMENSIONS - 1)
    assert is_usable_embedding_vector([1.0, *zero_tail])
    assert is_usable_embedding_vector([3.4028234e38, *zero_tail])
    for vector in (
        [1e39, *zero_tail],
        [-1e39, *zero_tail],
        [3.5e38, *zero_tail],
        [1e-50, *zero_tail],
    ):
        assert not is_usable_embedding_vector(vector)


async def test_postgres_similarity_search_rejects_out_of_float32_before_binding(
    db_session: AsyncSession,
) -> None:
    repo = MemoryRepository(db_session)
    if not repo.supports_vector_search:
        pytest.skip("PostgreSQL-only binding guard")

    source_id = await _source(db_session)
    embedder = DeterministicEmbedder()
    query = "Lighthouse keeper"
    await _add_memory(
        db_session,
        source_id,
        title="Lighthouse keeper",
        narrative=query,
        embedding=await embedder.embed(query),
    )
    zero_tail = [0.0] * (EMBEDDING_DIMENSIONS - 1)
    assert await repo.similarity_search([1e39, *zero_tail]) == []
    assert await repo.similarity_search([-1e39, *zero_tail]) == []


async def test_malformed_candidate_provider_vectors_are_rejected_safely(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session)
    query = "Lighthouse keeper"
    query_vector = await DeterministicEmbedder().embed(query)
    await _add_memory(
        db_session,
        source_id,
        title="Unembedded candidate",
        narrative=query,
        embedding=None,
    )
    zero_tail = [0.0] * (EMBEDDING_DIMENSIONS - 1)
    for candidate_vector in (
        [10**400, *zero_tail],
        [1e39, *zero_tail],
        [-1e39, *zero_tail],
        [float("nan"), *zero_tail],
        [float("inf"), *zero_tail],
        [1.0, 0.0],
    ):
        embedder = _SequenceEmbedder([query_vector, candidate_vector])
        result = await SemanticRetriever(
            embedder=embedder,
            memory_repo=MemoryRepository(db_session),
        ).search(
            query,
            memory_statuses=(MemoryStatus.consolidated,),
        )
        assert result.hits == []
        assert result.filtered_count == 0
        assert embedder.calls == 2


@pytest.mark.skipif(
    settings.test_database_url is not None,
    reason="relying on SQLite storing malformed embeddings; PostgreSQL enforces vector(1536)",
)
async def test_sqlite_rejects_stored_malformed_and_nonfinite_candidates(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session)
    embedder = DeterministicEmbedder()
    query = "Lighthouse keeper"
    query_vector = await embedder.embed(query)
    await _add_memory(
        db_session,
        source_id,
        title="Lighthouse keeper",
        narrative=query,
        embedding=query_vector,
    )
    await _add_memory(
        db_session,
        source_id,
        title="Wrong dimensions",
        embedding=[1.0, 0.0],
    )
    await _add_memory(
        db_session,
        source_id,
        title="Nonfinite",
        embedding=[float("nan")] + [0.0] * (EMBEDDING_DIMENSIONS - 1),
    )
    await _add_memory(
        db_session,
        source_id,
        title="Out of float32 range",
        embedding=[1e39] + [0.0] * (EMBEDDING_DIMENSIONS - 1),
    )
    result = await SemanticRetriever(
        embedder=embedder,
        memory_repo=MemoryRepository(db_session),
    ).search(query)
    assert [hit.memory.title for hit in result.hits] == ["Lighthouse keeper"]


async def test_stored_and_null_embeddings_merge_with_deterministic_ties(
    db_session: AsyncSession,
) -> None:
    source_id = await _source(db_session)
    vector = [1.0] + [0.0] * 1535
    embedder = _FixedEmbedder(vector)
    text = "Tardes de pesca en el faro"
    lower_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    higher_id = uuid.UUID("00000000-0000-0000-0000-000000000002")
    await _add_memory(
        db_session,
        source_id,
        title=text,
        embedding=vector,
        memory_id=higher_id,
    )
    await _add_memory(
        db_session,
        source_id,
        title=text,
        embedding=None,
        memory_id=lower_id,
    )

    retriever = SemanticRetriever(
        embedder=embedder,
        memory_repo=MemoryRepository(db_session),
    )
    query = "pesca faro"
    result = await retriever.search(
        query,
        limit=2,
        memory_statuses=(MemoryStatus.consolidated,),
    )
    assert [hit.memory.id for hit in result.hits] == [lower_id, higher_id]
    assert result.hits[0].score == pytest.approx(1.0)
    assert result.hits[1].score == pytest.approx(1.0)

    limited = await retriever.search(
        query,
        limit=1,
        memory_statuses=(MemoryStatus.consolidated,),
    )
    assert [hit.memory.id for hit in limited.hits] == [lower_id]


async def test_authorized_visibility_before_ranking_and_revocation(
    db_session: AsyncSession,
) -> None:
    subject_id = await _person(db_session, "Elena")
    outsider_id = await _person(db_session, "Ana")
    source_id = await _source(db_session)
    embedder = DeterministicEmbedder()
    query = "lighthouse keeper secret diaries"
    query_vector = await embedder.embed(query)
    allowed_id = uuid.UUID("00000000-0000-0000-0000-000000000010")
    blocked_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    unknown_role_id = uuid.UUID("00000000-0000-0000-0000-000000000011")
    await _add_memory(
        db_session,
        source_id,
        title="Allowed memory",
        narrative=query,
        embedding=None,
        memory_id=allowed_id,
        people=[(subject_id, "friend")],
    )
    await _add_memory(
        db_session,
        source_id,
        title="Outsider memory",
        narrative=query,
        embedding=query_vector,
        memory_id=blocked_id,
        people=[(outsider_id, "friend")],
    )
    await _add_memory(
        db_session,
        source_id,
        title="Unknown role memory",
        narrative=query,
        embedding=query_vector,
        memory_id=unknown_role_id,
        people=[(subject_id, "unknown_role")],
    )

    retriever = SemanticRetriever(
        embedder=embedder,
        memory_repo=MemoryRepository(db_session),
    )
    result = await retriever.search(
        query,
        limit=1,
        memory_statuses=(MemoryStatus.consolidated,),
        authorized_person_ids=frozenset({subject_id}),
        allowed_roles=frozenset({"friend"}),
    )
    assert [hit.memory.id for hit in result.hits] == [allowed_id]

    await db_session.execute(
        update(Memory)
        .where(Memory.id == allowed_id)
        .values(sensitivity_level=SensitivityLevel.high)
    )
    await db_session.commit()
    db_session.expire_all()
    revoked = await retriever.search(
        query,
        limit=1,
        memory_statuses=(MemoryStatus.consolidated,),
        authorized_person_ids=frozenset({subject_id}),
        allowed_roles=frozenset({"friend"}),
    )
    assert revoked.hits == []


async def test_protected_natural_demo_cruise_and_dancing_parity(
    app_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    universe = await seed_natural_demo(db_session)
    await _store_demo_embeddings(db_session, DeterministicEmbedder())

    cruise = await app_client.post(API, json={"message": "¿Recuerdas aquel crucero?"})
    assert cruise.status_code == 200, cruise.text
    cruise_body: dict[str, Any] = cruise.json()
    assert cruise_body["intent"] == "memory_query"
    assert cruise_body["answer"] == "No tengo guardado ese recuerdo todavía."
    assert cruise_body["sources"] == []

    dancing_query = "¿Te acuerdas de cuando bailaban en el salón del pueblo?"
    dancing = await app_client.post(API, json={"message": dancing_query})
    assert dancing.status_code == 200, dancing.text
    dancing_body: dict[str, Any] = dancing.json()
    assert dancing_body["answer"] == (
        "No sé si te refieres a esto, pero tengo guardado este recuerdo: "
        "'Carmen y Antonio bailaban juntos en el salón del pueblo los sábados.'"
    )
    assert [source["entity_type"] for source in dancing_body["sources"]] == [
        "person",
        "memory",
        "source",
    ]

    await db_session.execute(
        update(Memory)
        .where(Memory.id == universe.memory_ids["dancing"])
        .values(sensitivity_level=SensitivityLevel.high)
    )
    await db_session.commit()
    revoked = await app_client.post(API, json={"message": dancing_query})
    assert revoked.status_code == 200, revoked.text
    revoked_body: dict[str, Any] = revoked.json()
    assert revoked_body["sources"] == []
    assert "bailaban" not in revoked_body["answer"]
    assert "No tengo guardado ese recuerdo todavía." in revoked_body["answer"]
