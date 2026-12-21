"""Isolated pure AnswerContract construction (R3.3a).

This module implements only the code-only construction boundary for the
approved R2.1 answer contract. It is pure and synchronous: it performs no
database access, no retrieval, no persistence, no provider/model call and no
rendering. It reuses the existing immutable contract/evidence/copy types,
the productive admission/authorized scope gates, the deterministic three-state
relevance classifiers/selectors and the additive request descriptor fields
already carried by ``AnswerContext``.

Construction fails closed. A caller must supply a real, productive
``EvidenceAdmission`` (never a UUID, context, boolean or ambient default) and
the original record for every candidate context item. Only evidence that is
simultaneously admitted by the existing admission policy, backed by authorized
original person/ownership records, provenance-complete, status/confidence/
sensitivity valid and classified ``relevant`` by the existing relevance rules
may enter grounded units. Everything else is excluded from units, dependencies
and sources.

``AnswerContractBuilder`` is intentionally not wired into
``ConversationService`` or any product flow by R3.3a. Product activation is a
separate authorized slice. ``related_fact`` evidence grounds target-owned fact
units plus the exact admitted/authorized/relevant relationship hop as a
nonverbal R3.1b identification dependency; the hop is never a claimable unit or
invented source claim.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from app.domain.answer_contract import (
    AbstainCopyVariant,
    AnswerContract,
    AnswerContractError,
    AnswerDecision,
    AnswerReason,
    ClarificationCandidate,
    ClarificationCopyVariant,
    ContinuityPolicy,
    ContractCopyInputs,
    EventDisplay,
    EventOwnership,
    EvidenceKind,
    EvidenceOrigin,
    EvidenceUnit,
    ExpressionMode,
    FactDisplay,
    FactOwnership,
    FollowUpTopic,
    MediaDisplay,
    MediaOwnership,
    MediaParticipant,
    MemoryDisplay,
    MemoryOwnership,
    ParticipantRole,
    PersonDisplay,
    Provenance,
    QueryCopyClass,
    RelatedFactIdentificationPlan,
    RelationalIdentificationDependency,
    RelationalLinguisticArticle,
    RelationalLinguisticLexeme,
    RelationalLinguisticPresentation,
    RelationshipDisplay,
    RelationshipLabelCode,
    RelationshipOwnership,
    RelationshipRoleCode,
    RelevanceAudit,
    RelevanceState,
    SensitiveCopyVariant,
    SensitivityOutcome,
    SocialCopyVariant,
    UnitSensitivity,
    UntrustedClarificationCopy,
    derive_dependencies,
)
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
    SourceType,
)
from app.domain.provisional_referent import ProvisionalReferent
from app.policies.trust import (
    epistemic_kind_for_fact,
    epistemic_kind_for_relationship,
    is_answerable_fact_status,
    is_answerable_relationship_status,
)
from app.relational.retriever import AuthorizedScope
from app.retrieval.context_builder import (
    AnswerContext,
    EventItem,
    FactItem,
    MediaItem,
    MemoryItem,
    RelationshipItem,
)
from app.retrieval.entity_resolver import ResolutionKind
from app.retrieval.intent_router import FOLLOW_UP_TOPIC_LABELS
from app.retrieval.query_descriptor import (
    FactContinuationStatus,
    MemoryRecallQueryDescriptor,
    RequestClass,
    SubjectOrigin,
    _freeze_unique_strings,
)
from app.retrieval.relational_plan import (
    RelationalPattern,
    parse_relational_plan,
)
from app.retrieval.relevance import (
    RelevanceRequest,
    _effective_request_class,
    classify_item_relevance,
    select_relevant_evidence,
)
from app.services.admission import EvidenceAdmission

EvidenceItem = RelationshipItem | FactItem | MemoryItem | EventItem | MediaItem


class AnswerContractBuilderError(ValueError):
    """Raised when the builder input cannot satisfy the R3.3a gate."""


@dataclass(frozen=True, slots=True)
class ContractEvidenceRecord:
    """Pairs a context evidence item with its original stored record."""

    item: EvidenceItem
    record: Any
    origin: EvidenceOrigin = EvidenceOrigin.stored_record

    def __post_init__(self) -> None:
        if not isinstance(
            self.item,
            RelationshipItem | FactItem | MemoryItem | EventItem | MediaItem,
        ):
            raise TypeError("item must be a supported AnswerContext evidence item")
        if self.record is None:
            raise ValueError("record is required for evidence admission")
        if not isinstance(self.origin, EvidenceOrigin):
            object.__setattr__(self, "origin", EvidenceOrigin(self.origin))


@dataclass(frozen=True, slots=True)
class AnswerContractBuildInput:
    """Complete, immutable input for one pure contract construction."""

    context: AnswerContext
    admission: EvidenceAdmission
    evidence: tuple[ContractEvidenceRecord, ...] = ()
    people: tuple[Any, ...] = ()
    social_reason: AnswerReason | None = None
    social_variant: SocialCopyVariant | None = None
    sensitive_variant: SensitiveCopyVariant | None = None
    abstain_variant: AbstainCopyVariant | None = None
    abstain_reason: AnswerReason | None = None
    clarification_variant: ClarificationCopyVariant | None = None
    identity_conflict: bool = False
    missing_subject: bool = False
    unintelligible_input: bool = False
    follow_up_topic: FollowUpTopic | None = None
    relationship_role: RelationshipRoleCode | None = None
    authorized_positive_topics: tuple[str, ...] = ()
    selected_positive_topic: str | None = None
    topic_suggestion_variant: int | None = None
    expression_allowed: tuple[ExpressionMode, ...] = (ExpressionMode.deterministic,)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "evidence", _freeze_sequence(self.evidence, "evidence")
        )
        object.__setattr__(self, "people", _freeze_sequence(self.people, "people"))
        object.__setattr__(
            self,
            "authorized_positive_topics",
            _freeze_sequence(
                self.authorized_positive_topics, "authorized_positive_topics"
            ),
        )
        object.__setattr__(
            self,
            "expression_allowed",
            _freeze_sequence(self.expression_allowed, "expression_allowed"),
        )
        if self.social_reason is not None:
            object.__setattr__(
                self,
                "social_reason",
                _coerce_enum(AnswerReason, self.social_reason, "social_reason"),
            )
        if self.abstain_reason is not None:
            object.__setattr__(
                self,
                "abstain_reason",
                _coerce_enum(AnswerReason, self.abstain_reason, "abstain_reason"),
            )
        for field_name, enum_type in (
            ("social_variant", SocialCopyVariant),
            ("sensitive_variant", SensitiveCopyVariant),
            ("abstain_variant", AbstainCopyVariant),
            ("clarification_variant", ClarificationCopyVariant),
            ("follow_up_topic", FollowUpTopic),
            ("relationship_role", RelationshipRoleCode),
        ):
            value = getattr(self, field_name)
            if value is not None:
                object.__setattr__(
                    self, field_name, _coerce_enum(enum_type, value, field_name)
                )
        for field_name in (
            "identity_conflict",
            "missing_subject",
            "unintelligible_input",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, bool):
                raise TypeError(f"{field_name} must be a boolean")
        if self.selected_positive_topic is not None and not isinstance(
            self.selected_positive_topic, str
        ):
            raise TypeError("selected_positive_topic must be a string or None")
        for topic in self.authorized_positive_topics:
            if not isinstance(topic, str) or not topic.strip():
                raise ValueError("authorized_positive_topics entries must be strings")


def _freeze_sequence(value: Any, field_name: str) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, bytearray, Mapping)):
        raise TypeError(f"{field_name} must be an immutable sequence")
    if isinstance(value, tuple):
        return value
    try:
        return tuple(value)
    except TypeError as exc:
        raise TypeError(f"{field_name} must be an immutable sequence") from exc


def _coerce_enum(enum_type: type[Enum], value: Any, field_name: str) -> Any:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise AnswerContractBuilderError(
            f"{field_name} must be a closed {enum_type.__name__} value"
        ) from exc


def _enum_value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _is_utc_datetime(value: Any) -> bool:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return False
    offset = value.utcoffset()
    return offset is not None and offset == timedelta(0)


def _normalize_source_type(value: Any) -> str | None:
    if value is None:
        return None
    return str(_enum_value(value))


def _normalize_label(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _item_kind(item: EvidenceItem) -> EvidenceKind:
    if isinstance(item, RelationshipItem):
        return EvidenceKind.relationship
    if isinstance(item, FactItem):
        return EvidenceKind.fact
    if isinstance(item, MemoryItem):
        return EvidenceKind.memory
    if isinstance(item, EventItem):
        return EvidenceKind.event
    if isinstance(item, MediaItem):
        return EvidenceKind.media
    raise AnswerContractBuilderError("unsupported evidence item type")


def _item_key(item: EvidenceItem) -> tuple[EvidenceKind, uuid.UUID]:
    return (_item_kind(item), item.entity_id)


@dataclass(frozen=True, slots=True)
class _Invalid:
    kind: EvidenceKind
    entity_id: uuid.UUID
    state: RelevanceState
    reason: str
    admission_denied: bool = False


@dataclass(frozen=True, slots=True)
class _Checked:
    item: EvidenceItem
    kind: EvidenceKind
    ownership: Any
    epistemic: EpistemicKind
    status: Any
    provenance: Provenance
    sensitivity: UnitSensitivity
    claim_text: str
    display: Any


@dataclass(frozen=True, slots=True)
class _MemoryProjectionPolicy:
    """Validation inputs for the copy-only memory participant projection."""

    enabled: bool
    anchor_person_id: uuid.UUID | None
    allowed_roles: frozenset[str]


@dataclass(frozen=True, slots=True)
class _ExcludedAudit:
    kind: EvidenceKind
    entity_id: uuid.UUID
    state: RelevanceState
    reason: str


def _index_people(people: Sequence[Any]) -> dict[uuid.UUID, Any]:
    indexed: dict[uuid.UUID, Any] = {}
    for record in people:
        person_id = getattr(record, "id", None)
        if not isinstance(person_id, uuid.UUID):
            continue
        if person_id in indexed:
            raise AnswerContractBuilderError(
                "people must not repeat an original person record"
            )
        display_name = getattr(record, "display_name", None)
        if not isinstance(display_name, str) or not display_name.strip():
            continue
        indexed[person_id] = record
    return indexed


def _index_evidence(
    evidence: Sequence[ContractEvidenceRecord],
) -> dict[tuple[EvidenceKind, uuid.UUID], ContractEvidenceRecord]:
    indexed: dict[tuple[EvidenceKind, uuid.UUID], ContractEvidenceRecord] = {}
    for entry in evidence:
        if not isinstance(entry, ContractEvidenceRecord):
            raise AnswerContractBuilderError(
                "evidence entries must be ContractEvidenceRecord values"
            )
        key = _item_key(entry.item)
        if key in indexed:
            raise AnswerContractBuilderError(
                "evidence must not repeat the same original record"
            )
        indexed[key] = entry
    return indexed


def _authorized_display(
    person_id: Any,
    people: Mapping[uuid.UUID, Any],
    admission: EvidenceAdmission,
) -> PersonDisplay | None:
    if not isinstance(person_id, uuid.UUID):
        return None
    record = people.get(person_id)
    if record is None:
        return None
    if not admission.person_authorized(person_id):
        return None
    display_name = getattr(record, "display_name", None)
    if not isinstance(display_name, str) or not display_name.strip():
        return None
    try:
        return PersonDisplay(person_id, display_name)
    except AnswerContractError:
        return None


def _validate_provenance(
    item: EvidenceItem, record: Any
) -> tuple[Provenance | None, str | None]:
    source_id = getattr(record, "source_id", None)
    source = getattr(record, "source", None)
    if not isinstance(source_id, uuid.UUID):
        return None, "missing_provenance"
    if source is None or getattr(source, "id", None) != source_id:
        return None, "missing_provenance"
    if item.source_id != source_id:
        return None, "metadata_mismatch"
    source_type = _normalize_source_type(getattr(source, "source_type", None))
    if source_type != item.source_type:
        return None, "metadata_mismatch"
    label = _normalize_label(getattr(source, "description", None))
    if label != item.source_label:
        return None, "metadata_mismatch"
    if source_type is None:
        return None, "missing_provenance"
    try:
        provenance = Provenance(
            source_id=source_id,
            source_type=SourceType(source_type),
            label=label,
        )
    except (ValueError, AnswerContractError):
        return None, "invalid_provenance"
    return provenance, None


def _validate_sensitivity(
    item: EvidenceItem, record: Any
) -> tuple[UnitSensitivity | None, str | None]:
    level = getattr(record, "sensitivity_level", None)
    if level is None:
        return None, "missing_sensitivity"
    if not isinstance(level, SensitivityLevel):
        try:
            level = SensitivityLevel(level)
        except (TypeError, ValueError):
            return None, "invalid_sensitivity"
    if item.sensitivity_level != level:
        return None, "metadata_mismatch"
    if level is not SensitivityLevel.low:
        return None, "sensitivity_blocked"
    try:
        return UnitSensitivity(level=level, admitted=True, redacted=False), None
    except AnswerContractError:
        return None, "sensitivity_blocked"


def _stored_fact_claim_text(record: Any) -> str | None:
    """Reconstruct the original stored Fact claim text exactly.

    Mirrors ``ContextBuilder._fact_text`` over the original stored values so a
    context ``FactItem.text`` can never supply unverified or tampered prose.
    """
    value_text = getattr(record, "value_text", None)
    place_text = getattr(record, "place_text", None)
    fact_type = getattr(record, "fact_type", None)
    parts = [part for part in (value_text, place_text) if part]
    if parts:
        if any(not isinstance(part, str) for part in parts):
            return None
        return "; ".join(parts)
    if not isinstance(fact_type, str) or not fact_type.strip():
        return None
    return f"({fact_type})"


def _validate_fact_epistemic(
    item: FactItem,
    record: Any,
    request_class: RequestClass | None,
) -> tuple[FactStatus | None, EpistemicKind | None, str | None]:
    raw_status = getattr(record, "status", None)
    try:
        status = (
            raw_status if isinstance(raw_status, FactStatus) else FactStatus(raw_status)
        )
    except (TypeError, ValueError):
        return None, None, "invalid_status"
    if str(_enum_value(item.status)) != status.value:
        return None, None, "metadata_mismatch"
    if not is_answerable_fact_status(status):
        return None, None, "status_withheld"
    try:
        item_epistemic = (
            item.epistemic
            if isinstance(item.epistemic, EpistemicKind)
            else EpistemicKind(item.epistemic)
        )
    except (TypeError, ValueError):
        return None, None, "invalid_epistemic"
    try:
        expected = epistemic_kind_for_fact(status)
    except ValueError:
        return None, None, "status_withheld"
    if item_epistemic is expected:
        return status, expected, None
    # Context construction may carry the production path-downgraded item for a
    # verified stored fact in a related_fact request. Exact correlation with the
    # selected hop is enforced later; this is never an epistemic upgrade.
    if (
        expected is EpistemicKind.verified_fact
        and item_epistemic is EpistemicKind.probable_fact
        and request_class is RequestClass.related_fact
    ):
        return status, EpistemicKind.probable_fact, None
    return None, None, "epistemic_mismatch"


def _validate_relationship_epistemic(
    item: RelationshipItem,
    record: Any,
) -> tuple[RelationshipStatus | None, EpistemicKind | None, str | None]:
    raw_status = getattr(record, "status", None)
    try:
        status = (
            raw_status
            if isinstance(raw_status, RelationshipStatus)
            else RelationshipStatus(raw_status)
        )
    except (TypeError, ValueError):
        return None, None, "invalid_status"
    if str(_enum_value(item.status)) != status.value:
        return None, None, "metadata_mismatch"
    if not is_answerable_relationship_status(status):
        return None, None, "status_withheld"
    try:
        expected = epistemic_kind_for_relationship(status)
    except ValueError:
        return None, None, "status_withheld"
    # Context evidence can never downgrade or upgrade the stored relationship
    # hop; related_fact correlation derives fact certainty from this exact hop.
    if item.epistemic is expected:
        return status, expected, None
    return None, None, "epistemic_mismatch"


def _related_fact_effective_fact_epistemic(
    *,
    stored_status: FactStatus,
    selected_hop_epistemics: Sequence[EpistemicKind],
    item_epistemic: EpistemicKind,
) -> EpistemicKind:
    """Derive related_fact fact certainty strictly from the selected hop(s).

    A probable selected hop deterministically downgrades a verified stored fact
    to ``probable_fact`` (the stored ``verified`` status is preserved, matching
    the existing production path). Verified hops preserve ``verified_fact`` and
    a caller/context-only probable downgrade is ignored. A stored probable fact
    can never be upgraded. Missing selected hops fail closed.
    """
    if stored_status is FactStatus.probable:
        if item_epistemic is not EpistemicKind.probable_fact:
            raise AnswerContractBuilderError(
                "a probable fact cannot be upgraded to verified_fact"
            )
        return EpistemicKind.probable_fact
    if stored_status is not FactStatus.verified:
        raise AnswerContractBuilderError(
            "unanswerable fact status cannot be correlated to related_fact"
        )
    if item_epistemic not in (
        EpistemicKind.verified_fact,
        EpistemicKind.probable_fact,
    ):
        raise AnswerContractBuilderError(
            "related_fact fact requires verified/probable epistemology"
        )
    hop_epistemics = tuple(selected_hop_epistemics)
    if not hop_epistemics:
        raise AnswerContractBuilderError(
            "related_fact requires a selected relationship hop"
        )
    if any(
        hop not in (EpistemicKind.verified_fact, EpistemicKind.probable_fact)
        for hop in hop_epistemics
    ):
        raise AnswerContractBuilderError(
            "related_fact relationship hop requires verified/probable epistemology"
        )
    if any(hop is EpistemicKind.probable_fact for hop in hop_epistemics):
        return EpistemicKind.probable_fact
    # Verified hop: context-only downgrade is never authoritative.
    return EpistemicKind.verified_fact


def _correlate_related_fact_checkeds(
    selected: Sequence[_Checked],
) -> tuple[_Checked, ...]:
    """Return selected entries with fact certainty correlated to selected hops."""
    hop_epistemics = tuple(
        entry.epistemic for entry in selected if entry.kind is EvidenceKind.relationship
    )
    if not hop_epistemics:
        return tuple(selected)
    correlated: list[_Checked] = []
    for entry in selected:
        if entry.kind is not EvidenceKind.fact:
            correlated.append(entry)
            continue
        effective = _related_fact_effective_fact_epistemic(
            stored_status=entry.status,
            selected_hop_epistemics=hop_epistemics,
            item_epistemic=entry.epistemic,
        )
        correlated.append(replace(entry, epistemic=effective))
    return tuple(correlated)


def _related_fact_plan_from_context(
    context: AnswerContext,
    *,
    anchor_person_id: uuid.UUID | None,
    target_person_id: uuid.UUID | None,
) -> RelatedFactIdentificationPlan | None:
    """Build the exact related_fact identification plan from context metadata.

    Only closed oriented target relationship types from the request descriptor
    are accepted. Missing, invalid, empty, repeated or ``other`` types fail
    closed instead of widening the plan.
    """
    if (
        not isinstance(anchor_person_id, uuid.UUID)
        or not isinstance(target_person_id, uuid.UUID)
        or anchor_person_id == target_person_id
    ):
        return None
    if not context.relationship_types:
        return None
    relationship_types: list[RelationshipType] = []
    seen: set[RelationshipType] = set()
    for raw_type in context.relationship_types:
        try:
            relationship_type = (
                raw_type
                if isinstance(raw_type, RelationshipType)
                else RelationshipType(raw_type)
            )
        except (TypeError, ValueError):
            return None
        if relationship_type is RelationshipType.other or relationship_type in seen:
            return None
        seen.add(relationship_type)
        relationship_types.append(relationship_type)
    try:
        return RelatedFactIdentificationPlan(
            anchor_person_id=anchor_person_id,
            target_person_id=target_person_id,
            relationship_types=tuple(relationship_types),
        )
    except AnswerContractError:
        return None


def _make_related_fact_identification_dependency(
    hop: _Checked,
    *,
    plan: RelatedFactIdentificationPlan,
    dependent_unit_ids: Sequence[uuid.UUID],
) -> RelationalIdentificationDependency | None:
    """Build one nonverbal identification dependency from the exact hop."""
    if hop.kind is not EvidenceKind.relationship:
        return None
    ownership = hop.ownership
    if not isinstance(ownership, RelationshipOwnership):
        return None
    if ownership.oriented_from_person_id != plan.target_person_id:
        return None
    if ownership.oriented_to_person_id != plan.anchor_person_id:
        return None
    if {ownership.person_a_id, ownership.person_b_id} != {
        plan.target_person_id,
        plan.anchor_person_id,
    }:
        return None
    oriented_type = ownership.oriented_relationship_type
    if (
        oriented_type is RelationshipType.other
        or oriented_type not in plan.relationship_types
    ):
        return None
    pointer = getattr(hop.item, "related_person_id", None)
    if pointer is not None and pointer != ownership.oriented_to_person_id:
        return None
    unit_ids = tuple(dependent_unit_ids)
    if not unit_ids:
        return None
    try:
        return RelationalIdentificationDependency(
            entity_id=hop.item.entity_id,
            ownership=ownership,
            status=hop.status,
            epistemic=hop.epistemic,
            provenance=hop.provenance,
            sensitivity=hop.sensitivity,
            plan=plan,
            dependent_unit_ids=unit_ids,
            authorized=True,
            relevance=RelevanceState.relevant,
        )
    except AnswerContractError:
        return None


def _validate_common_participants(
    item: MemoryItem | EventItem | MediaItem,
    record: Any,
) -> tuple[tuple[Any, ...] | None, str | None]:
    raw_people = list(getattr(record, "people", ()) or ())
    if not raw_people:
        return None, "missing_ownership"
    try:
        if isinstance(item, MediaItem):
            participants = tuple(
                MediaParticipant(
                    person_id=getattr(person, "person_id", None),
                    is_primary=bool(getattr(person, "is_primary", False)),
                )
                for person in raw_people
            )
        else:
            participants = tuple(
                ParticipantRole(
                    person_id=getattr(person, "person_id", None),
                    role=(person.role if getattr(person, "role", None) else None),
                )
                for person in raw_people
            )
    except (TypeError, ValueError, AnswerContractError):
        return None, "metadata_mismatch"
    if participants != item.participants:
        return None, "metadata_mismatch"
    return participants, None


def _validated_verbalizable_participants(
    item: MemoryItem,
    *,
    participants: tuple[ParticipantRole, ...],
    people: Mapping[uuid.UUID, Any],
    admission: EvidenceAdmission,
    policy: _MemoryProjectionPolicy | None,
) -> tuple[PersonDisplay, ...]:
    """Validate the copy-only per-memory verbalizable participant projection.

    Every projected person must be an original participant of this exact
    memory, effectively authorized, carry a non-null role in the effective
    allowed roles, be distinct from the dialogue-subject anchor, and match the
    trusted authorized display record. Invalid entries are omitted (fail
    closed); projection validation never changes ownership, roles, confidence,
    provenance, dependencies or sources.
    """
    if (
        policy is None
        or not policy.enabled
        or policy.anchor_person_id is None
        or not item.verbalizable_participants
    ):
        return ()
    roles_by_id = {
        participant.person_id: participant.role for participant in participants
    }
    validated: list[PersonDisplay] = []
    seen: set[uuid.UUID] = set()
    for projected in item.verbalizable_participants:
        if not isinstance(projected, PersonDisplay):
            continue
        person_id = projected.person_id
        if person_id in seen or person_id == policy.anchor_person_id:
            continue
        role = roles_by_id.get(person_id)
        if (
            not isinstance(role, str)
            or not role.strip()
            or role not in policy.allowed_roles
        ):
            continue
        display = _authorized_display(person_id, people, admission)
        if display is None or display != projected:
            continue
        seen.add(person_id)
        validated.append(projected)
    return tuple(validated)


def _record_person_ids(record: Any, kind: EvidenceKind) -> tuple[Any, ...]:
    if kind is EvidenceKind.fact:
        return (
            getattr(record, "subject_person_id", None),
            getattr(record, "related_person_id", None),
        )
    if kind is EvidenceKind.relationship:
        return (
            getattr(record, "person_a_id", None),
            getattr(record, "person_b_id", None),
        )
    return tuple(
        getattr(person, "person_id", None)
        for person in (getattr(record, "people", ()) or ())
    )


def _admission_denied_invalid(
    item: EvidenceItem,
    record: Any,
    kind: EvidenceKind,
    people: Mapping[uuid.UUID, Any],
    admission: EvidenceAdmission,
    request_class: RequestClass | None,
    projection_policy: _MemoryProjectionPolicy | None = None,
) -> _Invalid:
    entity_id = item.entity_id
    source = getattr(record, "source", None)
    source_person_id = getattr(source, "person_id", None)
    if isinstance(source_person_id, uuid.UUID) and not admission.person_authorized(
        source_person_id
    ):
        return _Invalid(
            kind,
            entity_id,
            RelevanceState.irrelevant,
            "admission_denied",
            admission_denied=True,
        )
    person_ids = [
        person_id
        for person_id in _record_person_ids(record, kind)
        if person_id is not None
    ]
    if any(
        not isinstance(person_id, uuid.UUID)
        or not admission.person_authorized(person_id)
        for person_id in person_ids
    ):
        return _Invalid(
            kind,
            entity_id,
            RelevanceState.irrelevant,
            "admission_denied",
            admission_denied=True,
        )
    detail = _validate_record_details(
        item,
        record,
        kind,
        people,
        admission,
        request_class,
        projection_policy=projection_policy,
    )
    if isinstance(detail, _Invalid):
        return detail
    if kind is EvidenceKind.fact:
        raw_status = getattr(record, "status", None)
        if not is_answerable_fact_status(raw_status):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "status_withheld"
            )
        fact_type = getattr(record, "fact_type", None)
        if fact_type is None or str(fact_type).strip().lower() == "other":
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "unsupported_fact_type"
            )
    elif kind is EvidenceKind.relationship:
        raw_status = getattr(record, "status", None)
        if not is_answerable_relationship_status(raw_status):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "status_withheld"
            )
        relationship_type = getattr(record, "relationship_type", None)
        if str(_enum_value(relationship_type)) == RelationshipType.other.value:
            return _Invalid(
                kind,
                entity_id,
                RelevanceState.irrelevant,
                "unsupported_relationship_type",
            )
    elif kind is EvidenceKind.memory:
        raw_status = getattr(record, "memory_status", None)
        status_value = _enum_value(raw_status)
        if status_value not in (
            MemoryStatus.consolidated.value,
            MemoryStatus.recurring.value,
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "status_withheld"
            )
        allowed_roles = admission.scope.allowed_roles or frozenset()
        if any(
            getattr(person, "role", None) is not None
            and getattr(person, "role", None) not in allowed_roles
            for person in (getattr(record, "people", ()) or ())
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "role_not_authorized"
            )
    elif kind is EvidenceKind.event:
        raw_status = getattr(record, "status", None)
        status_value = _enum_value(raw_status)
        if status_value not in (
            EventStatus.planned.value,
            EventStatus.confirmed.value,
            EventStatus.completed.value,
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "status_withheld"
            )
        allowed_roles = admission.scope.allowed_roles or frozenset()
        if any(
            not isinstance(getattr(person, "role", None), str)
            or getattr(person, "role", None) not in allowed_roles
            for person in (getattr(record, "people", ()) or ())
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "role_not_authorized"
            )
    else:
        if not (getattr(record, "people", ()) or ()):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "missing_ownership"
            )
    return _Invalid(
        kind,
        entity_id,
        RelevanceState.irrelevant,
        "admission_denied",
        admission_denied=True,
    )


def _validate_evidence_entry(
    item: EvidenceItem,
    entry: ContractEvidenceRecord,
    admission: EvidenceAdmission,
    people: Mapping[uuid.UUID, Any],
    request_class: RequestClass | None,
    projection_policy: _MemoryProjectionPolicy | None = None,
) -> _Checked | _Invalid:
    kind = _item_kind(item)
    entity_id = item.entity_id
    if entry.item != item:
        return _Invalid(
            kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
        )
    if entry.origin not in (
        EvidenceOrigin.stored_record,
        EvidenceOrigin.stored_dependency,
    ):
        return _Invalid(kind, entity_id, RelevanceState.irrelevant, "untrusted_origin")

    record = entry.record
    try:
        if kind is EvidenceKind.fact:
            admitted = admission.admit_fact(record)
        elif kind is EvidenceKind.relationship:
            admitted = admission.admit_relationship(record)
        elif kind is EvidenceKind.memory:
            admitted = admission.admit_memory(record)
        elif kind is EvidenceKind.event:
            admitted = admission.admit_event(record)
        else:
            admitted = admission.admit_media(record)
    except (AttributeError, TypeError, ValueError, KeyError, AnswerContractError):
        return _Invalid(
            kind,
            entity_id,
            RelevanceState.indeterminate,
            "invalid_evidence_record",
        )
    if not admitted:
        return _admission_denied_invalid(
            item,
            record,
            kind,
            people,
            admission,
            request_class,
            projection_policy=projection_policy,
        )
    try:
        return _validate_record_details(
            item,
            record,
            kind,
            people,
            admission,
            request_class,
            projection_policy=projection_policy,
        )
    except (AttributeError, TypeError, ValueError, KeyError, AnswerContractError):
        return _Invalid(
            kind,
            entity_id,
            RelevanceState.indeterminate,
            "invalid_evidence_record",
        )


def _validate_record_details(
    item: EvidenceItem,
    record: Any,
    kind: EvidenceKind,
    people: Mapping[uuid.UUID, Any],
    admission: EvidenceAdmission,
    request_class: RequestClass | None,
    *,
    projection_policy: _MemoryProjectionPolicy | None = None,
) -> _Checked | _Invalid:
    entity_id = item.entity_id
    provenance, provenance_error = _validate_provenance(item, record)
    if provenance_error is not None or provenance is None:
        return _Invalid(
            kind,
            entity_id,
            RelevanceState.indeterminate,
            provenance_error or "missing_provenance",
        )
    sensitivity, sensitivity_error = _validate_sensitivity(item, record)
    if sensitivity_error is not None or sensitivity is None:
        state = (
            RelevanceState.indeterminate
            if sensitivity_error
            in (
                "metadata_mismatch",
                "missing_sensitivity",
                "invalid_sensitivity",
                "unclassified_sensitivity",
            )
            else RelevanceState.irrelevant
        )
        return _Invalid(
            kind, entity_id, state, sensitivity_error or "sensitivity_blocked"
        )

    if kind is EvidenceKind.fact:
        assert isinstance(item, FactItem)
        if (
            getattr(record, "id", None) != entity_id
            or getattr(record, "subject_person_id", None) != item.subject_person_id
            or getattr(record, "related_person_id", None) != item.related_person_id
            or getattr(record, "fact_type", None) != item.fact_type
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        status, epistemic, error = _validate_fact_epistemic(item, record, request_class)
        if error is not None or status is None or epistemic is None:
            state = (
                RelevanceState.irrelevant
                if error in ("status_withheld", "invalid_status")
                else RelevanceState.indeterminate
            )
            return _Invalid(kind, entity_id, state, error or "invalid_status")
        if item.subject_person_id is None:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "missing_ownership"
            )
        subject_display = _authorized_display(item.subject_person_id, people, admission)
        if subject_display is None:
            return _Invalid(
                kind,
                entity_id,
                RelevanceState.indeterminate,
                "unverified_person_identity",
            )
        related_display = None
        if item.related_person_id is not None:
            related_display = _authorized_display(
                item.related_person_id, people, admission
            )
            if related_display is None:
                return _Invalid(
                    kind,
                    entity_id,
                    RelevanceState.indeterminate,
                    "unverified_person_identity",
                )
        stored_claim_text = _stored_fact_claim_text(record)
        if stored_claim_text is None or not stored_claim_text.strip():
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "missing_claim_text"
            )
        if not isinstance(item.text, str) or item.text != stored_claim_text:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        return _Checked(
            item=item,
            kind=kind,
            ownership=FactOwnership(
                subject_person_id=item.subject_person_id,
                related_person_id=item.related_person_id,
            ),
            epistemic=epistemic,
            status=status,
            provenance=provenance,
            sensitivity=sensitivity,
            claim_text=stored_claim_text,
            display=FactDisplay(related_person=related_display),
        )

    if kind is EvidenceKind.relationship:
        assert isinstance(item, RelationshipItem)
        if getattr(record, "id", None) != entity_id:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        if (
            getattr(record, "person_a_id", None) != item.person_a_id
            or getattr(record, "person_b_id", None) != item.person_b_id
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        stored_type = getattr(record, "relationship_type", None)
        try:
            stored_type = (
                stored_type
                if isinstance(stored_type, RelationshipType)
                else RelationshipType(stored_type)
            )
        except (TypeError, ValueError):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        if stored_type != item.stored_relationship_type:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        ownership = item.contract_ownership()
        if ownership is None or ownership.relationship_type is not stored_type:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "missing_ownership"
            )
        if item.relationship_type is not ownership.oriented_relationship_type:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        status, epistemic, error = _validate_relationship_epistemic(item, record)
        if error is not None or status is None or epistemic is None:
            state = (
                RelevanceState.irrelevant
                if error in ("status_withheld", "invalid_status")
                else RelevanceState.indeterminate
            )
            return _Invalid(kind, entity_id, state, error or "invalid_status")
        endpoints = {ownership.person_a_id, ownership.person_b_id}
        if (
            item.related_person_id is not None
            and item.related_person_id not in endpoints
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.irrelevant, "wrong_endpoint"
            )
        displays: dict[uuid.UUID, PersonDisplay] = {}
        for person_id in endpoints:
            display = _authorized_display(person_id, people, admission)
            if display is None:
                return _Invalid(
                    kind,
                    entity_id,
                    RelevanceState.indeterminate,
                    "unverified_person_identity",
                )
            displays[person_id] = display
        pointer_id = item.related_person_id or ownership.oriented_to_person_id
        other_display = displays.get(pointer_id)
        if other_display is None:
            return _Invalid(
                kind,
                entity_id,
                RelevanceState.indeterminate,
                "unverified_person_identity",
            )
        if item.other_display_name != other_display.display_name:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        return _Checked(
            item=item,
            kind=kind,
            ownership=ownership,
            epistemic=epistemic,
            status=status,
            provenance=provenance,
            sensitivity=sensitivity,
            claim_text=item.other_display_name,
            display=RelationshipDisplay(
                other_person=other_display,
                person_a=displays[ownership.person_a_id],
                person_b=displays[ownership.person_b_id],
                label_code=RelationshipLabelCode(
                    ownership.oriented_relationship_type.value
                ),
            ),
        )

    if kind is EvidenceKind.memory:
        assert isinstance(item, MemoryItem)
        if (
            getattr(record, "id", None) != entity_id
            or getattr(record, "title", None) != item.title
            or getattr(record, "narrative", None) != item.narrative
            or getattr(record, "approx_period_text", None) != item.approx_period_text
            or getattr(record, "place_text", None) != item.place_text
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        raw_status = getattr(record, "memory_status", None)
        try:
            status = (
                raw_status
                if isinstance(raw_status, MemoryStatus)
                else MemoryStatus(raw_status)
            )
        except (TypeError, ValueError):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "invalid_status"
            )
        if item.memory_status is not status:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        if item.epistemic is not EpistemicKind.memory:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "epistemic_mismatch"
            )
        participants, participants_error = _validate_common_participants(item, record)
        if participants_error is not None or participants is None:
            return _Invalid(
                kind,
                entity_id,
                RelevanceState.indeterminate,
                participants_error or "missing_ownership",
            )
        displays = []
        for participant in participants:
            display = _authorized_display(participant.person_id, people, admission)
            if display is None:
                return _Invalid(
                    kind,
                    entity_id,
                    RelevanceState.indeterminate,
                    "unverified_person_identity",
                )
            displays.append(display)
        claim_text = item.narrative or item.title
        if not isinstance(claim_text, str) or not claim_text.strip():
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "missing_claim_text"
            )
        projected_displays = _validated_verbalizable_participants(
            item,
            participants=participants,
            people=people,
            admission=admission,
            policy=projection_policy,
        )
        return _Checked(
            item=item,
            kind=kind,
            ownership=MemoryOwnership(participants=participants),
            epistemic=EpistemicKind.memory,
            status=status,
            provenance=provenance,
            sensitivity=sensitivity,
            claim_text=claim_text,
            display=MemoryDisplay(
                title=item.title,
                participants=tuple(displays),
                verbalizable_participants=projected_displays,
            ),
        )

    if kind is EvidenceKind.event:
        assert isinstance(item, EventItem)
        if (
            getattr(record, "id", None) != entity_id
            or getattr(record, "title", None) != item.title
            or getattr(record, "start_at", None) != item.start_at
        ):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        if not _is_utc_datetime(item.start_at):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "invalid_event_time"
            )
        raw_status = getattr(record, "status", None)
        try:
            status = (
                raw_status
                if isinstance(raw_status, EventStatus)
                else EventStatus(raw_status)
            )
        except (TypeError, ValueError):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "invalid_status"
            )
        if item.status is not status:
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
        participants, participants_error = _validate_common_participants(item, record)
        if participants_error is not None or participants is None:
            return _Invalid(
                kind,
                entity_id,
                RelevanceState.indeterminate,
                participants_error or "missing_ownership",
            )
        displays = []
        for participant in participants:
            display = _authorized_display(participant.person_id, people, admission)
            if display is None:
                return _Invalid(
                    kind,
                    entity_id,
                    RelevanceState.indeterminate,
                    "unverified_person_identity",
                )
            displays.append(display)
        if not isinstance(item.title, str) or not item.title.strip():
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "missing_claim_text"
            )
        return _Checked(
            item=item,
            kind=kind,
            ownership=EventOwnership(participants=participants),
            epistemic=EpistemicKind.verified_fact,
            status=status,
            provenance=provenance,
            sensitivity=sensitivity,
            claim_text=item.title,
            display=EventDisplay(
                title=item.title,
                start_at=item.start_at,
                participants=tuple(displays),
            ),
        )

    assert isinstance(item, MediaItem)
    if getattr(record, "id", None) != entity_id:
        return _Invalid(
            kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
        )
    record_media_type = getattr(record, "media_type", None)
    if (
        str(_enum_value(item.media_type)).strip().lower()
        != str(_enum_value(record_media_type)).strip().lower()
    ):
        return _Invalid(
            kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
        )
    try:
        normalized_media_type = MediaType(
            str(_enum_value(item.media_type)).strip().lower()
        )
    except ValueError:
        return _Invalid(
            kind, entity_id, RelevanceState.indeterminate, "invalid_media_type"
        )
    for field_name in ("title", "description", "approx_date", "place_text"):
        if getattr(record, field_name, None) != getattr(item, field_name):
            return _Invalid(
                kind, entity_id, RelevanceState.indeterminate, "metadata_mismatch"
            )
    participants, participants_error = _validate_common_participants(item, record)
    if participants_error is not None or participants is None:
        return _Invalid(
            kind,
            entity_id,
            RelevanceState.indeterminate,
            participants_error or "missing_ownership",
        )
    displays = []
    for participant in participants:
        display = _authorized_display(participant.person_id, people, admission)
        if display is None:
            return _Invalid(
                kind,
                entity_id,
                RelevanceState.indeterminate,
                "unverified_person_identity",
            )
        displays.append(display)
    metadata_parts = [
        part
        for part in (item.title, item.description, item.place_text)
        if isinstance(part, str) and part.strip()
    ]
    claim_text = " ".join(metadata_parts) or normalized_media_type.value
    return _Checked(
        item=item,
        kind=kind,
        ownership=MediaOwnership(participants=participants),
        epistemic=EpistemicKind.verified_fact,
        status=None,
        provenance=provenance,
        sensitivity=sensitivity,
        claim_text=claim_text,
        display=MediaDisplay(
            media_type=normalized_media_type,
            approx_date=item.approx_date,
            place_text=item.place_text,
            participants=tuple(displays),
        ),
    )


class AnswerContractBuilder:
    """Pure, fail-closed builder for one immutable ``AnswerContract``."""

    def build(self, build_input: AnswerContractBuildInput) -> AnswerContract:
        if not isinstance(build_input, AnswerContractBuildInput):
            raise AnswerContractBuilderError(
                "build requires an AnswerContractBuildInput value"
            )
        return _build_contract(build_input)


def build_answer_contract(build_input: AnswerContractBuildInput) -> AnswerContract:
    """Module-level pure helper mirroring ``AnswerContractBuilder.build``."""
    return AnswerContractBuilder().build(build_input)


def _build_contract(build_input: AnswerContractBuildInput) -> AnswerContract:
    context = build_input.context
    if not isinstance(context, AnswerContext):
        raise AnswerContractBuilderError("context must be an AnswerContext value")
    admission = build_input.admission
    if not isinstance(admission, EvidenceAdmission):
        raise AnswerContractBuilderError(
            "verifiable EvidenceAdmission is required; UUID, context or boolean "
            "values are not authorization evidence"
        )
    scope = getattr(admission, "scope", None)
    if not isinstance(scope, AuthorizedScope):
        raise AnswerContractBuilderError(
            "EvidenceAdmission must carry a productive AuthorizedScope"
        )
    if (
        not isinstance(scope.authorized_person_ids, frozenset)
        or not scope.authorized_person_ids
    ):
        raise AnswerContractBuilderError("authorized scope requires a person universe")
    if not isinstance(scope.allowed_roles, frozenset) or not scope.allowed_roles:
        raise AnswerContractBuilderError("authorized scope requires explicit roles")

    now = context.now
    if not _is_utc_datetime(now):
        raise AnswerContractBuilderError(
            "contract clock must be a timezone-aware UTC datetime"
        )

    if (
        build_input.abstain_reason is not None
        and build_input.abstain_reason not in _ABSTAIN_REASONS
    ):
        raise AnswerContractBuilderError(
            "abstain_reason must be a closed abstain reason"
        )
    authorized_topics = _validate_authorized_positive_topics(
        build_input.authorized_positive_topics
    )
    selected_topic = _validate_selected_positive_topic(
        build_input.selected_positive_topic, authorized_topics
    )
    people = _index_people(build_input.people)
    evidence = _index_evidence(build_input.evidence)

    dialogue_subject_id = context.dialogue_subject_id
    dialogue_subject = _authorized_display(dialogue_subject_id, people, admission)
    subject_unauthorized = dialogue_subject_id is not None and dialogue_subject is None
    request_class = _effective_request_class(
        RelevanceRequest.from_context(context, now=now)
    )

    if context.sensitive_topic_requested is not None or context.sensitive_topic_generic:
        return _build_sensitive_contract(build_input, now=now)

    if build_input.identity_conflict:
        return _build_identity_conflict_contract(build_input, now=now)

    if (
        context.resolution is ResolutionKind.ambiguous or bool(context.candidates)
    ) and not build_input.identity_conflict:
        return _build_ambiguity_contract(build_input, people, admission, now=now)

    if _is_missing_subject_turn(build_input, dialogue_subject_id):
        return _build_missing_subject_contract(build_input, now=now)

    if build_input.unintelligible_input or (
        context.intent is Intent.unknown and build_input.social_reason is None
    ):
        return _build_unintelligible_contract(build_input, now=now)

    if request_class is not RequestClass.media_metadata:
        social_reason = _social_reason(build_input)
        if social_reason is not None:
            return _build_social_contract(
                build_input,
                reason=social_reason,
                now=now,
                selected_topic=selected_topic,
            )

    if (
        context.intent is Intent.orientation_query
        or request_class is RequestClass.orientation
    ):
        return _build_clock_contract(build_input, now=now)

    return _build_evidence_contract(
        build_input,
        people=people,
        evidence=evidence,
        dialogue_subject=dialogue_subject,
        subject_unauthorized=subject_unauthorized,
        now=now,
        request_class=request_class,
        selected_topic=selected_topic,
    )


def _validate_authorized_positive_topics(topics: Sequence[str]) -> tuple[str, ...]:
    normalized = _freeze_unique_strings(topics, "authorized_positive_topics")
    for topic in normalized:
        if any(ord(char) < 32 for char in topic) or len(topic) > 120:
            raise AnswerContractBuilderError(
                "authorized positive topics must be bounded copy values"
            )
    return normalized


def _validate_selected_positive_topic(
    selected: str | None, authorized: tuple[str, ...]
) -> str | None:
    if selected is None:
        return None
    if not isinstance(selected, str) or not selected.strip():
        raise AnswerContractBuilderError(
            "selected positive topic must be a non-empty string"
        )
    normalized = selected.strip()
    if normalized not in authorized:
        raise AnswerContractBuilderError(
            "selected positive topic label is not in the authorized profile list"
        )
    return normalized


def _context_request_class(context: AnswerContext) -> RequestClass | None:
    return _effective_request_class(
        RelevanceRequest.from_context(context, now=context.now)
    )


def _validate_decision_copy_hints(
    build_input: AnswerContractBuildInput,
    *,
    decision: AnswerDecision,
    reason: AnswerReason | None = None,
) -> None:
    checks = (
        ("social_variant", AnswerDecision.social),
        ("sensitive_variant", AnswerDecision.sensitive),
        ("abstain_variant", AnswerDecision.abstain),
        ("clarification_variant", AnswerDecision.clarify),
    )
    for field_name, expected_decision in checks:
        value = getattr(build_input, field_name)
        if value is not None and expected_decision is not decision:
            raise AnswerContractBuilderError(
                f"{field_name} is only valid for {expected_decision.value} contracts"
            )
    if build_input.social_reason is not None:
        if decision is not AnswerDecision.social:
            raise AnswerContractBuilderError(
                "social_reason is only valid for social contracts"
            )
        if build_input.social_reason not in _SOCIAL_REASONS:
            raise AnswerContractBuilderError(
                "social_reason must be a closed social reason"
            )
    if (
        build_input.abstain_reason is not None
        and decision is not AnswerDecision.abstain
    ):
        raise AnswerContractBuilderError(
            "abstain_reason is only valid for abstain contracts"
        )
    if (
        build_input.topic_suggestion_variant is not None
        and decision is not AnswerDecision.social
    ):
        raise AnswerContractBuilderError(
            "topic_suggestion_variant is only valid for social contracts"
        )
    if (
        build_input.selected_positive_topic is not None
        and decision is not AnswerDecision.social
    ):
        raise AnswerContractBuilderError(
            "positive topic labels are only attached to social copy"
        )
    request_class = _context_request_class(build_input.context)
    resolved_follow_up = _explicit_follow_up_topic(build_input, request_class)
    if reason is None:
        return
    if decision is AnswerDecision.social:
        if (
            build_input.social_reason is not None
            and build_input.social_reason is not reason
        ):
            raise AnswerContractBuilderError(
                "social_reason must match the social contract reason"
            )
        if build_input.social_variant is not None:
            _validate_social_variant(reason, build_input.social_variant)
    elif decision is AnswerDecision.clarify:
        expected = _CLARIFICATION_VARIANTS_BY_REASON.get(reason)
        if (
            expected is not None
            and build_input.clarification_variant is not None
            and build_input.clarification_variant is not expected
        ):
            raise AnswerContractBuilderError(
                "clarification copy variant must match the clarify reason"
            )
    elif decision is AnswerDecision.sensitive:
        requested = {
            SensitiveCopyVariant.requested_question,
            SensitiveCopyVariant.requested_statement,
        }
        if build_input.sensitive_variant is not None and (
            build_input.sensitive_variant in requested
        ) != (reason is AnswerReason.sensitive_topic_requested):
            raise AnswerContractBuilderError(
                "sensitive copy variant must match the sensitive reason"
            )
    elif decision is AnswerDecision.abstain and build_input.abstain_variant is not None:
        _validate_abstain_variant(
            reason,
            build_input.abstain_variant,
            follow_up_topic=resolved_follow_up,
        )


def _build_sensitive_contract(
    build_input: AnswerContractBuildInput, *, now: datetime
) -> AnswerContract:
    context = build_input.context
    generic = bool(context.sensitive_topic_generic)
    reason = (
        AnswerReason.sensitive_topic_generic
        if generic
        else AnswerReason.sensitive_topic_requested
    )
    variant = build_input.sensitive_variant
    if variant is None:
        variant = (
            SensitiveCopyVariant.generic_question
            if generic
            else SensitiveCopyVariant.requested_question
        )
    generic_variants = {
        SensitiveCopyVariant.generic_question,
        SensitiveCopyVariant.generic_statement,
    }
    if (variant in generic_variants) != generic:
        raise AnswerContractBuilderError(
            "sensitive copy variant must match requested/generic sensitivity state"
        )
    _validate_decision_copy_hints(
        build_input, decision=AnswerDecision.sensitive, reason=reason
    )
    sensitivity = SensitivityOutcome(
        requested_topic=context.sensitive_topic_requested,
        generic_reference=generic,
        redirect_topic=context.sensitive_redirect_topic,
        blocked_topics=context.blocked_sensitive_topics,
    )
    return AnswerContract(
        decision=AnswerDecision.sensitive,
        reason=reason,
        sensitivity=sensitivity,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.sensitive,
            sensitive_variant=variant,
        ),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _provisional_copy(
    referent: ProvisionalReferent | None,
) -> UntrustedClarificationCopy | None:
    if referent is None:
        return None
    surface = (
        referent.surface
        if isinstance(referent.surface, str) and referent.surface.strip()
        else None
    )
    description = (
        referent.description
        if isinstance(referent.description, str) and referent.description.strip()
        else None
    )
    if surface is None and description is None:
        return None
    return UntrustedClarificationCopy(surface=surface, description=description)


def _build_identity_conflict_contract(
    build_input: AnswerContractBuildInput, *, now: datetime
) -> AnswerContract:
    _validate_decision_copy_hints(
        build_input,
        decision=AnswerDecision.clarify,
        reason=AnswerReason.identity_conflict,
    )
    variant = (
        build_input.clarification_variant or ClarificationCopyVariant.identity_conflict
    )
    if variant is not ClarificationCopyVariant.identity_conflict:
        raise AnswerContractBuilderError(
            "identity_conflict clarification requires the identity_conflict variant"
        )
    untrusted = _provisional_copy(build_input.context.provisional_referent)
    if untrusted is None:
        raise AnswerContractBuilderError(
            "identity_conflict requires a provisional referent for untrusted copy"
        )
    return AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.identity_conflict,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.identity_conflict,
            clarification_variant=variant,
            untrusted_clarification=untrusted,
        ),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _safe_route_term(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > 120 or any(ord(char) < 32 for char in normalized):
        return None
    return normalized


def _build_ambiguity_contract(
    build_input: AnswerContractBuildInput,
    people: Mapping[uuid.UUID, Any],
    admission: EvidenceAdmission,
    *,
    now: datetime,
) -> AnswerContract:
    _validate_decision_copy_hints(
        build_input,
        decision=AnswerDecision.clarify,
        reason=AnswerReason.ambiguous_person,
    )
    variant = (
        build_input.clarification_variant or ClarificationCopyVariant.ambiguous_person
    )
    if variant is not ClarificationCopyVariant.ambiguous_person:
        raise AnswerContractBuilderError(
            "ambiguous_person clarification requires the ambiguous_person variant"
        )
    candidates: list[ClarificationCandidate] = []
    seen: set[uuid.UUID] = set()
    for candidate in build_input.context.candidates:
        person_id = getattr(candidate, "id", None)
        if not isinstance(person_id, uuid.UUID) or person_id in seen:
            continue
        display = _authorized_display(person_id, people, admission)
        if display is None:
            continue
        contextual_name = getattr(candidate, "display_name", None)
        if (
            isinstance(contextual_name, str)
            and contextual_name
            and contextual_name != display.display_name
        ):
            continue
        seen.add(person_id)
        candidates.append(
            ClarificationCandidate(
                person_id=display.person_id, display_name=display.display_name
            )
        )
    if len(candidates) < 2:
        context = build_input.context
        unauthorized = bool(context.candidates)
        reason = (
            AnswerReason.unauthorized_access if unauthorized else AnswerReason.not_found
        )
        if unauthorized:
            request_class = _effective_request_class(
                RelevanceRequest.from_context(context, now=now)
            )
            query_class = _query_class_for_abstain(request_class, context, reason)
            route_term = None
            abstain_variant = AbstainCopyVariant.unauthorized_access
        else:
            query_class = QueryCopyClass.not_found
            route_term = _safe_route_term(context.term)
            abstain_variant = AbstainCopyVariant.not_found
        return AnswerContract(
            decision=AnswerDecision.abstain,
            reason=reason,
            copy_inputs=ContractCopyInputs(
                query_class=query_class,
                route_term=route_term,
                abstain_variant=abstain_variant,
            ),
            expression_allowed=build_input.expression_allowed,
            now=now,
        )
    candidate_tuple = tuple(candidates)
    dependencies = derive_dependencies(candidates=candidate_tuple)
    continuity = ContinuityPolicy(
        may_carry_candidates=True,
        may_continue_topic=False,
        may_establish_subject=False,
        required_dependencies=dependencies,
    )
    return AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.ambiguous_person,
        candidates=candidate_tuple,
        dependencies=dependencies,
        continuity=continuity,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.ambiguous_person,
            route_term=_safe_route_term(build_input.context.term),
            clarification_variant=variant,
        ),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _is_missing_subject_turn(
    build_input: AnswerContractBuildInput, dialogue_subject_id: uuid.UUID | None
) -> bool:
    if build_input.missing_subject:
        return True
    context = build_input.context
    if context.resolution is ResolutionKind.not_found:
        return False
    request_class = _effective_request_class(
        RelevanceRequest.from_context(context, now=context.now)
    )
    if dialogue_subject_id is not None:
        return False
    if request_class is RequestClass.media_metadata:
        return True
    if request_class in (
        RequestClass.relationship_role,
        RequestClass.event_upcoming,
        RequestClass.topic_fact,
        RequestClass.general_person_facts,
        RequestClass.related_fact,
        RequestClass.fact_continuation,
    ):
        if context.term is None and context.resolution is None:
            return True
        if (
            request_class is RequestClass.relationship_role
            and context.person is None
            and context.resolution is None
        ):
            return True
    return False


def _build_missing_subject_contract(
    build_input: AnswerContractBuildInput, *, now: datetime
) -> AnswerContract:
    _validate_decision_copy_hints(
        build_input,
        decision=AnswerDecision.clarify,
        reason=AnswerReason.missing_subject,
    )
    variant = (
        build_input.clarification_variant or ClarificationCopyVariant.missing_subject
    )
    if variant is not ClarificationCopyVariant.missing_subject:
        raise AnswerContractBuilderError(
            "missing_subject clarification requires the missing_subject variant"
        )
    context = build_input.context
    role = _validated_relationship_role(
        build_input.relationship_role or context.relationship_role
    )
    return AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.missing_subject,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.missing_subject,
            route_term=_safe_route_term(context.term),
            relationship_role=role,
            clarification_variant=variant,
        ),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _build_unintelligible_contract(
    build_input: AnswerContractBuildInput, *, now: datetime
) -> AnswerContract:
    _validate_decision_copy_hints(
        build_input,
        decision=AnswerDecision.clarify,
        reason=AnswerReason.unintelligible_input,
    )
    variant = (
        build_input.clarification_variant
        or ClarificationCopyVariant.unintelligible_input
    )
    if variant is not ClarificationCopyVariant.unintelligible_input:
        raise AnswerContractBuilderError(
            "unintelligible_input clarification requires the unintelligible_input "
            "variant"
        )
    return AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.unintelligible_input,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.unintelligible_input,
            clarification_variant=variant,
        ),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _social_reason(build_input: AnswerContractBuildInput) -> AnswerReason | None:
    context = build_input.context
    if context.request_class is RequestClass.accepted_offer_no_data:
        return AnswerReason.no_stored_data_social
    if build_input.social_reason is not None:
        if context.intent not in (Intent.general_chat, Intent.unknown):
            raise AnswerContractBuilderError(
                "social_reason requires a conversational turn"
            )
        return build_input.social_reason
    if context.intent is Intent.general_chat:
        return AnswerReason.general_chat
    return None


def _default_social_variant(reason: AnswerReason) -> SocialCopyVariant:
    return {
        AnswerReason.greeting: SocialCopyVariant.general_greeting,
        AnswerReason.thanks: SocialCopyVariant.thanks,
        AnswerReason.farewell: SocialCopyVariant.farewell,
        AnswerReason.acknowledgement: SocialCopyVariant.acknowledgement,
        AnswerReason.general_chat: SocialCopyVariant.general_greeting,
        AnswerReason.no_stored_data_social: SocialCopyVariant.no_stored_data_continuation,
    }[reason]


def _build_social_contract(
    build_input: AnswerContractBuildInput,
    *,
    reason: AnswerReason,
    now: datetime,
    selected_topic: str | None,
) -> AnswerContract:
    if reason not in (
        AnswerReason.greeting,
        AnswerReason.thanks,
        AnswerReason.farewell,
        AnswerReason.acknowledgement,
        AnswerReason.general_chat,
        AnswerReason.no_stored_data_social,
    ):
        raise AnswerContractBuilderError("social_reason must be a closed social reason")
    _validate_decision_copy_hints(
        build_input, decision=AnswerDecision.social, reason=reason
    )
    variant = build_input.social_variant or _default_social_variant(reason)
    if reason is AnswerReason.no_stored_data_social:
        variant = SocialCopyVariant.no_stored_data_continuation
    _validate_social_variant(reason, variant)
    return AnswerContract(
        decision=AnswerDecision.social,
        reason=reason,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.social,
            social_variant=variant,
            topic_suggestion_variant=build_input.topic_suggestion_variant,
            positive_topic_label=selected_topic,
        ),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _build_clock_contract(
    build_input: AnswerContractBuildInput, *, now: datetime
) -> AnswerContract:
    _validate_decision_copy_hints(
        build_input,
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_clock,
    )
    return AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_clock,
        copy_inputs=ContractCopyInputs(query_class=QueryCopyClass.orientation),
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _validated_relationship_role(value: Any) -> RelationshipRoleCode | None:
    if value is None:
        return None
    if isinstance(value, RelationshipRoleCode):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().lower()
    if normalized == "conyuge":
        normalized = "cónyuge"
    try:
        return RelationshipRoleCode(normalized)
    except ValueError:
        return None


_SOCIAL_REASONS = frozenset(
    {
        AnswerReason.greeting,
        AnswerReason.thanks,
        AnswerReason.farewell,
        AnswerReason.acknowledgement,
        AnswerReason.general_chat,
        AnswerReason.no_stored_data_social,
    }
)

_ABSTAIN_REASONS = frozenset(
    {
        AnswerReason.no_data,
        AnswerReason.not_found,
        AnswerReason.irrelevant_evidence,
        AnswerReason.indeterminate_relevance,
        AnswerReason.unverified_ownership,
        AnswerReason.unavailable_access,
        AnswerReason.unauthorized_access,
        AnswerReason.revoked_dependency,
        AnswerReason.unsupported_answer_class,
    }
)

_SOCIAL_VARIANTS_BY_REASON: Mapping[AnswerReason, frozenset[SocialCopyVariant]] = {
    AnswerReason.greeting: frozenset({SocialCopyVariant.general_greeting}),
    AnswerReason.thanks: frozenset({SocialCopyVariant.thanks}),
    AnswerReason.farewell: frozenset({SocialCopyVariant.farewell}),
    AnswerReason.acknowledgement: frozenset({SocialCopyVariant.acknowledgement}),
    AnswerReason.general_chat: frozenset(
        {
            SocialCopyVariant.general_greeting,
            SocialCopyVariant.affirmation,
            SocialCopyVariant.negation,
            SocialCopyVariant.personal_comment,
            SocialCopyVariant.continuation,
            SocialCopyVariant.topic_suggestion,
            SocialCopyVariant.topic_rejection,
            SocialCopyVariant.do_you_know,
            SocialCopyVariant.invented_memory_refusal,
        }
    ),
    AnswerReason.no_stored_data_social: frozenset(
        {SocialCopyVariant.no_stored_data_continuation}
    ),
}

_CLARIFICATION_VARIANTS_BY_REASON: Mapping[AnswerReason, ClarificationCopyVariant] = {
    AnswerReason.ambiguous_person: ClarificationCopyVariant.ambiguous_person,
    AnswerReason.identity_conflict: ClarificationCopyVariant.identity_conflict,
    AnswerReason.missing_subject: ClarificationCopyVariant.missing_subject,
    AnswerReason.unintelligible_input: ClarificationCopyVariant.unintelligible_input,
}

_ABSTAIN_VARIANTS_BY_REASON: Mapping[AnswerReason, frozenset[AbstainCopyVariant]] = {
    AnswerReason.no_data: frozenset(
        {
            AbstainCopyVariant.no_data,
            AbstainCopyVariant.subject_only_no_data,
            AbstainCopyVariant.follow_up_topic_no_data,
        }
    ),
    AnswerReason.not_found: frozenset({AbstainCopyVariant.not_found}),
    AnswerReason.irrelevant_evidence: frozenset(
        {AbstainCopyVariant.irrelevant_evidence}
    ),
    AnswerReason.indeterminate_relevance: frozenset(
        {AbstainCopyVariant.indeterminate_relevance}
    ),
    AnswerReason.unverified_ownership: frozenset(
        {AbstainCopyVariant.unverified_ownership}
    ),
    AnswerReason.unavailable_access: frozenset({AbstainCopyVariant.unavailable_access}),
    AnswerReason.unauthorized_access: frozenset(
        {AbstainCopyVariant.unauthorized_access}
    ),
    AnswerReason.revoked_dependency: frozenset({AbstainCopyVariant.revoked_dependency}),
    AnswerReason.unsupported_answer_class: frozenset(
        {AbstainCopyVariant.unsupported_answer_class}
    ),
}


def _validate_social_variant(reason: AnswerReason, variant: SocialCopyVariant) -> None:
    allowed = _SOCIAL_VARIANTS_BY_REASON.get(reason)
    if allowed is None or variant not in allowed:
        raise AnswerContractBuilderError(
            "social copy variant must match the closed social reason"
        )


def _validate_abstain_variant(
    reason: AnswerReason,
    variant: AbstainCopyVariant,
    *,
    follow_up_topic: FollowUpTopic | None,
) -> None:
    allowed = _ABSTAIN_VARIANTS_BY_REASON.get(reason)
    if allowed is None or variant not in allowed:
        raise AnswerContractBuilderError(
            "abstain copy variant must match the closed abstain reason"
        )
    if (
        variant is AbstainCopyVariant.follow_up_topic_no_data
        and follow_up_topic is None
    ):
        raise AnswerContractBuilderError(
            "follow_up_topic_no_data requires an explicit follow_up_topic"
        )
    if (
        variant is AbstainCopyVariant.subject_only_no_data
        and follow_up_topic is not None
    ):
        raise AnswerContractBuilderError(
            "subject_only_no_data must not carry a follow_up_topic"
        )


def _grounded_reason(
    request_class: RequestClass | None, units: Sequence[EvidenceUnit]
) -> AnswerReason:
    kinds = {unit.kind for unit in units}
    if request_class is RequestClass.direct_identification:
        return (
            AnswerReason.grounded_relationship
            if EvidenceKind.relationship in kinds
            else AnswerReason.grounded_person
        )
    if request_class in (
        RequestClass.person_overview,
        RequestClass.accepted_offer_person,
    ):
        if EvidenceKind.relationship in kinds:
            return AnswerReason.grounded_relationship
        if EvidenceKind.fact in kinds:
            return AnswerReason.grounded_fact
        if EvidenceKind.media in kinds:
            return AnswerReason.grounded_media
        if EvidenceKind.memory in kinds:
            return AnswerReason.grounded_memory
        if EvidenceKind.event in kinds:
            return AnswerReason.grounded_event
        return AnswerReason.grounded_person
    if request_class in (
        RequestClass.general_person_facts,
        RequestClass.topic_fact,
        RequestClass.fact_continuation,
        RequestClass.accepted_offer_fact,
        RequestClass.related_fact,
    ):
        return AnswerReason.grounded_fact
    if request_class in (RequestClass.relation_person, RequestClass.relationship_role):
        return AnswerReason.grounded_relationship
    if request_class is RequestClass.event_upcoming:
        return AnswerReason.grounded_event
    if request_class is RequestClass.media_metadata:
        return AnswerReason.grounded_media
    if request_class in (
        RequestClass.memory_participant_activity,
        RequestClass.accepted_offer_memory,
    ):
        return AnswerReason.grounded_memory
    if EvidenceKind.relationship in kinds:
        return AnswerReason.grounded_relationship
    if EvidenceKind.fact in kinds:
        return AnswerReason.grounded_fact
    if EvidenceKind.memory in kinds:
        return AnswerReason.grounded_memory
    if EvidenceKind.event in kinds:
        return AnswerReason.grounded_event
    if EvidenceKind.media in kinds:
        return AnswerReason.grounded_media
    return AnswerReason.grounded_evidence


def _grounded_query_class(
    request_class: RequestClass | None, context: AnswerContext
) -> QueryCopyClass:
    if request_class is not None:
        mapping = {
            RequestClass.direct_identification: QueryCopyClass.person_identity,
            RequestClass.person_overview: QueryCopyClass.person_overview,
            RequestClass.general_person_facts: QueryCopyClass.fact_general,
            RequestClass.topic_fact: QueryCopyClass.fact_topic,
            RequestClass.relation_person: QueryCopyClass.relation_person,
            RequestClass.relationship_role: QueryCopyClass.relationship_role,
            RequestClass.related_fact: QueryCopyClass.related_fact,
            RequestClass.event_upcoming: QueryCopyClass.event,
            RequestClass.media_metadata: QueryCopyClass.media,
            RequestClass.memory_participant_activity: QueryCopyClass.memory_activity,
            RequestClass.memory_recall: QueryCopyClass.memory_recall,
            RequestClass.fact_continuation: QueryCopyClass.fact_topic,
            RequestClass.accepted_offer_memory: QueryCopyClass.continuation,
            RequestClass.accepted_offer_fact: QueryCopyClass.continuation,
            RequestClass.accepted_offer_person: QueryCopyClass.person_overview,
            RequestClass.accepted_offer_no_data: QueryCopyClass.social,
            RequestClass.orientation: QueryCopyClass.orientation,
            RequestClass.general_chat: QueryCopyClass.social,
            RequestClass.unknown: QueryCopyClass.unintelligible_input,
        }
        return mapping.get(request_class, QueryCopyClass.abstain)
    if context.intent is Intent.person_query:
        return QueryCopyClass.person_identity
    if context.intent is Intent.fact_query:
        return QueryCopyClass.fact_topic
    if context.intent is Intent.event_query:
        return QueryCopyClass.event
    if context.intent is Intent.memory_query:
        return QueryCopyClass.memory_recall
    return QueryCopyClass.abstain


def _query_class_for_abstain(
    request_class: RequestClass | None,
    context: AnswerContext,
    reason: AnswerReason,
) -> QueryCopyClass:
    if reason is AnswerReason.not_found:
        return QueryCopyClass.not_found
    return _grounded_query_class(request_class, context)


def _default_abstain_variant(
    reason: AnswerReason,
    *,
    retained_subject: bool,
    follow_up_topic: FollowUpTopic | None,
) -> AbstainCopyVariant:
    if reason is AnswerReason.no_data:
        if follow_up_topic is not None:
            return AbstainCopyVariant.follow_up_topic_no_data
        if retained_subject:
            return AbstainCopyVariant.subject_only_no_data
    return AbstainCopyVariant(reason.value)


def _approved_follow_up_form(
    build_input: AnswerContractBuildInput, request_class: RequestClass | None
) -> bool:
    """True only for the explicit possessive/elliptical fact-continuation forms."""
    context = build_input.context
    return (
        request_class is RequestClass.fact_continuation
        and context.intent is Intent.fact_query
        and context.subject_origin is SubjectOrigin.inherited
    )


def _follow_up_topic_from_label(raw_label: Any) -> FollowUpTopic | None:
    if not isinstance(raw_label, str) or not raw_label.strip():
        return None
    normalized = raw_label.strip()
    try:
        return FollowUpTopic(normalized)
    except ValueError:
        pass
    for fact_topic, label in FOLLOW_UP_TOPIC_LABELS.items():
        if label == normalized:
            try:
                return FollowUpTopic(fact_topic.value)
            except ValueError:
                return None
    return None


def _explicit_follow_up_topic(
    build_input: AnswerContractBuildInput,
    request_class: RequestClass | None,
) -> FollowUpTopic | None:
    """Resolve a follow-up topic only from explicit possessive/elliptical input.

    Ordinary topic-fact queries carry ``context.fact_topic`` for relevance and
    filtering; that alone never manufactures a follow-up topic or a follow-up
    no-data variant. Caller hints are accepted only on an approved
    possessive/elliptical fact-continuation form and must agree with the
    resolved context topic label/code.
    """
    context = build_input.context
    hint = build_input.follow_up_topic
    if not _approved_follow_up_form(build_input, request_class):
        if hint is not None:
            raise AnswerContractBuilderError(
                "follow_up_topic is only valid for explicit possessive/elliptical "
                "fact continuations"
            )
        return None

    label_topic: FollowUpTopic | None = None
    raw_label = context.follow_up_topic
    if raw_label is not None:
        label_topic = _follow_up_topic_from_label(raw_label)
        if label_topic is None:
            raise AnswerContractBuilderError(
                "explicit follow-up topic label is not in the approved table"
            )

    fact_topic: FollowUpTopic | None = None
    if context.fact_topic is not None:
        try:
            fact_topic = FollowUpTopic(context.fact_topic.value)
        except ValueError as exc:
            raise AnswerContractBuilderError(
                "explicit follow-up fact topic is not a valid follow-up topic"
            ) from exc

    if label_topic is not None and fact_topic is not None and label_topic != fact_topic:
        raise AnswerContractBuilderError(
            "explicit follow-up topic label does not match fact topic"
        )
    resolved = label_topic or fact_topic
    if hint is not None:
        if resolved is None:
            raise AnswerContractBuilderError(
                "follow_up_topic requires a resolved explicit follow-up topic"
            )
        if hint is not resolved:
            raise AnswerContractBuilderError(
                "follow_up_topic hint does not match resolved explicit follow-up topic"
            )
    return resolved


_RELATION_LABEL_ALIASES: Mapping[str, RelationshipLabelCode] = {
    "hijo": RelationshipLabelCode.child_of,
    "hija": RelationshipLabelCode.child_of,
    "hijos": RelationshipLabelCode.child_of,
    "hijas": RelationshipLabelCode.child_of,
    "progenitor": RelationshipLabelCode.parent_of,
    "progenitora": RelationshipLabelCode.parent_of,
    "madre": RelationshipLabelCode.parent_of,
    "padre": RelationshipLabelCode.parent_of,
    "madres": RelationshipLabelCode.parent_of,
    "padres": RelationshipLabelCode.parent_of,
    "abuelo": RelationshipLabelCode.grandparent_of,
    "abuela": RelationshipLabelCode.grandparent_of,
    "abuelos": RelationshipLabelCode.grandparent_of,
    "abuelas": RelationshipLabelCode.grandparent_of,
    "nieto": RelationshipLabelCode.grandchild_of,
    "nieta": RelationshipLabelCode.grandchild_of,
    "nietos": RelationshipLabelCode.grandchild_of,
    "nietas": RelationshipLabelCode.grandchild_of,
    "hermano": RelationshipLabelCode.sibling_of,
    "hermana": RelationshipLabelCode.sibling_of,
    "hermanos": RelationshipLabelCode.sibling_of,
    "hermanas": RelationshipLabelCode.sibling_of,
    "esposo": RelationshipLabelCode.spouse_of,
    "esposa": RelationshipLabelCode.spouse_of,
    "marido": RelationshipLabelCode.spouse_of,
    "mujer": RelationshipLabelCode.spouse_of,
    "conyuge": RelationshipLabelCode.spouse_of,
    "cónyuge": RelationshipLabelCode.spouse_of,
    "conyuges": RelationshipLabelCode.spouse_of,
    "cónyuges": RelationshipLabelCode.spouse_of,
    "pareja": RelationshipLabelCode.partner_of,
    "parejas": RelationshipLabelCode.partner_of,
    "amigo": RelationshipLabelCode.friend_of,
    "amiga": RelationshipLabelCode.friend_of,
    "amigos": RelationshipLabelCode.friend_of,
    "amigas": RelationshipLabelCode.friend_of,
}
_RELATION_LABEL_ARTICLES = (
    "el ",
    "la ",
    "los ",
    "las ",
    "mi ",
    "mis ",
    "tu ",
    "tus ",
    "su ",
    "sus ",
)


def _relation_label_code(raw_label: Any) -> RelationshipLabelCode | None:
    if raw_label is None:
        return None
    if isinstance(raw_label, RelationshipLabelCode):
        return raw_label
    if isinstance(raw_label, RelationshipType):
        try:
            return RelationshipLabelCode(raw_label.value)
        except ValueError:
            return None
    if not isinstance(raw_label, str):
        return None
    normalized = raw_label.strip().lower()
    if not normalized:
        return None
    for article in _RELATION_LABEL_ARTICLES:
        if normalized.startswith(article):
            normalized = normalized[len(article) :].strip()
            break
    try:
        return RelationshipLabelCode(normalized)
    except ValueError:
        return _RELATION_LABEL_ALIASES.get(normalized)


def _fold_relation_label_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


_RELATIONAL_REQUEST_CLASSES = frozenset(
    {
        RequestClass.relation_person,
        RequestClass.related_fact,
        RequestClass.relationship_role,
    }
)


def _relational_presentation(
    raw_label: Any,
    *,
    semantic_label: RelationshipLabelCode | None,
    selected_relationship_types: Sequence[RelationshipType],
) -> RelationalLinguisticPresentation | None:
    """Build a closed presentation only for compatible oriented evidence.

    The phrase is parsed through the existing closed relational parser
    vocabulary; no free-form text is accepted. Missing, malformed, tampered or
    orientation-incompatible phrasing simply omits the optional presentation
    without changing evidence, sources, dependencies or confidence.
    """
    if semantic_label is None or not selected_relationship_types:
        return None
    if not isinstance(raw_label, str):
        return None
    normalized = raw_label.strip()
    if not normalized:
        return None
    try:
        plan = parse_relational_plan(f"¿Quién es {normalized} de persona?")
    except (TypeError, ValueError):
        return None
    if plan is None or plan.pattern is not RelationalPattern.relation_person:
        return None
    if plan.anchor_term != "persona" or not plan.role_label:
        return None
    if _fold_relation_label_text(plan.role_label) != _fold_relation_label_text(
        normalized
    ):
        return None
    parts = plan.role_label.split()
    article: RelationalLinguisticArticle | None = None
    if len(parts) == 2 and parts[0] in {"el", "la", "los", "las"}:
        article = RelationalLinguisticArticle(parts[0])
        lexeme_text = parts[1]
    elif len(parts) == 1:
        lexeme_text = parts[0]
    else:
        return None
    try:
        presentation = RelationalLinguisticPresentation.from_lexeme(
            RelationalLinguisticLexeme(lexeme_text),
            label_code=semantic_label,
            article=article,
        )
        plan_types = tuple(
            RelationshipType(value) for value in plan.target_relationship_types
        )
        if any(
            not presentation.supports_relationship_type(value) for value in plan_types
        ):
            return None
        if any(
            not presentation.supports_relationship_type(value)
            for value in selected_relationship_types
        ):
            return None
        return presentation
    except (TypeError, ValueError):
        return None


def _build_copy_inputs(
    build_input: AnswerContractBuildInput,
    *,
    decision: AnswerDecision,
    reason: AnswerReason,
    request_class: RequestClass | None,
    retained_subject: bool = False,
    selected_relationship_types: Sequence[RelationshipType] = (),
) -> ContractCopyInputs:
    context = build_input.context
    _validate_decision_copy_hints(build_input, decision=decision, reason=reason)
    follow_up = _explicit_follow_up_topic(build_input, request_class)
    role = _validated_relationship_role(
        build_input.relationship_role or context.relationship_role
    )
    relation_label = _relation_label_code(context.relation_label)
    presentation = (
        _relational_presentation(
            context.relation_label,
            semantic_label=relation_label,
            selected_relationship_types=selected_relationship_types,
        )
        if decision is AnswerDecision.grounded
        and request_class in _RELATIONAL_REQUEST_CLASSES
        else None
    )
    if decision is AnswerDecision.grounded:
        return ContractCopyInputs(
            query_class=_grounded_query_class(request_class, context),
            follow_up_topic=follow_up,
            relationship_role=role,
            relationship_label=relation_label,
            relational_presentation=presentation,
        )
    if decision is AnswerDecision.abstain:
        variant = build_input.abstain_variant or _default_abstain_variant(
            reason,
            retained_subject=retained_subject,
            follow_up_topic=follow_up,
        )
        _validate_abstain_variant(reason, variant, follow_up_topic=follow_up)
        return ContractCopyInputs(
            query_class=_query_class_for_abstain(request_class, context, reason),
            route_term=(
                _safe_route_term(context.term)
                if reason is AnswerReason.not_found
                else None
            ),
            follow_up_topic=follow_up,
            relationship_role=role,
            relationship_label=relation_label,
            abstain_variant=variant,
        )
    raise AnswerContractBuilderError("copy inputs not expected for this decision")


def _build_evidence_contract(
    build_input: AnswerContractBuildInput,
    *,
    people: Mapping[uuid.UUID, Any],
    evidence: Mapping[tuple[EvidenceKind, uuid.UUID], ContractEvidenceRecord],
    dialogue_subject: PersonDisplay | None,
    subject_unauthorized: bool,
    now: datetime,
    request_class: RequestClass | None,
    selected_topic: str | None,
) -> AnswerContract:
    context = build_input.context
    admission = build_input.admission
    dialogue_subject_id = (
        dialogue_subject.person_id if dialogue_subject is not None else None
    )
    base_request = RelevanceRequest.from_context(context, now=now)
    if request_class is RequestClass.memory_participant_activity:
        scope_roles = tuple(sorted(admission.scope.allowed_roles))
        if context.allowed_roles is None:
            effective_roles = scope_roles
        else:
            effective_roles = tuple(
                role
                for role in context.allowed_roles
                if role in admission.scope.allowed_roles
            )
        base_request = replace(base_request, allowed_roles=effective_roles)
    else:
        effective_roles = ()
    projection_policy = _MemoryProjectionPolicy(
        enabled=request_class is RequestClass.memory_participant_activity,
        anchor_person_id=dialogue_subject_id,
        allowed_roles=frozenset(effective_roles),
    )
    relation_person_ids = {
        candidate.id
        for candidate in context.related_people
        if isinstance(getattr(candidate, "id", None), uuid.UUID)
    }

    checked: list[_Checked] = []
    excluded: list[_Invalid] = []
    seen_items: set[tuple[EvidenceKind, uuid.UUID]] = set()
    context_items: list[EvidenceItem] = [
        *context.verified_relations,
        *context.probable_relations,
        *context.facts,
        *context.memories,
        *context.events,
        *context.media,
    ]
    for item in context_items:
        if not isinstance(
            item,
            RelationshipItem | FactItem | MemoryItem | EventItem | MediaItem,
        ):
            raise AnswerContractBuilderError(
                "AnswerContext contains an unsupported evidence item"
            )
        key = _item_key(item)
        if key in seen_items:
            continue
        seen_items.add(key)
        entry = evidence.get(key)
        if entry is None:
            excluded.append(
                _Invalid(
                    key[0],
                    key[1],
                    RelevanceState.indeterminate,
                    "missing_evidence_record",
                )
            )
            continue
        result = _validate_evidence_entry(
            item,
            entry,
            admission,
            people,
            request_class,
            projection_policy=projection_policy,
        )
        if isinstance(result, _Invalid):
            excluded.append(result)
        else:
            checked.append(result)

    item_requests: dict[tuple[EvidenceKind, uuid.UUID], RelevanceRequest] = {}
    for entry in checked:
        item_request = base_request
        if request_class is RequestClass.relation_person and isinstance(
            entry.item, RelationshipItem
        ):
            target = entry.ownership.oriented_from_person_id
            if (
                relation_person_ids and target not in relation_person_ids
            ) or _authorized_display(target, people, admission) is None:
                item_request = replace(item_request, claim_subject_id=None)
            else:
                item_request = replace(item_request, claim_subject_id=target)
        item_requests[(entry.kind, entry.item.entity_id)] = item_request

    selected_items = _select_for_request_class(
        checked,
        request_class=request_class,
        request=base_request,
        item_requests=item_requests,
        now=now,
    )
    if request_class is RequestClass.accepted_offer_fact:
        selected_items = tuple(
            item
            for item in selected_items
            if isinstance(item, FactItem)
            and _accepted_offer_fact_membership_valid(build_input, item.entity_id)
        )
    if request_class is RequestClass.memory_recall:
        relevant_memories = tuple(
            item for item in selected_items if isinstance(item, MemoryItem)
        )
        if len(selected_items) != 1 or len(relevant_memories) != 1:
            selected_items = ()
    selected_keys = {_item_key(item) for item in selected_items}

    units: list[EvidenceUnit] = []
    unit_keys: set[tuple[str, uuid.UUID]] = set()
    role_code = _validated_relationship_role(context.relationship_role)
    checked_by_key = {(entry.kind, entry.item.entity_id): entry for entry in checked}

    identification_dependencies: tuple[RelationalIdentificationDependency, ...] = ()
    related_fact_failure: AnswerReason | None = None
    if request_class is RequestClass.related_fact:
        # Preserve selected input/canonical order: never iterate a set to
        # materialize correlated evidence, units, dependencies or sources.
        selected_checkeds = tuple(
            checked_by_key[_item_key(item)]
            for item in selected_items
            if _item_key(item) in checked_by_key
        )
        hop_entries = tuple(
            entry
            for entry in selected_checkeds
            if entry.kind is EvidenceKind.relationship
        )
        fact_entries = tuple(
            entry for entry in selected_checkeds if entry.kind is EvidenceKind.fact
        )
        if len(hop_entries) > 1:
            related_fact_failure = AnswerReason.indeterminate_relevance
        elif hop_entries and fact_entries:
            correlated = _correlate_related_fact_checkeds(selected_checkeds)
            correlated_by_key = {
                (entry.kind, entry.item.entity_id): entry for entry in correlated
            }
            related_units: list[EvidenceUnit] = []
            related_unit_keys: set[tuple[str, uuid.UUID]] = set()
            facts_valid = True
            for fact_entry in fact_entries:
                entry = correlated_by_key.get(
                    (fact_entry.kind, fact_entry.item.entity_id), fact_entry
                )
                unit = _make_unit(
                    entry,
                    dialogue_subject_id=dialogue_subject_id,
                    role_code=role_code,
                )
                if unit is None:
                    facts_valid = False
                    break
                key = (unit.kind.value, unit.entity_id)
                if key in related_unit_keys:
                    facts_valid = False
                    break
                related_unit_keys.add(key)
                related_units.append(unit)
            plan: RelatedFactIdentificationPlan | None = None
            if (
                facts_valid
                and dialogue_subject is not None
                and dialogue_subject_id is not None
                and context.claim_subject_id == dialogue_subject_id
                and related_units
            ):
                plan = _related_fact_plan_from_context(
                    context,
                    anchor_person_id=base_request.anchor_person_id,
                    target_person_id=dialogue_subject_id,
                )
            dependency: RelationalIdentificationDependency | None = None
            if plan is not None and related_units:
                dependency = _make_related_fact_identification_dependency(
                    hop_entries[0],
                    plan=plan,
                    dependent_unit_ids=tuple(unit.entity_id for unit in related_units),
                )
            if (
                not facts_valid
                or plan is None
                or dependency is None
                or dependency.dependent_unit_ids
                != tuple(unit.entity_id for unit in related_units)
            ):
                related_fact_failure = AnswerReason.indeterminate_relevance
            else:
                for unit in related_units:
                    units.append(unit)
                    unit_keys.add((unit.kind.value, unit.entity_id))
                identification_dependencies = (dependency,)
        elif fact_entries and not hop_entries:
            related_fact_failure = AnswerReason.indeterminate_relevance
    else:
        allow_single_participant_memory = (
            request_class is RequestClass.memory_recall
            and isinstance(
                base_request.memory_recall_descriptor,
                MemoryRecallQueryDescriptor,
            )
            and base_request.memory_recall_descriptor.is_usable
        )
        for item in selected_items:
            entry = checked_by_key.get(_item_key(item))
            if entry is None:
                continue
            unit = _make_unit(
                entry,
                dialogue_subject_id=dialogue_subject_id,
                role_code=role_code,
                allow_single_participant_memory=allow_single_participant_memory,
            )
            if unit is None:
                excluded.append(
                    _Invalid(
                        entry.kind,
                        entry.item.entity_id,
                        RelevanceState.indeterminate,
                        "subject_scope_invalid",
                    )
                )
                continue
            key = (unit.kind.value, unit.entity_id)
            if key in unit_keys:
                continue
            unit_keys.add(key)
            units.append(unit)

    audits = _build_audits(
        checked=checked,
        selected_keys=selected_keys,
        excluded=excluded,
        base_request=base_request,
        item_requests=item_requests,
        now=now,
        unit_keys=unit_keys,
    )

    if related_fact_failure is not None:
        return _related_fact_abstain_contract(
            build_input,
            reason=related_fact_failure,
            audits=audits,
            now=now,
            request_class=request_class,
        )

    if units:
        units_tuple = tuple(units)
        reason = _grounded_reason(request_class, units_tuple)
        dependencies = derive_dependencies(
            dialogue_subject=dialogue_subject,
            units=units_tuple,
            identification_dependencies=identification_dependencies,
        )
        continuity = _grounded_continuity(
            dialogue_subject=dialogue_subject,
            units=units_tuple,
            dependencies=dependencies,
        )
        selected_oriented_types: list[RelationshipType] = []
        for unit in units_tuple:
            if unit.kind is EvidenceKind.relationship and isinstance(
                unit.ownership, RelationshipOwnership
            ):
                selected_oriented_types.append(
                    unit.ownership.oriented_relationship_type
                )
        for dependency in identification_dependencies:
            selected_oriented_types.append(
                dependency.ownership.oriented_relationship_type
            )
        return AnswerContract(
            decision=AnswerDecision.grounded,
            reason=reason,
            dialogue_subject=dialogue_subject,
            units=units_tuple,
            dependencies=dependencies,
            continuity=continuity,
            copy_inputs=_build_copy_inputs(
                build_input,
                decision=AnswerDecision.grounded,
                reason=reason,
                request_class=request_class,
                selected_relationship_types=tuple(selected_oriented_types),
            ),
            audit=audits,
            identification_dependencies=identification_dependencies,
            expression_allowed=build_input.expression_allowed,
            now=now,
        )

    return _build_abstain_or_subject_only(
        build_input,
        checked=checked,
        excluded=excluded,
        audits=audits,
        dialogue_subject=dialogue_subject,
        subject_unauthorized=subject_unauthorized,
        now=now,
        request_class=request_class,
        selected_topic=selected_topic,
    )


def _related_fact_abstain_contract(
    build_input: AnswerContractBuildInput,
    *,
    reason: AnswerReason,
    audits: tuple[RelevanceAudit, ...],
    now: datetime,
    request_class: RequestClass,
) -> AnswerContract:
    """Fail closed when a related_fact identification hop is not exact.

    A related_fact answer may never ground without exactly one admitted,
    authorized, relevant relationship hop or with a hop whose dependency plan
    cannot be constructed. No fact unit, dependency or source ref is emitted.
    """
    if reason is not AnswerReason.indeterminate_relevance:
        raise AnswerContractBuilderError(
            "related_fact abstention requires indeterminate_relevance"
        )
    if (
        build_input.abstain_reason is not None
        and build_input.abstain_reason is not reason
    ):
        raise AnswerContractBuilderError(
            "abstain_reason conflicts with related_fact abstention"
        )
    _validate_decision_copy_hints(
        build_input,
        decision=AnswerDecision.abstain,
        reason=reason,
    )
    return AnswerContract(
        decision=AnswerDecision.abstain,
        reason=reason,
        copy_inputs=_build_copy_inputs(
            build_input,
            decision=AnswerDecision.abstain,
            reason=reason,
            request_class=request_class,
            retained_subject=False,
        ),
        audit=audits,
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _accepted_offer_fact_membership_valid(
    build_input: AnswerContractBuildInput, entity_id: uuid.UUID
) -> bool:
    context = build_input.context
    check = context.fact_continuation_check
    if check is None or not check.is_valid:
        return False
    if not check.cited_fact_ids or not check.revalidated_fact_ids:
        return False
    if not context.cited_source_ids or not context.revalidated_source_ids:
        return False
    return (
        entity_id in check.cited_fact_ids
        and entity_id in check.revalidated_fact_ids
        and entity_id in context.cited_source_ids
        and entity_id in context.revalidated_source_ids
    )


def _relevance_item(entry: _Checked) -> EvidenceItem:
    """Return a classification view preserving record-backed certainty.

    Context construction may downgrade a verified relation-path fact to
    ``probable_fact`` while preserving its stored ``verified`` status. The
    existing relevance classifier expects status and epistemic to agree, so the
    classification view restores the stored status's epistemic while the
    resulting unit keeps the downgraded certainty.
    """
    item = entry.item
    if (
        isinstance(item, FactItem)
        and entry.epistemic is EpistemicKind.probable_fact
        and str(_enum_value(item.status)) == FactStatus.verified.value
        and item.epistemic is EpistemicKind.probable_fact
    ):
        return replace(item, epistemic=EpistemicKind.verified_fact)
    if (
        isinstance(item, RelationshipItem)
        and entry.epistemic is EpistemicKind.probable_fact
        and str(_enum_value(item.status)) == RelationshipStatus.verified.value
        and item.epistemic is EpistemicKind.probable_fact
    ):
        return replace(item, epistemic=EpistemicKind.verified_fact)
    return item


def _select_for_request_class(
    checked: Sequence[_Checked],
    *,
    request_class: RequestClass | None,
    request: RelevanceRequest,
    item_requests: Mapping[tuple[EvidenceKind, uuid.UUID], RelevanceRequest],
    now: datetime,
) -> tuple[EvidenceItem, ...]:
    if not checked:
        return ()
    if request_class is RequestClass.relation_person:
        return tuple(
            entry.item
            for entry in checked
            if classify_item_relevance(
                _relevance_item(entry),
                item_requests[(entry.kind, entry.item.entity_id)],
                now=now,
            )
            is RelevanceState.relevant
        )
    return select_relevant_evidence(
        tuple(_relevance_item(entry) for entry in checked), request, now=now
    )


def _make_unit(
    entry: _Checked,
    *,
    dialogue_subject_id: uuid.UUID | None,
    role_code: RelationshipRoleCode | None,
    allow_single_participant_memory: bool = False,
) -> EvidenceUnit | None:
    ownership = entry.ownership
    claim_subject_id: uuid.UUID | None
    if entry.kind is EvidenceKind.fact:
        claim_subject_id = ownership.subject_person_id
        if dialogue_subject_id is None or claim_subject_id != dialogue_subject_id:
            return None
    elif entry.kind is EvidenceKind.relationship:
        claim_subject_id = ownership.oriented_from_person_id
        endpoints = {ownership.person_a_id, ownership.person_b_id}
        if dialogue_subject_id is None or dialogue_subject_id not in endpoints:
            return None
    else:
        participant_ids = {
            participant.person_id for participant in ownership.participants
        }
        if dialogue_subject_id is not None:
            if dialogue_subject_id not in participant_ids:
                return None
            claim_subject_id = dialogue_subject_id
        else:
            minimum_participants = 1 if allow_single_participant_memory else 2
            if len(ownership.participants) < minimum_participants:
                return None
            claim_subject_id = None
    display = entry.display
    if isinstance(display, RelationshipDisplay) and role_code is not None:
        display = replace(display, role_code=role_code)
    try:
        return EvidenceUnit(
            kind=entry.kind,
            entity_id=entry.item.entity_id,
            claim_subject_id=claim_subject_id,
            claim_text=entry.claim_text,
            epistemic=entry.epistemic,
            status=entry.status,
            provenance=entry.provenance,
            ownership=ownership,
            relevance=RelevanceState.relevant,
            sensitivity=entry.sensitivity,
            authorized=True,
            admitted=True,
            origin=EvidenceOrigin.stored_record,
            display=display,
        )
    except AnswerContractError:
        return None


def _build_audits(
    *,
    checked: Sequence[_Checked],
    selected_keys: set[tuple[EvidenceKind, uuid.UUID]],
    excluded: Sequence[_Invalid],
    base_request: RelevanceRequest,
    item_requests: Mapping[tuple[EvidenceKind, uuid.UUID], RelevanceRequest],
    now: datetime,
    unit_keys: set[tuple[str, uuid.UUID]],
) -> tuple[RelevanceAudit, ...]:
    entries: list[_ExcludedAudit] = []
    seen: set[tuple[EvidenceKind, uuid.UUID]] = set()
    for invalid in excluded:
        key = (invalid.kind, invalid.entity_id)
        if key in seen or (invalid.kind.value, invalid.entity_id) in unit_keys:
            continue
        seen.add(key)
        entries.append(
            _ExcludedAudit(
                invalid.kind, invalid.entity_id, invalid.state, invalid.reason
            )
        )
    for entry in checked:
        key = (entry.kind, entry.item.entity_id)
        if key in selected_keys or key in seen:
            continue
        state = classify_item_relevance(
            _relevance_item(entry), item_requests.get(key, base_request), now=now
        )
        if state is RelevanceState.relevant:
            continue
        seen.add(key)
        entries.append(
            _ExcludedAudit(entry.kind, entry.item.entity_id, state, "relevance")
        )
    return tuple(
        RelevanceAudit(
            entity_type=entry.kind,
            entity_id=entry.entity_id,
            state=entry.state,
            reason=entry.reason,
        )
        for entry in entries
        if (entry.kind.value, entry.entity_id) not in unit_keys
    )


def _grounded_continuity(
    *,
    dialogue_subject: PersonDisplay | None,
    units: Sequence[EvidenceUnit],
    dependencies: tuple[Any, ...],
) -> ContinuityPolicy:
    if dialogue_subject is not None:
        return ContinuityPolicy(
            may_establish_subject=True,
            may_continue_topic=True,
            required_dependencies=dependencies,
        )
    if units:
        return ContinuityPolicy(
            may_continue_topic=True, required_dependencies=dependencies
        )
    return ContinuityPolicy()


def _subject_only_grounded_contract(
    build_input: AnswerContractBuildInput,
    *,
    dialogue_subject: PersonDisplay,
    request_class: RequestClass | None,
    now: datetime,
    audits: tuple[RelevanceAudit, ...],
) -> AnswerContract:
    dependencies = derive_dependencies(dialogue_subject=dialogue_subject)
    subject_dependency = dependencies[0]
    continuity = ContinuityPolicy(
        may_establish_subject=True,
        may_continue_topic=False,
        required_dependencies=(subject_dependency,),
    )
    return AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_person,
        dialogue_subject=dialogue_subject,
        dependencies=dependencies,
        continuity=continuity,
        copy_inputs=_build_copy_inputs(
            build_input,
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_person,
            request_class=request_class,
        ),
        audit=audits,
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


def _continuation_carry_valid(
    build_input: AnswerContractBuildInput,
    *,
    dialogue_subject: PersonDisplay | None,
    request_class: RequestClass | None,
) -> bool:
    context = build_input.context
    if dialogue_subject is None:
        return False
    requires_carry = request_class in (
        RequestClass.fact_continuation,
        RequestClass.accepted_offer_person,
    ) or (
        context.subject_origin is SubjectOrigin.inherited
        and request_class
        in (RequestClass.direct_identification, RequestClass.person_overview)
    )
    if not requires_carry:
        return True
    subject_id = dialogue_subject.person_id
    cited = context.cited_source_ids
    revalidated = context.revalidated_source_ids
    return subject_id in cited and subject_id in revalidated


def _carry_failure_reason(
    build_input: AnswerContractBuildInput,
    *,
    dialogue_subject: PersonDisplay | None,
) -> AnswerReason | None:
    context = build_input.context
    if dialogue_subject is None:
        return None
    subject_id = dialogue_subject.person_id
    cited = context.cited_source_ids
    revalidated = context.revalidated_source_ids
    if not cited and not revalidated:
        return AnswerReason.indeterminate_relevance
    if not cited:
        return AnswerReason.revoked_dependency
    if subject_id not in cited:
        return AnswerReason.irrelevant_evidence
    if not revalidated or subject_id not in revalidated:
        return AnswerReason.revoked_dependency
    return None


def _abstain_reason(
    build_input: AnswerContractBuildInput,
    *,
    checked: Sequence[_Checked],
    excluded: Sequence[_Invalid],
    audits: tuple[RelevanceAudit, ...],
    dialogue_subject: PersonDisplay | None,
    subject_unauthorized: bool,
    request_class: RequestClass | None,
) -> AnswerReason:
    context = build_input.context
    if build_input.abstain_reason is not None:
        if build_input.abstain_reason not in _ABSTAIN_REASONS:
            raise AnswerContractBuilderError(
                "abstain_reason must be a closed abstain reason"
            )
        return build_input.abstain_reason

    if request_class is RequestClass.memory_recall:
        has_admissible_hit = any(entry.kind is EvidenceKind.memory for entry in checked)
        return (
            AnswerReason.indeterminate_relevance
            if has_admissible_hit
            else AnswerReason.no_data
        )
    if subject_unauthorized:
        return (
            AnswerReason.unverified_ownership
            if context.dialogue_subject_id is not None
            and build_input.admission.person_authorized(context.dialogue_subject_id)
            else AnswerReason.unauthorized_access
        )
    if context.resolution is ResolutionKind.not_found:
        return AnswerReason.not_found

    requires_carry = request_class in (
        RequestClass.fact_continuation,
        RequestClass.accepted_offer_person,
    ) or (
        context.subject_origin is SubjectOrigin.inherited
        and request_class
        in (RequestClass.direct_identification, RequestClass.person_overview)
    )
    if (
        requires_carry
        and dialogue_subject is not None
        and not _continuation_carry_valid(
            build_input,
            dialogue_subject=dialogue_subject,
            request_class=request_class,
        )
    ):
        carry_reason = _carry_failure_reason(
            build_input, dialogue_subject=dialogue_subject
        )
        if carry_reason is not None:
            return carry_reason

    check = context.fact_continuation_check
    if (
        request_class
        in (
            RequestClass.fact_continuation,
            RequestClass.accepted_offer_fact,
        )
        and check is not None
        and not check.is_valid
    ):
        if check.status is FactContinuationStatus.revoked_or_unauthorized:
            return AnswerReason.revoked_dependency
        if check.status is FactContinuationStatus.incomplete_sources:
            return AnswerReason.revoked_dependency
        if check.status in (
            FactContinuationStatus.missing_ownership,
            FactContinuationStatus.mixed_subjects,
        ):
            return AnswerReason.unverified_ownership
        return AnswerReason.no_data
    if request_class is RequestClass.accepted_offer_fact:
        if check is None:
            return AnswerReason.indeterminate_relevance
        if (
            not check.cited_fact_ids
            or not check.revalidated_fact_ids
            or not context.cited_source_ids
            or not context.revalidated_source_ids
        ):
            return AnswerReason.revoked_dependency

    if request_class is RequestClass.accepted_offer_memory:
        cited = context.cited_source_ids
        revalidated = context.revalidated_source_ids
        if not cited or not revalidated:
            return AnswerReason.revoked_dependency
        if not set(cited).issubset(set(revalidated)):
            return AnswerReason.revoked_dependency
        if any(invalid.admission_denied for invalid in excluded):
            return AnswerReason.revoked_dependency
        if any(audit.state is RelevanceState.indeterminate for audit in audits):
            return AnswerReason.indeterminate_relevance
        if any(audit.state is RelevanceState.irrelevant for audit in audits):
            return AnswerReason.irrelevant_evidence
        return AnswerReason.no_data

    if any(invalid.admission_denied for invalid in excluded):
        return AnswerReason.unauthorized_access
    if any(audit.state is RelevanceState.indeterminate for audit in audits):
        return AnswerReason.indeterminate_relevance
    if request_class is RequestClass.event_upcoming:
        return AnswerReason.no_data
    if any(audit.state is RelevanceState.irrelevant for audit in audits):
        return AnswerReason.irrelevant_evidence
    if dialogue_subject is None and subject_unauthorized:
        return AnswerReason.unauthorized_access
    return AnswerReason.no_data


def _abstain_retains_subject(
    build_input: AnswerContractBuildInput,
    *,
    reason: AnswerReason,
    dialogue_subject: PersonDisplay | None,
    request_class: RequestClass | None,
) -> bool:
    if dialogue_subject is None:
        return False
    if reason in (
        AnswerReason.revoked_dependency,
        AnswerReason.unauthorized_access,
        AnswerReason.unverified_ownership,
        AnswerReason.unavailable_access,
        AnswerReason.unsupported_answer_class,
    ):
        return False
    if request_class is RequestClass.fact_continuation and not (
        _continuation_carry_valid(
            build_input,
            dialogue_subject=dialogue_subject,
            request_class=request_class,
        )
    ):
        return False
    check = build_input.context.fact_continuation_check
    if (
        request_class
        in (
            RequestClass.fact_continuation,
            RequestClass.accepted_offer_fact,
        )
        and check is not None
        and not check.is_valid
    ):
        return False
    return request_class in (
        RequestClass.topic_fact,
        RequestClass.general_person_facts,
        RequestClass.fact_continuation,
        RequestClass.relationship_role,
    )


def _build_abstain_or_subject_only(
    build_input: AnswerContractBuildInput,
    *,
    checked: Sequence[_Checked],
    excluded: Sequence[_Invalid],
    audits: tuple[RelevanceAudit, ...],
    dialogue_subject: PersonDisplay | None,
    subject_unauthorized: bool,
    now: datetime,
    request_class: RequestClass | None,
    selected_topic: str | None,
) -> AnswerContract:
    del selected_topic
    if (
        request_class
        in (
            RequestClass.direct_identification,
            RequestClass.person_overview,
            RequestClass.accepted_offer_person,
        )
        and dialogue_subject is not None
        and _continuation_carry_valid(
            build_input,
            dialogue_subject=dialogue_subject,
            request_class=request_class,
        )
    ):
        return _subject_only_grounded_contract(
            build_input,
            dialogue_subject=dialogue_subject,
            request_class=request_class,
            now=now,
            audits=audits,
        )

    reason = _abstain_reason(
        build_input,
        checked=checked,
        excluded=excluded,
        audits=audits,
        dialogue_subject=dialogue_subject,
        subject_unauthorized=subject_unauthorized,
        request_class=request_class,
    )
    retain_subject = _abstain_retains_subject(
        build_input,
        reason=reason,
        dialogue_subject=dialogue_subject,
        request_class=request_class,
    )
    subject = dialogue_subject if retain_subject else None
    if subject is not None:
        dependencies = derive_dependencies(dialogue_subject=subject)
        continuity = ContinuityPolicy(
            may_establish_subject=True,
            may_continue_topic=False,
            required_dependencies=dependencies,
        )
    else:
        dependencies = ()
        continuity = ContinuityPolicy()
    return AnswerContract(
        decision=AnswerDecision.abstain,
        reason=reason,
        dialogue_subject=subject,
        dependencies=dependencies,
        continuity=continuity,
        copy_inputs=_build_copy_inputs(
            build_input,
            decision=AnswerDecision.abstain,
            reason=reason,
            request_class=request_class,
            retained_subject=retain_subject,
        ),
        audit=audits,
        expression_allowed=build_input.expression_allowed,
        now=now,
    )


__all__ = [
    "AnswerContractBuildInput",
    "AnswerContractBuilder",
    "AnswerContractBuilderError",
    "ContractEvidenceRecord",
    "build_answer_contract",
]
