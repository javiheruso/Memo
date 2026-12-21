"""B3.1 tests: authorized relational plans in the protected conversation flow.

These tests exercise the typed server-side relational parser and its protected
integration into ``ConversationService``: ``relation_person``, memory
participant activity, and ``related_fact``. They cover the productive admission
scope, B2 one-hop execution, post-B2 memory participant lexical filtering,
re-admission of backing rows/provenance, continuity dependencies and the API,
web and voice protected boundaries.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    FactStatus,
    Intent,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.embeddings.deterministic import DeterministicEmbedder
from app.llm.deterministic import DeterministicResponder
from app.llm.openai_compatible import OpenAICompatibleResponder
from app.relational.retriever import (
    ParticipantDomain,
    RelationalRetriever,
    RetrievalBudget,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    TargetResolution,
)
from app.repositories.conversation import ConversationRepository
from app.repositories.fact import FactRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.relationship import RelationshipRepository
from app.retrieval.relational_plan import (
    RelationalPattern,
    parse_relational_plan,
)
from app.schemas.fact import FactCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.relationship import RelationshipCreate
from app.security import issue_chat_session_cookie
from app.services.answer_contract_builder import AnswerContractBuilder
from app.services.authorized_scope import build_authorized_scope
from app.services.chat_session import validate_chat_session_cookie
from app.services.conversation import ConversationService
from app.services.instance_identity import InstanceIdentityService
from app.services.relational_adapter import (
    activity_matches_memory,
    activity_tokens,
    adapt_memory_participants,
)
from demo.natural_conversation.seed import NaturalDemoUniverse, seed_natural_demo

pytestmark = pytest.mark.protected_chat

API = "/api/v1/chat"
VOICE = "/api/v1/chat/voice"
UI = "/chat"


class _CapturingResponder:
    def __init__(self) -> None:
        self._inner = DeterministicResponder()
        self.contexts = []

    async def respond(self, context, *, message=None, history=(), style=None):
        self.contexts.append(context)
        return await self._inner.respond(
            context, message=message, history=history, style=style
        )


@pytest.fixture
async def natural_demo(db_session: AsyncSession) -> NaturalDemoUniverse:
    return await seed_natural_demo(db_session)


async def _protected_service(
    session: AsyncSession, responder=None
) -> tuple[ConversationService, _CapturingResponder | None]:
    resolution = await InstanceIdentityService(session).resolve()
    assert resolution.is_ready is True
    cookie = issue_chat_session_cookie(uuid.uuid4(), resolution.identity.instance_id)
    validated = validate_chat_session_cookie(cookie, resolution.identity.instance_id)
    assert validated is not None
    scope = await build_authorized_scope(session, resolution, validated)
    capture = responder if isinstance(responder, _CapturingResponder) else None
    actual_responder = responder or DeterministicResponder()
    service = ConversationService(
        session,
        actual_responder,
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=resolution.subject_person.id,
        authorized_profile_id=resolution.profile.id,
    )
    return service, capture


def _capture_builder_contexts(monkeypatch: pytest.MonkeyPatch) -> list:
    contexts = []
    original = AnswerContractBuilder.build

    def spy(self, build_input):
        contexts.append(build_input.context)
        return original(self, build_input)

    monkeypatch.setattr(AnswerContractBuilder, "build", spy)
    return contexts


async def _add_residence_for_maria(
    session: AsyncSession, universe: NaturalDemoUniverse
) -> uuid.UUID:
    fact = await FactRepository(session).create(
        FactCreate(
            subject_person_id=universe.person_ids["maria"],
            fact_type="residencia",
            value_text="Alicante",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=universe.source_ids["family_records"],
        )
    )
    return fact.id


async def _add_person(session: AsyncSession, name: str) -> uuid.UUID:
    person = await PersonRepository(session).create(PersonCreate(first_name=name))
    return person.id


def _provider_client(payload: dict) -> httpx.AsyncClient:
    content = json.dumps(payload)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _provider_responder(client: httpx.AsyncClient) -> OpenAICompatibleResponder:
    return OpenAICompatibleResponder(
        base_url="http://llm.test",
        model="test-model",
        client=client,
    )


async def _add_relationship(
    session: AsyncSession,
    source_id: uuid.UUID,
    person_a_id: uuid.UUID,
    person_b_id: uuid.UUID,
    *,
    relationship_type: RelationshipType = RelationshipType.child_of,
    status: RelationshipStatus = RelationshipStatus.verified,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
) -> uuid.UUID:
    relationship = await RelationshipRepository(session).create(
        RelationshipCreate(
            person_a_id=person_a_id,
            person_b_id=person_b_id,
            relationship_type=relationship_type,
            status=status,
            sensitivity_level=sensitivity,
            source_id=source_id,
        )
    )
    return relationship.id


# ---------------------------------------------------------------------------
# Typed server-side plan parser
# ---------------------------------------------------------------------------


def test_parser_relation_person_spanish_variants() -> None:
    cases = [
        (
            "¿Quién es la hija de Carmen?",
            "carmen",
            "hija",
            ("parent_of",),
            ("child_of",),
        ),
        ("quien era el hijo de maria", "maria", "hijo", ("parent_of",), ("child_of",)),
        (
            "¿Cómo se llama la madre de Antonio?",
            "antonio",
            "madre",
            ("child_of",),
            ("parent_of",),
        ),
        (
            "¿Quién es la pareja de Carmen?",
            "carmen",
            "pareja",
            ("spouse_of", "partner_of"),
            ("spouse_of", "partner_of"),
        ),
        (
            "¿Quiénes son los hijos de Carmen?",
            "carmen",
            "hijos",
            ("parent_of",),
            ("child_of",),
        ),
        (
            "¿Quién es el abuelo de Javi?",
            "javi",
            "abuelo",
            ("grandchild_of",),
            ("grandparent_of",),
        ),
    ]
    for text, anchor, label, query_types, target_types in cases:
        plan = parse_relational_plan(text)
        assert plan is not None, text
        assert plan.pattern is RelationalPattern.relation_person
        assert plan.anchor_term == anchor
        assert plan.role_label and label in plan.role_label
        assert plan.query_relationship_types == query_types
        assert plan.target_relationship_types == target_types


def test_parser_memory_participant_activity_variants() -> None:
    cases = [
        ("¿Con quién iba Antonio a pescar?", "antonio", "pescar"),
        ("con quien compartia antonio las tardes de pesca", "antonio", "pesca"),
        ("¿Con quién iba a pescar Antonio?", "antonio", "pescar"),
        ("¿Con quién salía Antonio al mercado?", "antonio", "mercado"),
    ]
    for text, anchor, activity in cases:
        plan = parse_relational_plan(text)
        assert plan is not None, text
        assert plan.pattern is RelationalPattern.memory_participant_activity
        assert plan.anchor_term == anchor
        assert activity in (plan.activity or "")


def test_parser_related_fact_spanish_variants() -> None:
    cases = [
        ("¿Dónde vive la hija de Carmen?", "carmen", "hija", "residencia"),
        ("donde vive la hija de carmen", "carmen", "hija", "residencia"),
        ("¿A qué se dedica el hijo de María?", "maria", "hijo", "oficio"),
        ("¿Qué aficiones tiene la mujer de Antonio?", "antonio", "mujer", "aficion"),
        ("que le gusta a la hija de carmen", "carmen", "hija", "gusto"),
    ]
    for text, anchor, role, stored_type in cases:
        plan = parse_relational_plan(text)
        assert plan is not None, text
        assert plan.pattern is RelationalPattern.related_fact
        assert plan.anchor_term == anchor
        assert plan.role_label and role in plan.role_label
        assert stored_type in plan.fact_types


def test_parser_rejects_plain_queries_and_narratives() -> None:
    for text in (
        "¿Quién es Carmen?",
        "¿Dónde vive Carmen?",
        "¿Con quién iba Antonio?",
        "Ayer vi a María en el mercado.",
        "La hija de Carmen vive en Alicante.",
        "Me gusta Elena.",
        "",
    ):
        assert parse_relational_plan(text) is None, text


# ---------------------------------------------------------------------------
# Activity normalization and post-B2 participant adapter
# ---------------------------------------------------------------------------


def test_activity_normalization_is_accent_and_morphology_tolerant() -> None:
    assert "pesc" in activity_tokens("¿A pescar?")
    assert "bail" in activity_tokens("bailaban")


def test_activity_matches_memory_title_and_narrative() -> None:
    fishing = type(
        "MemoryLike",
        (),
        {
            "title": "Tardes de pesca",
            "narrative": "Carmen recuerda las tardes de pesca con Antonio y Paco.",
        },
    )()
    assert activity_matches_memory("pescar", fishing) is True
    assert activity_matches_memory("las tardes de pesca", fishing) is True
    assert activity_matches_memory("bailar", fishing) is False
    assert activity_matches_memory("", fishing) is False


async def test_participant_adapter_abstains_for_truncated_and_indeterminate_reports(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    service, _ = await _protected_service(db_session)
    admission = service._admission
    assert admission is not None
    query = StructuredQuery(
        operation=RetrievalOperation.participants,
        anchors=(natural_demo.person_ids["antonio"],),
        target=RetrievalTarget(participant_domain=ParticipantDomain.memory),
        scope=admission.scope,
        budget=RetrievalBudget(max_hops=1),
    )
    report = await RelationalRetriever(db_session).retrieve(query)
    admitted = await adapt_memory_participants(
        db_session,
        admission,
        report,
        anchor_person_id=natural_demo.person_ids["antonio"],
        activity="pescar",
    )
    assert admitted
    assert admitted[0].target_person_id == natural_demo.person_ids["paco"]

    truncated = await adapt_memory_participants(
        db_session,
        admission,
        replace(report, truncated=True),
        anchor_person_id=natural_demo.person_ids["antonio"],
        activity="pescar",
    )
    assert truncated == ()
    indeterminate = await adapt_memory_participants(
        db_session,
        admission,
        replace(report, target_resolution=TargetResolution.indeterminate),
        anchor_person_id=natural_demo.person_ids["antonio"],
        activity="pescar",
    )
    assert indeterminate == ()
    no_relevant = await adapt_memory_participants(
        db_session,
        admission,
        report,
        anchor_person_id=natural_demo.person_ids["antonio"],
        activity="bailar",
    )
    assert no_relevant == ()


# ---------------------------------------------------------------------------
# Protected relation_person
# ---------------------------------------------------------------------------


async def test_protected_relation_person_answers_maria_with_truthful_sources(
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contexts = _capture_builder_contexts(monkeypatch)
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Quién es la hija de Carmen?")

    assert result.intent == Intent.person_query
    assert "María" in result.answer
    assert "hija de Carmen" in result.answer
    source_kinds = {
        (source.entity_type, source.usage_type) for source in result.sources
    }
    assert ("person", "subject") in source_kinds
    assert ("person", "related") in source_kinds
    assert ("relationship", "verified_fact") in source_kinds
    assert any(
        source.entity_id == natural_demo.relationship_ids["maria_carmen"]
        for source in result.sources
    )
    assert ("fact", "verified_fact") not in source_kinds
    context = contexts[-1]
    assert context.relational_pattern == "relation_person"
    assert context.person is not None
    assert context.person.id == natural_demo.person_ids["carmen"]
    assert any(
        person.id == natural_demo.person_ids["maria"]
        for person in context.related_people
    )
    assert any(
        item.relationship_type is RelationshipType.child_of
        for item in context.verified_relations
    )


async def test_protected_relation_person_probable_is_uncertain(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    teresa = await _add_person(db_session, "Teresa")
    lucia = await _add_person(db_session, "Lucía")
    await _add_relationship(
        db_session,
        natural_demo.source_ids["family_records"],
        lucia,
        teresa,
        status=RelationshipStatus.probable,
    )
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Quién es la hija de Teresa?")

    assert "Lucía" in result.answer
    assert "Creo que" in result.answer
    assert "no está confirmado" in result.answer
    source_kinds = {
        (source.entity_type, source.usage_type) for source in result.sources
    }
    assert ("relationship", "probable_fact") in source_kinds
    assert ("relationship", "verified_fact") not in source_kinds


async def test_protected_relation_person_blocks_unclassified_and_abstains(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    teresa = await _add_person(db_session, "Teresa")
    lucia = await _add_person(db_session, "Lucía")
    await _add_relationship(
        db_session,
        natural_demo.source_ids["family_records"],
        lucia,
        teresa,
        sensitivity=None,
    )
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Quién es la hija de Teresa?")

    assert "Lucía" not in result.answer
    assert result.sources == []


async def test_protected_relation_person_ambiguous_anchor_does_not_pick(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    await PersonRepository(db_session).create(
        PersonCreate(first_name="Paco", last_name="García", display_name="Paco García")
    )
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Quién es la hija de Paco?")

    assert "María" not in result.answer
    assert "Paco Navarro" in result.answer
    assert "Paco García" in result.answer
    assert "¿A cuál te refieres?" in result.answer
    assert result.sources
    assert all(source.usage_type == "candidate" for source in result.sources)
    assert all(source.entity_type == "person" for source in result.sources)


# ---------------------------------------------------------------------------
# Protected memory participant activity
# ---------------------------------------------------------------------------


async def test_protected_memory_participants_use_lexical_activity_and_memory_sources(
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contexts = _capture_builder_contexts(monkeypatch)
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Con quién iba Antonio a pescar?")

    assert result.intent == Intent.memory_query
    assert "Paco Navarro" in result.answer
    assert "pesca" in result.answer
    source_kinds = {
        (source.entity_type, source.usage_type) for source in result.sources
    }
    assert ("person", "subject") in source_kinds
    assert ("person", "related") in source_kinds
    assert ("memory", "memory") in source_kinds
    assert ("relationship", "verified_fact") not in source_kinds
    assert ("fact", "verified_fact") not in source_kinds
    assert any(
        source.entity_id == natural_demo.memory_ids["fishing"]
        for source in result.sources
    )
    context = contexts[-1]
    assert context.relational_pattern == "memory_participant_activity"
    assert context.person is not None
    assert context.person.id == natural_demo.person_ids["antonio"]
    assert any(
        person.id == natural_demo.person_ids["paco"]
        for person in context.related_people
    )
    assert any(
        memory.entity_id == natural_demo.memory_ids["fishing"]
        for memory in context.memories
    )


async def test_protected_memory_participants_spanish_variant_and_lexical_relevance(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    service, _ = await _protected_service(db_session)
    relevant = await service.handle_user_message(
        "¿Con quién compartía Antonio las tardes de pesca?"
    )
    assert "Paco Navarro" in relevant.answer
    assert any(source.entity_type == "memory" for source in relevant.sources)

    irrelevant = await service.handle_user_message("¿Con quién iba Antonio a bailar?")
    assert "Paco" not in irrelevant.answer
    assert irrelevant.sources == []


async def test_memory_participants_exclude_role_none_and_event_only_participants(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    elena = await _add_person(db_session, "Elena")
    await MemoryRepository(db_session).create(
        MemoryCreate(
            title="Tarde de natación",
            narrative="Antonio y Elena nadaban juntos en la piscina.",
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=natural_demo.source_ids["shared_by_carmen"],
            people=[
                MemoryPersonCreate(
                    person_id=natural_demo.person_ids["antonio"], role="marido"
                ),
                MemoryPersonCreate(person_id=elena, role=None),
            ],
        )
    )
    service, _ = await _protected_service(db_session)
    no_role = await service.handle_user_message("¿Con quién iba Antonio a nadar?")
    assert "Elena" not in no_role.answer
    assert no_role.sources == []

    # The natural demo has a low event with María and Carmen; memory-only
    # participant activity must not surface event participants.
    event_only = await service.handle_user_message("¿Con quién iba María a visitar?")
    assert "Carmen" not in event_only.answer
    assert event_only.sources == []


async def test_memory_participants_dedupe_targets_and_preserve_all_evidence(
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second = await MemoryRepository(db_session).create(
        MemoryCreate(
            title="Otra tarde de pesca",
            narrative="Antonio y Paco Navarro volvieron a pescar en Guardamar.",
            memory_status=MemoryStatus.recurring,
            sensitivity_level=SensitivityLevel.low,
            source_id=natural_demo.source_ids["shared_by_carmen"],
            people=[
                MemoryPersonCreate(
                    person_id=natural_demo.person_ids["antonio"], role="marido"
                ),
                MemoryPersonCreate(
                    person_id=natural_demo.person_ids["paco"], role="amigo"
                ),
            ],
        )
    )
    contexts = _capture_builder_contexts(monkeypatch)
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Con quién iba Antonio a pescar?")

    assert result.answer.count("Paco Navarro") >= 1
    memory_source_ids = {
        source.entity_id for source in result.sources if source.entity_type == "memory"
    }
    assert memory_source_ids == {
        natural_demo.memory_ids["fishing"],
        second.id,
    }
    related_ids = [person.id for person in contexts[-1].related_people]
    assert related_ids == [natural_demo.person_ids["paco"]]


# ---------------------------------------------------------------------------
# Protected related_fact: target subject, wrong-anchor prevention, continuity
# ---------------------------------------------------------------------------


async def test_protected_related_fact_answers_target_not_anchor_and_persists_dependencies(
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    residence_id = await _add_residence_for_maria(db_session, natural_demo)
    contexts = _capture_builder_contexts(monkeypatch)
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Dónde vive la hija de Carmen?")

    assert result.intent == Intent.fact_query
    assert "Alicante" in result.answer
    assert "Sobre María" in result.answer
    assert "Santa Pola" not in result.answer
    source_kinds = {
        (source.entity_type, source.usage_type) for source in result.sources
    }
    assert ("person", "subject") in source_kinds
    assert ("person", "related") in source_kinds
    assert ("fact", "verified_fact") in source_kinds
    assert ("source", "provenance") in source_kinds
    assert ("relationship", "verified_fact") in source_kinds
    assert any(source.entity_id == residence_id for source in result.sources)
    assert any(
        source.entity_id == natural_demo.relationship_ids["maria_carmen"]
        for source in result.sources
    )
    context = contexts[-1]
    assert context.relational_pattern == "related_fact"
    assert context.person is not None
    assert context.person.id == natural_demo.person_ids["maria"]
    assert any(
        person.id == natural_demo.person_ids["carmen"]
        for person in context.related_people
    )
    assert any(
        item.relationship_type is RelationshipType.child_of
        for item in context.verified_relations
    )


async def test_protected_related_fact_missing_target_fact_abstains_without_anchor_fact(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Dónde vive la hija de Carmen?")

    assert "María" not in result.answer or "No tengo guardado" in result.answer
    assert "Santa Pola" not in result.answer
    assert "1985" not in result.answer
    assert result.sources == []


async def test_protected_related_fact_probable_relation_downgrades_confidence(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    teresa = await _add_person(db_session, "Teresa")
    lucia = await _add_person(db_session, "Lucía")
    await _add_relationship(
        db_session,
        natural_demo.source_ids["family_records"],
        lucia,
        teresa,
        status=RelationshipStatus.probable,
    )
    await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=lucia,
            fact_type="residencia",
            value_text="Villamar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=natural_demo.source_ids["family_records"],
        )
    )
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Dónde vive la hija de Teresa?")

    assert "Villamar" in result.answer
    assert "probable" in result.answer
    assert "confirmado" not in result.answer
    source_kinds = {
        (source.entity_type, source.usage_type) for source in result.sources
    }
    assert ("fact", "probable_fact") in source_kinds
    assert ("relationship", "probable_fact") in source_kinds
    assert ("relationship", "verified_fact") not in source_kinds
    assert ("fact", "verified_fact") not in source_kinds


async def test_related_fact_continuity_uses_target(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    await _add_residence_for_maria(db_session, natural_demo)
    service, _ = await _protected_service(db_session)
    first = await service.handle_user_message("¿Dónde vive la hija de Carmen?")
    assert "Sobre María" in first.answer

    follow = await service.handle_user_message(
        "Háblame sobre su infancia", conversation_id=first.conversation_id
    )
    assert follow.intent == Intent.fact_query
    assert "María" in follow.answer
    assert "Carmen" not in follow.answer.replace("María", "")


async def test_related_fact_continuity_is_invalidated_by_revoking_hop(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    await _add_residence_for_maria(db_session, natural_demo)
    service, _ = await _protected_service(db_session)
    first = await service.handle_user_message("¿Dónde vive la hija de Carmen?")
    assert "Sobre María" in first.answer

    await RelationshipRepository(db_session).set_sensitivity_level(
        natural_demo.relationship_ids["maria_carmen"], None
    )
    after_revoke = await service.handle_user_message(
        "Háblame sobre su infancia", conversation_id=first.conversation_id
    )
    assert after_revoke.intent != Intent.fact_query
    assert "María" not in after_revoke.answer


async def test_related_fact_continuity_is_invalidated_by_revoking_fact(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    residence_id = await _add_residence_for_maria(db_session, natural_demo)
    service, _ = await _protected_service(db_session)
    first = await service.handle_user_message("¿Dónde vive la hija de Carmen?")
    assert "Sobre María" in first.answer

    await FactRepository(db_session).set_sensitivity_level(residence_id, None)
    after_revoke = await service.handle_user_message(
        "Háblame sobre su infancia", conversation_id=first.conversation_id
    )
    assert after_revoke.intent != Intent.fact_query
    assert "María" not in after_revoke.answer


async def test_relation_person_does_not_promote_related_target_as_continuity_subject(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    service, _ = await _protected_service(db_session)
    first = await service.handle_user_message("¿Quién es la hija de Carmen?")
    assert "María" in first.answer
    follow = await service.handle_user_message(
        "Háblame sobre su infancia", conversation_id=first.conversation_id
    )
    assert "María" not in follow.answer


async def test_relation_person_mixed_verified_and_probable_targets_are_all_surfaced(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    teresa = await _add_person(db_session, "Teresa")
    lucia = await _add_person(db_session, "Lucía")
    marta = await _add_person(db_session, "Marta")
    lucia_relationship = await _add_relationship(
        db_session,
        natural_demo.source_ids["family_records"],
        lucia,
        teresa,
        status=RelationshipStatus.verified,
    )
    marta_relationship = await _add_relationship(
        db_session,
        natural_demo.source_ids["family_records"],
        marta,
        teresa,
        status=RelationshipStatus.probable,
    )
    service, _ = await _protected_service(db_session)
    result = await service.handle_user_message("¿Quién es la hija de Teresa?")

    assert "Lucía" in result.answer
    assert "Marta" in result.answer
    assert "confirmado" in result.answer
    assert "probable" in result.answer
    assert "sin confirmar" in result.answer
    source_keys = {
        (source.entity_type, str(source.entity_id), source.usage_type)
        for source in result.sources
    }
    assert (
        "relationship",
        str(lucia_relationship),
        "verified_fact",
    ) in source_keys
    assert (
        "relationship",
        str(marta_relationship),
        "probable_fact",
    ) in source_keys


# ---------------------------------------------------------------------------
# Provider-path regressions for B3.1 relational contexts
# ---------------------------------------------------------------------------


async def test_provider_related_fact_forces_hop_and_fact_dependency_sources(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    residence_id = await _add_residence_for_maria(db_session, natural_demo)
    payload = {
        "answer": "Alicante.",
        "sources": [
            {"entity_type": "fact", "entity_id": str(residence_id)},
        ],
    }
    async with _provider_client(payload) as client:
        service, _ = await _protected_service(db_session, _provider_responder(client))
        result = await service.handle_user_message("¿Dónde vive la hija de Carmen?")

    assert result.intent == Intent.fact_query
    assert "Alicante" in result.answer
    assert "Sobre María" in result.answer
    source_keys = {
        (source.entity_type, str(source.entity_id), source.usage_type)
        for source in result.sources
    }
    assert (
        "fact",
        str(residence_id),
        "verified_fact",
    ) in source_keys
    assert (
        "relationship",
        str(natural_demo.relationship_ids["maria_carmen"]),
        "verified_fact",
    ) in source_keys
    assert (
        "person",
        str(natural_demo.person_ids["maria"]),
        "subject",
    ) in source_keys
    assert (
        "person",
        str(natural_demo.person_ids["carmen"]),
        "related",
    ) in source_keys
    assert ("source", "provenance") in {
        (source.entity_type, source.usage_type) for source in result.sources
    }

    messages = await ConversationRepository(db_session).list_messages(
        result.conversation_id
    )
    persisted = {
        (
            row.source_entity_type,
            str(row.source_entity_id),
            row.usage_type,
        )
        for message in messages
        if message.speaker == "assistant"
        for row in message.response_sources
    }
    assert (
        "fact",
        str(residence_id),
        "verified_fact",
    ) in persisted
    assert (
        "relationship",
        str(natural_demo.relationship_ids["maria_carmen"]),
        "verified_fact",
    ) in persisted


async def test_provider_probable_related_fact_falls_back_to_uncertain_reply(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    teresa = await _add_person(db_session, "Teresa")
    lucia = await _add_person(db_session, "Lucía")
    await _add_relationship(
        db_session,
        natural_demo.source_ids["family_records"],
        lucia,
        teresa,
        status=RelationshipStatus.probable,
    )
    fact = await FactRepository(db_session).create(
        FactCreate(
            subject_person_id=lucia,
            fact_type="residencia",
            value_text="Villamar",
            status=FactStatus.verified,
            sensitivity_level=SensitivityLevel.low,
            source_id=natural_demo.source_ids["family_records"],
        )
    )
    payload = {
        "answer": "Villamar.",
        "sources": [
            {"entity_type": "fact", "entity_id": str(fact.id)},
        ],
    }
    async with _provider_client(payload) as client:
        service, _ = await _protected_service(db_session, _provider_responder(client))
        result = await service.handle_user_message("¿Dónde vive la hija de Teresa?")

    assert "Villamar" in result.answer
    assert "probable" in result.answer
    assert "confirmado" not in result.answer
    source_kinds = {
        (source.entity_type, source.usage_type) for source in result.sources
    }
    assert ("fact", "probable_fact") in source_kinds
    assert ("relationship", "probable_fact") in source_kinds
    assert ("fact", "verified_fact") not in source_kinds
    assert ("relationship", "verified_fact") not in source_kinds


async def test_provider_unresolved_relational_plans_abstain_honestly(
    db_session: AsyncSession, natural_demo: NaturalDemoUniverse
) -> None:
    missing_fact_payload = {
        "answer": "María vive en Denia.",
        "sources": [],
    }
    async with _provider_client(missing_fact_payload) as client:
        service, _ = await _protected_service(db_session, _provider_responder(client))
        fact_result = await service.handle_user_message(
            "¿Dónde vive la hija de Carmen?"
        )
    assert "Denia" not in fact_result.answer
    assert "Santa Pola" not in fact_result.answer
    assert fact_result.answer == "No tengo guardado ningún dato sobre eso."
    assert fact_result.sources == []

    missing_anchor_payload = {
        "answer": "Desconocida no tiene hija.",
        "sources": [],
    }
    async with _provider_client(missing_anchor_payload) as client:
        service, _ = await _protected_service(db_session, _provider_responder(client))
        relation_result = await service.handle_user_message(
            "¿Quién es la hija de Desconocida?"
        )
    assert relation_result.answer == "No tengo guardado ese dato."
    assert relation_result.sources == []


async def test_relational_b2_query_scope_disables_laboratory_flags_server_side(
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_service, _ = await _protected_service(db_session)
    admission = base_service._admission
    assert admission is not None
    widened = replace(
        admission.scope,
        allow_unclassified=True,
        explore_withheld=True,
        explore_above_threshold=True,
        authorized_diagnostics=True,
    )
    service = ConversationService(
        db_session,
        DeterministicResponder(),
        embedder=DeterministicEmbedder(),
        authorized_scope=widened,
        authorized_subject_id=admission.subject_person_id,
        authorized_profile_id=admission.profile_id,
    )
    captured = {}
    original = RelationalRetriever.retrieve

    async def spy(self, query):
        captured["scope"] = query.scope
        return await original(self, query)

    monkeypatch.setattr(RelationalRetriever, "retrieve", spy)
    result = await service.handle_user_message("¿Quién es la hija de Carmen?")
    assert "María" in result.answer
    scope = captured["scope"]
    assert scope.allow_unclassified is False
    assert scope.explore_withheld is False
    assert scope.explore_above_threshold is False
    assert scope.authorized_diagnostics is False


# ---------------------------------------------------------------------------
# Protected API / web / voice boundaries
# ---------------------------------------------------------------------------


async def test_protected_api_relation_person_memory_and_related_fact(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    await _add_residence_for_maria(db_session, natural_demo)

    relation = await app_client.post(
        API, json={"message": "¿Quién es la hija de Carmen?"}
    )
    assert relation.status_code == 200, relation.text
    relation_body = relation.json()
    assert "María" in relation_body["answer"]
    assert any(
        source["entity_type"] == "relationship" for source in relation_body["sources"]
    )

    memory = await app_client.post(
        API, json={"message": "¿Con quién iba Antonio a pescar?"}
    )
    assert memory.status_code == 200, memory.text
    memory_body = memory.json()
    assert "Paco Navarro" in memory_body["answer"]
    assert any(source["entity_type"] == "memory" for source in memory_body["sources"])

    fact = await app_client.post(
        API,
        json={
            "message": "¿Dónde vive la hija de Carmen?",
            "conversation_id": relation_body["conversation_id"],
        },
    )
    assert fact.status_code == 200, fact.text
    fact_body = fact.json()
    assert "Alicante" in fact_body["answer"]
    assert "Santa Pola" not in fact_body["answer"]
    assert {
        (source["entity_type"], source["usage_type"]) for source in fact_body["sources"]
    } >= {
        ("person", "subject"),
        ("person", "related"),
        ("fact", "verified_fact"),
        ("source", "provenance"),
        ("relationship", "verified_fact"),
    }


async def test_protected_web_and_voice_relational_queries(
    app_client: AsyncClient,
    db_session: AsyncSession,
    natural_demo: NaturalDemoUniverse,
) -> None:
    await _add_residence_for_maria(db_session, natural_demo)

    web = await app_client.post(UI, data={"message": "¿Quién es la hija de Carmen?"})
    assert web.status_code == 303
    page = await app_client.get(UI)
    assert page.status_code == 200
    assert "María" in page.text

    voice = await app_client.post(
        VOICE, data={"text": "¿Con quién iba Antonio a pescar?"}
    )
    assert voice.status_code == 200, voice.text
    voice_body = voice.json()
    assert voice_body["intent"] == Intent.memory_query.value
    assert "Paco Navarro" in voice_body["answer"]

    voice_fact = await app_client.post(
        VOICE, data={"text": "¿Dónde vive la hija de Carmen?"}
    )
    assert voice_fact.status_code == 200, voice_fact.text
    voice_fact_body = voice_fact.json()
    assert voice_fact_body["intent"] == Intent.fact_query.value
    assert "Alicante" in voice_fact_body["answer"]
