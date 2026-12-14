"""B2 experimental, isolated relational retriever.

This module is the B2 lab artifact. It consumes the B1 read primitives
(:class:`~app.relational.reader.RelationalReader` and
:class:`~app.relational.connections.Connection`) and answers *structured*
queries that carry explicit person ids and typed constraints. It never parses
natural language, never routes intents, never builds context, never calls a
responder and never writes a row.

The retriever can take exactly **one directed relational hop**. There is no
BFS, no DFS and no generic graph traversal: ``RetrievalBudget.max_hops`` is
validated to be ``0`` (no expansion, the retrieval-level A baseline) or ``1``
(one typed hop). Anything else raises ``ValueError``.

The four supported operations are:

``relation_person``
    Resolve a target person from one explicit personal relationship of the
    anchor (operation 1).
``participants``
    Resolve target people from the other participants of a memory or event
    that includes the anchor (operation 2).
``related_fact``
    Resolve a target person through one explicit personal relationship, then
    read that target's facts of the requested type as evidence (operation 3).
``direct_relation``
    Resolve a direct typed relationship between two already identified ids
    (operation 4).

See ``docs/relational-retrieval-b2.md`` for the formal contract, the
allowed/blocked paths and the security model.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from enum import Enum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.enums import (
    EventStatus,
    FactStatus,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
)
from app.models import Fact, Source
from app.policies.trust import (
    is_answerable_fact_status,
    is_answerable_relationship_status,
    sensitivity_levels_at_or_below,
)
from app.relational.connections import (
    Connection,
    ConnectionDirection,
    ConnectionKind,
    ConnectionStateKind,
    dedupe_connections,
)
from app.relational.reader import RelationalReader
from app.relational.sensitivity import combine_sensitivity

# ``other`` is intentionally never a valid relational path, even if a caller
# lists it in the requested types. It carries no falsifiable personal meaning.
_UNSUPPORTED_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    {RelationshipType.other.value}
)

DEFAULT_ALLOWED_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    relationship_type.value
    for relationship_type in RelationshipType
    if relationship_type.value not in _UNSUPPORTED_RELATIONSHIP_TYPES
)

DEFAULT_ALLOWED_MEMORY_STATUSES: frozenset[str] = frozenset(
    {MemoryStatus.consolidated.value, MemoryStatus.recurring.value}
)

DEFAULT_ALLOWED_EVENT_STATUSES: frozenset[str] = frozenset(
    {
        EventStatus.planned.value,
        EventStatus.confirmed.value,
        EventStatus.completed.value,
    }
)

# Placeholder used only by the consumable report when a blocked result must be
# counted without revealing which person it refers to.
_REDACTED_PERSON_ID = uuid.UUID(int=0)


class _EmptyScope(Exception):
    """Raised internally when the effective scope denies every option.

    The retriever turns it into a ``scope_denied`` report before any read, so an
    empty allowlist cannot silently fall through to ``not_found``.
    """


class RetrievalOperation(str, Enum):
    relation_person = "relation_person"
    participants = "participants"
    related_fact = "related_fact"
    direct_relation = "direct_relation"


class ParticipantDomain(str, Enum):
    memory = "memory"
    event = "event"
    both = "both"


class TargetResolution(str, Enum):
    resolved = "resolved"
    ambiguous = "ambiguous"
    not_found = "not_found"
    blocked = "blocked"
    # A limited read cannot prove that exactly one target exists, so the
    # resolution is neither resolved nor ambiguous. It is deliberately
    # indeterminate: the caller must not treat it as a definitive answer.
    indeterminate = "indeterminate"


class EvidenceDisposition(str, Enum):
    """How an evidence item was classified by the authorization gate."""

    authorized = "authorized"
    blocked = "blocked"


class AmbiguityKind(str, Enum):
    none = "none"
    ambiguous_anchor = "ambiguous_anchor"
    ambiguous_target = "ambiguous_target"
    ambiguous_relation = "ambiguous_relation"


class BlockReason(str, Enum):
    unclassified_sensitivity = "unclassified_sensitivity"
    sensitivity_above_threshold = "sensitivity_above_threshold"
    state_withheld = "state_withheld"
    unsupported_relationship_type = "unsupported_relationship_type"
    kind_not_authorized = "kind_not_authorized"
    role_not_authorized = "role_not_authorized"
    scope_denied = "scope_denied"
    ambiguous_input = "ambiguous_input"
    budget_exceeded = "budget_exceeded"
    no_relational_semantics = "no_relational_semantics"
    target_mismatch = "target_mismatch"
    probable_not_verified = "probable_not_verified"
    no_data = "no_data"


@dataclass(frozen=True, slots=True)
class AuthorizedScope:
    """The caller's explicit authorization decision for one query.

    The caller has already resolved and authorized the person ids it passes;
    this scope only narrows what the retriever may turn into authorized
    evidence.

    ``allow_unclassified`` is a **laboratory/test-only** switch, not a product
    mechanism. Relationships, facts and events carry a nullable
    ``sensitivity_level`` whose stored ``NULL`` means *unclassified*; a
    ``Connection`` for any of them exposes that stored level. ``None`` is never
    treated as ``low``. When
    ``allow_unclassified`` is ``False`` (the production-safe default) such a hop
    or fact is blocked with ``unclassified_sensitivity``. A lab/test caller may
    set it to ``True`` to explicitly authorize unclassified evidence; the result
    still records the sensitivity as unclassified, never ``low``.

    ``explore_withheld`` and ``explore_above_threshold`` are diagnostic lab
    flags. They fetch withheld rows or above-threshold memories so the retriever
    can record them as *blocked* evidence with a reason. They never authorize
    those rows.

    ``authorized_diagnostics`` explicitly opts a lab/test caller into the full
    internal traceability (blocked target ids, paths and reasons). Without it the
    consumable report redacts blocked evidence and only exposes non-identifying
    counts; the default is deliberately safe.
    """

    allowed_kinds: frozenset[ConnectionKind]
    allowed_relationship_types: frozenset[str]
    max_sensitivity: SensitivityLevel = SensitivityLevel.low
    allow_unclassified: bool = False
    require_verified: bool = False
    allowed_memory_statuses: frozenset[str] = DEFAULT_ALLOWED_MEMORY_STATUSES
    allowed_event_statuses: frozenset[str] = DEFAULT_ALLOWED_EVENT_STATUSES
    allowed_roles: frozenset[str] | None = None
    authorized_person_ids: frozenset[uuid.UUID] | None = None
    explore_withheld: bool = False
    explore_above_threshold: bool = False
    authorized_diagnostics: bool = False

    def authorized_for_person(self, person_id: uuid.UUID) -> bool:
        """True when the caller supplied this id under an authorized scope."""
        if self.authorized_person_ids is None:
            return True
        return person_id in self.authorized_person_ids


@dataclass(frozen=True, slots=True)
class RetrievalTarget:
    """Typed constraints for the target of a structured query.

    ``None`` means "no constraint from the target" for every optional
    collection (relationship types, roles, lifecycle statuses). An **empty**
    collection is an explicit deny: the target authorizes nothing for that
    dimension. This is the same ``None`` vs empty rule the scope follows.
    """

    relationship_types: frozenset[str] | None = None
    participant_domain: ParticipantDomain = ParticipantDomain.both
    memory_statuses: frozenset[str] | None = None
    event_statuses: frozenset[str] | None = None
    roles: frozenset[str] | None = None
    fact_types: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class RetrievalBudget:
    """Initial lab limits. These are tested parameters, not configuration."""

    max_hops: int = 1
    max_candidates: int = 16
    max_results: int = 16
    max_evidence_per_result: int = 16
    max_relationship_rows: int | None = 200
    max_participant_rows: int | None = 200
    max_fact_rows: int | None = 200

    def __post_init__(self) -> None:
        if self.max_hops not in (0, 1):
            raise ValueError(
                "B2 allows at most one directed hop; got max_hops="
                f"{self.max_hops}. No BFS/DFS or generic graph expansion."
            )
        # A non-negative integer limit is valid. Zero is defined as "return no
        # rows/results and mark the read truncated", never as "unbounded".
        for name in (
            "max_candidates",
            "max_results",
            "max_evidence_per_result",
        ):
            value = getattr(self, name)
            if value < 0:
                raise ValueError(f"{name} must be zero or greater; got {value}")
        for name in (
            "max_relationship_rows",
            "max_participant_rows",
            "max_fact_rows",
        ):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise ValueError(f"{name} must be None or non-negative; got {value}")


@dataclass(frozen=True, slots=True)
class StructuredQuery:
    """A query built from ids and typed constraints, never natural language."""

    operation: RetrievalOperation
    anchors: tuple[uuid.UUID, ...]
    target: RetrievalTarget
    scope: AuthorizedScope
    budget: RetrievalBudget = RetrievalBudget()
    left_person_id: uuid.UUID | None = None
    right_person_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        # ``RetrievalBudget.__post_init__`` already rejects >1 hop. This is a
        # second, operation-level guard so a caller cannot smuggle recursion.
        if self.budget.max_hops not in (0, 1):
            raise ValueError("B2 supports exactly zero or one hop")
        if self.operation is RetrievalOperation.direct_relation:
            if self.left_person_id is None or self.right_person_id is None:
                raise ValueError(
                    "direct_relation requires left_person_id and right_person_id"
                )
            if self.left_person_id == self.right_person_id:
                raise ValueError("direct_relation requires two distinct person ids")
        else:
            if not self.anchors:
                raise ValueError(
                    f"{self.operation.value} requires at least one anchor id"
                )
        if (
            self.operation is RetrievalOperation.related_fact
            and not self.target.fact_types
        ):
            raise ValueError("related_fact requires at least one fact_type")


@dataclass(frozen=True, slots=True)
class Evidence:
    """One backing record that supports a path hop or a fact read."""

    backing_record_id: uuid.UUID
    kind: ConnectionKind
    connection_type: str
    stored_type: str | None
    direction: ConnectionDirection
    role: str | None
    state: str
    state_kind: ConnectionStateKind
    provenance_source_id: uuid.UUID | None
    provenance_source_type: str | None
    sensitivity: SensitivityLevel | None
    sensitivity_classified: bool


@dataclass(frozen=True, slots=True)
class PathHop:
    """One directed person→person hop.

    A hop is exactly one stored relational, participant or fact-link record that
    connects two distinct people. With ``max_hops=1`` a path has at most one
    element; an evidence read (facts of a resolved target) is not a hop.
    """

    origin_person_id: uuid.UUID
    target_person_id: uuid.UUID
    kind: ConnectionKind
    connection_type: str
    stored_type: str | None
    direction: ConnectionDirection
    role: str | None
    meaning: str
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class FactEvidence:
    """One fact row read for a resolved target (an evidence read, not a hop)."""

    fact_id: uuid.UUID
    subject_person_id: uuid.UUID
    fact_type: str
    text: str | None
    state: str
    provenance_source_id: uuid.UUID | None
    provenance_source_type: str | None
    sensitivity: SensitivityLevel | None


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """One resolved (or blocked) target with its complete evidence record."""

    operation: RetrievalOperation
    origin_person_id: uuid.UUID
    target_person_id: uuid.UUID
    target_resolution: TargetResolution
    path: tuple[PathHop, ...]
    evidence: tuple[Evidence, ...]
    evidence_ids: tuple[uuid.UUID, ...]
    fact_evidence: tuple[FactEvidence, ...]
    original_states: tuple[tuple[str, str], ...]
    provenance: tuple[tuple[uuid.UUID | None, str | None], ...]
    sensitivity: SensitivityLevel | None
    sensitivity_classified: bool
    trust: str | None
    relevance: float
    disposition: EvidenceDisposition
    block_reasons: tuple[BlockReason, ...]
    # Internal traceability only. The consumable report strips these unless the
    # caller explicitly authorized diagnostics, so a suppressed blocked hop can
    # coexist with an authorized one without being promoted or exposed.
    suppressed_blocked_evidence: tuple[Evidence, ...] = ()
    suppressed_block_reasons: tuple[BlockReason, ...] = ()
    # Blocked fact evidence that coexists with authorized fact evidence. Kept
    # only for internal diagnostics, never in the consumable authorized result.
    suppressed_blocked_fact_evidence: tuple[FactEvidence, ...] = ()
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class RetrievalDiagnostics:
    """Explicitly authorized lab traceability.

    This is the only place that keeps blocked target ids, paths, states,
    sensitive text and block reasons. It is populated only when
    ``AuthorizedScope.authorized_diagnostics`` is true.
    """

    results: tuple[RetrievalResult, ...]

    @property
    def blocked(self) -> tuple[RetrievalResult, ...]:
        return tuple(
            result
            for result in self.results
            if result.disposition is EvidenceDisposition.blocked
        )


@dataclass(frozen=True, slots=True)
class AmbiguityState:
    kind: AmbiguityKind = AmbiguityKind.none
    candidate_ids: tuple[uuid.UUID, ...] = ()
    reason: str = ""

    @property
    def ambiguous(self) -> bool:
        return self.kind is not AmbiguityKind.none


@dataclass(frozen=True, slots=True)
class RetrievalReport:
    """The four-way separation demanded by the B2 security contract.

    ``candidates_explorable`` are caller-authorized people surfaced as possible
    targets but not authorized as final evidence; a blocked target is never a
    candidate. ``evidence_potential`` is every item the reads produced,
    ``evidence_authorized`` the subset that passed the authorization gate and
    ``evidence_blocked`` the subset that did not. Blocked entries in the
    consumable report are anonymized (no target id, path, evidence text or
    reason); the full record lives only in ``diagnostics`` when the caller
    explicitly authorized it.
    """

    operation: RetrievalOperation
    query: StructuredQuery
    ambiguity: AmbiguityState
    target_resolution: TargetResolution
    candidates_explorable: tuple[uuid.UUID, ...]
    evidence_potential: tuple[RetrievalResult, ...]
    evidence_authorized: tuple[RetrievalResult, ...]
    evidence_blocked: tuple[RetrievalResult, ...]
    hop_count: int
    truncated: bool
    exclusions: tuple[BlockReason, ...] = ()
    diagnostics: RetrievalDiagnostics | None = None

    @property
    def authorized_target_ids(self) -> tuple[uuid.UUID, ...]:
        return _unique(result.target_person_id for result in self.evidence_authorized)

    @property
    def blocked_reasons(self) -> tuple[BlockReason, ...]:
        reasons = [
            reason
            for result in self.evidence_blocked
            for reason in result.block_reasons
        ]
        reasons.extend(self.exclusions)
        return _unique(reasons)


def _unique(values: Iterable) -> tuple:
    seen = set()
    ordered = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return tuple(ordered)


def default_scope(
    *,
    allowed_relationship_types: Collection[str] | None = None,
    allow_unclassified: bool = False,
    require_verified: bool = False,
    max_sensitivity: SensitivityLevel = SensitivityLevel.low,
    allowed_memory_statuses: Collection[str] | None = None,
    allowed_event_statuses: Collection[str] | None = None,
    allowed_roles: Collection[str] | None = None,
    authorized_person_ids: Collection[uuid.UUID] | None = None,
    explore_withheld: bool = False,
    explore_above_threshold: bool = False,
    authorized_diagnostics: bool = False,
) -> AuthorizedScope:
    """Build a lab scope with the safe B2 defaults.

    The lifecycle status allowlists are explicit parameters so a caller can
    audit the B1-vs-B2 eligibility decision instead of relying on an implicit
    default. ``None`` keeps the safe B2 sets; an empty collection denies every
    lifecycle status.
    """
    relationship_types = (
        frozenset(allowed_relationship_types)
        if allowed_relationship_types is not None
        else DEFAULT_ALLOWED_RELATIONSHIP_TYPES
    )
    memory_statuses = (
        frozenset(allowed_memory_statuses)
        if allowed_memory_statuses is not None
        else DEFAULT_ALLOWED_MEMORY_STATUSES
    )
    event_statuses = (
        frozenset(allowed_event_statuses)
        if allowed_event_statuses is not None
        else DEFAULT_ALLOWED_EVENT_STATUSES
    )
    return AuthorizedScope(
        allowed_kinds=frozenset(ConnectionKind),
        allowed_relationship_types=relationship_types,
        max_sensitivity=max_sensitivity,
        allow_unclassified=allow_unclassified,
        require_verified=require_verified,
        allowed_memory_statuses=memory_statuses,
        allowed_event_statuses=event_statuses,
        allowed_roles=frozenset(allowed_roles) if allowed_roles is not None else None,
        authorized_person_ids=(
            frozenset(authorized_person_ids)
            if authorized_person_ids is not None
            else None
        ),
        explore_withheld=explore_withheld,
        explore_above_threshold=explore_above_threshold,
        authorized_diagnostics=authorized_diagnostics,
    )


def _connection_sort_key(connection: Connection) -> tuple:
    return (
        str(connection.origin_person_id),
        str(connection.target_person_id),
        connection.kind.value,
        connection.connection_type,
        connection.direction.value,
        str(connection.backing_record_id),
    )


def _evidence_from_connection(connection: Connection) -> Evidence:
    return Evidence(
        backing_record_id=connection.backing_record_id,
        kind=connection.kind,
        connection_type=connection.connection_type,
        stored_type=connection.stored_type,
        direction=connection.direction,
        role=connection.role,
        state=connection.state,
        state_kind=connection.state_kind,
        provenance_source_id=connection.provenance_source_id,
        provenance_source_type=connection.provenance_source_type,
        sensitivity=connection.sensitivity_level,
        sensitivity_classified=connection.sensitivity_level is not None,
    )


def _hop_from_connection(connection: Connection) -> PathHop:
    if connection.kind in (
        ConnectionKind.memory_participant,
        ConnectionKind.event_participant,
    ):
        meaning = (
            f"participant({connection.role})" if connection.role else "participant"
        )
    else:
        meaning = connection.connection_type
    return PathHop(
        origin_person_id=connection.origin_person_id,
        target_person_id=connection.target_person_id,
        kind=connection.kind,
        connection_type=connection.connection_type,
        stored_type=connection.stored_type,
        direction=connection.direction,
        role=connection.role,
        meaning=meaning,
        evidence=_evidence_from_connection(connection),
    )


def _fact_text(
    value_text: str | None,
    place_text: str | None,
    value_date,
) -> str | None:
    if value_text:
        return value_text
    if place_text:
        return place_text
    if value_date is not None:
        return value_date.isoformat()
    return None


class RelationalRetriever:
    """One-hop, read-only B2 retriever over the stored relational graph."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._reader = RelationalReader(session)

    async def retrieve(self, query: StructuredQuery) -> RetrievalReport:
        # Deduplicate anchor ids *before* cardinality: the same id supplied
        # twice is not an ambiguous anchor.
        if query.operation is not RetrievalOperation.direct_relation:
            query = replace(query, anchors=_unique(query.anchors))
        caller_ids = self._caller_ids(query)
        denied = [
            person_id
            for person_id in caller_ids
            if not query.scope.authorized_for_person(person_id)
        ]
        if denied:
            return self._blocked_scope_report(query, denied)

        if (
            query.operation is not RetrievalOperation.direct_relation
            and len(query.anchors) > 1
        ):
            candidates, candidates_truncated = self._limited_candidates(
                query, query.anchors
            )
            exclusions = [BlockReason.ambiguous_input]
            if candidates_truncated:
                exclusions.append(BlockReason.budget_exceeded)
            return RetrievalReport(
                operation=query.operation,
                query=query,
                ambiguity=AmbiguityState(
                    kind=AmbiguityKind.ambiguous_anchor,
                    candidate_ids=candidates,
                    reason=(
                        "Multiple anchor ids were supplied; B2 never picks one "
                        "arbitrarily."
                    ),
                ),
                target_resolution=TargetResolution.ambiguous,
                candidates_explorable=candidates,
                evidence_potential=(),
                evidence_authorized=(),
                evidence_blocked=(),
                hop_count=0,
                truncated=candidates_truncated,
                exclusions=_unique(exclusions),
            )

        if query.budget.max_hops == 0:
            return self._no_expansion_report(query)

        try:
            if query.operation is RetrievalOperation.direct_relation:
                return await self._direct_relation(query)
            if query.operation is RetrievalOperation.participants:
                return await self._participants(query)
            if query.operation is RetrievalOperation.related_fact:
                return await self._related_fact(query)
            return await self._relation_person(query)
        except _EmptyScope:
            # An empty effective allowlist denies the whole query before it can
            # be mistaken for "no data".
            return self._blocked_scope_report(query, caller_ids)

    # ------------------------------------------------------------------
    # Caller id helpers and scope/limit reports
    # ------------------------------------------------------------------

    @staticmethod
    def _caller_ids(query: StructuredQuery) -> tuple[uuid.UUID, ...]:
        if query.operation is RetrievalOperation.direct_relation:
            return _unique(
                [
                    query.left_person_id,
                    query.right_person_id,
                ]
            )
        return _unique(query.anchors)

    def _blocked_scope_report(
        self, query: StructuredQuery, denied: Sequence[uuid.UUID]
    ) -> RetrievalReport:
        candidates, candidates_truncated = self._limited_candidates(query, denied)
        exclusions = [BlockReason.scope_denied]
        if candidates_truncated:
            exclusions.append(BlockReason.budget_exceeded)
        return RetrievalReport(
            operation=query.operation,
            query=query,
            ambiguity=AmbiguityState(
                kind=AmbiguityKind.none,
                candidate_ids=candidates,
                reason="Caller-supplied ids are outside the authorized scope.",
            ),
            target_resolution=TargetResolution.blocked,
            candidates_explorable=candidates,
            evidence_potential=(),
            evidence_authorized=(),
            evidence_blocked=(),
            hop_count=0,
            truncated=candidates_truncated,
            exclusions=_unique(exclusions),
        )

    def _no_expansion_report(self, query: StructuredQuery) -> RetrievalReport:
        anchors, candidates_truncated = self._limited_candidates(
            query, self._caller_ids(query)
        )
        exclusions = (BlockReason.budget_exceeded,) if candidates_truncated else ()
        return RetrievalReport(
            operation=query.operation,
            query=query,
            ambiguity=AmbiguityState(),
            # A truncated no-expansion read cannot prove absence: it must never
            # be a definitive not_found.
            target_resolution=(
                TargetResolution.blocked
                if candidates_truncated
                else TargetResolution.not_found
            ),
            candidates_explorable=anchors,
            evidence_potential=(),
            evidence_authorized=(),
            evidence_blocked=(),
            hop_count=0,
            truncated=candidates_truncated,
            exclusions=exclusions,
        )

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------

    async def _relation_person(self, query: StructuredQuery) -> RetrievalReport:
        hops, truncated = await self._relationship_hops(query.anchors, query)
        results = self._group_hop_results(hops, query)
        return self._finalize(
            query,
            results,
            ambiguity_for_multiple=True,
            reads_truncated=truncated,
        )

    async def _participants(self, query: StructuredQuery) -> RetrievalReport:
        hops, truncated = await self._participant_hops(query.anchors, query)
        results = self._group_hop_results(hops, query)
        # Multiple participants are a valid multi-answer, not an ambiguity.
        return self._finalize(
            query,
            results,
            ambiguity_for_multiple=False,
            reads_truncated=truncated,
        )

    async def _related_fact(self, query: StructuredQuery) -> RetrievalReport:
        relation_hops, hop_truncated = await self._relationship_hops(
            query.anchors, query
        )
        hop_results = self._group_hop_results(relation_hops, query)
        authorized_targets = _unique(
            result.target_person_id
            for result in hop_results
            if result.disposition is EvidenceDisposition.authorized
        )
        if len(authorized_targets) > 1:
            return self._finalize(
                query,
                hop_results,
                ambiguity_for_multiple=True,
                reads_truncated=hop_truncated,
            )
        if not authorized_targets:
            return self._finalize(
                query,
                hop_results,
                ambiguity_for_multiple=False,
                reads_truncated=hop_truncated,
            )

        target_id = authorized_targets[0]
        fact_rows, fact_truncated = await self._read_facts([target_id], query)
        fact_results = self._fact_result(
            query, target_id, hop_results, fact_rows, truncated=fact_truncated
        )
        return self._finalize(
            query,
            fact_results,
            ambiguity_for_multiple=False,
            reads_truncated=hop_truncated,
        )

    async def _direct_relation(self, query: StructuredQuery) -> RetrievalReport:
        left = query.left_person_id
        right = query.right_person_id
        if left is None or right is None:  # validated already; defensive
            raise ValueError("direct_relation requires two ids")
        connections, truncated = await self._read_relationships(
            [left, right], query, max_rows=query.budget.max_relationship_rows
        )
        hops = [
            connection
            for connection in connections
            if connection.origin_person_id == left
            and connection.target_person_id == right
            and self._requested_relationship(connection, query)
        ]
        results = self._group_hop_results(hops, query)
        # A direct relation has exactly one identified target.
        return self._finalize(
            query,
            results,
            ambiguity_for_multiple=False,
            reads_truncated=truncated,
        )

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    @staticmethod
    def _fetch_limit(max_rows: int | None) -> int | None:
        """Fetch one extra row so truncation is detectable, never guessed."""
        if max_rows is None:
            return None
        return max_rows + 1

    @staticmethod
    def _sql_target_ids(query: StructuredQuery) -> frozenset[uuid.UUID] | None:
        """Push target authorization into SQL when it cannot erase diagnostics.

        In the production-safe (non-diagnostic) path an explicit person scope is
        applied before the reader limit, so an unauthorized target never
        consumes a slot. The explicitly authorized diagnostic path keeps the
        wider read so it can record the blocked row internally.
        """
        if query.scope.authorized_diagnostics:
            return None
        return query.scope.authorized_person_ids

    @staticmethod
    def _trim(rows: list, max_rows: int | None) -> tuple[list, bool]:
        if max_rows is None:
            return rows, False
        if len(rows) > max_rows:
            return rows[:max_rows], True
        return rows, False

    async def _read_relationships(
        self,
        person_ids: Sequence[uuid.UUID],
        query: StructuredQuery,
        *,
        max_rows: int | None,
    ) -> tuple[list[Connection], bool]:
        statuses = tuple(RelationshipStatus) if query.scope.explore_withheld else None
        types = self._effective_relationship_types(query)
        # The B2 lab intentionally reads the wider relationship set and
        # classifies sensitivity in memory: its consumable report must still be
        # able to count blocked evidence even without full diagnostics. The
        # reader's SQL-level sensitivity filter is available for future product
        # callers, but using it here would erase the lab's blocked evidence.
        connections = await self._reader.relationships_for_persons(
            person_ids,
            include_statuses=statuses,
            relationship_types=types,
            target_person_ids=self._sql_target_ids(query),
            limit=self._fetch_limit(max_rows),
        )
        return self._trim(list(connections), max_rows)

    async def _relationship_hops(
        self, anchors: Sequence[uuid.UUID], query: StructuredQuery
    ) -> tuple[list[Connection], bool]:
        anchor_set = set(anchors)
        connections, truncated = await self._read_relationships(
            anchors, query, max_rows=query.budget.max_relationship_rows
        )
        hops = [
            connection
            for connection in connections
            if connection.origin_person_id in anchor_set
            and connection.target_person_id != connection.origin_person_id
            and self._requested_relationship(connection, query)
        ]
        return (
            dedupe_connections(sorted(hops, key=_connection_sort_key)),
            truncated,
        )

    async def _participant_hops(
        self, anchors: Sequence[uuid.UUID], query: StructuredQuery
    ) -> tuple[list[Connection], bool]:
        anchor_set = set(anchors)
        connections: list[Connection] = []
        truncated = False
        domain = query.target.participant_domain
        roles = self._effective_roles(query)
        max_rows = query.budget.max_participant_rows
        memory_max_sensitivity = (
            SensitivityLevel.high
            if query.scope.explore_above_threshold
            else query.scope.max_sensitivity
        )
        if domain in (ParticipantDomain.memory, ParticipantDomain.both):
            effective_memory_statuses = self._effective_memory_statuses(query)
            if query.scope.explore_withheld:
                # Exploration reads every lifecycle row so it can record the
                # blocked ones, but the effective allowlist still decides what
                # is authorized.
                memory_statuses: tuple[str, ...] = tuple(
                    status.value for status in MemoryStatus
                )
            else:
                memory_statuses = tuple(effective_memory_statuses)
            rows = await self._reader.memory_participants_for_persons(
                anchors,
                max_sensitivity=memory_max_sensitivity,
                include_memory_statuses=memory_statuses,
                roles=roles,
                target_person_ids=self._sql_target_ids(query),
                limit=self._fetch_limit(max_rows),
            )
            rows, memory_truncated = self._trim(list(rows), max_rows)
            connections.extend(rows)
            truncated = truncated or memory_truncated
        if domain in (ParticipantDomain.event, ParticipantDomain.both):
            # Event sensitivity is classified in memory (in
            # ``_classify_connection``) exactly like relationships and facts:
            # the B2 report must keep blocked-event diagnostics, so the
            # reader's SQL-level event sensitivity filter is deliberately not
            # applied here.
            effective_event_statuses = self._effective_event_statuses(query)
            if query.scope.explore_withheld:
                event_statuses: tuple[str, ...] = tuple(
                    status.value for status in EventStatus
                )
            else:
                event_statuses = tuple(effective_event_statuses)
            rows = await self._reader.event_participants_for_persons(
                anchors,
                include_event_statuses=event_statuses,
                roles=roles,
                target_person_ids=self._sql_target_ids(query),
                limit=self._fetch_limit(max_rows),
            )
            rows, event_truncated = self._trim(list(rows), max_rows)
            connections.extend(rows)
            truncated = truncated or event_truncated
        hops = [
            connection
            for connection in connections
            if connection.origin_person_id in anchor_set
        ]
        return (
            dedupe_connections(sorted(hops, key=_connection_sort_key)),
            truncated,
        )

    async def _read_facts(
        self, person_ids: Sequence[uuid.UUID], query: StructuredQuery
    ) -> tuple[list, bool]:
        """Read the resolved target's facts as evidence.

        Sensitivity is *classified in memory* (:meth:`_classify_fact`) rather
        than filtered in SQL: the B2 consumable report must still be able to
        count blocked fact evidence and detect truncation, exactly like the
        relationship read. The reader exposes an SQL-level sensitivity filter for
        future product callers; using it here would erase the lab's blocked
        diagnostics.
        """
        fact_types = tuple(sorted(query.target.fact_types))
        if not fact_types:
            return [], False
        scope = query.scope
        if not all(scope.authorized_for_person(person_id) for person_id in person_ids):
            # The caller may not read a target's facts without target scope.
            return [], False
        max_rows = query.budget.max_fact_rows
        if scope.explore_withheld:
            statuses = tuple(FactStatus)
        else:
            statuses = tuple(
                status for status in FactStatus if is_answerable_fact_status(status)
            )
        stmt = (
            select(
                Fact.id,
                Fact.subject_person_id,
                Fact.fact_type,
                Fact.value_text,
                Fact.place_text,
                Fact.value_date,
                Fact.status,
                Fact.sensitivity_level,
                Fact.source_id,
                Source.source_type,
            )
            .outerjoin(Source, Source.id == Fact.source_id)
            .where(
                Fact.subject_person_id.in_(person_ids),
                Fact.fact_type.in_(fact_types),
                Fact.status.in_(statuses),
            )
            .order_by(Fact.created_at, Fact.id)
        )
        if max_rows is not None:
            stmt = stmt.limit(self._fetch_limit(max_rows))
        rows, truncated = self._trim(
            list((await self._session.execute(stmt)).all()), max_rows
        )
        return rows, truncated

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Effective (scope ∩ target) filters
    # ------------------------------------------------------------------

    @staticmethod
    def _effective_relationship_types(query: StructuredQuery) -> frozenset[str]:
        """Scope allowlist intersected with the target request.

        An empty scope allowlist denies every relationship. ``None`` on the
        target means "no target constraint"; an empty target set is an explicit
        deny. A target never widens scope, and the intersection can only narrow
        it.
        """
        allowed = query.scope.allowed_relationship_types
        if not allowed:
            raise _EmptyScope
        requested = query.target.relationship_types
        if requested is None:
            return frozenset(allowed)
        if not requested:
            raise _EmptyScope
        effective = frozenset(allowed) & frozenset(requested)
        if not effective:
            raise _EmptyScope
        return effective

    @staticmethod
    def _effective_statuses(
        scope_statuses: frozenset[str],
        target_statuses: frozenset[str] | None,
    ) -> frozenset[str]:
        """Uniform ``None`` vs empty lifecycle semantics.

        ``None`` adds no target restriction; an empty scope or target set, or a
        disjoint intersection, authorizes nothing. Exploration may read wider
        rows for diagnostics, but it never widens this effective allowlist.
        """
        if not scope_statuses:
            raise _EmptyScope
        if target_statuses is None:
            return frozenset(scope_statuses)
        if not target_statuses:
            raise _EmptyScope
        effective = frozenset(scope_statuses) & frozenset(target_statuses)
        if not effective:
            raise _EmptyScope
        return effective

    @classmethod
    def _effective_memory_statuses(cls, query: StructuredQuery) -> frozenset[str]:
        return cls._effective_statuses(
            query.scope.allowed_memory_statuses,
            query.target.memory_statuses,
        )

    @classmethod
    def _effective_event_statuses(cls, query: StructuredQuery) -> frozenset[str]:
        return cls._effective_statuses(
            query.scope.allowed_event_statuses,
            query.target.event_statuses,
        )

    @staticmethod
    def _effective_roles(query: StructuredQuery) -> frozenset[str] | None:
        """Role allowlist intersected with scope; ``None`` means "any role".

        An explicit empty set on the scope or target denies every participant
        role instead of being silently treated as "no constraint".
        """
        scope_roles = query.scope.allowed_roles
        target_roles = query.target.roles
        if scope_roles is None and target_roles is None:
            return None
        if scope_roles is not None and not scope_roles:
            raise _EmptyScope
        if target_roles is not None and not target_roles:
            raise _EmptyScope
        if scope_roles is None:
            return frozenset(target_roles)
        if target_roles is None:
            return frozenset(scope_roles)
        effective = frozenset(scope_roles) & frozenset(target_roles)
        if not effective:
            raise _EmptyScope
        return effective

    def _classify_connection(
        self, connection: Connection, query: StructuredQuery
    ) -> tuple[EvidenceDisposition, tuple[BlockReason, ...]]:
        scope = query.scope
        reasons: list[BlockReason] = []

        if connection.kind not in scope.allowed_kinds:
            reasons.append(BlockReason.kind_not_authorized)

        # The caller's person scope gates the target and every hop, not just
        # the anchor. Knowing the anchor never grants access to its connections.
        if not scope.authorized_for_person(connection.target_person_id):
            reasons.append(BlockReason.scope_denied)

        if connection.kind is ConnectionKind.relationship:
            if (
                connection.connection_type in _UNSUPPORTED_RELATIONSHIP_TYPES
                or not self._relationship_type_requested(connection, query)
            ):
                reasons.append(BlockReason.unsupported_relationship_type)
            if not is_answerable_relationship_status(connection.state):
                reasons.append(BlockReason.state_withheld)
            elif (
                scope.require_verified
                and connection.state != RelationshipStatus.verified.value
            ):
                reasons.append(BlockReason.probable_not_verified)

        elif connection.kind is ConnectionKind.related_fact:
            if not is_answerable_fact_status(connection.state):
                reasons.append(BlockReason.state_withheld)
            elif (
                scope.require_verified and connection.state != FactStatus.verified.value
            ):
                reasons.append(BlockReason.probable_not_verified)

        elif connection.kind in (
            ConnectionKind.memory_participant,
            ConnectionKind.event_participant,
        ):
            # The effective lifecycle allowlist is ``scope ∩ target``. It is
            # enforced here as well as in SQL so an exploratory wider read can
            # never authorize a state the target did not request.
            if connection.kind is ConnectionKind.memory_participant:
                allowed_statuses = self._effective_memory_statuses(query)
            else:
                allowed_statuses = self._effective_event_statuses(query)
            if connection.state not in allowed_statuses:
                reasons.append(BlockReason.state_withheld)
            allowed_roles = self._effective_roles(query)
            if allowed_roles is not None and connection.role not in allowed_roles:
                reasons.append(BlockReason.role_not_authorized)

        reasons.extend(self._sensitivity_reasons(connection.sensitivity_level, scope))
        if reasons:
            return EvidenceDisposition.blocked, _unique(reasons)
        return EvidenceDisposition.authorized, ()

    def _classify_fact(
        self, fact_row, query: StructuredQuery
    ) -> tuple[EvidenceDisposition, tuple[BlockReason, ...]]:
        scope = query.scope
        state = fact_row.status.value
        reasons: list[BlockReason] = []
        # Fact evidence is only readable for a caller-authorized target.
        if not scope.authorized_for_person(fact_row.subject_person_id):
            reasons.append(BlockReason.scope_denied)
        if not is_answerable_fact_status(fact_row.status):
            reasons.append(BlockReason.state_withheld)
        elif scope.require_verified and state != FactStatus.verified.value:
            reasons.append(BlockReason.probable_not_verified)
        # Facts now carry a nullable sensitivity classification; ``None`` stays
        # unclassified (never ``low``) and is gated by ``allow_unclassified``.
        reasons.extend(self._sensitivity_reasons(fact_row.sensitivity_level, scope))
        if reasons:
            return EvidenceDisposition.blocked, _unique(reasons)
        return EvidenceDisposition.authorized, ()

    @staticmethod
    def _sensitivity_reasons(
        sensitivity: SensitivityLevel | None,
        scope: AuthorizedScope,
    ) -> list[BlockReason]:
        if sensitivity is None:
            if scope.allow_unclassified:
                return []
            return [BlockReason.unclassified_sensitivity]
        if sensitivity not in sensitivity_levels_at_or_below(scope.max_sensitivity):
            return [BlockReason.sensitivity_above_threshold]
        return []

    @staticmethod
    def _requested_relationship(connection: Connection, query: StructuredQuery) -> bool:
        """True when the *oriented* hop type is allowed and requested.

        Matching uses ``connection_type`` (the type oriented from the origin),
        never ``stored_type``. ``stored_type`` is provenance only: accepting it
        would let a stored inverse (e.g. ``child_of``) satisfy a request for the
        opposite direction. Directed pairs (parent/child, grandparent/
        grandchild) and symmetric types all match through their oriented value.
        """
        effective = RelationalRetriever._effective_relationship_types(query)
        return connection.connection_type in effective

    @staticmethod
    def _relationship_type_requested(
        connection: Connection, query: StructuredQuery
    ) -> bool:
        if connection.connection_type in _UNSUPPORTED_RELATIONSHIP_TYPES:
            return False
        effective = RelationalRetriever._effective_relationship_types(query)
        return connection.connection_type in effective

    # ------------------------------------------------------------------
    # Result assembly
    # ------------------------------------------------------------------

    def _group_hop_results(
        self, hops: Sequence[Connection], query: StructuredQuery
    ) -> list[RetrievalResult]:
        """Build one result per distinct target, deterministically ordered.

        When a target has both authorized and blocked hops, only the authorized
        hops form the public path/evidence. The blocked hops are preserved in
        the internal ``suppressed_*`` fields so diagnostics can distinguish
        them, but they are never promoted to authorized evidence.
        """
        grouped: dict[
            uuid.UUID, list[tuple[Connection, EvidenceDisposition, tuple]]
        ] = {}
        for connection in hops:
            disposition, reasons = self._classify_connection(connection, query)
            grouped.setdefault(connection.target_person_id, []).append(
                (connection, disposition, reasons)
            )

        limit = query.budget.max_evidence_per_result
        results: list[RetrievalResult] = []
        for target_id, items in sorted(grouped.items(), key=lambda pair: str(pair[0])):
            items.sort(key=lambda item: _connection_sort_key(item[0]))
            authorized = [
                item for item in items if item[1] is EvidenceDisposition.authorized
            ]
            blocked = [item for item in items if item[1] is EvidenceDisposition.blocked]
            considered = authorized or blocked
            connections = [item[0] for item in considered][:limit]
            truncated = len(considered) > limit
            if not connections:
                # ``max_evidence_per_result == 0`` is an explicit budget that
                # permits no evidence at all. A conclusion without its backing
                # path/evidence must never be authorized, so the result stays
                # blocked and truncated.
                results.append(
                    RetrievalResult(
                        operation=query.operation,
                        origin_person_id=considered[0][0].origin_person_id,
                        target_person_id=target_id,
                        target_resolution=TargetResolution.blocked,
                        path=(),
                        evidence=(),
                        evidence_ids=(),
                        fact_evidence=(),
                        original_states=(),
                        provenance=(),
                        sensitivity=None,
                        sensitivity_classified=False,
                        trust=None,
                        relevance=0.0,
                        disposition=EvidenceDisposition.blocked,
                        block_reasons=(BlockReason.budget_exceeded,),
                        truncated=True,
                    )
                )
                continue
            hops = tuple(_hop_from_connection(connection) for connection in connections)
            evidence = tuple(hop.evidence for hop in hops)
            # Combine only the evidence that forms this authorized path. The
            # profile keeps the highest classified level *and* whether any
            # required evidence is still unclassified, so a mixed path is never
            # reported as classified only.
            profile = combine_sensitivity(hop.evidence.sensitivity for hop in hops)
            origin_id = hops[0].origin_person_id
            disposition = (
                EvidenceDisposition.authorized
                if authorized
                else EvidenceDisposition.blocked
            )
            reasons = (
                ()
                if authorized
                else _unique(reason for item in considered for reason in item[2])
            )
            suppressed_evidence: tuple[Evidence, ...] = ()
            suppressed_reasons: tuple[BlockReason, ...] = ()
            if authorized and blocked:
                suppressed_connections = [item[0] for item in blocked][:limit]
                suppressed_evidence = tuple(
                    _evidence_from_connection(connection)
                    for connection in suppressed_connections
                )
                suppressed_reasons = _unique(
                    reason for item in blocked for reason in item[2]
                )
                truncated = truncated or len(blocked) > limit
            results.append(
                RetrievalResult(
                    operation=query.operation,
                    origin_person_id=origin_id,
                    target_person_id=target_id,
                    target_resolution=(
                        TargetResolution.resolved
                        if disposition is EvidenceDisposition.authorized
                        else TargetResolution.blocked
                    ),
                    path=hops,
                    evidence=evidence,
                    evidence_ids=tuple(item.backing_record_id for item in evidence),
                    fact_evidence=(),
                    original_states=_unique(
                        (hop.evidence.state_kind.value, hop.evidence.state)
                        for hop in hops
                    ),
                    provenance=_unique(
                        (
                            hop.evidence.provenance_source_id,
                            hop.evidence.provenance_source_type,
                        )
                        for hop in hops
                    ),
                    sensitivity=profile.max_classified,
                    sensitivity_classified=profile.fully_classified,
                    trust=self._trust_from_hops(considered),
                    relevance=(
                        1.0 if disposition is EvidenceDisposition.authorized else 0.0
                    ),
                    disposition=disposition,
                    block_reasons=reasons,
                    suppressed_blocked_evidence=suppressed_evidence,
                    suppressed_block_reasons=suppressed_reasons,
                    truncated=truncated,
                )
            )
        return results

    def _fact_result(
        self,
        query: StructuredQuery,
        target_id: uuid.UUID,
        hop_results: Sequence[RetrievalResult],
        fact_rows: Sequence,
        *,
        truncated: bool = False,
    ) -> list[RetrievalResult]:
        hop_result = next(
            (
                result
                for result in hop_results
                if result.target_person_id == target_id
                and result.disposition is EvidenceDisposition.authorized
            ),
            None,
        )
        if hop_result is None:
            return list(hop_results)

        fact_dispositions = [
            (row, *self._classify_fact(row, query)) for row in fact_rows
        ]
        authorized_facts = [
            row
            for row, disposition, _ in fact_dispositions
            if disposition is EvidenceDisposition.authorized
        ]
        blocked_fact_rows = [
            (row, reasons)
            for row, disposition, reasons in fact_dispositions
            if disposition is EvidenceDisposition.blocked
        ]
        limit = query.budget.max_evidence_per_result
        # ``max_evidence_per_result`` is a *total* budget: the authorized path
        # hop and its fact evidence are counted together, so a result can never
        # carry ``limit`` hops plus ``limit`` facts.
        remaining = max(limit - len(hop_result.path), 0)
        considered_facts = authorized_facts or [row for row, _, _ in fact_dispositions]
        truncated = truncated or len(considered_facts) > remaining
        considered_facts = considered_facts[:remaining]

        def _fact_evidence(row) -> FactEvidence:
            return FactEvidence(
                fact_id=row.id,
                subject_person_id=row.subject_person_id,
                fact_type=row.fact_type,
                text=_fact_text(row.value_text, row.place_text, row.value_date),
                state=row.status.value,
                provenance_source_id=row.source_id,
                provenance_source_type=(
                    row.source_type.value if row.source_type is not None else None
                ),
                sensitivity=row.sensitivity_level,
            )

        fact_evidence = tuple(_fact_evidence(row) for row in considered_facts)
        # Blocked fact rows that coexist with an authorized fact are retained
        # for internal diagnostics only; the consumable report strips them.
        suppressed_fact_evidence: tuple[FactEvidence, ...] = ()
        suppressed_fact_reasons: tuple[BlockReason, ...] = ()
        if authorized_facts and blocked_fact_rows:
            suppressed_fact_evidence = tuple(
                _fact_evidence(row) for row, _ in blocked_fact_rows[:limit]
            )
            suppressed_fact_reasons = _unique(
                reason for _, reasons in blocked_fact_rows for reason in reasons
            )
            truncated = truncated or len(blocked_fact_rows) > limit

        if authorized_facts and fact_evidence:
            disposition = EvidenceDisposition.authorized
            reasons: tuple[BlockReason, ...] = ()
            resolution = TargetResolution.resolved
        elif authorized_facts:
            # The evidence budget allowed zero fact rows: an authorized fact
            # conclusion without its fact evidence is not allowed.
            disposition = EvidenceDisposition.blocked
            reasons = (BlockReason.budget_exceeded,)
            resolution = TargetResolution.blocked
            truncated = True
        elif fact_rows:
            disposition = EvidenceDisposition.blocked
            reasons = _unique(
                reason
                for _, block, block_reasons in fact_dispositions
                if block is EvidenceDisposition.blocked
                for reason in block_reasons
            )
            resolution = TargetResolution.blocked
        elif truncated:
            # A truncated fact read cannot prove "no data": it is never a
            # definitive not_found.
            disposition = EvidenceDisposition.blocked
            reasons = (BlockReason.budget_exceeded,)
            resolution = TargetResolution.blocked
        else:
            # No fact rows is "not found", not a policy block. The report level
            # must not present it as blocked evidence.
            disposition = EvidenceDisposition.blocked
            reasons = (BlockReason.no_data,)
            resolution = TargetResolution.not_found

        # A related-fact path requires both the relationship hop and the fact
        # evidence. Combining them keeps ``max_classified`` and
        # ``has_unclassified`` separately, so a classified hop never promotes a
        # path whose required fact evidence is still unclassified.
        #
        # The hop result already merged its own path evidence: feeding back only
        # ``hop_result.sensitivity`` would drop its ``has_unclassified`` flag, so
        # a high hop that shares the path with an unclassified relationship (and
        # no fact rows) would be misreported as fully classified. Rebuild the
        # hop's contribution from both stored facts instead.
        hop_levels: list[SensitivityLevel | None] = []
        if hop_result.sensitivity is not None:
            hop_levels.append(hop_result.sensitivity)
        if not hop_result.sensitivity_classified:
            hop_levels.append(None)
        profile = combine_sensitivity(
            hop_levels + [fact.sensitivity for fact in fact_evidence]
        )
        trust = self._combine_trust(
            hop_result.trust, self._trust_from_facts(authorized_facts)
        )

        return [
            RetrievalResult(
                operation=query.operation,
                origin_person_id=hop_result.origin_person_id,
                target_person_id=target_id,
                target_resolution=resolution,
                path=hop_result.path,
                evidence=hop_result.evidence,
                evidence_ids=hop_result.evidence_ids
                + tuple(fact.fact_id for fact in fact_evidence),
                fact_evidence=fact_evidence,
                original_states=hop_result.original_states
                + _unique(("fact", fact.state) for fact in fact_evidence),
                provenance=hop_result.provenance
                + _unique(
                    (
                        fact.provenance_source_id,
                        fact.provenance_source_type,
                    )
                    for fact in fact_evidence
                ),
                sensitivity=profile.max_classified,
                sensitivity_classified=profile.fully_classified,
                trust=trust,
                relevance=(
                    1.0
                    if authorized_facts
                    and fact_evidence
                    and all(
                        fact.fact_type in query.target.fact_types
                        for fact in fact_evidence
                    )
                    else 0.0
                ),
                disposition=disposition,
                block_reasons=reasons,
                suppressed_blocked_evidence=hop_result.suppressed_blocked_evidence,
                suppressed_block_reasons=_unique(
                    hop_result.suppressed_block_reasons + suppressed_fact_reasons
                ),
                suppressed_blocked_fact_evidence=suppressed_fact_evidence,
                truncated=truncated or hop_result.truncated,
            )
        ]

    @staticmethod
    def _trust_from_hops(
        items: Sequence[tuple[Connection, EvidenceDisposition, tuple]],
    ) -> str | None:
        """Trust from the authorized path, never the most favorable state.

        A mixed verified/probable target is ``probable``: the weaker closed
        state wins so a probable hop is never promoted. Memory/event lifecycle
        states are kept independent and only used when no relationship/fact hop
        contributes a trust label.
        """
        trust_states: list[str] = []
        lifecycle_kinds: list[str] = []
        for connection, disposition, _ in items:
            if disposition is not EvidenceDisposition.authorized:
                continue
            if connection.kind in (
                ConnectionKind.relationship,
                ConnectionKind.related_fact,
            ):
                trust_states.append(connection.state)
            else:
                lifecycle_kinds.append(connection.state_kind.value)
        if trust_states:
            if all(state == FactStatus.verified.value for state in trust_states):
                return FactStatus.verified.value
            return FactStatus.probable.value
        if lifecycle_kinds:
            return _unique(sorted(lifecycle_kinds))[0]
        return None

    @staticmethod
    def _trust_from_facts(fact_rows: Sequence) -> str | None:
        states = [row.status.value for row in fact_rows]
        if not states:
            return None
        if all(state == FactStatus.verified.value for state in states):
            return FactStatus.verified.value
        return FactStatus.probable.value

    @staticmethod
    def _combine_trust(*values: str | None) -> str | None:
        """Combine independent trust labels with the least favorable one."""
        order = {"verified": 2, "probable": 1}
        scored = [value for value in values if value in order]
        if not scored:
            return None
        return min(scored, key=lambda value: order[value])

    @staticmethod
    def _redact_authorized_result(result: RetrievalResult) -> RetrievalResult:
        """Drop internal suppressed hops/facts from an authorized consumable result."""
        if not (
            result.suppressed_blocked_evidence
            or result.suppressed_blocked_fact_evidence
            or result.suppressed_block_reasons
        ):
            return result
        return replace(
            result,
            suppressed_blocked_evidence=(),
            suppressed_block_reasons=(),
            suppressed_blocked_fact_evidence=(),
        )

    @staticmethod
    def _redact_blocked_result(result: RetrievalResult) -> RetrievalResult:
        """Anonymize a blocked result for the consumable report.

        No target id, path, evidence text, provenance or block reason survives.
        The count and the blocked/not-found resolution are kept; the caller can
        only learn that *something* was withheld, never who or what.
        """
        return replace(
            result,
            target_person_id=_REDACTED_PERSON_ID,
            path=(),
            evidence=(),
            evidence_ids=(),
            fact_evidence=(),
            original_states=(),
            provenance=(),
            sensitivity=None,
            sensitivity_classified=False,
            trust=None,
            relevance=0.0,
            block_reasons=(),
            suppressed_blocked_evidence=(),
            suppressed_block_reasons=(),
            suppressed_blocked_fact_evidence=(),
        )

    def _consumable_results(
        self, results: Sequence[RetrievalResult]
    ) -> tuple[RetrievalResult, ...]:
        return tuple(
            self._redact_authorized_result(result)
            if result.disposition is EvidenceDisposition.authorized
            else self._redact_blocked_result(result)
            for result in results
        )

    def _finalize(
        self,
        query: StructuredQuery,
        results: Sequence[RetrievalResult],
        *,
        ambiguity_for_multiple: bool,
        reads_truncated: bool = False,
        presentation_truncated: bool = False,
    ) -> RetrievalReport:
        # Keep the full result set to detect ambiguity and prove or disprove
        # target uniqueness *before* the presentation limit is applied.
        ordered_full = sorted(
            results,
            key=lambda result: (
                str(result.origin_person_id),
                str(result.target_person_id),
            ),
        )
        truncated = reads_truncated or presentation_truncated

        authorized_full = [
            result
            for result in ordered_full
            if result.disposition is EvidenceDisposition.authorized
        ]
        blocked_full = [
            result
            for result in ordered_full
            if result.disposition is EvidenceDisposition.blocked
        ]

        ambiguity = AmbiguityState()
        if (
            ambiguity_for_multiple
            and len(_unique(result.target_person_id for result in authorized_full)) > 1
        ):
            ambiguity = AmbiguityState(
                kind=AmbiguityKind.ambiguous_relation,
                candidate_ids=_unique(
                    result.target_person_id for result in authorized_full
                ),
                reason=(
                    "The structured query resolved to several targets; B2 "
                    "surfaces them instead of picking one."
                ),
            )
            ordered_full = [
                replace(result, target_resolution=TargetResolution.ambiguous)
                if result.disposition is EvidenceDisposition.authorized
                else result
                for result in ordered_full
            ]

        # Presentation limit is applied after ambiguity is known. It may hide
        # rows, but it can never turn several authorized targets into a
        # definitive "resolved".
        ordered = ordered_full
        if len(ordered) > query.budget.max_results:
            ordered = ordered[: query.budget.max_results]
            truncated = True
        truncated = truncated or any(result.truncated for result in ordered_full)

        authorized = [
            result
            for result in ordered
            if result.disposition is EvidenceDisposition.authorized
        ]
        blocked = [
            result
            for result in ordered
            if result.disposition is EvidenceDisposition.blocked
        ]

        if ambiguity.ambiguous:
            target_resolution = TargetResolution.ambiguous
        elif authorized:
            # A truncated read cannot prove the single target is unique.
            target_resolution = (
                TargetResolution.indeterminate
                if reads_truncated
                else TargetResolution.resolved
            )
        elif (
            blocked
            and not truncated
            and all(
                result.target_resolution is TargetResolution.not_found
                for result in blocked
            )
        ):
            target_resolution = TargetResolution.not_found
        elif blocked or truncated:
            # A truncation is never a definitive "not found".
            target_resolution = TargetResolution.blocked
        else:
            target_resolution = TargetResolution.not_found

        candidates_full = self._candidate_ids(query, ordered_full, ambiguity)
        candidates, candidates_truncated = self._limited_candidates(
            query, candidates_full
        )
        if ambiguity.ambiguous:
            ambiguity = replace(ambiguity, candidate_ids=candidates)
        if candidates_truncated:
            truncated = True

        exclusions: list[BlockReason] = []
        if truncated:
            exclusions.append(BlockReason.budget_exceeded)
        if ambiguity.ambiguous:
            exclusions.append(BlockReason.ambiguous_input)

        full_results = tuple(ordered)
        consumable = self._consumable_results(full_results)
        consumable_authorized = tuple(
            result
            for result in consumable
            if result.disposition is EvidenceDisposition.authorized
        )
        consumable_blocked = tuple(
            result
            for result in consumable
            if result.disposition is EvidenceDisposition.blocked
        )
        diagnostics = (
            RetrievalDiagnostics(results=full_results)
            if query.scope.authorized_diagnostics
            else None
        )

        return RetrievalReport(
            operation=query.operation,
            query=query,
            ambiguity=ambiguity,
            target_resolution=target_resolution,
            candidates_explorable=candidates,
            evidence_potential=consumable,
            evidence_authorized=consumable_authorized,
            evidence_blocked=consumable_blocked,
            hop_count=1 if ordered_full and (authorized_full or blocked_full) else 0,
            truncated=truncated,
            exclusions=_unique(exclusions),
            diagnostics=diagnostics,
        )

    @staticmethod
    def _candidate_ids(
        query: StructuredQuery,
        results: Sequence[RetrievalResult],
        ambiguity: AmbiguityState,
    ) -> tuple[uuid.UUID, ...]:
        """Caller-authorized candidates, never blocked targets.

        For an ambiguous relation the candidates are the authorized targets
        detected before any presentation limit. In every other case only
        caller-supplied anchors are candidates; a blocked target is never
        exposed as a "candidate" because that would reveal unauthorized
        existence.
        """
        if ambiguity.kind is AmbiguityKind.ambiguous_relation:
            candidate_ids = _unique(
                result.target_person_id
                for result in results
                if result.disposition is EvidenceDisposition.authorized
            )
        else:
            candidate_ids = _unique(
                person_id
                for person_id in query.anchors
                if query.scope.authorized_for_person(person_id)
            )
        return tuple(
            person_id
            for person_id in candidate_ids
            if query.scope.authorized_for_person(person_id)
        )

    @staticmethod
    def _limited_candidates(
        query: StructuredQuery, candidates: Sequence[uuid.UUID]
    ) -> tuple[tuple[uuid.UUID, ...], bool]:
        """Deduplicate, then apply ``max_candidates`` to every return path."""
        deduped = _unique(candidates)
        limit = query.budget.max_candidates
        if len(deduped) > limit:
            return deduped[:limit], True
        return deduped, False


__all__ = [
    "DEFAULT_ALLOWED_EVENT_STATUSES",
    "DEFAULT_ALLOWED_MEMORY_STATUSES",
    "DEFAULT_ALLOWED_RELATIONSHIP_TYPES",
    "AmbiguityKind",
    "AmbiguityState",
    "AuthorizedScope",
    "BlockReason",
    "Evidence",
    "EvidenceDisposition",
    "FactEvidence",
    "ParticipantDomain",
    "PathHop",
    "RelationalRetriever",
    "RetrievalBudget",
    "RetrievalDiagnostics",
    "RetrievalOperation",
    "RetrievalReport",
    "RetrievalResult",
    "RetrievalTarget",
    "StructuredQuery",
    "TargetResolution",
    "default_scope",
]
