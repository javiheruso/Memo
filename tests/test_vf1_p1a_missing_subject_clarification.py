"""VF1-P1a missing-subject clarification regression tests.

Focused protected-flow tests for the approved slice: when an existing
pronoun, possessive or elliptical factual follow-up route is recognised but
there is no safe dialogue subject, the turn emits the existing
``clarify/missing_subject`` contract with no sources, candidates or knowledge
gap, while preserving the historical intent and all higher-precedence rules.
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
from app.domain.enums import Intent
from app.embeddings.deterministic import DeterministicEmbedder
from app.llm.deterministic import DeterministicResponder
from app.llm.prompt_builder import build_prompt
from app.models import KnowledgeGap
from app.repositories.conversation import ConversationRepository
from app.repositories.fact import FactRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.schemas.person import PersonCreate
from app.schemas.profile import (
    ConversationProfileCreate,
    SensitiveTopicCreate,
)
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


class _CapturingLegacyResponder:
    def __init__(self) -> None:
        self.contexts: list[Any] = []
        self._inner = DeterministicResponder()

    async def respond(self, context, *, message=None, history=(), style=None):
        self.contexts.append(context)
        return await self._inner.respond(
            context, message=message, history=history, style=style
        )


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


async def _add_person(session: AsyncSession, name: str) -> uuid.UUID:
    return (await PersonRepository(session).create(PersonCreate(first_name=name))).id


async def _add_sensitive_ready_subject(
    session: AsyncSession, trigger: str
) -> uuid.UUID:
    subject_id = await _add_person(session, "Elena")
    await ConversationProfileRepository(session).create(
        ConversationProfileCreate(
            person_id=subject_id,
            preferred_name="Elena",
            conversational_style="Cercano.",
            positive_topics=[],
            sensitive_topics=[
                SensitiveTopicCreate(
                    topic="tema sensible de prueba",
                    handling="No iniciar.",
                    triggers=[trigger],
                )
            ],
            is_active=True,
        )
    )
    await InstanceIdentityService(session).bind(subject_id)
    return subject_id


async def _persisted_sources(
    session: AsyncSession, conversation_id: uuid.UUID
) -> list[tuple[str, uuid.UUID, str | None]]:
    messages = await ConversationRepository(session).list_messages(conversation_id)
    assistant = [message for message in messages if message.speaker == "assistant"]
    assert assistant
    return [
        (source.entity_type, source.entity_id, source.usage_type)
        for source in assistant[-1].response_sources
    ]


async def _gap_count(session: AsyncSession) -> int:
    return int(
        (
            await session.execute(select(func.count()).select_from(KnowledgeGap))
        ).scalar_one()
    )


async def _assert_missing_subject_clarification(
    session: AsyncSession,
    result,
    calls: list[tuple[AnswerContractBuildInput, Any, AnswerContract]],
    *,
    gap_count_before: int,
) -> None:
    assert result.intent is Intent.general_chat
    build_input, _context, contract = calls[-1]
    assert build_input.missing_subject is True
    assert contract.decision is AnswerDecision.clarify
    assert contract.reason is AnswerReason.missing_subject
    assert contract.dialogue_subject is None
    assert contract.units == ()
    assert contract.candidates == ()
    assert contract.source_refs == ()
    assert contract.copy_inputs.query_class is QueryCopyClass.missing_subject
    assert (
        contract.copy_inputs.clarification_variant
        is ClarificationCopyVariant.missing_subject
    )
    assert result.answer == "¿De quién quieres saber ese dato?"
    assert result.sources == []
    assert result.ambiguity is None
    assert result.gap is None
    assert result.gap_created is False
    assert await _persisted_sources(session, result.conversation_id) == []
    assert await _gap_count(session) == gap_count_before
    messages = await ConversationRepository(session).list_messages(
        result.conversation_id
    )
    user_messages = [message for message in messages if message.speaker == "user"]
    assistant_messages = [
        message for message in messages if message.speaker == "assistant"
    ]
    assert user_messages[-1].intent == Intent.general_chat.value
    assert assistant_messages[-1].intent == Intent.general_chat.value


async def test_missing_subject_clarifies_after_memory_and_topic_change(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    universe = await seed_natural_demo(db_session)
    service, responder = await _protected_service(db_session)
    calls = _spy_builder(monkeypatch)
    gaps_before = await _gap_count(db_session)

    memory = await service.handle_user_message(
        "¿Te acuerdas de cuando bailaban en el salón del pueblo?"
    )
    assert memory.intent is Intent.memory_query
    clarify_family = await service.handle_user_message(
        "Cuéntame de su familia", conversation_id=memory.conversation_id
    )
    await _assert_missing_subject_clarification(
        db_session, clarify_family, calls, gap_count_before=gaps_before
    )
    assert "Carmen" not in clarify_family.answer
    assert "Antonio" not in clarify_family.answer

    # Next turn with explicit identification works and can establish a subject.
    explicit = await service.handle_user_message(
        "Háblame de María", conversation_id=memory.conversation_id
    )
    assert explicit.intent is Intent.person_query
    explicit_contract = calls[-1][2]
    assert explicit_contract.reason is not AnswerReason.missing_subject
    assert any(
        source.entity_type == "person"
        and source.entity_id == universe.person_ids["maria"]
        and source.usage_type == "subject"
        for source in explicit.sources
    )

    # The same possessive request now uses the valid dialogue subject.
    valid_family = await service.handle_user_message(
        "Cuéntame de su familia", conversation_id=memory.conversation_id
    )
    assert valid_family.intent is Intent.fact_query
    assert not calls[-1][0].missing_subject
    assert calls[-1][2].reason is not AnswerReason.missing_subject
    assert valid_family.sources
    assert any(
        source.entity_type == "person"
        and source.entity_id == universe.person_ids["maria"]
        and source.usage_type == "subject"
        for source in valid_family.sources
    )
    assert valid_family.gap is None

    # Valid elliptical factual and pronoun follow-ups keep their normal routes.
    valid_food = await service.handle_user_message(
        "¿Y de comer?", conversation_id=memory.conversation_id
    )
    assert valid_food.intent is Intent.fact_query
    assert not calls[-1][0].missing_subject
    assert calls[-1][2].reason is not AnswerReason.missing_subject
    assert any(
        source.entity_type == "person"
        and source.entity_id == universe.person_ids["maria"]
        and source.usage_type == "subject"
        for source in valid_food.sources
    )

    valid_person = await service.handle_user_message(
        "Háblame de Antonio", conversation_id=memory.conversation_id
    )
    assert valid_person.intent is Intent.person_query
    valid_pronoun = await service.handle_user_message(
        "¿Y él?", conversation_id=memory.conversation_id
    )
    assert valid_pronoun.intent is Intent.person_query
    assert not calls[-1][0].missing_subject
    assert calls[-1][2].reason is not AnswerReason.missing_subject
    assert any(
        source.entity_type == "person"
        and source.entity_id == universe.person_ids["antonio"]
        and source.usage_type == "subject"
        for source in valid_pronoun.sources
    )

    # Topic change resets continuity: pronoun and fact follow-ups clarify.
    topic = await service.handle_user_message(
        "Hoy hace buen día para pasear", conversation_id=memory.conversation_id
    )
    assert topic.intent is Intent.general_chat
    gaps_before_pronoun = await _gap_count(db_session)
    clarify_pronoun = await service.handle_user_message(
        "¿Y él?", conversation_id=memory.conversation_id
    )
    await _assert_missing_subject_clarification(
        db_session, clarify_pronoun, calls, gap_count_before=gaps_before_pronoun
    )
    assert "Antonio" not in clarify_pronoun.answer

    gaps_before_fact = await _gap_count(db_session)
    clarify_fact = await service.handle_user_message(
        "¿Y de comer?", conversation_id=memory.conversation_id
    )
    await _assert_missing_subject_clarification(
        db_session, clarify_fact, calls, gap_count_before=gaps_before_fact
    )
    assert responder.calls == 0


async def test_missing_subject_clarifies_after_revocation_and_never_recovers_data(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    universe = await seed_natural_demo(db_session)
    service, responder = await _protected_service(db_session)
    calls = _spy_builder(monkeypatch)

    first = await service.handle_user_message("¿A qué se dedica la hija de Carmen?")
    assert "maestra" in first.answer
    conversation_id = first.conversation_id

    # Revoke the fact dependency so the whole prior turn is invalidated.
    await FactRepository(db_session).set_sensitivity_level(
        universe.fact_ids["maria_occupation"], None
    )
    gaps_before = await _gap_count(db_session)
    clarify = await service.handle_user_message(
        "Háblame sobre su infancia.", conversation_id=conversation_id
    )
    await _assert_missing_subject_clarification(
        db_session, clarify, calls, gap_count_before=gaps_before
    )
    for forbidden in ("María", "Carmen", "maestra", "infancia"):
        assert forbidden not in clarify.answer
    assert universe.person_ids["maria"] not in {
        source.entity_id for source in clarify.sources
    }

    # Attempting to recover the revoked fact still fails closed with no leak.
    retry = await service.handle_user_message(
        "¿A qué se dedica María?", conversation_id=conversation_id
    )
    assert "maestra" not in retry.answer
    assert universe.fact_ids["maria_occupation"] not in {
        source.entity_id for source in retry.sources
    }
    assert retry.gap is None

    # A following explicit identification still works for an authorized person.
    explicit = await service.handle_user_message(
        "Háblame de Antonio", conversation_id=conversation_id
    )
    assert explicit.intent is Intent.person_query
    assert "Antonio" in explicit.answer
    assert not calls[-1][0].missing_subject
    assert responder.calls == 0


async def test_missing_subject_preserves_ambiguity_and_provisional_boundary(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_natural_demo(db_session)
    await _add_person(db_session, "Paco García")
    service, responder = await _protected_service(db_session)
    calls = _spy_builder(monkeypatch)

    # Pending ambiguity keeps its precedence and no follow-up selects a person.
    ambiguous = await service.handle_user_message("¿Quién era Paco?")
    assert ambiguous.ambiguity is not None
    ambiguity_contract = calls[-1][2]
    assert ambiguity_contract.decision is AnswerDecision.clarify
    assert ambiguity_contract.reason is AnswerReason.ambiguous_person
    assert len(ambiguity_contract.candidates) >= 2
    assert all(source.usage_type == "candidate" for source in ambiguous.sources)

    gaps_before = await _gap_count(db_session)
    clarify = await service.handle_user_message(
        "¿Y él?", conversation_id=ambiguous.conversation_id
    )
    await _assert_missing_subject_clarification(
        db_session, clarify, calls, gap_count_before=gaps_before
    )
    for forbidden in ("Paco", "Francisco", "Paco García"):
        assert forbidden not in clarify.answer

    # An explicit identification still resolves without being stolen by P1a.
    explicit = await service.handle_user_message(
        "¿Quién es Javi?", conversation_id=ambiguous.conversation_id
    )
    assert explicit.intent is Intent.person_query
    assert calls[-1][2].reason is not AnswerReason.missing_subject
    assert "Javi" in explicit.answer

    # A provisional narrative referent is never used as the dialogue subject.
    narrative = await service.handle_user_message(
        "Marta, mi vecina, vino a casa y charlamos."
    )
    gaps_before_provisional = await _gap_count(db_session)
    provisional_follow = await service.handle_user_message(
        "Háblame sobre su infancia.",
        conversation_id=narrative.conversation_id,
    )
    await _assert_missing_subject_clarification(
        db_session,
        provisional_follow,
        calls,
        gap_count_before=gaps_before_provisional,
    )
    assert "Marta" not in provisional_follow.answer
    assert responder.calls == 0


async def test_missing_subject_sensitive_topic_precedence(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _add_sensitive_ready_subject(db_session, trigger="familia")
    service, responder = await _protected_service(db_session)
    calls = _spy_builder(monkeypatch)
    gaps_before = await _gap_count(db_session)

    sensitive = await service.handle_user_message("Cuéntame de su familia")
    build_input, _context, contract = calls[-1]
    assert build_input.missing_subject is True
    assert contract.decision is AnswerDecision.sensitive
    assert contract.reason in (
        AnswerReason.sensitive_topic_requested,
        AnswerReason.sensitive_topic_generic,
    )
    assert contract.candidates == ()
    assert contract.source_refs == ()
    assert sensitive.sources == []
    assert sensitive.ambiguity is None
    assert sensitive.gap is None
    assert sensitive.gap_created is False
    assert await _gap_count(db_session) == gaps_before
    assert await _persisted_sources(db_session, sensitive.conversation_id) == []
    assert responder.calls == 0


async def test_legacy_without_admission_keeps_provisional_referent_and_prompt(
    db_session: AsyncSession,
) -> None:
    await seed_natural_demo(db_session)
    capture = _CapturingLegacyResponder()
    service = ConversationService(
        db_session,
        capture,
        embedder=DeterministicEmbedder(),
    )

    narrative = await service.handle_user_message(
        "Marta, mi vecina, vino a casa y charlamos."
    )
    assert narrative.intent is Intent.general_chat
    assert capture.contexts[-1].provisional_referent is not None

    # A recognised possessive follow-up without a resolved subject must keep
    # the exact pre-P1a legacy path: no missing-subject reset/suppression, and
    # the provisional referent still reaches both context and prompt.
    follow = await service.handle_user_message(
        "Háblame sobre su infancia.",
        conversation_id=narrative.conversation_id,
    )
    assert follow.intent is Intent.general_chat
    assert follow.answer != "¿De quién quieres saber ese dato?"
    context = capture.contexts[-1]
    assert context.provisional_referent is not None
    assert context.provisional_referent.surface == "Marta"
    assert context.provisional_referent.description == "vecina"

    prompt = build_prompt(context, message="Háblame sobre su infancia.")
    assert "PROVISIONAL CONVERSATION REFERENT" in prompt.user
    assert "Surface name or expression: Marta" in prompt.user
    assert "Conversational description or relationship: vecina" in prompt.user
