"""Pure deterministic three-state relevance classification (R3.2).

Relevance is deliberately conservative and lexical. It reuses only the two
explicit deterministic signals already demonstrated in the codebase:

* :func:`app.retrieval.fact_topics.fact_matches_topic` for stored fact-family
  scope (never the broad ``general`` family);
* :func:`app.services.relational_adapter.activity_matches_memory` for
  memory-participant activity matching, using its conservative token-subset
  rule.

An exact typed relational plan or a matched deterministic topic/activity is
``relevant``. An explicit typed mismatch, wrong ownership target or wrong
relationship orientation is ``irrelevant``. Semantic-only hits, partial
matches, negation, synonyms, paraphrases, general/unknown requests and missing
metadata remain ``indeterminate``; none of them may enable a personal claim.

This module is pure: it performs no retrieval, persistence, policy mutation or
provider call. It consumes the additive item metadata carried by
``AnswerContext`` DTOs.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any

from app.domain.answer_contract import RelevanceState
from app.domain.enums import Intent, RelationshipType
from app.models import Memory
from app.retrieval.context_builder import (
    AnswerContext,
    EventItem,
    FactItem,
    MediaItem,
    MemoryItem,
    RelationshipItem,
)
from app.retrieval.fact_topics import FactTopic, fact_matches_topic
from app.retrieval.intent_router import RouteResult
from app.retrieval.query_descriptor import (
    FactContinuationCheck,
    FactContinuationStatus,
    MediaScope,
    PersonQueryMode,
    RequestClass,
    SubjectOrigin,
    TemporalScope,
    _freeze_unique_uuids,
)
from app.services.relational_adapter import activity_matches_memory, activity_tokens

_NEGATION = re.compile(
    r"\b(?:no|nunca|jamas|tampoco|ni|sin|not|never|neither|nor|without|"
    r"dont|doesnt|didnt|isnt|arent|wasnt|werent|cant|cannot|wont)\b"
)


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _has_negation(*values: str | None) -> bool:
    for value in values:
        if value and _NEGATION.search(_fold(value)):
            return True
    return False


def _freeze_strings(values: Any, field_name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes, bytearray)):
        raise TypeError(f"{field_name} must be a sequence of strings")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError(f"{field_name} must be a sequence of strings") from exc
    normalized: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item:
            raise ValueError(f"{field_name} entries must be non-empty strings")
        normalized.append(item)
    return tuple(normalized)


def _coerce_optional_enum(enum_type: Any, value: Any, field_name: str) -> Any:
    if value is None:
        return None
    if isinstance(value, enum_type):
        return value
    return enum_type(value)


@dataclass(frozen=True, slots=True)
class RelevanceRequest:
    """Deterministic request description used for classification.

    ``fact_types`` and ``relationship_types`` are exact finite typed-plan
    allowlists. ``claim_subject_id`` is the target/owner role the claim must
    occupy in the original record; it is never derived from an ambient context
    subject. ``activity`` is the explicit memory-participant activity phrase.

    R3.2a additive descriptor fields preserve the original producer's closed
    request class, direct-identification/overview distinction, subject
    provenance, relational orientation/roles, approved temporal/media scopes,
    cited/revalidated continuation source ids and the accepted-offer fact
    continuation check. They are descriptive only: a caller-provided id or
    flag is never proof of authorization, resolution or revalidation.
    """

    intent: Intent = Intent.unknown
    fact_topic: FactTopic | None = None
    fact_types: tuple[str, ...] = ()
    relational_pattern: str | None = None
    relationship_types: tuple[str, ...] = ()
    activity: str | None = None
    claim_subject_id: uuid.UUID | None = None
    allowed_roles: tuple[str, ...] | None = None
    semantic_only: bool = False
    request_class: RequestClass | None = None
    person_query_mode: PersonQueryMode | None = None
    dialogue_subject_id: uuid.UUID | None = None
    subject_origin: SubjectOrigin | None = None
    query_relationship_types: tuple[str, ...] = ()
    relation_label: str | None = None
    temporal_scope: TemporalScope | None = None
    media_scope: MediaScope | None = None
    cited_source_ids: tuple[uuid.UUID, ...] = ()
    revalidated_source_ids: tuple[uuid.UUID, ...] = ()
    fact_continuation_check: FactContinuationCheck | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.intent, Intent):
            object.__setattr__(self, "intent", Intent(self.intent))
        if self.fact_topic is not None and not isinstance(self.fact_topic, FactTopic):
            object.__setattr__(self, "fact_topic", FactTopic(self.fact_topic))
        object.__setattr__(
            self, "fact_types", _freeze_strings(self.fact_types, "fact_types")
        )
        object.__setattr__(
            self,
            "relationship_types",
            _freeze_strings(
                (
                    item.value if isinstance(item, RelationshipType) else item
                    for item in self.relationship_types
                ),
                "relationship_types",
            ),
        )
        object.__setattr__(
            self,
            "query_relationship_types",
            _freeze_strings(
                (
                    item.value if isinstance(item, RelationshipType) else item
                    for item in self.query_relationship_types
                ),
                "query_relationship_types",
            ),
        )
        if self.allowed_roles is not None:
            object.__setattr__(
                self,
                "allowed_roles",
                _freeze_strings(self.allowed_roles, "allowed_roles"),
            )
        for field_name in (
            "claim_subject_id",
            "dialogue_subject_id",
        ):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, uuid.UUID):
                raise TypeError(f"{field_name} must be a UUID")
        if not isinstance(self.semantic_only, bool):
            raise TypeError("semantic_only must be a boolean")
        if self.activity is not None and not isinstance(self.activity, str):
            raise TypeError("activity must be a string or None")
        object.__setattr__(
            self,
            "request_class",
            _coerce_optional_enum(RequestClass, self.request_class, "request_class"),
        )
        object.__setattr__(
            self,
            "person_query_mode",
            _coerce_optional_enum(
                PersonQueryMode, self.person_query_mode, "person_query_mode"
            ),
        )
        object.__setattr__(
            self,
            "subject_origin",
            _coerce_optional_enum(SubjectOrigin, self.subject_origin, "subject_origin"),
        )
        object.__setattr__(
            self,
            "cited_source_ids",
            _freeze_unique_uuids(self.cited_source_ids, "cited_source_ids"),
        )
        object.__setattr__(
            self,
            "revalidated_source_ids",
            _freeze_unique_uuids(self.revalidated_source_ids, "revalidated_source_ids"),
        )
        if self.temporal_scope is not None and not isinstance(
            self.temporal_scope, TemporalScope
        ):
            raise TypeError("temporal_scope must be TemporalScope")
        if self.media_scope is not None and not isinstance(
            self.media_scope, MediaScope
        ):
            raise TypeError("media_scope must be MediaScope")
        if self.fact_continuation_check is not None and not isinstance(
            self.fact_continuation_check, FactContinuationCheck
        ):
            raise TypeError("fact_continuation_check must be a FactContinuationCheck")

    @classmethod
    def from_plan(
        cls,
        plan: Any,
        *,
        claim_subject_id: uuid.UUID | None = None,
        intent: Intent | None = None,
    ) -> RelevanceRequest:
        """Build a request from a typed relational plan."""
        pattern = getattr(plan.pattern, "value", plan.pattern)
        fact_topic = getattr(plan, "fact_topic", None)
        fact_types = tuple(getattr(plan, "fact_types", ()) or ())
        relationship_types = tuple(getattr(plan, "target_relationship_types", ()) or ())
        query_relationship_types = tuple(
            getattr(plan, "query_relationship_types", ()) or ()
        )
        activity = getattr(plan, "activity", None)
        request_class = {
            "relation_person": RequestClass.relation_person,
            "memory_participant_activity": (RequestClass.memory_participant_activity),
            "related_fact": RequestClass.related_fact,
        }.get(pattern)
        return cls(
            intent=intent or Intent(getattr(plan, "intent_name", "unknown")),
            fact_topic=fact_topic,
            fact_types=fact_types,
            relational_pattern=pattern,
            relationship_types=relationship_types,
            activity=activity,
            claim_subject_id=claim_subject_id,
            request_class=request_class,
            query_relationship_types=query_relationship_types,
            relation_label=getattr(plan, "role_label", None),
        )

    @classmethod
    def from_route(
        cls,
        route: RouteResult,
        *,
        claim_subject_id: uuid.UUID | None = None,
        intent: Intent | None = None,
    ) -> RelevanceRequest:
        """Build a request from a RouteResult's additive descriptor fields."""
        return cls(
            intent=intent or route.intent,
            fact_topic=route.fact_topic,
            fact_types=route.fact_types,
            relational_pattern=route.relational_pattern,
            relationship_types=route.relationship_types,
            activity=route.activity,
            claim_subject_id=claim_subject_id or route.claim_subject_id,
            allowed_roles=route.allowed_roles,
            semantic_only=route.semantic_only,
            request_class=route.request_class,
            person_query_mode=route.person_query_mode,
            dialogue_subject_id=route.dialogue_subject_id,
            subject_origin=route.subject_origin,
            query_relationship_types=route.query_relationship_types,
            relation_label=route.relation_label,
            temporal_scope=route.temporal_scope,
            media_scope=route.media_scope,
            cited_source_ids=route.cited_source_ids,
            revalidated_source_ids=route.revalidated_source_ids,
            fact_continuation_check=route.fact_continuation_check,
        )

    @classmethod
    def from_context(
        cls,
        context: AnswerContext,
        *,
        claim_subject_id: uuid.UUID | None = None,
    ) -> RelevanceRequest:
        """Build a request from an AnswerContext's additive descriptor fields."""
        return cls(
            intent=context.intent,
            fact_topic=context.fact_topic,
            fact_types=context.fact_types,
            relational_pattern=context.relational_pattern,
            relationship_types=context.relationship_types,
            activity=context.activity,
            claim_subject_id=claim_subject_id or context.claim_subject_id,
            allowed_roles=context.allowed_roles,
            semantic_only=context.semantic_only,
            request_class=context.request_class,
            person_query_mode=context.person_query_mode,
            dialogue_subject_id=context.dialogue_subject_id,
            subject_origin=context.subject_origin,
            query_relationship_types=context.query_relationship_types,
            relation_label=context.relation_label,
            temporal_scope=context.temporal_scope,
            media_scope=context.media_scope,
            cited_source_ids=context.cited_source_ids,
            revalidated_source_ids=context.revalidated_source_ids,
            fact_continuation_check=context.fact_continuation_check,
        )


def _relationship_type_value(value: RelationshipType | str) -> str:
    return value.value if isinstance(value, RelationshipType) else str(value)


def classify_fact_relevance(
    item: FactItem, request: RelevanceRequest
) -> RelevanceState:
    """Classify one fact item using only deterministic typed/scope signals."""
    if request.intent in (Intent.general_chat, Intent.unknown):
        # General chat and unknown turns have no personal-claim relevance
        # authority, regardless of a stray topic or typed fact allowlist.
        return RelevanceState.indeterminate
    check = request.fact_continuation_check
    check_applies = check is not None and request.request_class in (
        None,
        RequestClass.fact_continuation,
        RequestClass.accepted_offer_fact,
    )
    if (
        check_applies
        and check is not None
        and check.status is not FactContinuationStatus.valid
    ):
        # Mixed, revoked, incomplete or ownership-free accepted-offer fact
        # continuation evidence cannot enable a personal claim.
        return RelevanceState.indeterminate
    if item.subject_person_id is None:
        return RelevanceState.indeterminate
    if request.semantic_only:
        return RelevanceState.indeterminate
    if (
        check_applies
        and check is not None
        and check.status is FactContinuationStatus.valid
        and check.subject_person_id is not None
        and item.subject_person_id != check.subject_person_id
    ):
        return RelevanceState.irrelevant
    if (
        request.claim_subject_id is not None
        and item.subject_person_id != request.claim_subject_id
    ):
        # The fact belongs to another subject (or related_person_id was
        # mistaken for the owner): explicit cross-person mismatch.
        return RelevanceState.irrelevant
    accepted_offer_valid = (
        check_applies
        and check is not None
        and check.status is FactContinuationStatus.valid
        and request.request_class is RequestClass.accepted_offer_fact
    )
    if request.fact_topic is FactTopic.general and not accepted_offer_valid:
        # The broad ``general`` family is not a precise relevance signal and
        # must win over plan ``fact_types``. Validated accepted-offer fact
        # continuations are the approved bounded exception.
        return RelevanceState.indeterminate
    if request.fact_types:
        if not item.fact_type:
            return RelevanceState.indeterminate
        if item.fact_type in request.fact_types:
            return RelevanceState.relevant
        return RelevanceState.irrelevant
    if accepted_offer_valid:
        return RelevanceState.relevant
    if request.fact_topic is not None:
        if not item.fact_type:
            return RelevanceState.indeterminate
        if fact_matches_topic(item.fact_type, topic=request.fact_topic):
            return RelevanceState.relevant
        return RelevanceState.irrelevant
    return RelevanceState.indeterminate


def classify_relationship_relevance(
    item: RelationshipItem, request: RelevanceRequest
) -> RelevanceState:
    """Classify one oriented relationship item from original-record metadata."""
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    if request.semantic_only:
        return RelevanceState.indeterminate
    if (
        request.claim_subject_id is not None
        and item.oriented_from_person_id != request.claim_subject_id
    ):
        return RelevanceState.irrelevant
    if request.relationship_types:
        oriented = item.oriented_relationship_type or item.relationship_type
        value = _relationship_type_value(oriented)
        if value in request.relationship_types:
            return RelevanceState.relevant
        return RelevanceState.irrelevant
    return RelevanceState.indeterminate


def _memory_role_allowed(
    item: MemoryItem, subject_id: uuid.UUID, allowed_roles: tuple[str, ...] | None
) -> bool:
    if allowed_roles is None:
        return True
    for participant in item.participants:
        if participant.person_id == subject_id:
            return participant.role in allowed_roles
    return False


def classify_memory_relevance(
    item: MemoryItem,
    request: RelevanceRequest,
    *,
    memory: Memory | None = None,
) -> RelevanceState:
    """Classify one memory item.

    ``memory`` may be supplied only to reuse ``activity_matches_memory`` with a
    real ``Memory`` record; by default the item's title/narrative provide the
    same ``title``/``narrative`` attributes without any extra access.
    """
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    if request.semantic_only:
        return RelevanceState.indeterminate
    if request.claim_subject_id is not None:
        if not ownership.owns_claim(request.claim_subject_id):
            return RelevanceState.irrelevant
        if not _memory_role_allowed(
            item, request.claim_subject_id, request.allowed_roles
        ):
            return RelevanceState.irrelevant
    activity = request.activity
    if (
        activity is not None
        or request.relational_pattern == "memory_participant_activity"
    ):
        if not activity or not activity_tokens(activity):
            return RelevanceState.indeterminate
        text = f"{item.title or ''} {item.narrative or ''}"
        if _has_negation(activity) or _has_negation(text):
            return RelevanceState.indeterminate
        target = memory if memory is not None else item
        if activity_matches_memory(activity, target):
            return RelevanceState.relevant
        # Partial lexical overlap, synonyms and paraphrases are not a
        # demonstrated negative rule; fail closed as indeterminate.
        return RelevanceState.indeterminate
    # Generic semantic memory recall and general/unknown turns have no approved
    # production relevance authority.
    return RelevanceState.indeterminate


def classify_event_relevance(
    item: EventItem, request: RelevanceRequest
) -> RelevanceState:
    """Classify one event item; no event topic matcher is demonstrated yet."""
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    if request.semantic_only:
        return RelevanceState.indeterminate
    if request.claim_subject_id is not None and not ownership.owns_claim(
        request.claim_subject_id
    ):
        return RelevanceState.irrelevant
    return RelevanceState.indeterminate


def classify_media_relevance(
    item: MediaItem, request: RelevanceRequest
) -> RelevanceState:
    """Classify one metadata-only media item.

    Media without ``MediaPerson`` ownership (including primary-media fallback
    rows) is excluded by the contract-ready projection and is indeterminate.
    """
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    if request.semantic_only:
        return RelevanceState.indeterminate
    if request.claim_subject_id is not None and not ownership.owns_claim(
        request.claim_subject_id
    ):
        return RelevanceState.irrelevant
    return RelevanceState.indeterminate


def classify_item_relevance(item: Any, request: RelevanceRequest) -> RelevanceState:
    """Dispatch relevance classification for any AnswerContext evidence item."""
    if not isinstance(request, RelevanceRequest):
        raise TypeError("request must be a RelevanceRequest")
    if isinstance(item, FactItem):
        return classify_fact_relevance(item, request)
    if isinstance(item, RelationshipItem):
        return classify_relationship_relevance(item, request)
    if isinstance(item, MemoryItem):
        return classify_memory_relevance(item, request)
    if isinstance(item, EventItem):
        return classify_event_relevance(item, request)
    if isinstance(item, MediaItem):
        return classify_media_relevance(item, request)
    raise ValueError("unsupported evidence item type")


# Convenience aliases used by callers that refer to the classifier generically.
classify_relevance = classify_item_relevance
classify_evidence_relevance = classify_item_relevance


__all__ = [
    "RelevanceRequest",
    "classify_event_relevance",
    "classify_evidence_relevance",
    "classify_fact_relevance",
    "classify_item_relevance",
    "classify_media_relevance",
    "classify_memory_relevance",
    "classify_relationship_relevance",
    "classify_relevance",
]
