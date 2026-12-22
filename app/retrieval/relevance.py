"""Pure deterministic three-state relevance classification and selection (R3.2).

Relevance is deliberately conservative and lexical. It reuses only the
explicit deterministic signals already demonstrated in the codebase:

* :func:`app.retrieval.fact_topics.fact_matches_topic` for stored fact-family
  scope (never the broad ``general`` family unless it is an explicit
  general-fact request or a validated accepted-offer continuation);
* :func:`app.services.relational_adapter.activity_matches_memory` for
  memory-participant activity matching, using its conservative token-subset
  rule.

The approved R2.1 normative rules are implemented here as pure functions over
already-available request descriptors and original-record item metadata:

* direct identification relationship rules and verified-before-probable tier
  selection;
* explicit general person overview's bounded tier ladder (relationships, facts,
  one primary photo, subject-only);
* explicit general person facts limited to subject-owned facts;
* event upcoming relevance (subject participant, planned/confirmed lifecycle,
  future UTC start time, provenance, low sensitivity);
* explicit media metadata requests and overview primary-photo relevance;
* relationship/endpoint/orientation validation for relation/role/related-fact
  plans;
* factual, memory and personal continuation cited/revalidated record
  membership and single-subject rules;
* memory participant activity matching.

An exact typed relational plan or a matched deterministic topic/activity is
``relevant``. An explicit typed mismatch, wrong ownership target, wrong
endpoint/orientation or explicit scope mismatch is ``irrelevant``.
Semantic-only hits, partial matches, negation, synonyms, paraphrases, generic
semantic memory recall, unknown/general-chat requests and missing metadata
remain ``indeterminate``; none of them may enable a personal claim.

This module is pure: it performs no retrieval, persistence, policy mutation or
provider call. It consumes only metadata already carried by ``AnswerContext``
DTOs and request descriptors.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.domain.answer_contract import RelevanceState
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    FactStatus,
    Intent,
    MediaType,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.models import Memory
from app.policies.trust import is_answerable_relationship_status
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
from app.retrieval.lexical import (
    has_negation as _has_negation,
)
from app.retrieval.memory_recall import evaluate_memory_recall_relevance
from app.retrieval.query_descriptor import (
    APPROVED_EVENT_TIMEZONE,
    FactContinuationCheck,
    FactContinuationStatus,
    MediaScope,
    MediaScopeKind,
    MemoryRecallQueryDescriptor,
    PersonQueryMode,
    RequestClass,
    SubjectOrigin,
    TemporalDayQualifier,
    TemporalScope,
    _freeze_unique_uuids,
)
from app.services.relational_adapter import activity_matches_memory, activity_tokens

_APPROVED_EVENT_STATUSES = frozenset(
    {EventStatus.planned.value, EventStatus.confirmed.value}
)
_ADMISSIBLE_MEMORY_STATUSES = frozenset(
    {MemoryStatus.consolidated.value, MemoryStatus.recurring.value}
)
_EXCLUDED_MEMORY_STATUSES = frozenset(
    {MemoryStatus.candidate.value, MemoryStatus.archived.value}
)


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


def _enum_value(value: Any) -> Any:
    if value is None:
        return None
    return value.value if hasattr(value, "value") else value


@dataclass(frozen=True, slots=True)
class RelevanceRequest:
    """Deterministic request description used for classification and selection.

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

    ``now`` and ``anchor_person_id`` are pure relevance/selection inputs derived
    from already-available ``AnswerContext`` metadata (``context.now`` and the
    resolved related-person anchor) without adding retrieval or a second
    descriptor engine. Missing or inconsistent values fail closed.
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
    memory_recall_descriptor: MemoryRecallQueryDescriptor | None = None
    now: datetime | None = None
    anchor_person_id: uuid.UUID | None = None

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
            "anchor_person_id",
        ):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, uuid.UUID):
                raise TypeError(f"{field_name} must be a UUID")
        if not isinstance(self.semantic_only, bool):
            raise TypeError("semantic_only must be a boolean")
        if self.activity is not None and not isinstance(self.activity, str):
            raise TypeError("activity must be a string or None")
        if self.now is not None and not isinstance(self.now, datetime):
            raise TypeError("now must be a datetime or None")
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
        if self.memory_recall_descriptor is not None and not isinstance(
            self.memory_recall_descriptor, MemoryRecallQueryDescriptor
        ):
            raise TypeError(
                "memory_recall_descriptor must be a MemoryRecallQueryDescriptor"
            )

    @classmethod
    def from_plan(
        cls,
        plan: Any,
        *,
        claim_subject_id: uuid.UUID | None = None,
        intent: Intent | None = None,
        now: datetime | None = None,
        anchor_person_id: uuid.UUID | None = None,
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
            now=now,
            anchor_person_id=anchor_person_id,
        )

    @classmethod
    def from_route(
        cls,
        route: RouteResult,
        *,
        claim_subject_id: uuid.UUID | None = None,
        intent: Intent | None = None,
        now: datetime | None = None,
        anchor_person_id: uuid.UUID | None = None,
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
            memory_recall_descriptor=route.memory_recall_descriptor,
            now=now,
            anchor_person_id=anchor_person_id,
        )

    @classmethod
    def from_context(
        cls,
        context: AnswerContext,
        *,
        claim_subject_id: uuid.UUID | None = None,
        now: datetime | None = None,
        anchor_person_id: uuid.UUID | None = None,
    ) -> RelevanceRequest:
        """Build a request from an AnswerContext's additive descriptor fields.

        ``context.now`` and the already-resolved single related-person anchor
        for a ``related_fact`` plan are copied without any new retrieval.
        """
        request_class = context.request_class
        pattern = context.relational_pattern
        derived_anchor = anchor_person_id
        if (
            derived_anchor is None
            and (
                request_class is RequestClass.related_fact or pattern == "related_fact"
            )
            and len(context.related_people) == 1
        ):
            derived_anchor = context.related_people[0].id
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
            memory_recall_descriptor=context.memory_recall_descriptor,
            now=now if now is not None else context.now,
            anchor_person_id=derived_anchor,
        )


def _relationship_type_value(value: RelationshipType | str) -> str:
    return value.value if isinstance(value, RelationshipType) else str(value)


def _effective_request_class(request: RelevanceRequest) -> RequestClass | None:
    if request.request_class is not None:
        return request.request_class
    if request.person_query_mode is PersonQueryMode.overview:
        return RequestClass.person_overview
    if request.person_query_mode is PersonQueryMode.direct_identification:
        return RequestClass.direct_identification
    if request.relational_pattern == "relation_person":
        return RequestClass.relation_person
    if request.relational_pattern == "related_fact":
        return RequestClass.related_fact
    if request.relational_pattern == "memory_participant_activity":
        return RequestClass.memory_participant_activity
    return None


def _is_utc_datetime(value: Any) -> bool:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return False
    offset = value.utcoffset()
    return offset is not None and offset == timedelta(0)


def _utc_day_window(
    now_value: datetime, qualifier: TemporalDayQualifier
) -> tuple[datetime, datetime] | None:
    """Return the closed [start, end) UTC calendar-day window, or None."""
    day_offset = qualifier.day_offset
    if day_offset is None:
        return None
    start = datetime(
        now_value.year, now_value.month, now_value.day, tzinfo=UTC
    ) + timedelta(days=day_offset)
    return start, start + timedelta(days=1)


def _single_subject_state(
    request: RelevanceRequest,
) -> tuple[uuid.UUID | None, bool]:
    dialogue = request.dialogue_subject_id
    claim = request.claim_subject_id
    if dialogue is not None and claim is not None and dialogue != claim:
        return None, False
    return (dialogue if dialogue is not None else claim), True


def _required_subject_metadata_state(
    request: RelevanceRequest,
) -> RelevanceState | None:
    """Fail closed when fact/legacy relationship subject metadata is incomplete."""
    dialogue = request.dialogue_subject_id
    claim = request.claim_subject_id
    if dialogue is None or claim is None or dialogue != claim:
        return RelevanceState.indeterminate
    return None


def _sensitivity_state(item: Any) -> RelevanceState | None:
    level = item.sensitivity_level
    if level is None:
        return RelevanceState.indeterminate
    if level is SensitivityLevel.low:
        return None
    return RelevanceState.irrelevant


def _provenance_state(item: Any) -> RelevanceState | None:
    source_id = getattr(item, "source_id", None)
    source_type = getattr(item, "source_type", None)
    return (
        None
        if source_id is not None and source_type is not None
        else (RelevanceState.indeterminate)
    )


def _fact_metadata_state(item: FactItem) -> RelevanceState | None:
    status = _enum_value(item.status)
    if status in (FactStatus.verified.value, FactStatus.probable.value):
        expected = (
            EpistemicKind.verified_fact
            if status == FactStatus.verified.value
            else EpistemicKind.probable_fact
        )
        if item.epistemic is not expected:
            return RelevanceState.indeterminate
    elif status in (FactStatus.pending.value, FactStatus.rejected.value):
        return RelevanceState.irrelevant
    else:
        return RelevanceState.indeterminate
    sensitivity = _sensitivity_state(item)
    if sensitivity is not None:
        return sensitivity
    return _provenance_state(item)


def _relationship_metadata_state(item: RelationshipItem) -> RelevanceState | None:
    if not is_answerable_relationship_status(item.status):
        status_value = _enum_value(item.status)
        if status_value in (
            RelationshipStatus.pending.value,
            RelationshipStatus.rejected.value,
        ):
            return RelevanceState.irrelevant
        return RelevanceState.indeterminate
    expected = (
        EpistemicKind.verified_fact
        if _enum_value(item.status) == RelationshipStatus.verified.value
        else EpistemicKind.probable_fact
    )
    if item.epistemic is not expected:
        return RelevanceState.indeterminate
    sensitivity = _sensitivity_state(item)
    if sensitivity is not None:
        return sensitivity
    return _provenance_state(item)


def _memory_metadata_state(item: MemoryItem) -> RelevanceState | None:
    if item.epistemic is not EpistemicKind.memory:
        return RelevanceState.indeterminate
    status = _enum_value(item.memory_status)
    if status in _ADMISSIBLE_MEMORY_STATUSES:
        pass
    elif status in _EXCLUDED_MEMORY_STATUSES:
        return RelevanceState.irrelevant
    else:
        return RelevanceState.indeterminate
    sensitivity = _sensitivity_state(item)
    if sensitivity is not None:
        return sensitivity
    return _provenance_state(item)


def _carried_subject_state(request: RelevanceRequest) -> RelevanceState | None:
    subject, consistent = _single_subject_state(request)
    if not consistent or subject is None:
        return RelevanceState.indeterminate
    cited = request.cited_source_ids
    revalidated = request.revalidated_source_ids
    if not cited and not revalidated:
        return RelevanceState.indeterminate
    if not cited:
        return RelevanceState.indeterminate
    if subject not in cited:
        return RelevanceState.irrelevant
    if not revalidated:
        return RelevanceState.indeterminate
    if subject not in revalidated:
        return RelevanceState.irrelevant
    return None


def _overview_continuation_state(
    request: RelevanceRequest, request_class: RequestClass | None
) -> RelevanceState | None:
    if request_class is RequestClass.accepted_offer_person:
        return _carried_subject_state(request)
    if (
        request_class
        in (
            RequestClass.direct_identification,
            RequestClass.person_overview,
        )
        and request.subject_origin is SubjectOrigin.inherited
    ):
        return _carried_subject_state(request)
    return None


def _continuation_membership_state(
    entity_id: uuid.UUID, request: RelevanceRequest
) -> RelevanceState | None:
    cited = request.cited_source_ids
    revalidated = request.revalidated_source_ids
    if not cited and not revalidated:
        return RelevanceState.indeterminate
    if not cited:
        return RelevanceState.indeterminate
    if entity_id not in cited:
        return RelevanceState.irrelevant
    if not revalidated:
        return RelevanceState.indeterminate
    if entity_id not in revalidated:
        return RelevanceState.irrelevant
    return None


def _fact_continuation_state(
    item: FactItem,
    request: RelevanceRequest,
    check: FactContinuationCheck,
) -> RelevanceState | None:
    if check.status is not FactContinuationStatus.valid:
        return RelevanceState.indeterminate
    if check.subject_person_id is None:
        return RelevanceState.indeterminate
    if (
        request.claim_subject_id is not None
        and request.claim_subject_id != check.subject_person_id
    ):
        return RelevanceState.indeterminate
    if (
        request.dialogue_subject_id is not None
        and request.dialogue_subject_id != check.subject_person_id
    ):
        return RelevanceState.indeterminate
    if item.subject_person_id != check.subject_person_id:
        return RelevanceState.irrelevant
    if not check.cited_fact_ids or not check.revalidated_fact_ids:
        return RelevanceState.indeterminate
    if item.entity_id not in check.cited_fact_ids:
        return RelevanceState.irrelevant
    if item.entity_id not in check.revalidated_fact_ids:
        return RelevanceState.irrelevant
    if request.cited_source_ids and item.entity_id not in request.cited_source_ids:
        return RelevanceState.irrelevant
    if (
        request.revalidated_source_ids
        and item.entity_id not in request.revalidated_source_ids
    ):
        return RelevanceState.irrelevant
    return None


def _relationship_endpoint_state(
    item: RelationshipItem,
    ownership: Any,
    *,
    expected_from: uuid.UUID | None = None,
    expected_to: uuid.UUID | None = None,
    related_person_matches_from: bool = False,
) -> RelevanceState | None:
    if expected_from is not None and ownership.oriented_from_person_id != expected_from:
        return RelevanceState.irrelevant
    if expected_to is not None and ownership.oriented_to_person_id != expected_to:
        return RelevanceState.irrelevant
    if item.related_person_id is not None:
        if related_person_matches_from:
            if item.related_person_id != ownership.oriented_from_person_id:
                return RelevanceState.irrelevant
        elif item.related_person_id != ownership.oriented_to_person_id:
            return RelevanceState.irrelevant
    derived_type = ownership.oriented_relationship_type
    if item.relationship_type != derived_type:
        return RelevanceState.indeterminate
    if (
        item.oriented_relationship_type is not None
        and item.oriented_relationship_type != derived_type
    ):
        return RelevanceState.indeterminate
    return None


def classify_fact_relevance(
    item: FactItem, request: RelevanceRequest
) -> RelevanceState:
    """Classify one fact item using only deterministic typed/scope signals."""
    if request.intent in (Intent.general_chat, Intent.unknown):
        # General chat and unknown turns have no personal-claim relevance
        # authority, regardless of a stray topic or typed fact allowlist.
        return RelevanceState.indeterminate
    rc = _effective_request_class(request)
    if rc in (
        RequestClass.general_chat,
        RequestClass.unknown,
        RequestClass.orientation,
    ):
        return RelevanceState.indeterminate
    if rc is RequestClass.general_person_facts and (
        request.intent is not Intent.fact_query
        or request.fact_topic is not FactTopic.general
    ):
        return RelevanceState.indeterminate
    if request.semantic_only:
        return RelevanceState.indeterminate
    subject_metadata_state = _required_subject_metadata_state(request)
    if subject_metadata_state is not None:
        return subject_metadata_state

    check = request.fact_continuation_check
    check_applies = check is not None and rc in (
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
    if rc is RequestClass.fact_continuation:
        carry_state = _carried_subject_state(request)
        if carry_state is not None:
            return carry_state
    elif rc in (RequestClass.person_overview, RequestClass.accepted_offer_person):
        gate = _overview_continuation_state(request, rc)
        if gate is not None:
            return gate

    if item.subject_person_id is None:
        return RelevanceState.indeterminate
    if rc in (
        RequestClass.direct_identification,
        RequestClass.relation_person,
        RequestClass.relationship_role,
        RequestClass.event_upcoming,
        RequestClass.media_metadata,
        RequestClass.memory_participant_activity,
        RequestClass.memory_recall,
        RequestClass.accepted_offer_memory,
        RequestClass.accepted_offer_no_data,
    ):
        return RelevanceState.irrelevant

    metadata_state = _fact_metadata_state(item)
    if metadata_state is not None:
        return metadata_state

    if rc is RequestClass.accepted_offer_fact:
        if check is None or check.status is not FactContinuationStatus.valid:
            return RelevanceState.indeterminate
        continuation_state = _fact_continuation_state(item, request, check)
        if continuation_state is not None:
            return continuation_state
        return RelevanceState.relevant

    if (
        check_applies
        and check is not None
        and check.status is FactContinuationStatus.valid
    ):
        continuation_state = _fact_continuation_state(item, request, check)
        if continuation_state is not None:
            return continuation_state

    if rc is RequestClass.related_fact:
        if (
            request.dialogue_subject_id is not None
            and request.claim_subject_id is not None
            and request.dialogue_subject_id != request.claim_subject_id
        ):
            return RelevanceState.indeterminate
        subject = request.claim_subject_id or request.dialogue_subject_id
        if subject is None:
            return RelevanceState.indeterminate
        if request.anchor_person_id is None or request.anchor_person_id == subject:
            return RelevanceState.indeterminate
        if item.subject_person_id != subject:
            return RelevanceState.irrelevant
    elif rc in (
        RequestClass.general_person_facts,
        RequestClass.fact_continuation,
        RequestClass.person_overview,
        RequestClass.accepted_offer_person,
    ):
        if rc is RequestClass.general_person_facts and (
            request.dialogue_subject_id is None
            or request.claim_subject_id is None
            or request.dialogue_subject_id != request.claim_subject_id
        ):
            return RelevanceState.indeterminate
        subject, consistent = _single_subject_state(request)
        if not consistent or subject is None:
            return RelevanceState.indeterminate
        if item.subject_person_id != subject:
            return RelevanceState.irrelevant
        if rc in (
            RequestClass.general_person_facts,
            RequestClass.person_overview,
            RequestClass.accepted_offer_person,
        ):
            if (
                rc is RequestClass.accepted_offer_person
                and item.entity_id in request.cited_source_ids
            ):
                return RelevanceState.irrelevant
            return RelevanceState.relevant
    elif (
        request.claim_subject_id is not None
        and item.subject_person_id != request.claim_subject_id
    ):
        # The fact belongs to another subject (or related_person_id was
        # mistaken for the owner): explicit cross-person mismatch.
        return RelevanceState.irrelevant

    if request.fact_topic is FactTopic.general:
        # The broad ``general`` family is not a precise relevance signal and
        # must win over plan ``fact_types`` outside the explicit general-fact
        # request class or a validated accepted-offer continuation.
        return RelevanceState.indeterminate
    if request.fact_types:
        if not item.fact_type:
            return RelevanceState.indeterminate
        if item.fact_type in request.fact_types:
            return RelevanceState.relevant
        return RelevanceState.irrelevant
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
    if request.semantic_only:
        return RelevanceState.indeterminate
    rc = _effective_request_class(request)
    if rc in (RequestClass.person_overview, RequestClass.accepted_offer_person) or (
        rc is RequestClass.direct_identification
        and request.subject_origin is SubjectOrigin.inherited
    ):
        gate = _overview_continuation_state(request, rc)
        if gate is not None:
            return gate
    if rc not in (
        None,
        RequestClass.direct_identification,
        RequestClass.person_overview,
        RequestClass.relation_person,
        RequestClass.relationship_role,
        RequestClass.related_fact,
        RequestClass.accepted_offer_person,
    ):
        return RelevanceState.irrelevant
    if rc is None:
        subject_metadata_state = _required_subject_metadata_state(request)
        if subject_metadata_state is not None:
            return subject_metadata_state
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    metadata_state = _relationship_metadata_state(item)
    if metadata_state is not None:
        return metadata_state
    oriented_type = ownership.oriented_relationship_type
    if (
        item.oriented_relationship_type is not None
        and item.oriented_relationship_type != oriented_type
    ):
        return RelevanceState.indeterminate
    if _relationship_type_value(oriented_type) == RelationshipType.other.value:
        return RelevanceState.irrelevant

    if rc in (
        RequestClass.direct_identification,
        RequestClass.person_overview,
        RequestClass.accepted_offer_person,
    ):
        subject, consistent = _single_subject_state(request)
        if not consistent or subject is None:
            return RelevanceState.indeterminate
        endpoint_state = _relationship_endpoint_state(
            item, ownership, expected_from=subject
        )
        if endpoint_state is not None:
            return endpoint_state
        if (
            request.relationship_types
            and _relationship_type_value(oriented_type)
            not in request.relationship_types
        ):
            return RelevanceState.irrelevant
        if (
            rc is RequestClass.accepted_offer_person
            and item.entity_id in request.cited_source_ids
        ):
            return RelevanceState.irrelevant
        return RelevanceState.relevant

    if rc is RequestClass.relation_person:
        if request.claim_subject_id is None:
            return RelevanceState.indeterminate
        anchors: list[uuid.UUID] = []
        if request.dialogue_subject_id is not None:
            anchors.append(request.dialogue_subject_id)
        if request.anchor_person_id is not None:
            anchors.append(request.anchor_person_id)
        if not anchors or len(set(anchors)) != 1:
            return RelevanceState.indeterminate
        anchor = anchors[0]
        target = request.claim_subject_id
        if target == anchor:
            return RelevanceState.indeterminate
        endpoint_state = _relationship_endpoint_state(
            item,
            ownership,
            expected_from=target,
            expected_to=anchor,
            related_person_matches_from=True,
        )
        if endpoint_state is not None:
            return endpoint_state
        if not request.relationship_types:
            return RelevanceState.indeterminate
        if _relationship_type_value(oriented_type) not in request.relationship_types:
            return RelevanceState.irrelevant
        return RelevanceState.relevant

    if rc is RequestClass.relationship_role:
        subject, consistent = _single_subject_state(request)
        if not consistent or subject is None:
            return RelevanceState.indeterminate
        endpoint_state = _relationship_endpoint_state(
            item, ownership, expected_from=subject
        )
        if endpoint_state is not None:
            return endpoint_state
        allowed_types = request.relationship_types or request.query_relationship_types
        if not allowed_types:
            return RelevanceState.indeterminate
        if _relationship_type_value(oriented_type) not in allowed_types:
            return RelevanceState.irrelevant
        return RelevanceState.relevant

    if rc is RequestClass.related_fact:
        if (
            request.dialogue_subject_id is not None
            and request.claim_subject_id is not None
            and request.dialogue_subject_id != request.claim_subject_id
        ):
            return RelevanceState.indeterminate
        target = request.claim_subject_id or request.dialogue_subject_id
        if target is None:
            return RelevanceState.indeterminate
        anchor = request.anchor_person_id
        if anchor is None or anchor == target:
            return RelevanceState.indeterminate
        endpoint_state = _relationship_endpoint_state(
            item, ownership, expected_from=target, expected_to=anchor
        )
        if endpoint_state is not None:
            return endpoint_state
        if not request.relationship_types:
            return RelevanceState.indeterminate
        if _relationship_type_value(oriented_type) not in request.relationship_types:
            return RelevanceState.irrelevant
        return RelevanceState.relevant

    # Legacy typed relationship request without an explicit request class.
    if (
        item.related_person_id is not None
        and item.related_person_id != ownership.oriented_to_person_id
    ):
        return RelevanceState.irrelevant
    if ownership.oriented_from_person_id != request.claim_subject_id:
        return RelevanceState.irrelevant
    if request.relationship_types:
        if _relationship_type_value(oriented_type) in request.relationship_types:
            return RelevanceState.relevant
        return RelevanceState.irrelevant
    return RelevanceState.indeterminate


def _memory_activity_participants_state(
    item: MemoryItem,
    anchor_id: uuid.UUID,
    allowed_roles: tuple[str, ...] | None,
) -> RelevanceState | None:
    if not allowed_roles:
        return RelevanceState.indeterminate
    if not any(participant.person_id == anchor_id for participant in item.participants):
        return RelevanceState.irrelevant
    if not any(
        participant.person_id != anchor_id
        and participant.role is not None
        and participant.role in allowed_roles
        for participant in item.participants
    ):
        return RelevanceState.irrelevant
    return None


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
    rc = _effective_request_class(request)
    if request.semantic_only:
        descriptor = request.memory_recall_descriptor
        if not (
            rc is RequestClass.memory_recall
            and isinstance(descriptor, MemoryRecallQueryDescriptor)
        ):
            return RelevanceState.indeterminate
    if rc is RequestClass.accepted_offer_person:
        gate = _overview_continuation_state(request, rc)
        if gate is not None:
            return gate
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    if rc in (RequestClass.person_overview, RequestClass.accepted_offer_person):
        subject, consistent = _single_subject_state(request)
        if not consistent or subject is None:
            return RelevanceState.indeterminate
        if not ownership.owns_claim(subject):
            return RelevanceState.irrelevant
        return RelevanceState.indeterminate
    if rc in (
        RequestClass.direct_identification,
        RequestClass.general_person_facts,
        RequestClass.topic_fact,
        RequestClass.relation_person,
        RequestClass.relationship_role,
        RequestClass.related_fact,
        RequestClass.event_upcoming,
        RequestClass.media_metadata,
        RequestClass.fact_continuation,
        RequestClass.accepted_offer_fact,
        RequestClass.accepted_offer_no_data,
        RequestClass.orientation,
        RequestClass.general_chat,
        RequestClass.unknown,
    ):
        return RelevanceState.irrelevant
    metadata_state = _memory_metadata_state(item)
    if metadata_state is not None:
        return metadata_state

    if rc is RequestClass.accepted_offer_memory:
        membership_state = _continuation_membership_state(item.entity_id, request)
        if membership_state is not None:
            return membership_state
        if request.claim_subject_id is not None and not ownership.owns_claim(
            request.claim_subject_id
        ):
            return RelevanceState.irrelevant
        if request.dialogue_subject_id is not None and not ownership.owns_claim(
            request.dialogue_subject_id
        ):
            return RelevanceState.irrelevant
        return RelevanceState.relevant

    if rc is RequestClass.memory_recall:
        descriptor = request.memory_recall_descriptor
        if descriptor is None:
            # Without a validated descriptor generic semantic recall remains
            # indeterminate, preserving the R3.2a fail-closed behavior.
            return RelevanceState.indeterminate
        if not isinstance(descriptor, MemoryRecallQueryDescriptor):
            return RelevanceState.indeterminate
        if (
            request.activity is not None
            or request.relational_pattern is not None
            or request.dialogue_subject_id is not None
            or request.claim_subject_id is not None
        ):
            return RelevanceState.indeterminate
        return evaluate_memory_recall_relevance(item, descriptor)

    activity = request.activity
    if rc is RequestClass.memory_participant_activity:
        if not activity or not activity_tokens(activity):
            return RelevanceState.indeterminate
        subject, consistent = _single_subject_state(request)
        if not consistent or subject is None:
            return RelevanceState.indeterminate
        participant_state = _memory_activity_participants_state(
            item, subject, request.allowed_roles
        )
        if participant_state is not None:
            return participant_state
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
    item: EventItem,
    request: RelevanceRequest,
    *,
    now: datetime | None = None,
) -> RelevanceState:
    """Classify one event item using approved upcoming-event metadata rules."""
    if request.semantic_only:
        return RelevanceState.indeterminate
    rc = _effective_request_class(request)
    if rc is RequestClass.event_upcoming and request.intent is not Intent.event_query:
        return RelevanceState.indeterminate
    if rc in (RequestClass.person_overview, RequestClass.accepted_offer_person):
        gate = _overview_continuation_state(request, rc)
        if gate is not None:
            return gate
        subject, consistent = _single_subject_state(request)
        if not consistent or subject is None:
            return RelevanceState.indeterminate
        ownership = item.contract_ownership()
        if ownership is not None and not ownership.owns_claim(subject):
            return RelevanceState.irrelevant
        return RelevanceState.indeterminate
    if rc is None:
        if request.intent is not Intent.event_query:
            return RelevanceState.indeterminate
    elif rc is not RequestClass.event_upcoming:
        return RelevanceState.irrelevant
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate
    if request.claim_subject_id is not None and not ownership.owns_claim(
        request.claim_subject_id
    ):
        return RelevanceState.irrelevant
    if request.dialogue_subject_id is not None and not ownership.owns_claim(
        request.dialogue_subject_id
    ):
        return RelevanceState.irrelevant
    subject, consistent = _single_subject_state(request)
    if not consistent or subject is None:
        return RelevanceState.indeterminate
    raw_status = item.status
    if raw_status is None:
        return RelevanceState.indeterminate
    try:
        event_status = (
            raw_status
            if isinstance(raw_status, EventStatus)
            else EventStatus(raw_status)
        )
    except (TypeError, ValueError):
        return RelevanceState.indeterminate
    if event_status.value not in _APPROVED_EVENT_STATUSES:
        return RelevanceState.irrelevant
    sensitivity = _sensitivity_state(item)
    if sensitivity is not None:
        return sensitivity
    provenance = _provenance_state(item)
    if provenance is not None:
        return provenance
    if rc not in (None, RequestClass.event_upcoming) or request.temporal_scope is None:
        return RelevanceState.indeterminate
    scope = request.temporal_scope
    if not scope.upcoming:
        return RelevanceState.indeterminate
    allowed_statuses = {_enum_value(status) for status in scope.allowed_statuses}
    if not allowed_statuses:
        return RelevanceState.indeterminate
    if event_status.value not in allowed_statuses:
        return RelevanceState.irrelevant
    if scope.timezone_name != APPROVED_EVENT_TIMEZONE:
        return RelevanceState.indeterminate
    now_value = now if now is not None else request.now
    if not _is_utc_datetime(now_value) or not _is_utc_datetime(item.start_at):
        return RelevanceState.indeterminate
    if item.start_at < now_value:
        return RelevanceState.irrelevant
    if scope.day_qualifier is not None:
        day_window = _utc_day_window(now_value, scope.day_qualifier)
        if day_window is None:
            return RelevanceState.indeterminate
        window_start, window_end = day_window
        if not (window_start <= item.start_at < window_end):
            return RelevanceState.irrelevant
    return RelevanceState.relevant


def _media_type_value(item: MediaItem) -> MediaType | None:
    raw = item.media_type
    if isinstance(raw, MediaType):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return MediaType(raw.strip().lower())
    except ValueError:
        return None


def classify_media_relevance(
    item: MediaItem, request: RelevanceRequest
) -> RelevanceState:
    """Classify one metadata-only media item.

    Media without ``MediaPerson`` ownership (including primary-media fallback
    rows) is excluded by the contract-ready projection and is indeterminate.
    """
    if request.semantic_only:
        return RelevanceState.indeterminate
    rc = _effective_request_class(request)
    scope = request.media_scope
    ownership = item.contract_ownership()
    if ownership is None:
        return RelevanceState.indeterminate

    if rc in (RequestClass.person_overview, RequestClass.accepted_offer_person):
        if (
            scope is not None
            and scope.kind is not MediaScopeKind.overview_primary_photo
        ):
            return RelevanceState.indeterminate
        mode = "overview"
    elif rc is RequestClass.media_metadata:
        if scope is None or scope.kind is not MediaScopeKind.explicit_metadata:
            return RelevanceState.indeterminate
        mode = "explicit"
    elif rc is None:
        if scope is None:
            return RelevanceState.indeterminate
        mode = (
            "explicit" if scope.kind is MediaScopeKind.explicit_metadata else "overview"
        )
    else:
        return RelevanceState.irrelevant

    if mode == "overview":
        gate = _overview_continuation_state(request, rc)
        if gate is not None:
            return gate
    subject, consistent = _single_subject_state(request)
    if not consistent or subject is None:
        return RelevanceState.indeterminate
    participant = next(
        (
            candidate
            for candidate in ownership.participants
            if candidate.person_id == subject
        ),
        None,
    )
    if participant is None:
        return RelevanceState.irrelevant
    sensitivity = _sensitivity_state(item)
    if sensitivity is not None:
        return sensitivity
    provenance = _provenance_state(item)
    if provenance is not None:
        return provenance
    media_type = _media_type_value(item)
    if media_type is None:
        return RelevanceState.indeterminate

    if mode == "explicit":
        if scope is None or scope.kind is not MediaScopeKind.explicit_metadata:
            return RelevanceState.indeterminate
        if media_type not in scope.media_types:
            return RelevanceState.irrelevant
        return RelevanceState.relevant

    # Overview mode only accepts the approved primary-photo scope. The
    # one-photo selection cap is enforced by the selectors below.
    if scope is not None and scope.kind is not MediaScopeKind.overview_primary_photo:
        return RelevanceState.indeterminate
    if media_type is not MediaType.photo:
        return RelevanceState.indeterminate
    if participant.is_primary is not True:
        return RelevanceState.indeterminate
    if (
        rc is RequestClass.accepted_offer_person
        and item.entity_id in request.cited_source_ids
    ):
        return RelevanceState.irrelevant
    return RelevanceState.relevant


def classify_item_relevance(
    item: Any,
    request: RelevanceRequest,
    *,
    now: datetime | None = None,
) -> RelevanceState:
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
        return classify_event_relevance(item, request, now=now)
    if isinstance(item, MediaItem):
        return classify_media_relevance(item, request)
    raise ValueError("unsupported evidence item type")


# Convenience aliases used by callers that refer to the classifier generically.
classify_relevance = classify_item_relevance
classify_evidence_relevance = classify_item_relevance


def _select_relationship_tier(
    relationships: Iterable[RelationshipItem],
) -> tuple[RelationshipItem, ...]:
    relevant = tuple(relationships)
    verified = tuple(
        item for item in relevant if item.epistemic is EpistemicKind.verified_fact
    )
    if verified:
        return verified
    return tuple(
        item for item in relevant if item.epistemic is EpistemicKind.probable_fact
    )


def select_direct_identification_relationships(
    relationships: Iterable[RelationshipItem],
    request: RelevanceRequest,
) -> tuple[RelationshipItem, ...]:
    """Select the verified tier, else the probable tier, of identity relations."""
    if not isinstance(request, RelevanceRequest):
        raise TypeError("request must be a RelevanceRequest")
    candidates: list[RelationshipItem] = []
    for item in relationships:
        if not isinstance(item, RelationshipItem):
            raise TypeError("relationships must contain RelationshipItem values")
        if classify_relationship_relevance(item, request) is RelevanceState.relevant:
            candidates.append(item)
    return _select_relationship_tier(candidates)


def select_overview_evidence(
    items: Iterable[Any],
    request: RelevanceRequest,
) -> tuple[Any, ...]:
    """Select the first non-empty overview tier from already-available items.

    Tier order is identity relationships (verified tier, else probable tier),
    subject-owned facts, one primary photo, then the empty subject-only tier.
    Memories and events are never selected by overview.
    """
    if not isinstance(request, RelevanceRequest):
        raise TypeError("request must be a RelevanceRequest")
    evidence = tuple(items)
    relationships = [
        item
        for item in evidence
        if isinstance(item, RelationshipItem)
        and classify_relationship_relevance(item, request) is RelevanceState.relevant
    ]
    selected_relationships = _select_relationship_tier(relationships)
    if selected_relationships:
        return selected_relationships
    facts = tuple(
        item
        for item in evidence
        if isinstance(item, FactItem)
        and classify_fact_relevance(item, request) is RelevanceState.relevant
    )
    if facts:
        return facts
    media = [
        item
        for item in evidence
        if isinstance(item, MediaItem)
        and classify_media_relevance(item, request) is RelevanceState.relevant
    ]
    if media:
        return (media[0],)
    return ()


def select_event_evidence(
    events: Iterable[EventItem],
    request: RelevanceRequest,
    *,
    now: datetime | None = None,
) -> tuple[EventItem, ...]:
    """Select relevant upcoming events using already-available metadata."""
    if not isinstance(request, RelevanceRequest):
        raise TypeError("request must be a RelevanceRequest")
    selected: list[EventItem] = []
    for item in events:
        if not isinstance(item, EventItem):
            raise TypeError("events must contain EventItem values")
        if classify_event_relevance(item, request, now=now) is RelevanceState.relevant:
            selected.append(item)
    return tuple(selected)


def select_media_evidence(
    media: Iterable[MediaItem],
    request: RelevanceRequest,
) -> tuple[MediaItem, ...]:
    """Select relevant media; overview selection is capped at one primary photo."""
    if not isinstance(request, RelevanceRequest):
        raise TypeError("request must be a RelevanceRequest")
    selected: list[MediaItem] = []
    for item in media:
        if not isinstance(item, MediaItem):
            raise TypeError("media must contain MediaItem values")
        if classify_media_relevance(item, request) is RelevanceState.relevant:
            selected.append(item)
    rc = _effective_request_class(request)
    scope = request.media_scope
    overview_limited = rc in (
        RequestClass.person_overview,
        RequestClass.accepted_offer_person,
    ) or (scope is not None and scope.kind is MediaScopeKind.overview_primary_photo)
    if overview_limited:
        return tuple(selected[:1])
    return tuple(selected)


def _select_related_fact_evidence(
    evidence: tuple[Any, ...],
    request: RelevanceRequest,
) -> tuple[Any, ...]:
    """Select a related_fact fact only with a separately supplied relevant hop."""
    has_relevant_hop = any(
        isinstance(item, RelationshipItem)
        and classify_relationship_relevance(item, request) is RelevanceState.relevant
        for item in evidence
    )
    if not has_relevant_hop:
        return ()
    selected: list[Any] = []
    for item in evidence:
        if (
            isinstance(item, RelationshipItem)
            and classify_relationship_relevance(item, request)
            is RelevanceState.relevant
        ) or (
            isinstance(item, FactItem)
            and classify_fact_relevance(item, request) is RelevanceState.relevant
        ):
            selected.append(item)
    return tuple(selected)


def select_relevant_evidence(
    items: Iterable[Any],
    request: RelevanceRequest,
    *,
    now: datetime | None = None,
) -> tuple[Any, ...]:
    """Pure class-aware selection over already-available candidate evidence."""
    if not isinstance(request, RelevanceRequest):
        raise TypeError("request must be a RelevanceRequest")
    evidence = tuple(items)
    rc = _effective_request_class(request)
    if rc in (RequestClass.person_overview, RequestClass.accepted_offer_person):
        return select_overview_evidence(evidence, request)
    if rc is RequestClass.direct_identification:
        return select_direct_identification_relationships(
            [item for item in evidence if isinstance(item, RelationshipItem)],
            request,
        )
    if rc is RequestClass.related_fact:
        return _select_related_fact_evidence(evidence, request)
    if rc is RequestClass.memory_recall:
        relevant = [
            item
            for item in evidence
            if classify_item_relevance(item, request, now=now)
            is RelevanceState.relevant
        ]
        if len(relevant) != 1 or not isinstance(relevant[0], MemoryItem):
            return ()
        return (relevant[0],)
    return tuple(
        item
        for item in evidence
        if classify_item_relevance(item, request, now=now) is RelevanceState.relevant
    )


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
    "select_direct_identification_relationships",
    "select_event_evidence",
    "select_media_evidence",
    "select_overview_evidence",
    "select_relevant_evidence",
]
