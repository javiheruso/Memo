"""Reusable fail-closed evidence admission for protected conversations (S3.3).

The admission gate consumes only a productive :class:`AuthorizedScope` built by
S3.2. It never accepts request parameters, laboratory flags or persisted
history as authority. Every helper fails closed: unclassified (``NULL``)
sensitivity, above-threshold levels, withheld lifecycle/trust states,
unsupported types, unknown explicit roles and out-of-scope people are rejected
before an
``AnswerContext`` is built.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace

from app.domain.enums import (
    EventStatus,
    MemoryStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.policies.trust import (
    is_answerable_fact_status,
    is_answerable_relationship_status,
    sensitivity_levels_at_or_below,
)
from app.relational.retriever import AuthorizedScope
from app.retrieval.entity_resolver import (
    PersonCandidate,
    Resolution,
    ResolutionKind,
)
from app.retrieval.structured_retriever import PersonData

ADMISSIBLE_MEMORY_STATUSES: frozenset[str] = frozenset(
    {MemoryStatus.consolidated.value, MemoryStatus.recurring.value}
)
ADMISSIBLE_EVENT_STATUSES: frozenset[str] = frozenset(
    {
        EventStatus.planned.value,
        EventStatus.confirmed.value,
        EventStatus.completed.value,
    }
)


class AdmissionError(Exception):
    """Base class for fail-closed admission errors."""


class AdmissionUnavailableError(AdmissionError):
    """Raised when the protected conversation authorization is unavailable."""


@dataclass(frozen=True, slots=True)
class MemoryAdmissionFilter:
    """Explicit parameters pushed into semantic memory SQL queries."""

    memory_statuses: frozenset[str]
    sensitivity_levels: tuple[SensitivityLevel, ...]
    authorized_person_ids: frozenset[uuid.UUID]
    allowed_roles: frozenset[str]


class EvidenceAdmission:
    """Fail-closed admission over one fresh ``AuthorizedScope``.

    The scope is validated once. All row checks are pure and deterministic;
    none mutates ``AuthorizedScope`` or widens its allowlists.
    """

    def __init__(
        self,
        scope: AuthorizedScope,
        *,
        subject_person_id: uuid.UUID | None = None,
        profile_id: uuid.UUID | None = None,
    ) -> None:
        if not isinstance(scope, AuthorizedScope):
            raise AdmissionUnavailableError("Productive authorization scope required")
        ids = scope.authorized_person_ids
        if (
            not isinstance(ids, frozenset)
            or not ids
            or any(not isinstance(person_id, uuid.UUID) for person_id in ids)
        ):
            raise AdmissionUnavailableError(
                "Productive scope must carry an explicit non-empty person universe"
            )
        roles = scope.allowed_roles
        if (
            not isinstance(roles, frozenset)
            or not roles
            or any(not isinstance(role, str) or not role for role in roles)
        ):
            raise AdmissionUnavailableError(
                "Productive scope must carry an explicit non-empty role allowlist"
            )
        relationship_types = scope.allowed_relationship_types
        if (
            not isinstance(relationship_types, frozenset)
            or not relationship_types
            or RelationshipType.other.value in relationship_types
        ):
            raise AdmissionUnavailableError(
                "Productive scope must exclude unsupported relationship types"
            )
        if not scope.allowed_memory_statuses or not scope.allowed_event_statuses:
            raise AdmissionUnavailableError(
                "Productive scope lifecycle allowlists must not be empty"
            )
        if not isinstance(scope.max_sensitivity, SensitivityLevel):
            raise AdmissionUnavailableError(
                "Productive scope must carry a valid sensitivity threshold"
            )
        self.scope = scope
        self.subject_person_id = subject_person_id
        self.profile_id = profile_id
        # Protected evidence is always low-only. A laboratory scope with a
        # wider ``max_sensitivity`` cannot widen conversational admission.
        self._allowed_levels = frozenset(
            sensitivity_levels_at_or_below(SensitivityLevel.low)
        )
        self._memory_statuses = frozenset(
            str(status)
            for status in scope.allowed_memory_statuses
            if str(status) in ADMISSIBLE_MEMORY_STATUSES
        )
        self._event_statuses = frozenset(
            str(status)
            for status in scope.allowed_event_statuses
            if str(status) in ADMISSIBLE_EVENT_STATUSES
        )
        if not self._memory_statuses or not self._event_statuses:
            raise AdmissionUnavailableError(
                "Productive scope authorizes no eligible lifecycle states"
            )

    def person_authorized(self, person_id: uuid.UUID | None) -> bool:
        return (
            isinstance(person_id, uuid.UUID)
            and person_id in self.scope.authorized_person_ids
        )

    def admit_profile(self, profile) -> bool:
        if profile is None or getattr(profile, "is_active", None) is not True:
            return False
        if not self.person_authorized(getattr(profile, "person_id", None)):
            return False
        if (
            self.subject_person_id is not None
            and getattr(profile, "person_id", None) != self.subject_person_id
        ):
            return False
        return not (
            self.profile_id is not None
            and getattr(profile, "id", None) != self.profile_id
        )

    def admit_source_record(self, source) -> bool:
        if source is None:
            return False
        person_id = getattr(source, "person_id", None)
        return person_id is None or self.person_authorized(person_id)

    def _provenance_authorized(self, evidence) -> bool:
        source_id = getattr(evidence, "source_id", None)
        if not isinstance(source_id, uuid.UUID):
            return False
        source = getattr(evidence, "source", None)
        if source is None or getattr(source, "id", None) != source_id:
            return False
        return self.admit_source_record(source)

    def admit_relationship(self, relationship) -> bool:
        if relationship is None:
            return False
        if not self._provenance_authorized(relationship):
            return False
        if not self.person_authorized(getattr(relationship, "person_a_id", None)):
            return False
        if not self.person_authorized(getattr(relationship, "person_b_id", None)):
            return False
        relationship_type = getattr(relationship, "relationship_type", None)
        if isinstance(relationship_type, RelationshipType):
            relationship_type_value = relationship_type.value
        else:
            relationship_type_value = relationship_type
        if (
            relationship_type_value is None
            or relationship_type_value == RelationshipType.other.value
            or relationship_type_value not in self.scope.allowed_relationship_types
        ):
            return False
        if not is_answerable_relationship_status(getattr(relationship, "status", None)):
            return False
        return self._sensitivity_ok(getattr(relationship, "sensitivity_level", None))

    def admit_fact(self, fact) -> bool:
        if fact is None:
            return False
        if not self._provenance_authorized(fact):
            return False
        if not self.person_authorized(getattr(fact, "subject_person_id", None)):
            return False
        related_person_id = getattr(fact, "related_person_id", None)
        if related_person_id is not None and not self.person_authorized(
            related_person_id
        ):
            return False
        fact_type = getattr(fact, "fact_type", None)
        if fact_type is None or str(fact_type).strip().lower() == "other":
            return False
        if not is_answerable_fact_status(getattr(fact, "status", None)):
            return False
        return self._sensitivity_ok(getattr(fact, "sensitivity_level", None))

    def admit_memory(self, memory) -> bool:
        if memory is None:
            return False
        if not self._provenance_authorized(memory):
            return False
        status = getattr(memory, "memory_status", None)
        status_value = status.value if hasattr(status, "value") else status
        if (
            status_value not in ADMISSIBLE_MEMORY_STATUSES
            or status_value not in self.scope.allowed_memory_statuses
        ):
            return False
        if not self._sensitivity_ok(getattr(memory, "sensitivity_level", None)):
            return False
        people = list(getattr(memory, "people", ()) or ())
        if not people:
            return False
        for participant in people:
            if not self.person_authorized(getattr(participant, "person_id", None)):
                return False
            # Direct protected retrieval admits an unassigned (NULL) role for an
            # already authorized participant (onboarding does not assign roles),
            # while an explicit unknown role still fails closed. B2 role-explicit
            # relational hops keep their own stricter role matching.
            role = getattr(participant, "role", None)
            if role is not None and (
                not isinstance(role, str) or role not in self._allowed_roles
            ):
                return False
        return True

    def admit_event(self, event) -> bool:
        if event is None:
            return False
        if not self._provenance_authorized(event):
            return False
        status = getattr(event, "status", None)
        status_value = status.value if hasattr(status, "value") else status
        if (
            status_value not in ADMISSIBLE_EVENT_STATUSES
            or status_value not in self.scope.allowed_event_statuses
        ):
            return False
        if not self._sensitivity_ok(getattr(event, "sensitivity_level", None)):
            return False
        people = list(getattr(event, "people", ()) or ())
        if not people:
            return False
        for participant in people:
            if not self.person_authorized(getattr(participant, "person_id", None)):
                return False
            role = getattr(participant, "role", None)
            if not isinstance(role, str) or role not in self._allowed_roles:
                return False
        return True

    def admit_media(
        self,
        media,
        *,
        subject_person_id: uuid.UUID | None = None,
        primary_media_id: uuid.UUID | None = None,
        allow_unlinked: bool = False,
    ) -> bool:
        # ``allow_unlinked`` is accepted only for call-site compatibility; it
        # never grants access to an unlinked media row.
        del allow_unlinked
        if media is None:
            return False
        if not self._sensitivity_ok(getattr(media, "sensitivity_level", None)):
            return False
        if not self._provenance_authorized(media):
            return False
        people = list(getattr(media, "people", ()) or ())
        if people:
            return all(
                self.person_authorized(getattr(participant, "person_id", None))
                for participant in people
            )
        if subject_person_id is None:
            return False
        if not self.person_authorized(subject_person_id):
            return False
        if (
            self.subject_person_id is not None
            and subject_person_id != self.subject_person_id
        ):
            return False
        return isinstance(primary_media_id, uuid.UUID) and primary_media_id == getattr(
            media, "id", None
        )

    def admit_resolution(self, resolution: Resolution) -> Resolution:
        if not isinstance(resolution, Resolution):
            raise AdmissionUnavailableError("Resolution input is invalid")
        if resolution.kind is ResolutionKind.resolved:
            person = resolution.person
            if person is None or not self.person_authorized(person.id):
                return Resolution(
                    kind=ResolutionKind.not_found,
                    term=resolution.term,
                    candidates=[],
                )
            return resolution
        if resolution.kind is ResolutionKind.ambiguous:
            candidates = [
                candidate
                for candidate in resolution.candidates
                if self.person_authorized(candidate.id)
            ]
            if not candidates:
                return Resolution(
                    kind=ResolutionKind.not_found,
                    term=resolution.term,
                    candidates=[],
                )
            if len(candidates) == 1:
                return Resolution(
                    kind=ResolutionKind.resolved,
                    term=resolution.term,
                    candidates=candidates,
                    person=candidates[0],
                )
            return Resolution(
                kind=ResolutionKind.ambiguous,
                term=resolution.term,
                candidates=candidates,
            )
        return resolution

    def admit_person_data(self, data: PersonData) -> PersonData | None:
        if data is None or not self.person_authorized(getattr(data.person, "id", None)):
            return None
        return replace(
            data,
            relationships=[
                relationship
                for relationship in data.relationships
                if self.admit_relationship(relationship)
            ],
            facts=[fact for fact in data.facts if self.admit_fact(fact)],
            memories=[memory for memory in data.memories if self.admit_memory(memory)],
            events=[event for event in data.events if self.admit_event(event)],
            media=[
                media
                for media in data.media
                if self.admit_media(
                    media,
                    subject_person_id=data.person.id,
                    primary_media_id=data.person.primary_media_id,
                )
            ],
        )

    def memory_filter(self) -> MemoryAdmissionFilter:
        return MemoryAdmissionFilter(
            memory_statuses=self._memory_statuses,
            sensitivity_levels=tuple(
                level
                for level in sensitivity_levels_at_or_below(SensitivityLevel.low)
                if level in self._allowed_levels
            ),
            authorized_person_ids=self.scope.authorized_person_ids,
            allowed_roles=self.scope.allowed_roles,
        )

    def _sensitivity_ok(self, level: SensitivityLevel | None) -> bool:
        # A stored NULL is unclassified and is never authorized, even if a
        # laboratory scope set allow_unclassified=True.
        if level is None:
            return False
        return level in self._allowed_levels

    @property
    def _allowed_roles(self) -> frozenset[str]:
        return self.scope.allowed_roles


def admissible_candidate_ids(
    admission: EvidenceAdmission | None, candidates: Iterable[PersonCandidate]
) -> list[PersonCandidate]:
    return [
        candidate
        for candidate in candidates
        if admission is None or admission.person_authorized(candidate.id)
    ]


__all__ = [
    "ADMISSIBLE_EVENT_STATUSES",
    "ADMISSIBLE_MEMORY_STATUSES",
    "AdmissionError",
    "AdmissionUnavailableError",
    "EvidenceAdmission",
    "MemoryAdmissionFilter",
    "admissible_candidate_ids",
]
