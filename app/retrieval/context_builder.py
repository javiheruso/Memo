import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from app.domain.answer_contract import (
    AnswerContractError,
    EventOwnership,
    FactOwnership,
    MediaOwnership,
    MediaParticipant,
    MemoryOwnership,
    ParticipantRole,
    PersonDisplay,
    Provenance,
    RelationshipOwnership,
)
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    FactStatus,
    Intent,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    invert_relationship_type,
)
from app.domain.evidence_metadata import RetrievalOrigin
from app.domain.provisional_referent import ProvisionalReferent
from app.models import Event, Fact, Memory, Person, Relationship
from app.policies.trust import (
    epistemic_kind_for_fact,
    epistemic_kind_for_relationship,
    filter_sensitive_memories,
    is_answerable_fact_status,
    is_answerable_relationship_status,
)
from app.retrieval.entity_resolver import PersonCandidate, Resolution, ResolutionKind
from app.retrieval.fact_topics import FactTopic
from app.retrieval.query_descriptor import (
    FactContinuationCheck,
    MediaScope,
    MemoryRecallQueryDescriptor,
    PersonQueryMode,
    RequestClass,
    SubjectOrigin,
    TemporalScope,
    _coerce_enum,
    _freeze_unique_strings,
    _freeze_unique_uuids,
)
from app.retrieval.semantic_retriever import SemanticSearchResult
from app.retrieval.structured_retriever import PersonData


def _enum_value(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


def _normalize_source_type(value: Any) -> str | None:
    if value is None:
        return None
    return str(_enum_value(value))


def _optional_loaded_text(record: Any, field_name: str) -> str | None:
    """Read an already-loaded optional text column without lazy attribute access."""
    data = getattr(record, "__dict__", None)
    if isinstance(data, dict) and field_name in data:
        value = data[field_name]
        return value if isinstance(value, str) else None
    return None


def _normalize_label(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _coerce_optional_uuid(value: Any, field_name: str) -> uuid.UUID | None:
    if value is None:
        return None
    if not isinstance(value, uuid.UUID):
        raise AnswerContractError(f"{field_name} must be a UUID")
    return value


def _coerce_optional_sensitivity(value: Any) -> SensitivityLevel | None:
    if value is None:
        return None
    if isinstance(value, SensitivityLevel):
        return value
    return SensitivityLevel(value)


def _coerce_optional_origin(value: Any) -> RetrievalOrigin | None:
    if value is None:
        return None
    if isinstance(value, RetrievalOrigin):
        return value
    return RetrievalOrigin(value)


def _coerce_optional_relationship_type(
    value: Any, field_name: str
) -> RelationshipType | None:
    if value is None:
        return None
    if isinstance(value, RelationshipType):
        return value
    try:
        return RelationshipType(value)
    except (TypeError, ValueError) as exc:
        raise AnswerContractError(f"{field_name} must be a relationship type") from exc


def _freeze_participant_roles(
    participants: Any, field_name: str
) -> tuple[ParticipantRole, ...]:
    if participants is None:
        return ()
    if isinstance(participants, (str, bytes, bytearray)):
        raise AnswerContractError(f"{field_name} must be a sequence")
    try:
        items = tuple(participants)
    except TypeError as exc:
        raise AnswerContractError(f"{field_name} must be a sequence") from exc
    seen: set[uuid.UUID] = set()
    for participant in items:
        if not isinstance(participant, ParticipantRole):
            raise AnswerContractError(
                f"{field_name} entries must be ParticipantRole values"
            )
        if participant.person_id in seen:
            raise AnswerContractError(f"{field_name} must not repeat a person")
        seen.add(participant.person_id)
    return items


def _freeze_person_displays(
    participants: Any, field_name: str
) -> tuple[PersonDisplay, ...]:
    if participants is None:
        return ()
    if isinstance(participants, (str, bytes, bytearray)):
        raise AnswerContractError(f"{field_name} must be a sequence")
    try:
        items = tuple(participants)
    except TypeError as exc:
        raise AnswerContractError(f"{field_name} must be a sequence") from exc
    seen: set[uuid.UUID] = set()
    for participant in items:
        if not isinstance(participant, PersonDisplay):
            raise AnswerContractError(
                f"{field_name} entries must be PersonDisplay values"
            )
        if participant.person_id in seen:
            raise AnswerContractError(f"{field_name} must not repeat a person")
        seen.add(participant.person_id)
    return items


def _freeze_media_participants(
    participants: Any, field_name: str
) -> tuple[MediaParticipant, ...]:
    if participants is None:
        return ()
    if isinstance(participants, (str, bytes, bytearray)):
        raise AnswerContractError(f"{field_name} must be a sequence")
    try:
        items = tuple(participants)
    except TypeError as exc:
        raise AnswerContractError(f"{field_name} must be a sequence") from exc
    seen: set[uuid.UUID] = set()
    for participant in items:
        if not isinstance(participant, MediaParticipant):
            raise AnswerContractError(
                f"{field_name} entries must be MediaParticipant values"
            )
        if participant.person_id in seen:
            raise AnswerContractError(f"{field_name} must not repeat a person")
        seen.add(participant.person_id)
    return items


@dataclass(frozen=True)
class RelationshipItem:
    entity_id: uuid.UUID
    other_display_name: str
    relationship_type: RelationshipType
    status: RelationshipStatus
    epistemic: EpistemicKind
    related_person_id: uuid.UUID | None = None
    source_id: uuid.UUID | None = None
    source_type: str | None = None
    source_label: str | None = None
    person_a_id: uuid.UUID | None = None
    person_b_id: uuid.UUID | None = None
    stored_relationship_type: RelationshipType | None = None
    oriented_relationship_type: RelationshipType | None = None
    oriented_from_person_id: uuid.UUID | None = None
    oriented_to_person_id: uuid.UUID | None = None
    sensitivity_level: SensitivityLevel | None = None
    retrieval_origin: RetrievalOrigin | None = None

    def __post_init__(self) -> None:
        relationship_type = _coerce_optional_relationship_type(
            self.relationship_type, "relationship_type"
        )
        if relationship_type is None:
            raise AnswerContractError("relationship_type must not be None")
        stored_type = _coerce_optional_relationship_type(
            self.stored_relationship_type, "stored_relationship_type"
        )
        oriented_type = _coerce_optional_relationship_type(
            self.oriented_relationship_type, "oriented_relationship_type"
        )
        if oriented_type is None:
            oriented_type = relationship_type
        if oriented_type != relationship_type:
            raise AnswerContractError(
                "oriented_relationship_type must match relationship_type"
            )
        object.__setattr__(self, "relationship_type", relationship_type)
        object.__setattr__(self, "stored_relationship_type", stored_type)
        object.__setattr__(self, "oriented_relationship_type", oriented_type)

        source_id = _coerce_optional_uuid(self.source_id, "source_id")
        object.__setattr__(self, "source_id", source_id)
        object.__setattr__(
            self, "source_type", _normalize_source_type(self.source_type)
        )
        object.__setattr__(self, "source_label", _normalize_label(self.source_label))

        person_a_id = _coerce_optional_uuid(self.person_a_id, "person_a_id")
        person_b_id = _coerce_optional_uuid(self.person_b_id, "person_b_id")
        related_person_id = _coerce_optional_uuid(
            self.related_person_id, "related_person_id"
        )
        oriented_from = _coerce_optional_uuid(
            self.oriented_from_person_id, "oriented_from_person_id"
        )
        oriented_to = _coerce_optional_uuid(
            self.oriented_to_person_id, "oriented_to_person_id"
        )
        object.__setattr__(self, "person_a_id", person_a_id)
        object.__setattr__(self, "person_b_id", person_b_id)
        object.__setattr__(self, "related_person_id", related_person_id)
        object.__setattr__(self, "oriented_from_person_id", oriented_from)
        object.__setattr__(self, "oriented_to_person_id", oriented_to)

        if (person_a_id is None) != (person_b_id is None):
            raise AnswerContractError(
                "relationship metadata must keep both endpoints or neither"
            )
        if person_a_id is not None and person_a_id == person_b_id:
            raise AnswerContractError(
                "relationship metadata requires two distinct endpoints"
            )
        if (oriented_from is None) != (oriented_to is None):
            raise AnswerContractError(
                "relationship orientation must keep both endpoints or neither"
            )
        if oriented_from is not None:
            if person_a_id is None or person_b_id is None:
                raise AnswerContractError(
                    "oriented relationship metadata requires stored endpoints"
                )
            if oriented_from == oriented_to:
                raise AnswerContractError(
                    "relationship orientation requires two distinct endpoints"
                )
            if {oriented_from, oriented_to} != {person_a_id, person_b_id}:
                raise AnswerContractError(
                    "relationship orientation must preserve the stored endpoints"
                )
            if stored_type is not None:
                expected = (
                    stored_type
                    if oriented_from == person_a_id
                    else invert_relationship_type(stored_type)
                )
                if oriented_type != expected:
                    raise AnswerContractError(
                        "oriented relationship type must match stored type and "
                        "direction"
                    )

        object.__setattr__(
            self,
            "sensitivity_level",
            _coerce_optional_sensitivity(self.sensitivity_level),
        )
        object.__setattr__(
            self, "retrieval_origin", _coerce_optional_origin(self.retrieval_origin)
        )

    @property
    def sensitivity(self) -> SensitivityLevel | None:
        return self.sensitivity_level

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source_id=self.source_id,
            source_type=self.source_type,
            label=self.source_label,
        )

    @property
    def contract_ready(self) -> bool:
        return self.contract_ownership() is not None

    @property
    def ownership(self) -> RelationshipOwnership | None:
        return self.contract_ownership()

    def contract_ownership(self) -> RelationshipOwnership | None:
        if (
            self.person_a_id is None
            or self.person_b_id is None
            or self.stored_relationship_type is None
            or self.oriented_from_person_id is None
            or self.oriented_to_person_id is None
        ):
            return None
        return RelationshipOwnership(
            person_a_id=self.person_a_id,
            person_b_id=self.person_b_id,
            relationship_type=self.stored_relationship_type,
            oriented_from_person_id=self.oriented_from_person_id,
            oriented_to_person_id=self.oriented_to_person_id,
        )


@dataclass(frozen=True)
class FactItem:
    entity_id: uuid.UUID
    text: str
    status: str
    epistemic: EpistemicKind
    fact_type: str | None = None
    source_id: uuid.UUID | None = None
    source_type: str | None = None
    source_label: str | None = None
    subject_person_id: uuid.UUID | None = None
    related_person_id: uuid.UUID | None = None
    sensitivity_level: SensitivityLevel | None = None
    retrieval_origin: RetrievalOrigin | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "source_id", _coerce_optional_uuid(self.source_id, "source_id")
        )
        object.__setattr__(
            self, "source_type", _normalize_source_type(self.source_type)
        )
        object.__setattr__(self, "source_label", _normalize_label(self.source_label))
        object.__setattr__(
            self,
            "subject_person_id",
            _coerce_optional_uuid(self.subject_person_id, "subject_person_id"),
        )
        object.__setattr__(
            self,
            "related_person_id",
            _coerce_optional_uuid(self.related_person_id, "related_person_id"),
        )
        object.__setattr__(
            self,
            "sensitivity_level",
            _coerce_optional_sensitivity(self.sensitivity_level),
        )
        object.__setattr__(
            self, "retrieval_origin", _coerce_optional_origin(self.retrieval_origin)
        )

    @property
    def sensitivity(self) -> SensitivityLevel | None:
        return self.sensitivity_level

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source_id=self.source_id,
            source_type=self.source_type,
            label=self.source_label,
        )

    @property
    def contract_ready(self) -> bool:
        return self.contract_ownership() is not None

    @property
    def ownership(self) -> FactOwnership | None:
        return self.contract_ownership()

    def contract_ownership(self) -> FactOwnership | None:
        if self.subject_person_id is None:
            return None
        return FactOwnership(
            subject_person_id=self.subject_person_id,
            related_person_id=self.related_person_id,
        )


@dataclass(frozen=True)
class MemoryItem:
    entity_id: uuid.UUID
    title: str | None
    narrative: str
    memory_status: MemoryStatus
    epistemic: EpistemicKind
    participants: tuple[ParticipantRole, ...] = ()
    source_id: uuid.UUID | None = None
    source_type: str | None = None
    source_label: str | None = None
    sensitivity_level: SensitivityLevel | None = None
    retrieval_origin: RetrievalOrigin | None = None
    verbalizable_participants: tuple[PersonDisplay, ...] = ()
    approx_period_text: str | None = None
    place_text: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "participants",
            _freeze_participant_roles(self.participants, "participants"),
        )
        object.__setattr__(
            self,
            "verbalizable_participants",
            _freeze_person_displays(
                self.verbalizable_participants, "verbalizable_participants"
            ),
        )
        object.__setattr__(
            self, "source_id", _coerce_optional_uuid(self.source_id, "source_id")
        )
        object.__setattr__(
            self, "source_type", _normalize_source_type(self.source_type)
        )
        object.__setattr__(self, "source_label", _normalize_label(self.source_label))
        object.__setattr__(
            self,
            "sensitivity_level",
            _coerce_optional_sensitivity(self.sensitivity_level),
        )
        object.__setattr__(
            self, "retrieval_origin", _coerce_optional_origin(self.retrieval_origin)
        )
        for field_name in ("approx_period_text", "place_text"):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{field_name} must be a string or None")

    @property
    def sensitivity(self) -> SensitivityLevel | None:
        return self.sensitivity_level

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source_id=self.source_id,
            source_type=self.source_type,
            label=self.source_label,
        )

    @property
    def contract_ready(self) -> bool:
        return bool(self.participants)

    @property
    def ownership(self) -> MemoryOwnership | None:
        return self.contract_ownership()

    @property
    def verbalizable_related_participants(self) -> tuple[PersonDisplay, ...]:
        """Compatibility alias for the per-memory verbalizable projection."""

        return self.verbalizable_participants

    def contract_ownership(self) -> MemoryOwnership | None:
        if not self.participants:
            return None
        return MemoryOwnership(participants=self.participants)


@dataclass(frozen=True)
class EventItem:
    entity_id: uuid.UUID
    title: str
    start_at: datetime
    status: EventStatus
    participants: tuple[ParticipantRole, ...] = ()
    source_id: uuid.UUID | None = None
    source_type: str | None = None
    source_label: str | None = None
    sensitivity_level: SensitivityLevel | None = None
    retrieval_origin: RetrievalOrigin | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "participants",
            _freeze_participant_roles(self.participants, "participants"),
        )
        object.__setattr__(
            self, "source_id", _coerce_optional_uuid(self.source_id, "source_id")
        )
        object.__setattr__(
            self, "source_type", _normalize_source_type(self.source_type)
        )
        object.__setattr__(self, "source_label", _normalize_label(self.source_label))
        object.__setattr__(
            self,
            "sensitivity_level",
            _coerce_optional_sensitivity(self.sensitivity_level),
        )
        object.__setattr__(
            self, "retrieval_origin", _coerce_optional_origin(self.retrieval_origin)
        )

    @property
    def sensitivity(self) -> SensitivityLevel | None:
        return self.sensitivity_level

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source_id=self.source_id,
            source_type=self.source_type,
            label=self.source_label,
        )

    @property
    def contract_ready(self) -> bool:
        return bool(self.participants)

    @property
    def ownership(self) -> EventOwnership | None:
        return self.contract_ownership()

    def contract_ownership(self) -> EventOwnership | None:
        if not self.participants:
            return None
        return EventOwnership(participants=self.participants)


@dataclass(frozen=True)
class MediaItem:
    """Metadata-only rendering of a stored media row.

    Carries exactly the columns a caregiver may have filled in (type, caption,
    approximate date, place) and nothing else. There is never an interpretation
    of the image content here, so no responder can describe what a photo
    "shows" from this item.

    The additive ownership metadata only comes from original ``MediaPerson``
    rows. A primary media row only associated through ``Person.primary_media_id``
    remains available to legacy renderers for compatibility, but has no
    established participant ownership and is not contract-ready.
    """

    entity_id: uuid.UUID
    media_type: str
    title: str | None
    description: str | None
    approx_date: date | None
    place_text: str | None
    participants: tuple[MediaParticipant, ...] = ()
    source_id: uuid.UUID | None = None
    source_type: str | None = None
    source_label: str | None = None
    sensitivity_level: SensitivityLevel | None = None
    retrieval_origin: RetrievalOrigin | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "participants",
            _freeze_media_participants(self.participants, "participants"),
        )
        object.__setattr__(
            self, "source_id", _coerce_optional_uuid(self.source_id, "source_id")
        )
        object.__setattr__(
            self, "source_type", _normalize_source_type(self.source_type)
        )
        object.__setattr__(self, "source_label", _normalize_label(self.source_label))
        object.__setattr__(
            self,
            "sensitivity_level",
            _coerce_optional_sensitivity(self.sensitivity_level),
        )
        object.__setattr__(
            self, "retrieval_origin", _coerce_optional_origin(self.retrieval_origin)
        )

    @property
    def sensitivity(self) -> SensitivityLevel | None:
        return self.sensitivity_level

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source_id=self.source_id,
            source_type=self.source_type,
            label=self.source_label,
        )

    @property
    def primary_participants(self) -> tuple[MediaParticipant, ...]:
        return tuple(
            participant for participant in self.participants if participant.is_primary
        )

    @property
    def contract_ready(self) -> bool:
        return bool(self.participants)

    @property
    def ownership(self) -> MediaOwnership | None:
        return self.contract_ownership()

    def contract_ownership(self) -> MediaOwnership | None:
        if not self.participants:
            return None
        return MediaOwnership(participants=self.participants)


@dataclass(frozen=True)
class AnswerContext:
    """The minimal, epistemically-tagged context handed to a responder.

    The responder only ever sees this context. Verified relations and facts
    live in one list, memories in another, and each item carries an explicit
    epistemic kind; nothing is merged across categories, so a memory can never
    be presented as a verified fact and the responder cannot invent data.
    Events keep their own status so a planned or confirmed event is never
    phrased as a completed one. ``now`` is a code-provided clock (UTC) so any
    day/date/time statement is grounded in the application's time, never the
    model's or the responder's own knowledge. ``follow_up_topic`` is set only
    when a possessive follow-up carried the previous person forward; it holds
    a natural Spanish noun phrase for an honest "no data about that yet" reply.
    """

    intent: Intent
    term: str | None = None
    resolution: ResolutionKind | None = None
    follow_up_topic: str | None = None
    accepted_offer: bool = False
    relationship_role: str | None = None
    candidates: list[PersonCandidate] = field(default_factory=list)
    person: PersonCandidate | None = None
    verified_relations: list[RelationshipItem] = field(default_factory=list)
    probable_relations: list[RelationshipItem] = field(default_factory=list)
    facts: list[FactItem] = field(default_factory=list)
    memories: list[MemoryItem] = field(default_factory=list)
    events: list[EventItem] = field(default_factory=list)
    media: list[MediaItem] = field(default_factory=list)
    policies: list[str] = field(default_factory=list)
    sensitive_topic_requested: str | None = None
    # True when only generic sensitive vocabulary matched a person-specific
    # configured topic. The requested label is then a neutral stand-in, not the
    # configured personal topic.
    sensitive_topic_generic: bool = False
    sensitive_redirect_topic: str | None = None
    blocked_sensitive_topics: tuple[str, ...] = ()
    # A user-authored, unverified conversational referent. It is deliberately
    # not an entity item: it has no id, never appears in ``allowed_sources`` and
    # can never become a fact, relationship, memory, claim, source or gap.
    provisional_referent: ProvisionalReferent | None = None
    # B3.1 relational context extensions. ``related_people`` are additional
    # stored people the answer truthfully references (the related target for
    # ``relation_person`` or the anchor for ``related_fact``). They are allowed
    # as ``person.related`` sources, never as the subject.
    related_people: list[PersonCandidate] = field(default_factory=list)
    relational_pattern: str | None = None
    relation_label: str | None = None
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Additive R3.2a request-descriptor metadata. Producer values are carried
    # verbatim; callers never infer authorization, resolution or revalidation
    # from these fields alone.
    fact_topic: FactTopic | None = None
    request_class: RequestClass | None = None
    person_query_mode: PersonQueryMode | None = None
    activity: str | None = None
    fact_types: tuple[str, ...] = ()
    relationship_types: tuple[str, ...] = ()
    query_relationship_types: tuple[str, ...] = ()
    allowed_roles: tuple[str, ...] | None = None
    dialogue_subject_id: uuid.UUID | None = None
    claim_subject_id: uuid.UUID | None = None
    subject_origin: SubjectOrigin | None = None
    cited_source_ids: tuple[uuid.UUID, ...] = ()
    revalidated_source_ids: tuple[uuid.UUID, ...] = ()
    fact_continuation_check: FactContinuationCheck | None = None
    temporal_scope: TemporalScope | None = None
    media_scope: MediaScope | None = None
    memory_recall_descriptor: MemoryRecallQueryDescriptor | None = None
    semantic_only: bool = False

    def __post_init__(self) -> None:
        if self.fact_topic is not None and not isinstance(self.fact_topic, FactTopic):
            object.__setattr__(self, "fact_topic", FactTopic(self.fact_topic))
        if self.request_class is not None:
            object.__setattr__(
                self,
                "request_class",
                _coerce_enum(RequestClass, self.request_class, "request_class"),
            )
        if self.person_query_mode is not None:
            object.__setattr__(
                self,
                "person_query_mode",
                _coerce_enum(
                    PersonQueryMode, self.person_query_mode, "person_query_mode"
                ),
            )
        if self.subject_origin is not None:
            object.__setattr__(
                self,
                "subject_origin",
                _coerce_enum(SubjectOrigin, self.subject_origin, "subject_origin"),
            )
        object.__setattr__(
            self, "fact_types", _freeze_unique_strings(self.fact_types, "fact_types")
        )
        object.__setattr__(
            self,
            "relationship_types",
            _freeze_unique_strings(self.relationship_types, "relationship_types"),
        )
        object.__setattr__(
            self,
            "query_relationship_types",
            _freeze_unique_strings(
                self.query_relationship_types, "query_relationship_types"
            ),
        )
        if self.allowed_roles is not None:
            object.__setattr__(
                self,
                "allowed_roles",
                _freeze_unique_strings(self.allowed_roles, "allowed_roles"),
            )
        for field_name in (
            "dialogue_subject_id",
            "claim_subject_id",
        ):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, uuid.UUID):
                raise TypeError(f"{field_name} must be a UUID or None")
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
        if self.fact_continuation_check is not None and not isinstance(
            self.fact_continuation_check, FactContinuationCheck
        ):
            raise TypeError("fact_continuation_check must be FactContinuationCheck")
        if self.temporal_scope is not None and not isinstance(
            self.temporal_scope, TemporalScope
        ):
            raise TypeError("temporal_scope must be TemporalScope")
        if self.media_scope is not None and not isinstance(
            self.media_scope, MediaScope
        ):
            raise TypeError("media_scope must be MediaScope")
        if self.memory_recall_descriptor is not None and not isinstance(
            self.memory_recall_descriptor, MemoryRecallQueryDescriptor
        ):
            raise TypeError(
                "memory_recall_descriptor must be a MemoryRecallQueryDescriptor"
            )
        if not isinstance(self.semantic_only, bool):
            raise TypeError("semantic_only must be a boolean")

    @property
    def contract_ready_media(self) -> tuple[MediaItem, ...]:
        """Media items with original participant ownership, ready for a contract."""
        return tuple(item for item in self.media if item.contract_ready)


def contract_ready_media_items(context: AnswerContext) -> tuple[MediaItem, ...]:
    """Return only media with established original-record participant ownership."""
    return tuple(item for item in context.media if item.contract_ready)


class ContextBuilder:
    """Build an ``AnswerContext`` applying the trust-model policies in code."""

    def build_from_resolution(
        self, resolution: Resolution, intent: Intent
    ) -> AnswerContext:
        if resolution.kind == ResolutionKind.ambiguous:
            return AnswerContext(
                intent=intent,
                term=resolution.term,
                resolution=resolution.kind,
                candidates=resolution.candidates,
                policies=[
                    (
                        "do_not_collapse_ambiguity: multiple candidates surfaced, "
                        "no arbitrary pick"
                    )
                ],
            )
        return AnswerContext(
            intent=intent,
            term=resolution.term,
            resolution=resolution.kind,
            policies=["do_not_invent: no stored data, acknowledge unknown"],
        )

    def build_from_person_data(
        self,
        data: PersonData,
        resolution: Resolution,
        intent: Intent = Intent.person_query,
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> AnswerContext:
        answerable_relationships = [
            relationship
            for relationship in data.relationships
            if is_answerable_relationship_status(relationship.status)
        ]
        withheld_relationships = [
            relationship
            for relationship in data.relationships
            if not is_answerable_relationship_status(relationship.status)
        ]
        verified_relations: list[RelationshipItem] = []
        probable_relations: list[RelationshipItem] = []
        for relationship in answerable_relationships:
            item = self.relationship_item(
                relationship,
                data.person.id,
                retrieval_origin=retrieval_origin,
            )
            if item.epistemic == EpistemicKind.verified_fact:
                verified_relations.append(item)
            else:
                probable_relations.append(item)

        answerable_facts = [
            fact for fact in data.facts if is_answerable_fact_status(fact.status)
        ]
        withheld_facts = [
            fact for fact in data.facts if not is_answerable_fact_status(fact.status)
        ]
        facts = [
            self.fact_item(fact, retrieval_origin=retrieval_origin)
            for fact in answerable_facts
        ]

        safe_memories, filtered_memories = filter_sensitive_memories(data.memories)
        policies: list[str] = []
        policies.extend(
            self._withheld_status_policies(
                facts=withheld_facts,
                relationships=withheld_relationships,
            )
        )
        if filtered_memories:
            policies.append(
                "sensitive_content_filtered: "
                f"{len(filtered_memories)} high-sensitivity memories excluded"
            )
        memories = [
            self.memory_item(memory, retrieval_origin=retrieval_origin)
            for memory in safe_memories
        ]

        events = [
            self.event_item(event, retrieval_origin=retrieval_origin)
            for event in data.events
        ]

        media = [
            self.media_item(item, retrieval_origin=retrieval_origin)
            for item in data.media
        ]

        return AnswerContext(
            intent=intent,
            term=resolution.term,
            resolution=ResolutionKind.resolved,
            person=resolution.person,
            verified_relations=verified_relations,
            probable_relations=probable_relations,
            facts=facts,
            memories=memories,
            events=events,
            media=media,
            policies=policies,
        )

    def build_from_relationship_query(
        self,
        person: Person | None,
        role: str,
        relationships: list[Relationship],
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.relational,
    ) -> AnswerContext:
        """Build a context for an explicit role question about an active person.

        Only verified and probable relationships are answerable; pending or
        rejected rows are withheld exactly like any other relationship answer.
        ``person`` is the resolved subject from the current conversation, and
        ``None`` means no safe subject exists, so the responder must not guess.
        """
        verified_relations: list[RelationshipItem] = []
        probable_relations: list[RelationshipItem] = []
        withheld: list[Relationship] = []
        if person is not None:
            for relationship in relationships:
                if not is_answerable_relationship_status(relationship.status):
                    withheld.append(relationship)
                    continue
                item = self.relationship_item(
                    relationship,
                    person.id,
                    retrieval_origin=retrieval_origin,
                )
                if item.epistemic == EpistemicKind.verified_fact:
                    verified_relations.append(item)
                else:
                    probable_relations.append(item)

        policies: list[str] = []
        if withheld:
            policies.extend(
                self._withheld_status_policies(
                    facts=[],
                    relationships=withheld,
                )
            )
        return AnswerContext(
            intent=Intent.person_query,
            term=role,
            resolution=(ResolutionKind.resolved if person is not None else None),
            person=(
                PersonCandidate(id=person.id, display_name=person.display_name)
                if person is not None
                else None
            ),
            verified_relations=verified_relations,
            probable_relations=probable_relations,
            policies=policies,
            relationship_role=role,
            request_class=RequestClass.relationship_role,
            relation_label=role,
            subject_origin=(SubjectOrigin.inherited if person is not None else None),
        )

    def build_from_memories(
        self,
        memories: list[Memory],
        *,
        term: str | None = None,
        intent: Intent = Intent.memory_query,
        filtered_count: int = 0,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> AnswerContext:
        """Wrap already-safe memory rows as ``memory`` epistemic items.

        Used by both semantic recall and verified continuation from a previous
        assistant offer. Sensitivity filtering is the caller's responsibility;
        ``filtered_count`` only records how many rows were withheld.
        """
        items = [
            self.memory_item(memory, retrieval_origin=retrieval_origin)
            for memory in memories
        ]
        policies: list[str] = []
        if filtered_count:
            policies.append(
                "sensitive_content_filtered: "
                f"{filtered_count} semantic memories excluded"
            )
        semantic_only = retrieval_origin is RetrievalOrigin.semantic
        return AnswerContext(
            intent=intent,
            term=term,
            memories=items,
            policies=policies,
            request_class=(RequestClass.memory_recall if semantic_only else None),
            semantic_only=semantic_only,
        )

    def build_from_semantic_memories(
        self,
        result: SemanticSearchResult,
        *,
        term: str | None = None,
        intent: Intent = Intent.memory_query,
    ) -> AnswerContext:
        """Build a context from semantic memory hits for a ``memory_query``.

        Sensitivity filtering already happened inside the retriever; this only
        wraps the safe hits as ``memory`` epistemic items so no semantic hit is
        ever presented as a verified fact. A note is added to ``policies`` when
        hits were excluded.
        """
        return self.build_from_memories(
            [hit.memory for hit in result.hits],
            term=term,
            intent=intent,
            filtered_count=result.filtered_count,
            retrieval_origin=RetrievalOrigin.semantic,
        )

    @staticmethod
    def _withheld_status_policies(
        *,
        facts: list[Fact],
        relationships: list[Relationship],
    ) -> list[str]:
        """Name every withheld row so pending is never silently re-labelled."""
        policies: list[str] = []
        pending_facts = sum(fact.status == FactStatus.pending for fact in facts)
        rejected_facts = sum(fact.status == FactStatus.rejected for fact in facts)
        pending_relationships = sum(
            relationship.status == RelationshipStatus.pending
            for relationship in relationships
        )
        rejected_relationships = sum(
            relationship.status == RelationshipStatus.rejected
            for relationship in relationships
        )
        if pending_facts:
            policies.append(
                "pending_facts_withheld: "
                f"{pending_facts} pending facts excluded until verified"
            )
        if rejected_facts:
            policies.append(
                "rejected_facts_excluded: "
                f"{rejected_facts} rejected facts excluded from answers"
            )
        if pending_relationships:
            policies.append(
                "pending_relationships_withheld: "
                f"{pending_relationships} pending relationships excluded until verified"
            )
        if rejected_relationships:
            policies.append(
                "rejected_relationships_excluded: "
                f"{rejected_relationships} rejected relationships excluded from answers"
            )
        return policies

    @staticmethod
    def _source_metadata(record: Any) -> tuple[str | None, str | None]:
        source = getattr(record, "source", None)
        if source is None:
            return None, None
        return (
            _normalize_source_type(getattr(source, "source_type", None)),
            _normalize_label(getattr(source, "description", None)),
        )

    def relationship_item(
        self,
        relationship: Relationship,
        subject_id: uuid.UUID,
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> RelationshipItem:
        person_a_id = relationship.person_a_id
        person_b_id = relationship.person_b_id
        stored_type = _coerce_optional_relationship_type(
            relationship.relationship_type, "relationship_type"
        )
        if stored_type is None:
            raise AnswerContractError("relationship.relationship_type is required")
        if person_a_id == subject_id:
            other = relationship.person_b
            oriented_from, oriented_to = person_a_id, person_b_id
            oriented_type = stored_type
        else:
            other = relationship.person_a
            oriented_from, oriented_to = person_b_id, person_a_id
            oriented_type = invert_relationship_type(stored_type)
        source_type, source_label = self._source_metadata(relationship)
        status = relationship.status
        if not isinstance(status, RelationshipStatus):
            status = RelationshipStatus(status)
        return RelationshipItem(
            entity_id=relationship.id,
            other_display_name=other.display_name if other else "?",
            relationship_type=oriented_type,
            status=status,
            epistemic=epistemic_kind_for_relationship(status),
            related_person_id=other.id if other else None,
            source_id=relationship.source_id,
            source_type=source_type,
            source_label=source_label,
            person_a_id=person_a_id,
            person_b_id=person_b_id,
            stored_relationship_type=stored_type,
            oriented_relationship_type=oriented_type,
            oriented_from_person_id=oriented_from,
            oriented_to_person_id=oriented_to,
            sensitivity_level=relationship.sensitivity_level,
            retrieval_origin=retrieval_origin,
        )

    def fact_item(
        self,
        fact: Fact,
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> FactItem:
        source_type, source_label = self._source_metadata(fact)
        status = fact.status
        if not isinstance(status, FactStatus):
            status = FactStatus(status)
        return FactItem(
            entity_id=fact.id,
            text=self._fact_text(fact),
            status=status.value,
            epistemic=epistemic_kind_for_fact(status),
            fact_type=fact.fact_type,
            source_id=fact.source_id,
            source_type=source_type,
            source_label=source_label,
            subject_person_id=fact.subject_person_id,
            related_person_id=fact.related_person_id,
            sensitivity_level=fact.sensitivity_level,
            retrieval_origin=retrieval_origin,
        )

    def memory_item(
        self,
        memory: Memory,
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> MemoryItem:
        source_type, source_label = self._source_metadata(memory)
        participants = tuple(
            ParticipantRole(
                person_id=participant.person_id,
                role=(participant.role if getattr(participant, "role", None) else None),
            )
            for participant in (getattr(memory, "people", ()) or ())
        )
        status = memory.memory_status
        if not isinstance(status, MemoryStatus):
            status = MemoryStatus(status)
        return MemoryItem(
            entity_id=memory.id,
            title=memory.title,
            narrative=memory.narrative,
            memory_status=status,
            epistemic=EpistemicKind.memory,
            participants=participants,
            source_id=memory.source_id,
            source_type=source_type,
            source_label=source_label,
            sensitivity_level=memory.sensitivity_level,
            retrieval_origin=retrieval_origin,
            approx_period_text=_optional_loaded_text(memory, "approx_period_text"),
            place_text=_optional_loaded_text(memory, "place_text"),
        )

    def event_item(
        self,
        event: Event,
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> EventItem:
        source_type, source_label = self._source_metadata(event)
        participants = tuple(
            ParticipantRole(
                person_id=participant.person_id,
                role=(participant.role if getattr(participant, "role", None) else None),
            )
            for participant in (getattr(event, "people", ()) or ())
        )
        status = event.status
        if not isinstance(status, EventStatus):
            status = EventStatus(status)
        return EventItem(
            entity_id=event.id,
            title=event.title,
            start_at=event.start_at,
            status=status,
            participants=participants,
            source_id=event.source_id,
            source_type=source_type,
            source_label=source_label,
            sensitivity_level=event.sensitivity_level,
            retrieval_origin=retrieval_origin,
        )

    def media_item(
        self,
        media: Any,
        *,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
    ) -> MediaItem:
        source_type, source_label = self._source_metadata(media)
        participants = tuple(
            MediaParticipant(
                person_id=participant.person_id,
                is_primary=bool(getattr(participant, "is_primary", False)),
            )
            for participant in (getattr(media, "people", ()) or ())
        )
        return MediaItem(
            entity_id=media.id,
            media_type=media.media_type,
            title=media.title,
            description=media.description,
            approx_date=media.approx_date,
            place_text=media.place_text,
            participants=participants,
            source_id=media.source_id,
            source_type=source_type,
            source_label=source_label,
            sensitivity_level=media.sensitivity_level,
            retrieval_origin=retrieval_origin,
        )

    # Private aliases retained for existing internal callers/tests.
    def _relationship_item(
        self, relationship: Relationship, subject_id: uuid.UUID
    ) -> RelationshipItem:
        return self.relationship_item(relationship, subject_id)

    def _fact_item(self, fact: Fact) -> FactItem:
        return self.fact_item(fact)

    def _event_item(self, event: Event) -> EventItem:
        return self.event_item(event)

    @staticmethod
    def _fact_text(fact: Fact) -> str:
        parts = [part for part in (fact.value_text, fact.place_text) if part]
        return "; ".join(parts) if parts else f"({fact.fact_type})"


__all__ = [
    "AnswerContext",
    "ContextBuilder",
    "EventItem",
    "FactItem",
    "MediaItem",
    "MemoryItem",
    "RelationshipItem",
    "RetrievalOrigin",
    "contract_ready_media_items",
]
