"""Integration checks for the disposable natural-conversation demo.

These tests use the real ``/api/v1/chat`` route through the application test
client and a fresh in-memory SQLite database. They seed the fictional Spanish
universe from ``demo.natural_conversation.seed``; the historical test fixture
is not modified.
"""

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import FactStatus, RelationshipStatus, SensitivityLevel
from app.embeddings.deterministic import DeterministicEmbedder
from app.models import (
    ConversationProfile,
    Fact,
    Memory,
    Message,
    Relationship,
    ResponseSource,
)
from app.repositories.memory import MemoryRepository
from app.repositories.profile import ConversationProfileRepository
from app.retrieval.semantic_retriever import SemanticRetriever
from demo.natural_conversation.scenarios import (
    API,
    TurnResult,
    assert_turn,
    build_scenarios,
)
from demo.natural_conversation.seed import NaturalDemoUniverse, seed_natural_demo


@pytest.fixture
async def natural_demo(db_session: AsyncSession) -> NaturalDemoUniverse:
    return await seed_natural_demo(db_session)


async def test_seed_has_spanish_narratives_provenance_and_trust_states(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    memories = list((await db_session.execute(select(Memory))).scalars())
    assert len(memories) == 7
    assert all(memory.source_id is not None for memory in memories)
    assert all(memory.narrative for memory in memories)
    dancing = next(memory for memory in memories if memory.title == "Bailes de los sábados")
    assert "bailaban" in dancing.narrative
    assert "salón" in dancing.narrative
    sensitive = next(
        memory for memory in memories if memory.title == "La despedida de Antonio"
    )
    assert sensitive.sensitivity_level == SensitivityLevel.high
    assert sensitive.id == natural_demo.memory_ids["antonio_hospital"]

    facts = list((await db_session.execute(select(Fact))).scalars())
    pending = next(fact for fact in facts if fact.id == natural_demo.fact_ids["antonio_politics_pending"])
    assert pending.status == FactStatus.pending
    assert all(fact.source_id is not None for fact in facts)

    relationships = list((await db_session.execute(select(Relationship))).scalars())
    assert any(
        relationship.status == RelationshipStatus.pending
        for relationship in relationships
    )
    assert all(
        relationship.source_id is not None for relationship in relationships
    )

    profile = await ConversationProfileRepository(db_session).get_active()
    assert isinstance(profile, ConversationProfile)
    assert profile.is_fictional is True
    assert profile.preferred_name == "Carmen"
    assert [topic.topic for topic in profile.sensitive_topics] == [
        "la muerte de Antonio"
    ]


async def test_deterministic_semantic_recall_finds_target_and_hides_sensitive_memory(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    async def search(query: str):
        return await SemanticRetriever(
            embedder=DeterministicEmbedder(),
            memory_repo=MemoryRepository(db_session),
        ).search(query)

    fishing = await search("¿Te acuerdas de las tardes de pesca con Antonio?")
    assert fishing.hits
    assert fishing.hits[0].memory.id == natural_demo.memory_ids["fishing"]

    hospital = await search("¿Te acuerdas del hospital?")
    assert all(
        hit.memory.id != natural_demo.memory_ids["antonio_hospital"]
        for hit in hospital.hits
    )
    assert hospital.filtered_count >= 1


async def test_scripted_conversation_end_to_end(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    conversation_id: str | None = None
    expectations = build_scenarios(natural_demo)

    for expectation in expectations:
        payload: dict[str, str] = {"message": expectation.message}
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        response = await app_client.post(API, json=payload)
        assert response.status_code == 200, response.text
        body = response.json()
        conversation_id = body["conversation_id"]
        result = TurnResult(
            message=expectation.message,
            intent=body["intent"],
            answer=body["answer"],
            sources=body["sources"],
            gap=body["gap"],
            latency_ms=0.0,
            body=body,
        )
        assert_turn(expectation, result, natural_demo)

    messages = list(
        (
            await db_session.execute(
                select(Message).where(
                    Message.conversation_id == uuid.UUID(conversation_id)
                )
            )
        ).scalars()
    )
    assert len(messages) == len(expectations) * 2

    persisted_sources = list(
        (await db_session.execute(select(ResponseSource))).scalars()
    )
    assert persisted_sources, "expected response provenance to be persisted"
    assert {source.source_entity_type for source in persisted_sources} >= {
        "person",
        "relationship",
        "fact",
        "memory",
        "event",
        "source",
    }
    known_ids = natural_demo.all_entity_ids() | set(
        natural_demo.source_ids.values()
    )
    assert all(
        source.source_entity_id in known_ids for source in persisted_sources
    )


async def test_sensitive_turn_has_no_sources_and_no_high_memory_narrative(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    response = await app_client.post(
        API, json={"message": "¿Te acuerdas del hospital?"}
    )
    assert response.status_code == 200
    body = response.json()

    assert body["intent"] == "memory_query"
    assert body["sources"] == []
    assert "despedida" not in body["answer"].lower()
    assert "hospital" not in body["answer"].lower()
    assert "No quiero inventar detalles" in body["answer"]

    high_memory = await db_session.get(
        Memory, natural_demo.memory_ids["antonio_hospital"]
    )
    assert high_memory is not None
    assert high_memory.narrative not in body["answer"]


async def test_unknown_person_creates_gap_and_returns_no_sources(
    app_client: AsyncClient,
) -> None:
    response = await app_client.post(
        API, json={"message": "¿Quién era Eustaquio?"}
    )
    assert response.status_code == 200
    body = response.json()

    assert body["intent"] == "person_query"
    assert body["answer"] == "No tengo guardado quién era Eustaquio."
    assert body["sources"] == []
    assert body["gap"] is not None
    assert body["gap"]["gap_type"] == "person_unknown"
    assert body["gap"]["canonical_reference"] == "eustaquio"
    assert body["gap"]["status"] == "observed"


async def test_pending_fact_and_pending_relationship_are_withheld(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    response = await app_client.post(
        API, json={"message": "¿Qué opina Antonio de la política?"}
    )
    assert response.status_code == 200
    body = response.json()

    assert body["intent"] == "fact_query"
    assert "Prefería no hablar de política" not in body["answer"]
    source_ids = {source["entity_id"] for source in body["sources"]}
    assert str(natural_demo.fact_ids["antonio_politics_pending"]) not in source_ids

    pending_relationship = await db_session.get(
        Relationship, natural_demo.relationship_ids["paco_carmen_pending"]
    )
    assert pending_relationship is not None
    assert pending_relationship.status == RelationshipStatus.pending


def test_demo_database_path_guard_rejects_unsafe_targets(tmp_path) -> None:
    from demo.natural_conversation.seed import (
        UnsafeDemoDatabase,
        ensure_safe_demo_path,
    )

    assert ensure_safe_demo_path(tmp_path / "memo-demo.sqlite3") == (
        tmp_path / "memo-demo.sqlite3"
    ).resolve()

    for unsafe in (
        tmp_path / "memo.sqlite3",
        tmp_path / "memo-demo.db",
        tmp_path / "production-demo.sqlite3",
        tmp_path / "dev-demo.sqlite3",
        tmp_path / "memo-test-demo.sqlite3",
    ):
        with pytest.raises(UnsafeDemoDatabase):
            ensure_safe_demo_path(unsafe)

    repo_path = Path(__file__).resolve().parents[1] / "memo-demo.sqlite3"
    with pytest.raises(UnsafeDemoDatabase):
        ensure_safe_demo_path(repo_path)
