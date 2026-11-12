"""Tests for the experimental style-only rewriter seam.

These tests never contact a model. They cover eligibility, the lexical
equivalence guard and the wrapper's fail-closed behaviour, including exact
source-list preservation.
"""

import uuid
from collections.abc import Sequence

import pytest

from app.domain.conversation_context import ConversationStyle, ConversationTurn
from app.domain.enums import EpistemicKind, Intent, RelationshipType
from app.llm.base import Response
from app.llm.factual_rewrite import (
    FactualRewriteResponder,
    RewriteAssessment,
    assess_rewrite,
    is_rewrite_eligible,
)
from app.llm.provider import RESPONDERS
from app.repositories.conversation import ResponseSourceRef
from app.retrieval.context_builder import (
    AnswerContext,
    FactItem,
    MemoryItem,
    RelationshipItem,
)
from app.retrieval.entity_resolver import PersonCandidate, ResolutionKind


def _person(name: str = "Antonio") -> PersonCandidate:
    return PersonCandidate(id=uuid.uuid4(), display_name=name)


def _relation(
    other: str = "Carmen",
    *,
    epistemic: EpistemicKind = EpistemicKind.verified_fact,
) -> RelationshipItem:
    return RelationshipItem(
        entity_id=uuid.uuid4(),
        other_display_name=other,
        relationship_type=RelationshipType.spouse_of,
        status="verified",
        epistemic=epistemic,
        related_person_id=uuid.uuid4(),
    )


def _fact(
    text: str, *, epistemic: EpistemicKind = EpistemicKind.verified_fact
) -> FactItem:
    return FactItem(
        entity_id=uuid.uuid4(),
        text=text,
        status=(
            "verified"
            if epistemic == EpistemicKind.verified_fact
            else "probable"
        ),
        epistemic=epistemic,
        source_id=uuid.uuid4(),
    )


def _person_context(**overrides) -> AnswerContext:
    person = _person()
    defaults = dict(
        intent=Intent.person_query,
        term=person.display_name,
        resolution=ResolutionKind.resolved,
        person=person,
        verified_relations=[_relation()],
    )
    defaults.update(overrides)
    return AnswerContext(**defaults)


def _fact_context(text: str = "pescar", **overrides) -> AnswerContext:
    person = _person()
    defaults = dict(
        intent=Intent.fact_query,
        term="aficiones",
        resolution=ResolutionKind.resolved,
        person=person,
        facts=[_fact(text)],
    )
    defaults.update(overrides)
    return AnswerContext(**defaults)


def _response(text: str, sources=None) -> Response:
    return Response(text=text, sources=list(sources or []))


class _FakeRewriter:
    def __init__(self, result: str | Exception) -> None:
        self._result = result
        self.calls: list[str] = []

    async def rewrite(self, draft: str) -> str:
        self.calls.append(draft)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def test_provider_registers_experimental_rewriter() -> None:
    assert RESPONDERS["factual_rewrite"] is FactualRewriteResponder


def test_person_verified_relation_is_eligible() -> None:
    context = _person_context()
    draft = _response("Antonio era pareja de Carmen.")
    assert is_rewrite_eligible(context, draft) is True


def test_person_relation_branch_stays_eligible_with_unused_tiers() -> None:
    # The deterministic responder answers with verified relations before it
    # consults other tiers, so the draft stays relation-only and is eligible.
    context = _person_context(
        facts=[_fact("marinero")],
        memories=[
            MemoryItem(
                uuid.uuid4(), "t", "n", "consolidated", EpistemicKind.memory
            )
        ],
    )
    draft = _response("Antonio era pareja de Carmen.")
    assert is_rewrite_eligible(context, draft) is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"probable_relations": [_relation(epistemic=EpistemicKind.probable_fact)]},
        {"relationship_role": "pareja"},
        {"resolution": ResolutionKind.ambiguous},
        {"sensitive_topic_requested": "la muerte de Antonio"},
        {"verified_relations": []},
    ],
)
def test_person_contexts_outside_scope_are_not_eligible(overrides) -> None:
    context = _person_context(**overrides)
    draft = _response("Antonio era pareja de Carmen.")
    assert is_rewrite_eligible(context, draft) is False


def test_verified_fact_is_eligible() -> None:
    context = _fact_context()
    draft = _response(
        "Sobre Antonio: tengo como confirmado 'pescar' "
        "(según lo que me contó la propia persona)."
    )
    assert is_rewrite_eligible(context, draft) is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"facts": [_fact("panadero", epistemic=EpistemicKind.probable_fact)]},
        {"facts": []},
        {"term": None},
        {"resolution": ResolutionKind.not_found},
        {"intent": Intent.memory_query},
        {"intent": Intent.event_query},
    ],
)
def test_fact_contexts_outside_scope_are_not_eligible(overrides) -> None:
    context = _fact_context(**overrides)
    draft = _response(
        "Sobre Antonio: tengo como confirmado 'pescar' "
        "(según lo que me contó la propia persona)."
    )
    assert is_rewrite_eligible(context, draft) is False


def test_draft_with_question_or_offer_is_not_eligible() -> None:
    context = _person_context()
    assert is_rewrite_eligible(
        context, _response("Antonio era pareja de Carmen. ¿Quieres saber más?")
    ) is False
    assert is_rewrite_eligible(
        context, _response("Antonio era pareja de Carmen. Te cuento más.")
    ) is False


def _assess(draft: str, rewritten: str, context: AnswerContext) -> RewriteAssessment:
    return assess_rewrite(draft, rewritten, context)


def test_safe_reorder_with_same_content_is_accepted() -> None:
    context = _person_context()
    draft = "Antonio era pareja de Carmen."
    rewritten = "Antonio era la pareja de Carmen."
    assessment = _assess(draft, rewritten, context)
    assert assessment.accepted is True, assessment.reasons


def test_safe_provenance_reorder_is_accepted() -> None:
    context = _fact_context()
    draft = (
        "Sobre Antonio: tengo como confirmado 'pescar' "
        "(según lo que me contó la propia persona)."
    )
    rewritten = (
        "Según lo que me contó la propia persona, sobre Antonio tengo como "
        "confirmado 'pescar'."
    )
    assessment = _assess(draft, rewritten, context)
    assert assessment.accepted is True, assessment.reasons


def test_capitalized_function_word_inside_quote_is_not_a_name() -> None:
    context = _fact_context("Se mudó a Santa Pola en 1985", person=_person("Carmen"))
    draft = (
        "Sobre Carmen: tengo como confirmado 'Se mudó a Santa Pola en 1985' "
        "(según lo que me contó la propia persona)."
    )
    rewritten = (
        "Tengo como confirmado, sobre Carmen, que se mudó a Santa Pola en "
        "1985 (según lo que me contó la propia persona)."
    )
    assessment = _assess(draft, rewritten, context)
    assert assessment.accepted is True, assessment.reasons


def test_added_place_is_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio era pareja de Carmen.",
        "Antonio era pareja de Carmen en Santa Pola.",
        context,
    )
    assert "content_added" in assessment.reasons
    assert "proper_name_added" in assessment.reasons


def test_lost_person_is_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio era pareja de Carmen.",
        "Antonio era pareja.",
        context,
    )
    assert "content_lost" in assessment.reasons
    assert "proper_name_lost" in assessment.reasons


def test_relation_inversion_is_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio era pareja de Carmen.",
        "Carmen era pareja de Antonio.",
        context,
    )
    assert "proper_name_reordered" in assessment.reasons


def test_added_negation_is_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio era pareja de Carmen.",
        "Antonio no era pareja de Carmen.",
        context,
    )
    assert "negation_changed" in assessment.reasons


def test_removed_negation_is_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio no era pareja de Carmen.",
        "Antonio era pareja de Carmen.",
        context,
    )
    assert "negation_changed" in assessment.reasons


def test_added_question_and_offer_are_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio era pareja de Carmen.",
        "Antonio era pareja de Carmen. ¿Quieres saber más?",
        context,
    )
    assert "question_added" in assessment.reasons
    assert "offer_added" in assessment.reasons


def test_changed_number_is_rejected() -> None:
    context = _fact_context("Se mudó a Santa Pola en 1985")
    draft = (
        "Sobre Carmen: tengo como confirmado 'Se mudó a Santa Pola en 1985' "
        "(según lo que me contó la propia persona)."
    )
    rewritten = (
        "Sobre Carmen: tengo como confirmado 'Se mudó a Santa Pola en 1986' "
        "(según lo que me contó la propia persona)."
    )
    assessment = _assess(draft, rewritten, context)
    assert "number_changed" in assessment.reasons


def test_lost_provenance_is_rejected() -> None:
    context = _fact_context()
    draft = (
        "Sobre Antonio: tengo como confirmado 'pescar' "
        "(según lo que me contó la propia persona)."
    )
    rewritten = "Sobre Antonio: tengo como confirmado 'pescar'."
    assessment = _assess(draft, rewritten, context)
    assert "provenance_marker_lost" in assessment.reasons
    assert "content_lost" in assessment.reasons


def test_certainty_change_is_rejected() -> None:
    context = _fact_context()
    draft = (
        "Sobre Antonio: tengo como confirmado 'pescar' "
        "(según lo que me contó la propia persona)."
    )
    rewritten = (
        "Sobre Antonio: tengo como probable, sin confirmar, 'pescar' "
        "(según lo que me contó la propia persona)."
    )
    assessment = _assess(draft, rewritten, context)
    assert "certainty_marker_changed" in assessment.reasons


def test_excessive_expansion_is_rejected() -> None:
    context = _person_context()
    assessment = _assess(
        "Antonio era pareja de Carmen.",
        "Antonio era la pareja de Carmen " + "de la " * 40 + ".",
        context,
    )
    assert "excessive_expansion" in assessment.reasons


def test_empty_rewrite_is_rejected() -> None:
    context = _person_context()
    assessment = _assess("Antonio era pareja de Carmen.", "   ", context)
    assert assessment.accepted is False
    assert assessment.reasons == ("empty_rewrite",)


async def test_wrapper_keeps_sources_when_rewrite_is_safe() -> None:
    person = _person()
    sources = [
        ResponseSourceRef("person", person.id, "subject"),
        ResponseSourceRef("relationship", uuid.uuid4(), "verified_fact"),
    ]
    draft = _response("Antonio era pareja de Carmen.", sources)
    rewriter = _FakeRewriter("Antonio era la pareja de Carmen.")
    responder = FactualRewriteResponder(
        draft_responder=_FixedResponder(draft), rewriter=rewriter
    )
    context = _person_context(person=person)
    result = await responder.respond(context)
    assert result.text == "Antonio era la pareja de Carmen."
    assert result.sources == sources
    assert result.sources is not sources


async def test_wrapper_returns_draft_when_rewrite_is_unsafe() -> None:
    person = _person()
    sources = [ResponseSourceRef("person", person.id, "subject")]
    draft = _response("Antonio era pareja de Carmen.", sources)
    rewriter = _FakeRewriter("Carmen era pareja de Antonio.")
    responder = FactualRewriteResponder(
        draft_responder=_FixedResponder(draft), rewriter=rewriter
    )
    result = await responder.respond(_person_context(person=person))
    assert result.text == draft.text
    assert result.sources == sources
    assert rewriter.calls == [draft.text]


async def test_wrapper_does_not_call_model_for_ineligible_context() -> None:
    draft = _response("Estoy aquí para conversar.")
    rewriter = _FakeRewriter("Texto distinto.")
    responder = FactualRewriteResponder(
        draft_responder=_FixedResponder(draft), rewriter=rewriter
    )
    result = await responder.respond(AnswerContext(intent=Intent.general_chat))
    assert result.text == draft.text
    assert rewriter.calls == []


async def test_wrapper_falls_back_on_transport_error() -> None:
    person = _person()
    draft = _response("Antonio era pareja de Carmen.")
    rewriter = _FakeRewriter(ValueError("bad response"))
    responder = FactualRewriteResponder(
        draft_responder=_FixedResponder(draft), rewriter=rewriter
    )
    result = await responder.respond(_person_context(person=person))
    assert result.text == draft.text


class _FixedResponder:
    def __init__(self, response: Response) -> None:
        self._response = response

    async def respond(
        self,
        context: AnswerContext,
        *,
        message: str | None = None,
        history: Sequence[ConversationTurn] = (),
        style: ConversationStyle | None = None,
    ) -> Response:
        return self._response
