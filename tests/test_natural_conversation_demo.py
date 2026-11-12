"""Integration checks for the disposable natural-conversation demo.

These tests use the real ``/api/v1/chat`` route through the application test
client and a fresh in-memory SQLite database. They seed the fictional Spanish
universe from ``demo.natural_conversation.seed``; the historical test fixture
is not modified.
"""

import json
import uuid
from pathlib import Path

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import FactStatus, Intent, RelationshipStatus, SensitivityLevel
from app.embeddings.deterministic import DeterministicEmbedder
from app.llm.base import Responder, Response
from app.llm.deterministic import DeterministicResponder
from app.llm.openai_compatible import OpenAICompatibleResponder
from app.main import app
from app.llm.provider import get_responder
from app.models import (
    ConversationProfile,
    Fact,
    Memory,
    Message,
    Relationship,
    ResponseSource,
)
from app.repositories.conversation import ResponseSourceRef
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.retrieval.context_builder import AnswerContext
from app.retrieval.semantic_retriever import SemanticRetriever
from app.schemas.person import PersonCreate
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


async def test_generic_hospital_narrative_does_not_request_personal_topic(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    response = await app_client.post(
        API, json={"message": "Rosa estuvo en el hospital"}
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["intent"] == "general_chat"
    assert body["sources"] == []
    assert body["gap"] is None
    assert "No quiero inventar detalles" in body["answer"]
    assert "Antonio" not in body["answer"]
    assert "muerte" not in body["answer"].lower()
    assert "despedida" not in body["answer"].lower()
    assert "hospital" not in body["answer"].lower()


async def test_person_hospital_narrative_still_applies_personal_topic_blocking(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    response = await app_client.post(
        API, json={"message": "Antonio estuvo en el hospital"}
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["intent"] == "general_chat"
    assert body["sources"] == []
    assert body["gap"] is None
    assert "la muerte de Antonio" in body["answer"]
    assert "No quiero inventar detalles" in body["answer"]
    assert "hospital" not in body["answer"].lower()
    assert "despedida" not in body["answer"].lower()


async def test_explicit_configured_topic_still_applies_blocking(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    response = await app_client.post(
        API, json={"message": "Quiero hablar de la muerte de Antonio"}
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["sources"] == []
    assert body["gap"] is None
    assert "la muerte de Antonio" in body["answer"]
    assert "No quiero inventar detalles" in body["answer"]


async def test_pronoun_sensitive_reference_without_context_reveals_nothing(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    response = await app_client.post(API, json={"message": "¿Y él ya no está?"})
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["intent"] == "general_chat"
    assert body["sources"] == []
    assert body["gap"] is None
    assert "Antonio" not in body["answer"]
    assert "muerte" not in body["answer"].lower()
    assert "despedida" not in body["answer"].lower()
    assert "hospital" not in body["answer"].lower()


async def test_unresolved_absence_question_never_confirms_absence(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    payload = json.dumps(
        {"answer": "No, ya no está.", "sources": []}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": payload}}]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as model_client:
        _use_responder(
            OpenAICompatibleResponder(
                base_url="http://llm.test",
                model="test-model",
                client=model_client,
            )
        )
        try:
            response = await app_client.post(
                API, json={"message": "¿Y él ya no está?"}
            )
        finally:
            _forget_responder()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["intent"] == "general_chat"
    assert body["sources"] == []
    assert body["gap"] is None
    assert "ya no está" not in body["answer"].lower()
    assert "murió" not in body["answer"].lower()
    assert "falleció" not in body["answer"].lower()


async def test_pronoun_sensitive_reference_after_verified_person_reveals_nothing(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    first = await app_client.post(API, json={"message": "¿Quién era Antonio?"})
    assert first.status_code == 200, first.text
    conversation_id = first.json()["conversation_id"]

    response = await app_client.post(
        API,
        json={
            "message": "¿Y él ya no está?",
            "conversation_id": conversation_id,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["intent"] == "general_chat"
    assert body["sources"] == []
    assert body["gap"] is None
    assert "muerte" not in body["answer"].lower()
    assert "despedida" not in body["answer"].lower()
    assert "hospital" not in body["answer"].lower()


async def test_topic_switch_after_generic_sensitive_turn_does_not_leak_label(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    first = await app_client.post(
        API, json={"message": "Rosa estuvo en el hospital"}
    )
    assert first.status_code == 200, first.text

    response = await app_client.post(
        API,
        json={
            "message": "Cambiando de tema, háblame de la playa",
            "conversation_id": first.json()["conversation_id"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["sources"] == []
    assert "Antonio" not in body["answer"]
    assert "muerte" not in body["answer"].lower()
    assert "despedida" not in body["answer"].lower()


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


class _OfferResponder(Responder):
    """Return one assistant offer, then delegate the continuation turn.

    This isolates the acceptance policy from any particular responder. The
    first call can cite stored sources exactly like a real answer; later calls
    use the deterministic responder unless a test supplies another one.
    """

    def __init__(
        self,
        offer_text: str,
        *,
        sources_for=None,
        follow_up: Responder | None = None,
    ) -> None:
        self._offer_text = offer_text
        self._sources_for = sources_for
        self._follow_up = follow_up or DeterministicResponder()
        self._offered = False
        self.calls: list[AnswerContext] = []

    async def respond(
        self,
        context: AnswerContext,
        *,
        message: str | None = None,
        history=(),
        style=None,
    ) -> Response:
        self.calls.append(context)
        if not self._offered:
            self._offered = True
            sources = self._sources_for(context) if self._sources_for else []
            return Response(text=self._offer_text, sources=sources)
        return await self._follow_up.respond(
            context, message=message, history=history, style=style
        )


def _use_responder(responder: Responder) -> None:
    app.dependency_overrides[get_responder] = lambda: responder


def _forget_responder() -> None:
    app.dependency_overrides.pop(get_responder, None)


async def test_acceptance_of_memory_offer_returns_verified_narrative(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    responder = _OfferResponder(
        "Tengo un recuerdo sobre las tardes de pesca. ¿Quieres que te lo cuente?",
        sources_for=lambda context: [
            ResponseSourceRef("memory", context.memories[0].entity_id, "memory")
        ],
    )
    _use_responder(responder)
    try:
        first = await app_client.post(
            API,
            json={"message": "¿Te acuerdas de las tardes de pesca con Antonio?"},
        )
        assert first.status_code == 200, first.text
        conversation_id = first.json()["conversation_id"]

        second = await app_client.post(
            API,
            json={"message": "Sí.", "conversation_id": conversation_id},
        )
    finally:
        _forget_responder()

    assert second.status_code == 200, second.text
    body = second.json()
    assert body["intent"] == Intent.memory_query.value
    assert "Carmen recuerda las tardes de pesca" in body["answer"]
    assert "¿Quieres que te lo cuente?" not in body["answer"]
    assert {source["entity_id"] for source in body["sources"]} == {
        str(natural_demo.memory_ids["fishing"])
    }
    assert len(responder.calls) == 2
    assert responder.calls[-1].accepted_offer is True
    assert [memory.entity_id for memory in responder.calls[-1].memories] == [
        natural_demo.memory_ids["fishing"]
    ]


@pytest.mark.parametrize(
    "acceptance",
    [
        "Sí.",
        "Claro.",
        "Cuéntame.",
        "Ese mismo.",
        "Sí, cuéntame.",
        "Cuéntame eso mismo.",
    ],
)
async def test_acceptance_without_verified_context_is_honest_and_not_repeated(
    app_client: AsyncClient,
    acceptance: str,
) -> None:
    responder = _OfferResponder("¿Te gustaría hablar de tus proyectos guardados?")
    _use_responder(responder)
    try:
        first = await app_client.post(
            API, json={"message": "Hola, hoy estoy un poco aburrida."}
        )
        assert first.status_code == 200, first.text
        conversation_id = first.json()["conversation_id"]

        second = await app_client.post(
            API,
            json={"message": acceptance, "conversation_id": conversation_id},
        )
    finally:
        _forget_responder()

    assert second.status_code == 200, second.text
    body = second.json()
    assert body["answer"] == (
        "No tengo nada guardado sobre eso todavía. No quiero inventar detalles."
    )
    assert body["sources"] == []
    assert "?" not in body["answer"]
    assert "proyectos guardados" not in body["answer"].lower()
    # The no-data path is fail-closed: the responder is never called again.
    assert len(responder.calls) == 1


async def test_memory_continuation_after_memory_answer_stays_verified(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    first = await app_client.post(
        API, json={"message": "¿Te acuerdas de las tardes de pesca con Antonio?"}
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert str(natural_demo.memory_ids["fishing"]) in {
        source["entity_id"] for source in first_body["sources"]
    }

    second = await app_client.post(
        API,
        json={
            "message": "Sí, cuéntame.",
            "conversation_id": first_body["conversation_id"],
        },
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["intent"] == Intent.memory_query.value
    assert "Carmen recuerda las tardes de pesca" in body["answer"]
    assert str(natural_demo.memory_ids["fishing"]) in {
        source["entity_id"] for source in body["sources"]
    }


async def test_topic_switch_after_offer_is_not_an_acceptance(
    app_client: AsyncClient,
) -> None:
    responder = _OfferResponder("¿Te gustaría hablar de tus proyectos guardados?")
    _use_responder(responder)
    try:
        first = await app_client.post(
            API, json={"message": "Hola, hoy estoy un poco aburrida."}
        )
        conversation_id = first.json()["conversation_id"]
        second = await app_client.post(
            API,
            json={
                "message": "Me apetece tomar un café.",
                "conversation_id": conversation_id,
            },
        )
    finally:
        _forget_responder()

    body = second.json()
    assert body["intent"] == Intent.general_chat.value
    assert body["sources"] == []
    assert body["answer"] != (
        "No tengo nada guardado sobre eso todavía. No quiero inventar detalles."
    )
    assert len(responder.calls) == 2


async def test_personal_knowledge_questions_reach_memory_retrieval(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    projects = await app_client.post(
        API, json={"message": "¿Tengo algún proyecto de costura?"}
    )
    assert projects.status_code == 200, projects.text
    projects_body = projects.json()
    assert projects_body["intent"] == Intent.memory_query.value
    assert projects_body["sources"] == []
    assert projects_body["answer"] == "No tengo guardado ese recuerdo todavía."

    memories = await app_client.post(
        API, json={"message": "¿Qué sabes de mis recuerdos de pesca?"}
    )
    assert memories.status_code == 200, memories.text
    memories_body = memories.json()
    assert memories_body["intent"] == Intent.memory_query.value
    assert "Carmen recuerda las tardes de pesca" in memories_body["answer"]
    assert {source["entity_id"] for source in memories_body["sources"]} == {
        str(natural_demo.memory_ids["fishing"])
    }


async def test_ambiguous_offer_is_not_collapsed_by_an_acceptance(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    assert natural_demo.person_ids["paco"]
    await PersonRepository(db_session).create(
        PersonCreate(
            first_name="Paco",
            last_name="García",
            display_name="Paco García",
        )
    )

    ambiguous = await app_client.post(API, json={"message": "¿Quién era Paco?"})
    assert ambiguous.status_code == 200, ambiguous.text
    body = ambiguous.json()
    assert body["ambiguity"] is not None
    assert "Paco Navarro" in body["answer"]
    assert "Paco García" in body["answer"]
    assert "¿A cuál te refieres?" in body["answer"]

    follow_up = await app_client.post(
        API,
        json={"message": "Ese mismo.", "conversation_id": body["conversation_id"]},
    )
    assert follow_up.status_code == 200, follow_up.text
    follow_body = follow_up.json()
    assert follow_body["sources"] == []
    assert "Paco Navarro" not in follow_body["answer"]
    assert "Paco García" not in follow_body["answer"]


async def test_acceptance_after_sensitive_turn_does_not_surface_protected_memory(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    sensitive = await app_client.post(
        API, json={"message": "¿Te acuerdas del hospital?"}
    )
    assert sensitive.status_code == 200, sensitive.text
    conversation_id = sensitive.json()["conversation_id"]

    follow_up = await app_client.post(
        API,
        json={"message": "Sí.", "conversation_id": conversation_id},
    )
    assert follow_up.status_code == 200, follow_up.text
    body = follow_up.json()
    assert body["sources"] == []
    assert "despedida" not in body["answer"].lower()
    assert "hospital" not in body["answer"].lower()
    assert body["answer"] != "No tengo nada guardado sobre eso todavía. No quiero inventar detalles."


async def test_acceptance_falls_back_when_model_invents_a_source(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    invented = uuid.uuid4()
    payload = json.dumps(
        {
            "answer": "Te cuento algo que no está en ningún recuerdo.",
            "sources": [
                {"entity_type": "memory", "entity_id": str(invented)}
            ],
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": payload}}]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as model_client:
        model_responder = OpenAICompatibleResponder(
            base_url="http://llm.test",
            model="test-model",
            client=model_client,
        )
        responder = _OfferResponder(
            "Tengo un recuerdo sobre las tardes de pesca. ¿Quieres que te lo cuente?",
            sources_for=lambda context: [
                ResponseSourceRef("memory", context.memories[0].entity_id, "memory")
            ],
            follow_up=model_responder,
        )
        _use_responder(responder)
        try:
            first = await app_client.post(
                API,
                json={"message": "¿Te acuerdas de las tardes de pesca con Antonio?"},
            )
            conversation_id = first.json()["conversation_id"]
            second = await app_client.post(
                API,
                json={"message": "Sí.", "conversation_id": conversation_id},
            )
        finally:
            _forget_responder()

    assert second.status_code == 200, second.text
    body = second.json()
    assert "Carmen recuerda las tardes de pesca" in body["answer"]
    source_ids = {source["entity_id"] for source in body["sources"]}
    assert str(invented) not in source_ids
    assert source_ids == {str(natural_demo.memory_ids["fishing"])}


async def test_model_memory_answer_with_invented_details_falls_back(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    payload = json.dumps(
        {
            "answer": (
                "Recuerdo las largas horas en el mar, compartiendo anécdotas "
                "y disfrutando del viento en la cara."
            ),
            "sources": [
                {
                    "entity_type": "memory",
                    "entity_id": str(natural_demo.memory_ids["fishing"]),
                }
            ],
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": payload}}]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as model_client:
        _use_responder(
            OpenAICompatibleResponder(
                base_url="http://llm.test",
                model="test-model",
                client=model_client,
            )
        )
        try:
            response = await app_client.post(
                API,
                json={"message": "¿Te acuerdas de las tardes de pesca con Antonio?"},
            )
        finally:
            _forget_responder()

    assert response.status_code == 200, response.text
    body = response.json()
    assert "viento" not in body["answer"]
    assert "Carmen recuerda las tardes de pesca" in body["answer"]
    assert str(natural_demo.memory_ids["fishing"]) in {
        source["entity_id"] for source in body["sources"]
    }
    assert all(source["entity_type"] == "memory" for source in body["sources"])


async def test_acceptance_continuation_uses_only_stored_facts(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    def person_sources(context: AnswerContext) -> list[ResponseSourceRef]:
        if context.person is None:
            return []
        return [
            ResponseSourceRef("person", context.person.id, "subject"),
            *[
                ResponseSourceRef(
                    "relationship", item.entity_id, item.epistemic.value
                )
                for item in context.verified_relations
            ],
        ]

    responder = _OfferResponder(
        "Antonio era pareja de Carmen. ¿Quieres saber más sobre él?",
        sources_for=person_sources,
    )
    _use_responder(responder)
    try:
        first = await app_client.post(API, json={"message": "¿Quién era Antonio?"})
        assert first.status_code == 200, first.text
        conversation_id = first.json()["conversation_id"]

        second = await app_client.post(
            API,
            json={"message": "Cuéntame.", "conversation_id": conversation_id},
        )
    finally:
        _forget_responder()

    assert second.status_code == 200, second.text
    body = second.json()
    assert body["intent"] == Intent.person_query.value
    assert "pescar" in body["answer"]
    assert "marinero" in body["answer"]
    assert "panadero" not in body["answer"]
    assert "política" not in body["answer"]
    source_types = {source["entity_type"] for source in body["sources"]}
    assert "fact" in source_types
    assert "relationship" not in source_types
    assert natural_demo.fact_ids["antonio_hobby"] in {
        uuid.UUID(source["entity_id"])
        for source in body["sources"]
        if source["entity_type"] == "fact"
    }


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


class _SuggestsTopicResponder(Responder):
    """Simulate a model that tries to re-offer a profile topic every turn.

    Factual and memory turns delegate to the deterministic responder so the
    test observes the normal grounded answer; general-chat turns append one
    configured-topic suggestion, which the service must bound.
    """

    def __init__(self, topic: str = "la costura") -> None:
        self._topic = topic
        self._inner = DeterministicResponder()
        self.calls: list[dict] = []

    async def respond(
        self,
        context: AnswerContext,
        *,
        message: str | None = None,
        history=(),
        style=None,
    ) -> Response:
        self.calls.append(
            {
                "context": context,
                "message": message,
                "history": tuple(history),
                "style": style,
            }
        )
        base = await self._inner.respond(
            context, message=message, history=history, style=style
        )
        if context.intent in (Intent.general_chat, Intent.unknown):
            return Response(
                text=f"{base.text} ¿Te apetece hablar de {self._topic}?",
                sources=base.sources,
            )
        return base


async def test_positive_topic_is_not_reoffered_after_rejection_or_topic_change(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    responder = _SuggestsTopicResponder("la costura")
    _use_responder(responder)
    try:
        first = await app_client.post(API, json={"message": "Hola"})
        assert first.status_code == 200, first.text
        first_body = first.json()
        conversation_id = first_body["conversation_id"]
        assert "costura" in first_body["answer"]
        assert first_body["sources"] == []
        assert responder.calls[-1]["style"].offer_positive_topics is True

        rejected = await app_client.post(
            API,
            json={
                "message": "No me apetece hablar de costura.",
                "conversation_id": conversation_id,
            },
        )
        chosen = await app_client.post(
            API,
            json={
                "message": "Prefiero hablar de mi familia.",
                "conversation_id": conversation_id,
            },
        )
    finally:
        _forget_responder()

    for response in (rejected, chosen):
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["intent"] == Intent.general_chat.value
        assert body["sources"] == []
        assert "costura" not in body["answer"].lower()
        assert "playa" not in body["answer"].lower()
        assert "¿" not in body["answer"]
    assert responder.calls[-1]["style"].offer_positive_topics is False


async def test_positive_topic_does_not_override_personal_fact_or_memory_queries(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    responder = _SuggestsTopicResponder("la playa")
    _use_responder(responder)
    try:
        greeting = await app_client.post(API, json={"message": "Hola"})
        conversation_id = greeting.json()["conversation_id"]
        assert "playa" in greeting.json()["answer"]

        person = await app_client.post(
            API,
            json={
                "message": "¿Quién era Antonio?",
                "conversation_id": conversation_id,
            },
        )
        memory = await app_client.post(
            API,
            json={
                "message": "¿Te acuerdas de cuando bailaban en el salón del pueblo?",
                "conversation_id": conversation_id,
            },
        )
    finally:
        _forget_responder()

    assert person.status_code == 200, person.text
    person_body = person.json()
    assert person_body["intent"] == Intent.person_query.value
    assert "Antonio" in person_body["answer"]
    assert "Carmen" in person_body["answer"]
    assert "playa" not in person_body["answer"].lower()
    assert {(source["entity_type"], source["usage_type"]) for source in person_body["sources"]} >= {
        ("person", "subject"),
        ("relationship", "verified_fact"),
    }

    assert memory.status_code == 200, memory.text
    memory_body = memory.json()
    assert memory_body["intent"] == Intent.memory_query.value
    assert "bailaban" in memory_body["answer"]
    assert "salón" in memory_body["answer"]
    assert "playa" not in memory_body["answer"].lower()
    assert {source["entity_id"] for source in memory_body["sources"]} == {
        str(natural_demo.memory_ids["dancing"])
    }
    assert responder.calls[-1]["style"].offer_positive_topics is False


async def test_positive_topic_acceptance_does_not_loop_or_invent_records(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    responder = _SuggestsTopicResponder("la costura")
    _use_responder(responder)
    try:
        first = await app_client.post(API, json={"message": "Hola"})
        conversation_id = first.json()["conversation_id"]
        assert "costura" in first.json()["answer"]

        accepted = await app_client.post(
            API,
            json={"message": "Sí.", "conversation_id": conversation_id},
        )
    finally:
        _forget_responder()

    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["sources"] == []
    assert body["answer"] == (
        "No tengo nada guardado sobre eso todavía. No quiero inventar detalles."
    )
    assert "costura" not in body["answer"].lower()
    assert "proyecto" not in body["answer"].lower()
    # The no-data continuation is fail-closed: the responder is not called again.
    assert len(responder.calls) == 1


async def test_positive_topic_stays_out_of_sensitive_and_ambiguous_turns(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    sensitive = await app_client.post(
        API, json={"message": "¿Te acuerdas del hospital?"}
    )
    assert sensitive.status_code == 200, sensitive.text
    sensitive_body = sensitive.json()
    assert sensitive_body["sources"] == []
    assert "despedida" not in sensitive_body["answer"].lower()
    assert "hospital" not in sensitive_body["answer"].lower()
    assert "No quiero inventar detalles" in sensitive_body["answer"]

    await PersonRepository(db_session).create(
        PersonCreate(
            first_name="Paco",
            last_name="García",
            display_name="Paco García",
        )
    )
    ambiguous = await app_client.post(API, json={"message": "¿Quién era Paco?"})
    assert ambiguous.status_code == 200, ambiguous.text
    ambiguous_body = ambiguous.json()
    assert ambiguous_body["ambiguity"] is not None
    assert "Paco Navarro" in ambiguous_body["answer"]
    assert "Paco García" in ambiguous_body["answer"]
    assert "costura" not in ambiguous_body["answer"].lower()
    assert "playa" not in ambiguous_body["answer"].lower()


async def test_stt_transcript_artifact_does_not_reoffer_positive_topic(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    responder = _SuggestsTopicResponder("la playa")
    _use_responder(responder)
    try:
        first = await app_client.post(API, json={"message": "Hola"})
        conversation_id = first.json()["conversation_id"]
        assert "playa" in first.json()["answer"]

        # A recognizer artifact, not a topic selection: it must not be treated
        # as consent to keep proposing the configured topic.
        artifact = await app_client.post(
            API,
            json={
                "message": "porque es cultura o playa",
                "conversation_id": conversation_id,
            },
        )
    finally:
        _forget_responder()

    assert artifact.status_code == 200, artifact.text
    body = artifact.json()
    assert body["intent"] == Intent.general_chat.value
    assert body["sources"] == []
    assert "playa" not in body["answer"].lower()
    assert "costura" not in body["answer"].lower()
    assert responder.calls[-1]["style"].offer_positive_topics is False


async def test_sensitive_hospital_question_never_accepts_invented_memory_detail(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    payload = json.dumps(
        {
            "answer": "Carmen estuvo en el hospital una semana en 1987.",
            "sources": [],
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": payload}}]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as model_client:
        _use_responder(
            OpenAICompatibleResponder(
                base_url="http://llm.test",
                model="test-model",
                client=model_client,
            )
        )
        try:
            response = await app_client.post(
                API, json={"message": "¿Te acuerdas del hospital?"}
            )
        finally:
            _forget_responder()

    assert response.status_code == 200, response.text
    body = response.json()
    assert "No quiero inventar detalles" in body["answer"]
    assert "1987" not in body["answer"]
    assert "hospital" not in body["answer"].lower()
    assert body["sources"] == []


async def test_person_answer_cannot_reattribute_a_fact_to_another_person(
    app_client: AsyncClient,
    natural_demo: NaturalDemoUniverse,
) -> None:
    payload = json.dumps(
        {
            "answer": (
                "María es la hija de Carmen. Carmen es maestra. También "
                "recuerdo que llevó a María a su primer día de colegio en "
                "Santa Pola."
            ),
            "sources": [
                {
                    "entity_type": "person",
                    "entity_id": str(natural_demo.person_ids["maria"]),
                },
                {
                    "entity_type": "relationship",
                    "entity_id": str(natural_demo.relationship_ids["maria_carmen"]),
                },
                {
                    "entity_type": "fact",
                    "entity_id": str(natural_demo.fact_ids["maria_occupation"]),
                },
                {
                    "entity_type": "memory",
                    "entity_id": str(natural_demo.memory_ids["maria_school"]),
                },
            ],
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": payload}}]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as model_client:
        _use_responder(
            OpenAICompatibleResponder(
                base_url="http://llm.test",
                model="test-model",
                client=model_client,
            )
        )
        try:
            response = await app_client.post(API, json={"message": "¿Quién es María?"})
        finally:
            _forget_responder()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == "María era hijo de Carmen."
    assert "maestra" not in body["answer"]
    assert "colegio" not in body["answer"]
    assert {source["entity_type"] for source in body["sources"]} == {
        "person",
        "relationship",
    }
