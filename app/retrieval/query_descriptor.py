"""Additive typed query descriptor values for R3.2a.

The values in this module are pure and immutable. They let existing routing,
context-building and relevance code carry the closed request-scope inputs
required by the approved R2.1 specification without introducing a second
routing engine, a second conversational state or a duplicate descriptor:

* direct identification versus broad person overview;
* the explicit closed request class;
* explicit or inherited subject provenance;
* relational activity, fact types, orientation and role metadata;
* cited and freshly revalidated continuation sources;
* approved event temporal and media metadata scopes.

Caller-provided identifiers or flags are never treated as authorization or
resolution proof by these value types. They only preserve information produced
by the original routing, resolution, admission or revalidation steps.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.domain.enums import EventStatus, MediaType, RelationshipType


class RequestClass(StrEnum):
    """Closed request classes from the approved R2.1 relevance rules."""

    direct_identification = "direct_identification"
    person_overview = "person_overview"
    general_person_facts = "general_person_facts"
    topic_fact = "topic_fact"
    relation_person = "relation_person"
    relationship_role = "relationship_role"
    related_fact = "related_fact"
    event_upcoming = "event_upcoming"
    media_metadata = "media_metadata"
    memory_participant_activity = "memory_participant_activity"
    memory_recall = "memory_recall"
    fact_continuation = "fact_continuation"
    accepted_offer_memory = "accepted_offer_memory"
    accepted_offer_fact = "accepted_offer_fact"
    accepted_offer_person = "accepted_offer_person"
    accepted_offer_no_data = "accepted_offer_no_data"
    orientation = "orientation"
    general_chat = "general_chat"
    unknown = "unknown"


class PersonQueryMode(StrEnum):
    """Whether a person query asks direct identity or a broad overview."""

    direct_identification = "direct_identification"
    overview = "overview"


class SubjectOrigin(StrEnum):
    """Where the resolved subject came from in the original request."""

    explicit = "explicit"
    inherited = "inherited"


class MediaRequestStatus(StrEnum):
    """Closed deterministic outcome of the media metadata request parser."""

    valid = "valid"
    ambiguous = "ambiguous"
    negated = "negated"
    incidental = "incidental"
    none = "none"


class MediaScopeKind(StrEnum):
    """Closed approved media request scopes."""

    explicit_metadata = "explicit_metadata"
    overview_primary_photo = "overview_primary_photo"


class FactContinuationStatus(StrEnum):
    """Closed outcome of accepted-offer fact continuation validation."""

    valid = "valid"
    mixed_subjects = "mixed_subjects"
    missing_ownership = "missing_ownership"
    revoked_or_unauthorized = "revoked_or_unauthorized"
    incomplete_sources = "incomplete_sources"
    no_evidence = "no_evidence"


class MemoryRecallAmbiguityReason(StrEnum):
    """Closed fail-closed reasons for an unusable memory-recall descriptor."""

    frame_only = "frame_only"
    malformed_request = "malformed_request"
    unsupported_temporal = "unsupported_temporal"
    unsupported_spatial = "unsupported_spatial"
    unresolved_participant = "unresolved_participant"
    ambiguous_participant = "ambiguous_participant"
    unauthorized_participant = "unauthorized_participant"
    conflicting_constraints = "conflicting_constraints"


def _freeze_unique_strings(values: Any, field_name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes, bytearray)):
        raise TypeError(f"{field_name} must be a sequence of strings")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError(f"{field_name} must be a sequence of strings") from exc
    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, RelationshipType):
            item = item.value
        if not isinstance(item, str) or not item:
            raise ValueError(f"{field_name} entries must be non-empty strings")
        if item in seen:
            continue
        seen.add(item)
        normalized.append(item)
    return tuple(normalized)


def _freeze_unique_uuids(values: Any, field_name: str) -> tuple[uuid.UUID, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes, bytearray)):
        raise TypeError(f"{field_name} must be a sequence of UUIDs")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError(f"{field_name} must be a sequence of UUIDs") from exc
    normalized: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for item in items:
        if not isinstance(item, uuid.UUID):
            raise TypeError(f"{field_name} entries must be UUIDs")
        if item in seen:
            continue
        seen.add(item)
        normalized.append(item)
    return tuple(normalized)


def _coerce_enum(enum_type: Any, value: Any, field_name: str) -> Any:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid {enum_type.__name__}") from exc


def _freeze_media_types(values: Any) -> tuple[MediaType, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes, bytearray)):
        raise TypeError("media_types must be a sequence of MediaType values")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError("media_types must be a sequence of MediaType values") from exc
    normalized: list[MediaType] = []
    seen: set[MediaType] = set()
    for item in items:
        media_type = _coerce_enum(MediaType, item, "media_type")
        if media_type in seen:
            continue
        seen.add(media_type)
        normalized.append(media_type)
    return tuple(normalized)


def _freeze_event_statuses(values: Any) -> tuple[EventStatus, ...]:
    if values is None:
        return ()
    if isinstance(values, (str, bytes, bytearray)):
        raise TypeError("allowed_statuses must be a sequence of EventStatus values")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError(
            "allowed_statuses must be a sequence of EventStatus values"
        ) from exc
    normalized: list[EventStatus] = []
    seen: set[EventStatus] = set()
    for item in items:
        status = _coerce_enum(EventStatus, item, "event_status")
        if status in seen:
            continue
        seen.add(status)
        normalized.append(status)
    return tuple(normalized)


@dataclass(frozen=True, slots=True)
class MediaScope:
    """Approved metadata-only media scope; never visual interpretation."""

    kind: MediaScopeKind
    media_types: tuple[MediaType, ...] = ()
    primary_only: bool = False

    def __post_init__(self) -> None:
        kind = _coerce_enum(MediaScopeKind, self.kind, "kind")
        media_types = _freeze_media_types(self.media_types)
        if not isinstance(self.primary_only, bool):
            raise TypeError("primary_only must be a boolean")
        if kind is MediaScopeKind.explicit_metadata:
            if not media_types:
                raise ValueError("explicit media scope requires media types")
            if self.primary_only:
                raise ValueError("explicit media scope is not primary-only")
        else:
            if media_types != (MediaType.photo,):
                raise ValueError("overview media scope is limited to the primary photo")
            if not self.primary_only:
                raise ValueError("overview media scope requires primary_only=True")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "media_types", media_types)

    @classmethod
    def explicit_metadata(cls, media_types: Sequence[MediaType]) -> MediaScope:
        return cls(
            kind=MediaScopeKind.explicit_metadata,
            media_types=tuple(media_types),
            primary_only=False,
        )

    @classmethod
    def overview_primary_photo(cls) -> MediaScope:
        return cls(
            kind=MediaScopeKind.overview_primary_photo,
            media_types=(MediaType.photo,),
            primary_only=True,
        )


APPROVED_OVERVIEW_MEDIA_SCOPE = MediaScope.overview_primary_photo()


APPROVED_EVENT_TIMEZONE = "UTC"


class TemporalDayQualifier(StrEnum):
    """Closed event relative-day interpretation outcome (VF1-P0).

    The supported offsets are computed only from the validated UTC code clock.
    ``ambiguous``, ``unsupported`` and ``unknown_timezone`` are fail-closed
    marker values that must never ground an event.
    """

    today = "today"
    tomorrow = "tomorrow"
    day_after_tomorrow = "day_after_tomorrow"
    ambiguous = "ambiguous"
    unsupported = "unsupported"
    unknown_timezone = "unknown_timezone"

    @property
    def day_offset(self) -> int | None:
        return {
            TemporalDayQualifier.today: 0,
            TemporalDayQualifier.tomorrow: 1,
            TemporalDayQualifier.day_after_tomorrow: 2,
        }.get(self)


@dataclass(frozen=True, slots=True)
class TemporalScope:
    """Approved event temporal/status scope.

    The base approved scope is upcoming planned/confirmed events. VF1-P0 adds
    a closed relative-day qualifier (``hoy``/``mañana``/``pasado mañana``)
    interpreted against the validated UTC code clock and original
    ``Event.start_at``. Any ambiguous, unsupported or non-UTC timezone state
    remains fail-closed.
    """

    upcoming: bool = False
    allowed_statuses: tuple[EventStatus, ...] = ()
    day_qualifier: TemporalDayQualifier | None = None
    timezone_name: str | None = APPROVED_EVENT_TIMEZONE

    def __post_init__(self) -> None:
        if not isinstance(self.upcoming, bool):
            raise TypeError("upcoming must be a boolean")
        object.__setattr__(
            self, "allowed_statuses", _freeze_event_statuses(self.allowed_statuses)
        )
        if self.upcoming and not self.allowed_statuses:
            raise ValueError("upcoming scope requires allowed event statuses")
        if self.day_qualifier is not None:
            object.__setattr__(
                self,
                "day_qualifier",
                _coerce_enum(TemporalDayQualifier, self.day_qualifier, "day_qualifier"),
            )
        if self.timezone_name is not None:
            if (
                not isinstance(self.timezone_name, str)
                or not self.timezone_name.strip()
            ):
                raise ValueError("timezone_name must be a non-empty string or None")
            object.__setattr__(self, "timezone_name", self.timezone_name.strip())
        if self.day_qualifier is not None and not self.upcoming:
            raise ValueError("day_qualifier requires upcoming=True")


APPROVED_EVENT_TEMPORAL_SCOPE = TemporalScope(
    upcoming=True,
    allowed_statuses=(EventStatus.planned, EventStatus.confirmed),
)


@dataclass(frozen=True, slots=True)
class MediaRequestParseResult:
    """Closed deterministic media metadata request parse outcome."""

    status: MediaRequestStatus
    media_types: tuple[MediaType, ...] = ()
    scope: MediaScope | None = None

    def __post_init__(self) -> None:
        status = _coerce_enum(MediaRequestStatus, self.status, "status")
        media_types = _freeze_media_types(self.media_types)
        if self.scope is not None and not isinstance(self.scope, MediaScope):
            raise TypeError("scope must be a MediaScope or None")
        if status is MediaRequestStatus.valid:
            if self.scope is None:
                raise ValueError("valid media request requires a scope")
            if self.scope.kind is not MediaScopeKind.explicit_metadata:
                raise ValueError("valid media request requires explicit scope")
            if self.scope.media_types != media_types:
                raise ValueError("scope media types must match parsed media types")
        elif self.scope is not None:
            raise ValueError("non-valid media request must not carry a scope")
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "media_types", media_types)


@dataclass(frozen=True, slots=True)
class FactContinuationCheck:
    """Immutable result of accepted-offer fact continuation validation."""

    status: FactContinuationStatus
    subject_person_id: uuid.UUID | None = None
    cited_fact_ids: tuple[uuid.UUID, ...] = ()
    revalidated_fact_ids: tuple[uuid.UUID, ...] = ()

    def __post_init__(self) -> None:
        status = _coerce_enum(FactContinuationStatus, self.status, "status")
        if self.subject_person_id is not None and not isinstance(
            self.subject_person_id, uuid.UUID
        ):
            raise TypeError("subject_person_id must be a UUID or None")
        object.__setattr__(
            self, "cited_fact_ids", _freeze_unique_uuids(self.cited_fact_ids, "cited")
        )
        object.__setattr__(
            self,
            "revalidated_fact_ids",
            _freeze_unique_uuids(self.revalidated_fact_ids, "revalidated"),
        )
        if status is FactContinuationStatus.valid:
            if self.subject_person_id is None:
                raise ValueError("valid fact continuation requires a subject")
        elif self.subject_person_id is not None:
            raise ValueError("non-valid fact continuation must not claim a subject")
        object.__setattr__(self, "status", status)

    @property
    def is_valid(self) -> bool:
        return self.status is FactContinuationStatus.valid


def evaluate_fact_continuation(
    cited_fact_ids: Sequence[uuid.UUID],
    revalidated_facts: Sequence[Any],
    *,
    revoked_or_unauthorized_ids: Sequence[uuid.UUID] = (),
    incomplete_source_ids: Sequence[uuid.UUID] = (),
) -> FactContinuationCheck:
    """Classify whether all cited, freshly revalidated facts share one subject.

    The helper is pure. ``revalidated_facts`` are objects exposing ``id`` and
    ``subject_person_id`` from original fact records that already passed fresh
    reload, answerability, admission and authorization checks. Missing or
    revoked/unauthorized identifiers are supplied separately so the caller can
    distinguish incomplete sources from revoked/unauthorized evidence without
    any additional database reads.
    """
    cited = _freeze_unique_uuids(cited_fact_ids, "cited_fact_ids")
    revoked = set(_freeze_unique_uuids(revoked_or_unauthorized_ids, "revoked"))
    incomplete = set(_freeze_unique_uuids(incomplete_source_ids, "incomplete"))
    revalidated_ids_list: list[uuid.UUID] = []
    subjects_by_id: dict[uuid.UUID, uuid.UUID | None] = {}
    for fact in revalidated_facts:
        fact_id = getattr(fact, "id", None)
        if not isinstance(fact_id, uuid.UUID):
            raise TypeError("revalidated facts must expose a UUID id")
        subject_id = getattr(fact, "subject_person_id", None)
        if subject_id is not None and not isinstance(subject_id, uuid.UUID):
            raise TypeError("fact subject_person_id must be a UUID or None")
        if fact_id in subjects_by_id:
            continue
        revalidated_ids_list.append(fact_id)
        subjects_by_id[fact_id] = subject_id
    revalidated_ids = tuple(revalidated_ids_list)

    if not cited:
        return FactContinuationCheck(
            status=FactContinuationStatus.no_evidence,
            cited_fact_ids=(),
            revalidated_fact_ids=revalidated_ids,
        )
    if revoked:
        return FactContinuationCheck(
            status=FactContinuationStatus.revoked_or_unauthorized,
            cited_fact_ids=cited,
            revalidated_fact_ids=revalidated_ids,
        )
    if incomplete or set(revalidated_ids) != set(cited):
        return FactContinuationCheck(
            status=FactContinuationStatus.incomplete_sources,
            cited_fact_ids=cited,
            revalidated_fact_ids=revalidated_ids,
        )
    subjects = [subjects_by_id[fact_id] for fact_id in revalidated_ids]
    if any(subject is None for subject in subjects):
        return FactContinuationCheck(
            status=FactContinuationStatus.missing_ownership,
            cited_fact_ids=cited,
            revalidated_fact_ids=revalidated_ids,
        )
    unique_subjects = set(subjects)
    if len(unique_subjects) != 1:
        return FactContinuationCheck(
            status=FactContinuationStatus.mixed_subjects,
            cited_fact_ids=cited,
            revalidated_fact_ids=revalidated_ids,
        )
    subject_id = next(iter(unique_subjects))
    return FactContinuationCheck(
        status=FactContinuationStatus.valid,
        subject_person_id=subject_id,
        cited_fact_ids=cited,
        revalidated_fact_ids=revalidated_ids,
    )


@dataclass(frozen=True, slots=True)
class MemoryRecallQueryDescriptor:
    """Immutable typed query metadata for deterministic memory-recall recovery.

    The descriptor carries only normalized request terms and resolved person
    ids produced by the deterministic parser, resolver and admission flow. It
    is never evidence, never a source, and never contains raw message text.
    """

    content_terms: tuple[str, ...] = ()
    explicit_participant_ids: tuple[uuid.UUID, ...] = ()
    negated: bool = False
    temporal_terms: tuple[str, ...] = ()
    spatial_terms: tuple[str, ...] = ()
    unsupported_or_ambiguous: bool = False
    ambiguity_reason: MemoryRecallAmbiguityReason | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "content_terms",
            _freeze_unique_strings(self.content_terms, "content_terms"),
        )
        object.__setattr__(
            self,
            "explicit_participant_ids",
            _freeze_unique_uuids(
                self.explicit_participant_ids, "explicit_participant_ids"
            ),
        )
        object.__setattr__(
            self,
            "temporal_terms",
            _freeze_unique_strings(self.temporal_terms, "temporal_terms"),
        )
        object.__setattr__(
            self,
            "spatial_terms",
            _freeze_unique_strings(self.spatial_terms, "spatial_terms"),
        )
        if not isinstance(self.negated, bool):
            raise TypeError("negated must be a boolean")
        if not isinstance(self.unsupported_or_ambiguous, bool):
            raise TypeError("unsupported_or_ambiguous must be a boolean")
        reason = self.ambiguity_reason
        if reason is not None:
            reason = _coerce_enum(
                MemoryRecallAmbiguityReason, reason, "ambiguity_reason"
            )
            object.__setattr__(self, "ambiguity_reason", reason)
        if self.unsupported_or_ambiguous and reason is None:
            raise ValueError(
                "unsupported/ambiguous descriptor requires a closed reason"
            )
        if not self.unsupported_or_ambiguous and reason is not None:
            raise ValueError("ambiguity_reason requires unsupported_or_ambiguous=True")

    @property
    def is_usable(self) -> bool:
        return (
            not self.negated
            and not self.unsupported_or_ambiguous
            and bool(self.content_terms)
        )


__all__ = [
    "APPROVED_EVENT_TEMPORAL_SCOPE",
    "APPROVED_EVENT_TIMEZONE",
    "APPROVED_OVERVIEW_MEDIA_SCOPE",
    "FactContinuationCheck",
    "FactContinuationStatus",
    "MediaRequestParseResult",
    "MediaRequestStatus",
    "MediaScope",
    "MediaScopeKind",
    "MemoryRecallAmbiguityReason",
    "MemoryRecallQueryDescriptor",
    "PersonQueryMode",
    "RequestClass",
    "SubjectOrigin",
    "TemporalDayQualifier",
    "TemporalScope",
    "evaluate_fact_continuation",
]
