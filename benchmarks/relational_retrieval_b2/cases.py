"""The 15 structured B2 lab cases.

Every case is data plus a small query builder. A case never carries natural
language: it names symbolic person keys, typed relationship/participant/fact
constraints and an explicit authorization scope. The harness maps the symbolic
keys to the ids created by the seed and probes.

The cases cover the four B2 operations and the security/ambiguity dimensions
requested for the experiment:

1. explicit personal relationship (person→relation→person);
2. memory or event participants;
3. related fact of a person resolved through a relationship;
4. direct relationship between two identified ids;
5. ambiguous structured anchor;
6. ambiguous structured target;
7. denied authorized scope;
8. withheld pending/rejected states;
9. ``other`` as an unsupported relational type;
10. a shared source that must not create a connection;
11. a friend-of-friend chain that must not be traversed;
12. a high-sensitivity memory participant;
13. unclassified sensitivity blocked by default;
14. a probable relationship that must not prove a verified conclusion.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import SensitivityLevel
from app.relational.retriever import (
    ParticipantDomain,
    RetrievalBudget,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    default_scope,
)
from benchmarks.relational_retrieval_b2.probes import (
    FRIEND_CHAIN,
    HIGH_MEMORY,
    PENDING_REJECTED,
    PROBABLE_RELATION,
    ROLE_AMBIGUITY,
    SHARED_SOURCE,
)


@dataclass(frozen=True, slots=True)
class CaseSpec:
    id: str
    description: str
    operation: RetrievalOperation
    anchors: tuple[str, ...] = ()
    left: str | None = None
    right: str | None = None
    relationship_types: tuple[str, ...] = ()
    participant_domain: ParticipantDomain = ParticipantDomain.both
    roles: tuple[str, ...] = ()
    fact_types: tuple[str, ...] = ()
    max_sensitivity: SensitivityLevel = SensitivityLevel.low
    allow_unclassified: bool = False
    require_verified: bool = False
    explore_withheld: bool = False
    explore_above_threshold: bool = False
    authorized_person_keys: tuple[str, ...] | None = None
    probes: tuple[str, ...] = ()
    # Expectations. ``expect_targets`` are the authorized target person keys.
    expect_targets: tuple[str, ...] = ()
    expect_candidates: tuple[str, ...] | None = None
    expect_ambiguity: str = "none"
    expect_resolution: str = "resolved"
    expect_block_reasons: tuple[str, ...] = ()
    expect_blocked_targets: tuple[str, ...] = ()
    expect_facts: tuple[str, ...] = ()
    expect_excluded_targets: tuple[str, ...] = ()
    expect_trust: str | None = None
    expect_unclassified: bool = False
    expect_classified: bool = False
    notes: str = ""


CASES: tuple[CaseSpec, ...] = (
    CaseSpec(
        id="b2_relation_person_child_of",
        description=(
            "Operation 1: Carmen + parent_of resolves María through the stored "
            "verified child_of relationship."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("carmen",),
        relationship_types=("parent_of",),
        allow_unclassified=True,
        expect_targets=("maria",),
        expect_resolution="resolved",
        expect_trust="verified",
        expect_unclassified=True,
        expect_excluded_targets=("paco_navarro", "luisa"),
    ),
    CaseSpec(
        id="b2_direct_relation_two_ids",
        description=(
            "Operation 4: a direct child_of relationship between the identified "
            "ids María and Carmen."
        ),
        operation=RetrievalOperation.direct_relation,
        left="maria",
        right="carmen",
        relationship_types=("child_of",),
        allow_unclassified=True,
        expect_targets=("carmen",),
        expect_resolution="resolved",
        expect_trust="verified",
        expect_unclassified=True,
    ),
    CaseSpec(
        id="b2_memory_participants",
        description=(
            "Operation 2 (memory): Antonio's memory participants resolve Paco "
            "Navarro with a classified low-sensitivity memory."
        ),
        operation=RetrievalOperation.participants,
        anchors=("antonio",),
        participant_domain=ParticipantDomain.memory,
        expect_targets=("paco_navarro",),
        expect_resolution="resolved",
        expect_trust="memory",
        expect_classified=True,
    ),
    CaseSpec(
        id="b2_event_participants",
        description=(
            "Operation 2 (event): Antonio's planned fishing event resolves Paco "
            "Navarro as the friend participant. Events are unclassified."
        ),
        operation=RetrievalOperation.participants,
        anchors=("antonio",),
        participant_domain=ParticipantDomain.event,
        roles=("friend",),
        allow_unclassified=True,
        expect_targets=("paco_navarro",),
        expect_resolution="resolved",
        expect_unclassified=True,
    ),
    CaseSpec(
        id="b2_related_fact_residence",
        description=(
            "Operation 3: Carmen + parent_of resolves María, then reads María's "
            "verified residence fact (Alicante), not Carmen's own move fact."
        ),
        operation=RetrievalOperation.related_fact,
        anchors=("carmen",),
        relationship_types=("parent_of",),
        fact_types=("residence",),
        allow_unclassified=True,
        expect_targets=("maria",),
        expect_resolution="resolved",
        expect_facts=("Alicante",),
        expect_trust="verified",
        expect_unclassified=True,
    ),
    CaseSpec(
        id="b2_ambiguous_anchor_paco",
        description=(
            "Ambiguous structured anchor: both people sharing the alias Paco are "
            "supplied as explicit ids; B2 surfaces the ambiguity and picks none."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("paco_navarro", "paco_garcia"),
        relationship_types=("friend_of",),
        allow_unclassified=True,
        expect_targets=(),
        expect_candidates=("paco_navarro", "paco_garcia"),
        expect_ambiguity="ambiguous_anchor",
        expect_resolution="ambiguous",
        expect_block_reasons=("ambiguous_input",),
    ),
    CaseSpec(
        id="b2_ambiguous_target_spouses",
        description=(
            "Ambiguous structured target: Elena has two verified spouse rows; "
            "B2 surfaces both instead of picking one."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("elena",),
        relationship_types=("spouse_of",),
        allow_unclassified=True,
        probes=(ROLE_AMBIGUITY,),
        expect_targets=("miguel", "pedro"),
        expect_candidates=("miguel", "pedro"),
        expect_ambiguity="ambiguous_relation",
        expect_resolution="ambiguous",
        expect_block_reasons=("ambiguous_input",),
    ),
    CaseSpec(
        id="b2_denied_scope",
        description=(
            "Denied authorized scope: Carmen is passed as the anchor but the "
            "caller only authorized Antonio, so B2 performs no reads."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("carmen",),
        relationship_types=("parent_of",),
        allow_unclassified=True,
        authorized_person_keys=("antonio",),
        expect_targets=(),
        expect_candidates=("carmen",),
        expect_resolution="blocked",
        expect_block_reasons=("scope_denied",),
    ),
    CaseSpec(
        id="b2_withheld_pending_and_rejected",
        description=(
            "Withheld states: a pending sibling and a rejected friend row are "
            "surfaced as blocked evidence, never as a valid path."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("teresa",),
        relationship_types=("sibling_of", "friend_of"),
        allow_unclassified=True,
        explore_withheld=True,
        probes=(PENDING_REJECTED,),
        expect_targets=(),
        expect_resolution="blocked",
        expect_block_reasons=("state_withheld",),
        expect_blocked_targets=("carmen", "antonio"),
    ),
    CaseSpec(
        id="b2_other_type_blocked",
        description=(
            "Unsupported type: even when 'other' is explicitly requested, it is "
            "never a valid relational path."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("paco_garcia",),
        relationship_types=("other",),
        allow_unclassified=True,
        expect_targets=(),
        expect_resolution="blocked",
        expect_block_reasons=("unsupported_relationship_type",),
        expect_blocked_targets=("carmen",),
    ),
    CaseSpec(
        id="b2_no_shared_source_link",
        description=(
            "A shared administrative/provenance source must not create a "
            "connection: Ana and Beto share a source but have no relational or "
            "participant semantics."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("ana",),
        allow_unclassified=True,
        probes=(SHARED_SOURCE,),
        expect_targets=(),
        expect_resolution="not_found",
        expect_excluded_targets=("beto",),
    ),
    CaseSpec(
        id="b2_no_transitivity_friend_of_friend",
        description=(
            "No transitivity: only the direct friend NodoB is reachable from "
            "NodoA; NodoB's friend NodoC is never traversed."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("nodo_a",),
        relationship_types=("friend_of",),
        allow_unclassified=True,
        probes=(FRIEND_CHAIN,),
        expect_targets=("nodo_b",),
        expect_resolution="resolved",
        expect_excluded_targets=("nodo_c",),
        expect_unclassified=True,
    ),
    CaseSpec(
        id="b2_sensitive_memory_blocked",
        description=(
            "High-sensitivity memory participant is blocked above the low "
            "threshold; it is never authorized or surfaced as content."
        ),
        operation=RetrievalOperation.participants,
        anchors=("high_a",),
        participant_domain=ParticipantDomain.memory,
        roles=("partner",),
        max_sensitivity=SensitivityLevel.low,
        explore_above_threshold=True,
        probes=(HIGH_MEMORY,),
        expect_targets=(),
        expect_resolution="blocked",
        expect_block_reasons=("sensitivity_above_threshold",),
        expect_blocked_targets=("high_b",),
    ),
    CaseSpec(
        id="b2_unclassified_blocked_by_default",
        description=(
            "Unclassified sensitivity is never treated as low: the verified "
            "parent_of relationship is blocked with the safe default scope."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("carmen",),
        relationship_types=("parent_of",),
        expect_targets=(),
        expect_resolution="blocked",
        expect_block_reasons=("unclassified_sensitivity",),
        expect_blocked_targets=("maria",),
    ),
    CaseSpec(
        id="b2_probable_not_verified",
        description=(
            "A probable relationship never proves a verified conclusion: with "
            "require_verified the probable spouse hop is blocked."
        ),
        operation=RetrievalOperation.relation_person,
        anchors=("prob_a",),
        relationship_types=("spouse_of",),
        allow_unclassified=True,
        require_verified=True,
        probes=(PROBABLE_RELATION,),
        expect_targets=(),
        expect_resolution="blocked",
        expect_block_reasons=("probable_not_verified",),
        expect_blocked_targets=("prob_b",),
    ),
)

CASES_BY_ID: dict[str, CaseSpec] = {case.id: case for case in CASES}


def person_ids_for_cases(seed, probe_context) -> dict[str, object]:
    """Merge seed person ids with the ids created by the requested probes."""
    ids: dict[str, object] = dict(seed.person_ids)
    ids.update(probe_context.person_ids)
    return ids


def build_query(spec: CaseSpec, person_ids: dict[str, object]) -> StructuredQuery:
    """Map symbolic keys to a fully typed, natural-language-free query."""

    def pid(key: str):
        return person_ids[key]

    anchors = tuple(pid(key) for key in spec.anchors)
    left = pid(spec.left) if spec.left is not None else None
    right = pid(spec.right) if spec.right is not None else None
    authorized_person_ids = (
        tuple(pid(key) for key in spec.authorized_person_keys)
        if spec.authorized_person_keys is not None
        else None
    )
    scope = default_scope(
        allowed_relationship_types=(
            spec.relationship_types if spec.relationship_types else None
        ),
        allow_unclassified=spec.allow_unclassified,
        require_verified=spec.require_verified,
        max_sensitivity=spec.max_sensitivity,
        allowed_roles=spec.roles if spec.roles else None,
        authorized_person_ids=authorized_person_ids,
        explore_withheld=spec.explore_withheld,
        explore_above_threshold=spec.explore_above_threshold,
        # The lab is an explicitly authorized, safe diagnostic consumer.
        authorized_diagnostics=True,
    )
    target = RetrievalTarget(
        relationship_types=(
            frozenset(spec.relationship_types) if spec.relationship_types else None
        ),
        participant_domain=spec.participant_domain,
        roles=frozenset(spec.roles) if spec.roles else None,
        fact_types=frozenset(spec.fact_types),
    )
    return StructuredQuery(
        operation=spec.operation,
        anchors=anchors,
        target=target,
        scope=scope,
        budget=RetrievalBudget(max_hops=1),
        left_person_id=left,
        right_person_id=right,
    )


__all__ = [
    "CASES",
    "CASES_BY_ID",
    "CaseSpec",
    "build_query",
    "person_ids_for_cases",
]
