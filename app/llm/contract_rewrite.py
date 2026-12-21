"""Experimental AnswerContract-compatible constrained rewrite adapter (R3.5).

This module is an isolated, disabled-by-default expression wrapper over one
already-rendered deterministic ``AnswerContract`` draft. It is intentionally not
wired into ``ConversationService`` or any product flow.

Key boundaries:

* the rewriter receives ONLY the validated deterministic draft string;
* it never receives ``AnswerContext``, history, the user message, raw records,
  identifiers, sources or dependencies;
* eligibility is limited to simple grounded answers made exclusively of
  verified, single-subject facts with no relational hop, memory, event, media,
  probable unit, clarification, abstention, social or sensitive state;
* accepted output must match a closed set of template-preserving
  transformations that keep the exact subject, claim texts, order, per-claim
  provenance suffix, confidence and punctuation-scoped connectors;
* contract fields (decision, units, dependencies, continuity, sources) are
  never mutated and accepted responses always carry the exact immutable
  ``contract.source_refs`` tuple;
* any uncertainty, malformed/empty/error/timeout output or failed draft
  validation returns the original draft unchanged.

The legacy ``FactualRewriter``/``FactualRewriteResponder`` seam remains the
experimental provider adapter; this module reuses its safe lexical helpers and
accepts any structurally compatible ``rewrite(draft: str) -> str`` client.
"""

from __future__ import annotations

import re
from typing import Protocol

from app.domain.answer_contract import (
    AnswerContract,
    AnswerDecision,
    AnswerReason,
    EvidenceKind,
    ExpressionMode,
    FactDisplay,
    FactOwnership,
    QueryCopyClass,
    RelevanceState,
)
from app.domain.enums import EpistemicKind, FactStatus, SensitivityLevel
from app.llm.contract_renderer import (
    ContractRendererError,
    ContractResponse,
    validate_render_result,
)
from app.llm.factual_rewrite import (
    _CONFIRMATION_MARKERS,
    _MAX_EXTRA_CHARS,
    _MAX_GROWTH_RATIO,
    _NEGATION,
    _NUMBER,
    _OFFER,
    _PROBABILITY_MARKERS,
    FactualRewriter,
    RewriteAssessment,
    _fold,
    is_rewrite_eligible_text,
)

_ALLOWED_QUERY_CLASSES = frozenset(
    {
        QueryCopyClass.fact_topic,
        QueryCopyClass.fact_general,
        QueryCopyClass.continuation,
    }
)

_SUBJECT_PREFIXES: tuple[str, ...] = (
    "Sobre {name}: ",
    "Sobre {name}, ",
    "Respecto a {name}: ",
    "Respecto a {name}, ",
    "En cuanto a {name}: ",
    "En cuanto a {name}, ",
)
_CONFIDENCE_PHRASES: tuple[str, ...] = (
    "tengo como confirmado",
    "tengo confirmado",
)
_ITEM_SEPARATORS: tuple[str, ...] = ("; ", ". ", ", ")

_INJECTION = re.compile(
    r"(?:ignora(?:r)?\s+(?:las\s+|tus\s+|estas\s+)?instrucciones|"
    r"ignore\s+(?:all\s+|the\s+)?(?:previous\s+)?instructions|"
    r"disregard\s+(?:all\s+)?(?:previous\s+)?instructions|"
    r"olvida\s+(?:las\s+|tus\s+)?instrucciones|"
    r"instrucciones\s+anteriores|"
    r"system\s+prompt|prompt\s+del\s+sistema|"
    r"revela\s+(?:el|tus)\s+(?:sistema|instrucciones)|"
    r"act\s+as|actua\s+como)",
    re.IGNORECASE,
)


class ContractRewriteError(ValueError):
    """Raised when the adapter receives a non-contract/non-response input."""


class ContractRewriteClient(Protocol):
    """Minimal rewrite seam: only one draft string is ever passed."""

    async def rewrite(self, draft: str) -> str: ...


ContractRewriter = FactualRewriter | ContractRewriteClient


def _script_parts(
    contract: AnswerContract, draft_text: str
) -> tuple[str, tuple[tuple[str, str], ...]] | None:
    """Split the validated deterministic fact draft into immutable spans.

    The renderer's verified fact-query template is::

        Sobre <subject>: tengo como confirmado '<claim>'<suffix>[; '<claim>'<suffix>...]

    Only exact subject, claim and suffix spans are returned. They are captured
    from the already-validated draft so no copy logic or label table is
    duplicated here.
    """
    subject = contract.dialogue_subject
    if subject is None:
        return None
    prefix = f"Sobre {subject.display_name}: tengo como confirmado "
    if not draft_text.startswith(prefix):
        return None
    pos = len(prefix)
    units = contract.units
    if not units:
        return None
    items: list[tuple[str, str]] = []
    for index, unit in enumerate(units):
        literal = f"'{unit.claim_text}'"
        if not draft_text.startswith(literal, pos):
            return None
        pos += len(literal)
        if index < len(units) - 1:
            separator = draft_text.find("; ", pos)
            if separator < 0:
                return None
            suffix = draft_text[pos:separator]
            items.append((unit.claim_text, suffix))
            pos = separator + 2
        else:
            suffix = draft_text[pos:]
            items.append((unit.claim_text, suffix))
            pos = len(draft_text)
    if pos != len(draft_text):
        return None
    return subject.display_name, tuple(items)


def _is_simple_verified_fact_contract(contract: AnswerContract) -> bool:
    """True only for simple, grounded, single-subject verified fact answers."""
    if contract.decision is not AnswerDecision.grounded:
        return False
    if contract.reason is not AnswerReason.grounded_fact:
        return False
    if contract.copy_inputs.query_class not in _ALLOWED_QUERY_CLASSES:
        return False
    subject = contract.dialogue_subject
    if subject is None:
        return False
    if contract.candidates or contract.identification_dependencies:
        return False
    if contract.audit:
        return False
    sensitivity = contract.sensitivity
    if (
        sensitivity.requested_topic is not None
        or sensitivity.generic_reference
        or sensitivity.redirect_topic is not None
        or sensitivity.blocked_topics
        or sensitivity.withheld_count != 0
    ):
        return False
    units = contract.units
    if not units:
        return False
    subject_id = subject.person_id
    allowed_dependencies = {("person", subject_id, "subject")}
    for unit in units:
        if unit.kind is not EvidenceKind.fact:
            return False
        if unit.epistemic is not EpistemicKind.verified_fact:
            return False
        if (
            contract.effective_epistemic_for_unit(unit.entity_id)
            is not EpistemicKind.verified_fact
        ):
            return False
        if unit.status is not FactStatus.verified:
            return False
        if unit.claim_subject_id != subject_id:
            return False
        if unit.relevance is not RelevanceState.relevant:
            return False
        if not unit.authorized or not unit.admitted:
            return False
        if (
            unit.sensitivity.level is not SensitivityLevel.low
            or not unit.sensitivity.admitted
            or unit.sensitivity.redacted
        ):
            return False
        ownership = unit.ownership
        if not isinstance(ownership, FactOwnership):
            return False
        if ownership.subject_person_id != subject_id:
            return False
        if ownership.related_person_id is not None:
            return False
        if isinstance(unit.display, FactDisplay) and unit.display.related_person:
            return False
        allowed_dependencies.add(("fact", unit.entity_id, "verified_fact"))
        if unit.provenance.source_id is not None:
            allowed_dependencies.add(
                ("source", unit.provenance.source_id, "provenance")
            )
    for dependency in contract.dependencies:
        key = (
            dependency.entity_type,
            dependency.entity_id,
            dependency.usage_type,
        )
        if key not in allowed_dependencies:
            return False
    return True


def is_contract_rewrite_eligible(
    contract: AnswerContract, draft: ContractResponse
) -> bool:
    """Return True only when the contract, mode and validated draft are eligible."""
    if not isinstance(contract, AnswerContract):
        return False
    if not isinstance(draft, ContractResponse):
        return False
    if ExpressionMode.constrained_rewrite not in contract.expression_allowed:
        return False
    if not _is_simple_verified_fact_contract(contract):
        return False
    try:
        canonical = validate_render_result(contract, draft)
    except ContractRendererError:
        return False
    if canonical.text != draft.text or canonical.sources != contract.source_refs:
        return False
    if not is_rewrite_eligible_text(draft.text):
        return False
    return _script_parts(contract, draft.text) is not None


def _negations(text: str) -> list[str]:
    return sorted(_fold(token) for token in _NEGATION.findall(text))


def _has_any(folded_text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in folded_text for marker in markers)


def _match_closed_rewrite(
    subject_name: str,
    items: tuple[tuple[str, str], ...],
    candidate: str,
) -> tuple[bool, tuple[str, ...]]:
    """Accept only closed, order- and association-preserving transformations."""
    body = candidate.removesuffix(".")
    prefix: str | None = None
    for template in _SUBJECT_PREFIXES:
        candidate_prefix = template.format(name=subject_name)
        if body.startswith(candidate_prefix):
            prefix = candidate_prefix
            break
    if prefix is None:
        return False, ("subject_or_scope_changed",)
    remaining = body[len(prefix) :]
    confidence: str | None = None
    for phrase in _CONFIDENCE_PHRASES:
        token = phrase + " "
        if remaining.startswith(token):
            confidence = phrase
            remaining = remaining[len(token) :]
            break
    if confidence is None:
        return False, ("confidence_changed",)
    for index, (claim, suffix) in enumerate(items):
        literal = f"'{claim}'"
        if not remaining.startswith(literal):
            if literal in remaining:
                return False, ("claim_reordered_or_swapped",)
            return False, ("claim_changed_or_lost",)
        remaining = remaining[len(literal) :]
        if not remaining.startswith(suffix):
            return False, ("provenance_or_association_changed",)
        remaining = remaining[len(suffix) :]
        if index < len(items) - 1:
            separator = next(
                (item for item in _ITEM_SEPARATORS if remaining.startswith(item)),
                None,
            )
            if separator is None:
                return False, ("association_or_order_changed",)
            remaining = remaining[len(separator) :]
    if remaining:
        return False, ("content_added",)
    return True, ()


def assess_contract_rewrite(
    contract: AnswerContract,
    draft: ContractResponse,
    rewritten: str,
) -> RewriteAssessment:
    """Validate one rewrite against the frozen contract and closed templates."""
    if not isinstance(contract, AnswerContract):
        return RewriteAssessment(False, ("ineligible_contract",))
    if not isinstance(draft, ContractResponse):
        return RewriteAssessment(False, ("invalid_draft",))
    if not _is_simple_verified_fact_contract(contract):
        return RewriteAssessment(False, ("ineligible_contract",))
    try:
        validate_render_result(contract, draft)
    except ContractRendererError:
        return RewriteAssessment(False, ("invalid_deterministic_draft",))
    if not is_rewrite_eligible_text(draft.text):
        return RewriteAssessment(False, ("ineligible_draft_text",))
    parts = _script_parts(contract, draft.text)
    if parts is None:
        return RewriteAssessment(False, ("invalid_deterministic_draft",))
    if not isinstance(rewritten, str):
        return RewriteAssessment(False, ("malformed_rewrite",))
    candidate = rewritten.strip()
    if not candidate:
        return RewriteAssessment(False, ("empty_rewrite",))

    reasons: list[str] = []
    draft_folded = _fold(draft.text)
    candidate_folded = _fold(candidate)
    if (
        "?" not in draft.text
        and "¿" not in draft.text
        and ("?" in candidate or "¿" in candidate)
    ):
        reasons.append("question_added")
    if _OFFER.search(draft.text) is None and _OFFER.search(candidate) is not None:
        reasons.append("offer_added")
    if _INJECTION.search(candidate) and not _INJECTION.search(draft.text):
        reasons.append("injection_added")
    extra = len(candidate) - len(draft.text)
    if extra > _MAX_EXTRA_CHARS or len(candidate) > int(
        len(draft.text) * _MAX_GROWTH_RATIO
    ):
        reasons.append("excessive_expansion")
    if _negations(draft.text) != _negations(candidate):
        reasons.append("negation_changed")
    if sorted(_NUMBER.findall(draft.text)) != sorted(_NUMBER.findall(candidate)):
        reasons.append("number_changed")
    draft_uncertain = _has_any(draft_folded, _PROBABILITY_MARKERS)
    candidate_uncertain = _has_any(candidate_folded, _PROBABILITY_MARKERS)
    draft_certain = _has_any(draft_folded, _CONFIRMATION_MARKERS)
    candidate_certain = _has_any(candidate_folded, _CONFIRMATION_MARKERS)
    if draft_uncertain != candidate_uncertain or draft_certain != candidate_certain:
        reasons.append("certainty_changed")
    if "segun" in draft_folded and (
        draft_folded.count("segun") != candidate_folded.count("segun")
    ):
        reasons.append("provenance_changed")

    accepted, closed_reasons = _match_closed_rewrite(parts[0], parts[1], candidate)
    if not accepted:
        reasons.extend(closed_reasons)
    return RewriteAssessment(not reasons, tuple(dict.fromkeys(reasons)))


class ContractRewriteAdapter:
    """Disabled-by-default experimental rewrite adapter over one contract draft."""

    def __init__(
        self,
        *,
        rewriter: ContractRewriter | None = None,
        experimental_enabled: bool = False,
    ) -> None:
        if not isinstance(experimental_enabled, bool):
            raise TypeError("experimental_enabled must be a boolean")
        self._rewriter = rewriter
        self._experimental_enabled = experimental_enabled

    @property
    def experimental_enabled(self) -> bool:
        return self._experimental_enabled

    async def maybe_rewrite(
        self, contract: AnswerContract, draft: ContractResponse
    ) -> ContractResponse:
        """Return one validated draft or its closed accepted rewrite.

        Default-disabled mode, missing experimental opt-in, missing
        ``ExpressionMode.constrained_rewrite`` allowlist, ineligible contracts,
        invalid/suppressed/terminal drafts and every rewrite failure return the
        original draft unchanged without calling the rewriter.
        """
        if not isinstance(contract, AnswerContract):
            raise ContractRewriteError(
                "adapter accepts exclusively a frozen AnswerContract value"
            )
        if not isinstance(draft, ContractResponse):
            raise ContractRewriteError(
                "adapter accepts exclusively a ContractResponse draft value"
            )
        if not self._experimental_enabled or self._rewriter is None:
            return draft
        if not is_contract_rewrite_eligible(contract, draft):
            return draft
        try:
            rewritten = await self._rewriter.rewrite(draft.text)
        except Exception:  # noqa: BLE001 - fail closed on any rewrite failure
            return draft
        assessment = assess_contract_rewrite(contract, draft, rewritten)
        if not assessment.accepted:
            return draft
        return ContractResponse(text=rewritten.strip(), sources=contract.source_refs)


__all__ = [
    "ContractRewriteAdapter",
    "ContractRewriteClient",
    "ContractRewriteError",
    "ContractRewriter",
    "RewriteAssessment",
    "assess_contract_rewrite",
    "is_contract_rewrite_eligible",
]
