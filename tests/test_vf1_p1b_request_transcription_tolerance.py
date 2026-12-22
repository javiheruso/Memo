"""VF1-P1b closed request-marker transcription tolerance tests.

Focused pure and protected-flow tests for the approved slice: only closed
request-intent marker variants (missing initial ``h`` in existing request
verbs, e.g. ``ablame`` for ``háblame``) are recognized. Names, relations,
dates, places, activities and the original message are never rewritten, and
sensitive/auth/relevance/continuity/entity-resolution behavior is unchanged.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.answer_contract import (
    AnswerContract,
    AnswerDecision,
    AnswerReason,
    ClarificationCopyVariant,
    QueryCopyClass,
)
from app.domain.enums import (
    FactStatus,
    Intent,
    MemoryStatus,
    SensitivityLevel,
    SourceType,
)
from app.embeddings.deterministic import DeterministicEmbedder
from app.models import KnowledgeGap
from app.repositories.conversation import ConversationRepository
from app.repositories.fact import FactRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.source import SourceRepository
from app.retrieval.intent_router import IntentRouter
from app.retrieval.relational_plan import parse_relational_plan
from app.retrieval.relationship_roles import parse_relationship_role_query
from app.schemas.fact import FactCreate
from app.schemas.memory import MemoryCreate, MemoryPersonCreate
from app.schemas.person import PersonCreate
from app.schemas.source import SourceCreate
from app.security import issue_chat_session_cookie
from app.services import conversation as conversation_module
from app.services.answer_contract_builder import AnswerContractBuildInput
from app.services.authorized_scope import build_authorized_scope
from app.services.chat_session import validate_chat_session_cookie
from app.services.conversation import ConversationService
from app.services.instance_identity import InstanceIdentityService
from demo.natural_conversation.seed import seed_natural_demo

pytestmark = pytest.mark.protected_chat


class _ForbiddenResponder:
    def __init__(self) -> None:
        self.calls = 0

    async def respond(self, context, *, message=None, history=(), style=None):
        self.calls += 1
        raise AssertionError("protected route called legacy responder")


def _spy_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[AnswerContractBuildInput, Any, AnswerContract]]:
    calls: list[tuple[AnswerContractBuildInput, Any, AnswerContract]] = []
    original = conversation_module.AnswerContractBuilder.build

    def spy(self, build_input: AnswerContractBuildInput) -> AnswerContract:
        contract = original(self, build_input)
        calls.append((build_input, build_input.context, contract))
        return contract

    monkeypatch.setattr(conversation_module.AnswerContractBuilder, "build", spy)
    return calls


async def _protected_service(
    session: AsyncSession,
) -> tuple[ConversationService, _ForbiddenResponder]:
    resolution = await InstanceIdentityService(session).resolve()
    assert resolution.is_ready is True
    assert resolution.identity is not None
    assert resolution.subject_person is not None
    assert resolution.profile is not None
    cookie = issue_chat_session_cookie(uuid.uuid4(), resolution.identity.instance_id)
    validated = validate_chat_session_cookie(cookie, resolution.identity.instance_id)
    assert validated is not None
    scope = await build_authorized_scope(session, resolution, validated)
    responder = _ForbiddenResponder()
    service = ConversationService(
        session,
        responder,
        embedder=DeterministicEmbedder(),
        authorized_scope=scope,
        authorized_subject_id=resolution.subject_person.id,
        authorized_profile_id=resolution.profile.id,
    )
    return service, responder


async def _source(
    session: AsyncSession, *, person_id: uuid.UUID | None = None
) -> uuid.UUID:
    return (
        await SourceRepository(session).create(
            SourceCreate(
                source_type=SourceType.family_member,
                person_id=person_id,
                description="familiar",
            )
        )
    ).id


async def _add_person_with_facts(
    session: AsyncSession,
    *,
    name: str,
    occupation: str,
    childhood: str,
) -> uuid.UUID:
    person = await PersonRepository(session).create(PersonCreate(first_name=name))
    source_id = await _source(session, person_id=person.id)
    facts = FactRepository(session)
    for fact_type, value in (
        ("oficio", occupation),
        ("infancia", childhood),
    ):
        await facts.create(
            FactCreate(
                subject_person_id=person.id,
                fact_type=fact_type,
                value_text=value,
                status=FactStatus.verified,
                sensitivity_level=SensitivityLevel.low,
                source_id=source_id,
            )
        )
    return person.id


async def _add_memory(
    session: AsyncSession,
    *,
    person_id: uuid.UUID,
    title: str,
    narrative: str,
    period: str | None = None,
    place: str | None = None,
) -> uuid.UUID:
    source_id = await _source(session, person_id=person_id)
    memory = await MemoryRepository(session).create(
        MemoryCreate(
            title=title,
            narrative=narrative,
            approx_period_text=period,
            place_text=place,
            memory_status=MemoryStatus.consolidated,
            sensitivity_level=SensitivityLevel.low,
            source_id=source_id,
            people=[MemoryPersonCreate(person_id=person_id, role="participante")],
        )
    )
    return memory.id


async def _gap_count(session: AsyncSession) -> int:
    return int(
        (
            await session.execute(select(func.count()).select_from(KnowledgeGap))
        ).scalar_one()
    )


def test_closed_request_marker_variants_route_without_touching_names() -> None:
    router = IntentRouter()

    for phrase, expected in (
        ("ablame de elena", "elena"),
        ("ablame de Elena", "Elena"),
        ("ABLAME DE ELENA", "ELENA"),
        ("ablame de paco garcia", "paco garcia"),
        ("puedes ablarme sobre elena", "elena"),
    ):
        result = router.route(phrase)
        assert result.intent is Intent.person_query, phrase
        assert result.term == expected, phrase
        assert router.is_personal_lookup_request(phrase), phrase

    # Closed markers only: other misspellings are not general spell correction.
    for phrase in (
        "abalme de elena",
        "ablme de elena",
        "habla me de elena",
        "ablamee de elena",
    ):
        result = router.route(phrase)
        assert result.intent is Intent.general_chat, phrase
        assert result.term is None, phrase
        assert not router.is_personal_lookup_request(phrase), phrase

    # Generic requests stay general chat, preserved from existing router rules.
    generic = router.route("ablame de la vida")
    assert generic.intent is Intent.general_chat
    assert generic.term is None


def test_closed_request_marker_variants_keep_follow_up_and_relation_patterns() -> None:
    router = IntentRouter()

    possessive = router.route_possessive_follow_up("ablame sobre su infancia")
    assert possessive is not None
    assert possessive.intent is Intent.fact_query
    assert possessive.fact_topic is not None
    assert possessive.fact_topic.value == "childhood"

    pronoun = router.route_pronoun_follow_up("ablame de ella")
    assert pronoun is not None
    assert pronoun.intent is Intent.person_query
    assert pronoun.term is None

    role = parse_relationship_role_query("ablame de mi pareja")
    assert role is not None
    assert role.role == "pareja"

    relational = parse_relational_plan("ablame de la hija de Carmen")
    assert relational is not None
    assert relational.anchor_term == "carmen"
    assert relational.role_label == "la hija"


async def test_ablame_recovers_distinct_synthetic_people_and_preserves_message(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_natural_demo(db_session)
    elena_id = await _add_person_with_facts(
        db_session,
        name="Elena",
        occupation="arqueóloga",
        childhood="Creció en Teruel",
    )
    bruno_id = await _add_person_with_facts(
        db_session,
        name="Bruno",
        occupation="carpintero",
        childhood="Creció en Cuenca",
    )
    service, responder = await _protected_service(db_session)
    calls = _spy_builder(monkeypatch)

    elena = await service.handle_user_message("ablame de elena")
    assert elena.intent is Intent.person_query
    assert "arqueóloga" in elena.answer
    assert "carpintero" not in elena.answer
    assert any(
        source.entity_type == "person"
        and source.entity_id == elena_id
        and source.usage_type == "subject"
        for source in elena.sources
    )
    assert calls[-1][0].context.term == "elena"
    messages = await ConversationRepository(db_session).list_messages(
        elena.conversation_id
    )
    user_messages = [message for message in messages if message.speaker == "user"]
    assert user_messages[-1].text == "ablame de elena"
    assert user_messages[-1].intent == Intent.person_query.value

    bruno = await service.handle_user_message("ablame de bruno")
    assert bruno.intent is Intent.person_query
    assert "carpintero" in bruno.answer
    assert "arqueóloga" not in bruno.answer
    assert any(
        source.entity_type == "person"
        and source.entity_id == bruno_id
        and source.usage_type == "subject"
        for source in bruno.sources
    )
    assert calls[-1][0].context.term == "bruno"

    # Wrong or nonexistent names never fuzzy-match a stored person.
    for phrase in ("ablame de Elna", "ablame de Ceferino"):
        wrong = await service.handle_user_message(phrase)
        assert wrong.intent is Intent.person_query
        assert wrong.sources == []
        assert calls[-1][2].decision is AnswerDecision.abstain
        assert calls[-1][2].reason is AnswerReason.not_found
        assert "arqueóloga" not in wrong.answer
        assert "carpintero" not in wrong.answer
    assert responder.calls == 0


async def test_ablame_possessive_and_pronoun_requests_reuse_valid_subject(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_natural_demo(db_session)
    await _add_person_with_facts(
        db_session,
        name="Elena",
        occupation="arqueóloga",
        childhood="Creció en Teruel",
    )
    await _add_person_with_facts(
        db_session,
        name="Bruno",
        occupation="carpintero",
        childhood="Creció en Cuenca",
    )
    service, responder = await _protected_service(db_session)
    calls = _spy_builder(monkeypatch)

    first = await service.handle_user_message("ablame de elena")
    possessive = await service.handle_user_message(
        "ablame sobre su infancia", conversation_id=first.conversation_id
    )
    assert possessive.intent is Intent.fact_query
    assert not calls[-1][0].missing_subject
    assert "Teruel" in possessive.answer
    assert "Cuenca" not in possessive.answer
    assert calls[-1][2].reason is not AnswerReason.missing_subject

    pronoun = await service.handle_user_message(
        "ablame de ella", conversation_id=first.conversation_id
    )
    assert pronoun.intent is Intent.person_query
    assert "arqueóloga" in pronoun.answer
    assert "carpintero" not in pronoun.answer
    assert calls[-1][2].reason is not AnswerReason.missing_subject

    male_start = await service.handle_user_message("ablame de bruno")
    male_pronoun = await service.handle_user_message(
        "ablame de él", conversation_id=male_start.conversation_id
    )
    assert male_pronoun.intent is Intent.person_query
    assert "carpintero" in male_pronoun.answer
    assert "arqueóloga" not in male_pronoun.answer

    # P1a missing-subject clarification still applies when no safe subject
    # exists; the closed marker tolerance does not change it.
    gaps_before = await _gap_count(db_session)
    no_subject = await service.handle_user_message("ablame sobre su infancia")
    assert no_subject.intent is Intent.general_chat
    build_input, _context, contract = calls[-1]
    assert build_input.missing_subject is True
    assert contract.decision is AnswerDecision.clarify
    assert contract.reason is AnswerReason.missing_subject
    assert contract.copy_inputs.query_class is QueryCopyClass.missing_subject
    assert (
        contract.copy_inputs.clarification_variant
        is ClarificationCopyVariant.missing_subject
    )
    assert no_subject.answer == "¿De quién quieres saber ese dato?"
    assert no_subject.sources == []
    assert await _gap_count(db_session) == gaps_before

    no_pronoun = await service.handle_user_message("ablame de ella")
    assert no_pronoun.intent is Intent.general_chat
    assert no_pronoun.answer == "¿De quién quieres saber ese dato?"
    assert no_pronoun.sources == []
    assert responder.calls == 0


async def test_typo_activities_ambiguous_and_nonexistent_memories_still_abstain(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_natural_demo(db_session)
    alba_id = await _add_person_with_facts(
        db_session,
        name="Alba",
        occupation="modista",
        childhood="Creció en Toledo",
    )
    lucia_id = await _add_person_with_facts(
        db_session,
        name="Lucía",
        occupation="jardinera",
        childhood="Creció en Cuenca",
    )
    await _add_memory(
        db_session,
        person_id=alba_id,
        title="Veranos en la huerta",
        narrative="Alba pasaba los veranos en la huerta de su abuelo.",
        period="años sesenta",
        place="Toledo",
    )
    await _add_memory(
        db_session,
        person_id=lucia_id,
        title="Tardes de pesca",
        narrative="Lucía pescaba en el río en 1982.",
        period="1982",
        place="río",
    )
    await _add_memory(
        db_session,
        person_id=lucia_id,
        title="Tardes de pesca",
        narrative="Lucía pescaba en el lago en 1987.",
        period="1987",
        place="lago",
    )
    service, responder = await _protected_service(db_session)
    _spy_builder(monkeypatch)

    guerta = await service.handle_user_message(
        "te acuerdas de los veranos en la guerta con alba"
    )
    assert guerta.intent is Intent.memory_query
    assert guerta.sources == []
    assert "huerta" not in guerta.answer.lower()

    pezca = await service.handle_user_message(
        "¿Te acuerdas de las tardes de pezca en el río con Lucía en 1982?"
    )
    assert pezca.intent is Intent.memory_query
    assert pezca.sources == []
    assert "pesca" not in pezca.answer.lower()

    ambiguous = await service.handle_user_message(
        "¿Te acuerdas de las tardes de pesca?"
    )
    assert ambiguous.intent is Intent.memory_query
    assert ambiguous.sources == []
    assert "1982" not in ambiguous.answer
    assert "1987" not in ambiguous.answer

    nonexistent = await service.handle_user_message(
        "¿Te acuerdas de la merienda en el parque?"
    )
    assert nonexistent.intent is Intent.memory_query
    assert nonexistent.sources == []
    assert "merienda" not in nonexistent.answer.lower()
    assert responder.calls == 0
