"""Experimental style-only rewriter for simple verified factual answers.

This is a bounded prototype, not the hybrid responder architecture. It wraps a
draft responder (the deterministic one by default) and lets a local model
rewrite ONLY the wording of an already-safe answer. The model never receives an
``AnswerContext``, source ids, conversation history, personal context or the
user message: it receives the deterministic draft plus one neutral instruction.

Only two response classes are eligible: a person answer made of verified
relations and nothing else, and a fact answer made of verified facts and nothing
else. Memories, events, sensitive topics, ambiguity, no-data, acceptance and
every other class delegate to the wrapped responder untouched.

Acceptance is conservative. The rewritten text is used only when a purely
lexical equivalence check shows that no content token was added or lost, that
proper names keep their relative order, and that negation, numbers, certainty
and provenance markers are unchanged. Otherwise the deterministic draft is
returned. The original source list is always copied exactly from the draft, so
``response_sources`` truthfulness is preserved by construction.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings
from app.domain.conversation_context import ConversationStyle, ConversationTurn
from app.domain.enums import EpistemicKind, Intent
from app.llm.base import Responder, Response
from app.llm.claim_grounding import content_tokens
from app.llm.deterministic import DeterministicResponder
from app.policies.trust import is_answerable_fact_status
from app.retrieval.context_builder import AnswerContext
from app.retrieval.entity_resolver import ResolutionKind

# Neutral, context-free instruction. It deliberately contains no example
# wording, no person, no source id and no user message: the model only sees the
# sentence it must restyle.
REWRITE_INSTRUCTION = (
    "Reescribe la frase que recibirás en español de forma más natural y "
    "fluida, sin cambiar su significado. Conserva exactamente los mismos "
    "datos, nombres, relaciones, lugares, fechas, números, negaciones y el "
    "grado de certeza, incluida cualquier indicación de la fuente. No añadas "
    "ni quites información, no hagas preguntas, no ofrezcas nada y no amplíes "
    "el texto. Devuelve solo la frase reescrita."
)

_REWRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rewritten": {
            "type": "string",
            "description": "The restyled Spanish sentence only.",
        }
    },
    "required": ["rewritten"],
    "additionalProperties": False,
}

_TOKEN = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_NEGATION = re.compile(
    r"\b(?:no|nunca|jamás|jamas|tampoco|ni|sin|nada|nadie|ningún|ningun|"
    r"ninguna|ninguno)\b",
    re.IGNORECASE,
)
_OFFER = re.compile(
    r"\b(?:quieres|quiere|podemos|puedo|te\s+gustar[íi]a|te\s+apetece|"
    r"te\s+interesa|si\s+quieres|te\s+cuento|hablamos\s+de)\b",
    re.IGNORECASE,
)
_PROBABILITY_MARKERS = (
    "probable",
    "posiblemente",
    "sin confirmar",
    "no esta confirmado",
    "no confirmado",
    "quizas",
    "creo",
)
_CONFIRMATION_MARKERS = (
    "tengo como confirmado",
    "esta confirmado",
    "confirmado",
    "confirmada",
)

_MAX_EXTRA_CHARS = 60
_MAX_GROWTH_RATIO = 2.0


@dataclass(frozen=True)
class RewriteAssessment:
    """Safe classification of one rewrite attempt."""

    accepted: bool
    reasons: tuple[str, ...] = ()


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).lower()
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _folded_words(text: str) -> set[str]:
    return {_fold(match.group()) for match in _TOKEN.finditer(text)}


def _known_names(context: AnswerContext) -> set[str]:
    names: set[str] = set()
    if context.person is not None:
        names |= _folded_words(context.person.display_name)
    for item in (*context.verified_relations, *context.probable_relations):
        names |= _folded_words(item.other_display_name)
    return names


def _proper_names(text: str, known: set[str]) -> list[str]:
    """Uppercase content words, ignoring sentence-initial function words.

    The first alphabetic word is skipped only when it is not one of the context
    names, so a rewrite that legitimately starts with the subject still keeps
    its name. Capitalized function words inside a quoted sentence (for example
    ``'Se mudó...'``) are ignored because they carry no content token. This is
    a lexical heuristic, not a linguistic parser.
    """
    names: list[str] = []
    first = True
    for match in _TOKEN.finditer(text):
        word = match.group()
        folded = _fold(word)
        if first:
            first = False
            if folded not in known:
                continue
        if not word[:1].isupper():
            continue
        if folded in known or content_tokens(word):
            names.append(folded)
    return names


def _first_positions(names: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def _negations(text: str) -> list[str]:
    return sorted(_fold(token) for token in _NEGATION.findall(text))


def _has_any(folded_text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in folded_text for marker in markers)


def _is_simple_verified_person(context: AnswerContext) -> bool:
    if context.intent != Intent.person_query:
        return False
    if context.relationship_role is not None:
        return False
    if context.resolution != ResolutionKind.resolved or context.person is None:
        return False
    # The deterministic responder returns this verified-relations branch before
    # looking at facts, memories, media or events, so a draft produced from this
    # context is relation-only. Unrelated tiers in the context never reach the
    # rewriter: only the draft text is sent.
    if not context.verified_relations:
        return False
    return not context.probable_relations


def _is_simple_verified_fact(context: AnswerContext) -> bool:
    if context.intent != Intent.fact_query:
        return False
    if context.resolution != ResolutionKind.resolved:
        return False
    if context.person is None or context.term is None:
        return False
    verified = [
        item
        for item in context.facts
        if is_answerable_fact_status(item.status)
        and item.epistemic == EpistemicKind.verified_fact
    ]
    probable = [
        item
        for item in context.facts
        if is_answerable_fact_status(item.status)
        and item.epistemic == EpistemicKind.probable_fact
    ]
    return bool(verified) and not probable


def is_rewrite_eligible(context: AnswerContext, draft: Response) -> bool:
    """True only for the two narrow, fully verified answer classes."""
    if context.sensitive_topic_requested is not None:
        return False
    if not is_rewrite_eligible_text(draft.text):
        return False
    return _is_simple_verified_person(context) or _is_simple_verified_fact(
        context
    )


def is_rewrite_eligible_text(text: str) -> bool:
    """Reject drafts that already ask, offer or lack factual content."""
    stripped = text.strip()
    if not stripped or not content_tokens(stripped):
        return False
    if "?" in stripped or "¿" in stripped:
        return False
    return _OFFER.search(stripped) is None


def assess_rewrite(
    draft: str, rewritten: str, context: AnswerContext
) -> RewriteAssessment:
    """Return ``accepted`` only when lexical equivalence can be established."""
    reasons: list[str] = []
    candidate = rewritten.strip()
    if not candidate:
        return RewriteAssessment(False, ("empty_rewrite",))

    draft_folded = _fold(draft)
    candidate_folded = _fold(candidate)

    if "?" not in draft and "¿" not in draft and (
        "?" in candidate or "¿" in candidate
    ):
        reasons.append("question_added")
    if _OFFER.search(draft) is None and _OFFER.search(candidate) is not None:
        reasons.append("offer_added")

    extra = len(candidate) - len(draft)
    if extra > _MAX_EXTRA_CHARS or len(candidate) > int(
        len(draft) * _MAX_GROWTH_RATIO
    ):
        reasons.append("excessive_expansion")

    draft_tokens = content_tokens(draft)
    candidate_tokens = content_tokens(candidate)
    if draft_tokens - candidate_tokens:
        reasons.append("content_lost")
    if candidate_tokens - draft_tokens:
        reasons.append("content_added")

    known = _known_names(context)
    draft_names = _proper_names(draft, known)
    candidate_names = _proper_names(candidate, known)
    if set(draft_names) - set(candidate_names):
        reasons.append("proper_name_lost")
    if set(candidate_names) - set(draft_names):
        reasons.append("proper_name_added")
    if (
        set(draft_names) == set(candidate_names)
        and _first_positions(draft_names) != _first_positions(candidate_names)
    ):
        reasons.append("proper_name_reordered")

    if _negations(draft) != _negations(candidate):
        reasons.append("negation_changed")

    if sorted(_NUMBER.findall(draft)) != sorted(_NUMBER.findall(candidate)):
        reasons.append("number_changed")

    if "segun" in draft_folded and "segun" not in candidate_folded:
        reasons.append("provenance_marker_lost")

    draft_uncertain = _has_any(draft_folded, _PROBABILITY_MARKERS)
    candidate_uncertain = _has_any(candidate_folded, _PROBABILITY_MARKERS)
    draft_certain = _has_any(draft_folded, _CONFIRMATION_MARKERS)
    candidate_certain = _has_any(candidate_folded, _CONFIRMATION_MARKERS)
    if (
        draft_uncertain != candidate_uncertain
        or draft_certain != candidate_certain
    ):
        reasons.append("certainty_marker_changed")

    return RewriteAssessment(not reasons, tuple(reasons))


def apply_rewrite(
    draft: Response, rewritten: str, context: AnswerContext
) -> tuple[Response, RewriteAssessment]:
    """Return the accepted rewrite or the untouched draft.

    The accepted text keeps the draft's source list object-for-object; the
    rewriter can never change provenance.
    """
    assessment = assess_rewrite(draft.text, rewritten, context)
    if not assessment.accepted:
        return draft, assessment
    return Response(text=rewritten.strip(), sources=list(draft.sources)), assessment


class FactualRewriter:
    """Call one loopback OpenAI-compatible model with only draft + instruction."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("base_url is required for the factual rewriter")
        if not model:
            raise ValueError("model is required for the factual rewriter")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> FactualRewriter:
        return cls(
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            timeout_seconds=settings.llm_timeout_seconds,
        )

    def _messages(self, draft: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": REWRITE_INSTRUCTION},
            {"role": "user", "content": draft},
        ]

    async def rewrite(self, draft: str) -> str:
        url = f"{self._base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": self._messages(draft),
            "temperature": 0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "memo_rewrite",
                    "strict": True,
                    "schema": _REWRITE_SCHEMA,
                },
            },
        }
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        if self._client is not None:
            response = await self._client.post(url, headers=headers, json=payload)
        else:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("rewrite response content is not text")
        return _parse_rewrite(content)


class FactualRewriteResponder(Responder):
    """Style-rewrite simple verified answers; everything else is delegated."""

    def __init__(
        self,
        draft_responder: Responder | None = None,
        *,
        rewriter: FactualRewriter | None = None,
    ) -> None:
        self._draft = draft_responder or DeterministicResponder()
        self._rewriter = rewriter

    @classmethod
    def from_settings(cls, settings: Settings) -> FactualRewriteResponder:
        return cls(rewriter=FactualRewriter.from_settings(settings))

    async def respond(
        self,
        context: AnswerContext,
        *,
        message: str | None = None,
        history: Sequence[ConversationTurn] = (),
        style: ConversationStyle | None = None,
    ) -> Response:
        draft = await self._draft.respond(
            context, message=message, history=history, style=style
        )
        if self._rewriter is None or not is_rewrite_eligible(context, draft):
            return draft
        try:
            rewritten = await self._rewriter.rewrite(draft.text)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            # Fail closed: any transport or shape problem keeps the draft.
            return draft
        response, _ = apply_rewrite(draft, rewritten, context)
        return response


def _parse_rewrite(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(value, dict) and isinstance(value.get("rewritten"), str):
        return value["rewritten"]
    return text
