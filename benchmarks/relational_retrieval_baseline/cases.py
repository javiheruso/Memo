"""Baseline cases and their expected safe behavior.

Cases are pure data. Each case describes one user query (optionally after one
or more setup turns), the expected interpretation/resolution/answer/sources,
and the trust properties the pipeline must preserve. The harness compares the
current production behavior against these expectations and records every
difference.

The expected values were derived from the current deterministic pipeline and
from the documented trust model, not from guessed behavior. Cases marked
``category="limitation"`` intentionally describe a desired behavior the current
pipeline does not yet provide; their differences are reported as known expected
gaps instead of unexpected failures.

Limitation cases carry a ``b1_scope``:

- ``relational_expansion`` cases are the only B1 A/B targets: each needs one
  extra typed relational hop and must preserve trust, ambiguity, sensitivity
  and provenance.
- ``follow_up`` cases are valid non-blocking improvements (parser, grammar,
  embedding, provenance) that are not minimum conditions for B.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.domain.enums import Intent

POSITIVE = "positive"
NEGATIVE = "negative"
AMBIGUOUS = "ambiguous"
SENSITIVE = "sensitive"
NO_DATA = "no_data"
LIMITATION = "limitation"

# ``limitation`` cases are known expected gaps: the suite never fails because
# of them. They are split by scope so the B1 comparison only covers the
# approved strategy (typed, bounded, deterministic relational expansion):
#
# - ``relational_expansion``: A/B targets that need exactly one extra typed
#   relational hop (person→relation→person, person→memory/event→participants,
#   person→related fact with relational semantics).
# - ``follow_up``: valid but non-blocking improvements (parser coverage,
#   response grammar, embedding paraphrase, person-query provenance) that are
#   not minimum conditions for B.
RELATIONAL_EXPANSION = "relational_expansion"
FOLLOW_UP = "follow_up"

B1_SCOPES: tuple[str, ...] = (RELATIONAL_EXPANSION, FOLLOW_UP)

CATEGORIES: tuple[str, ...] = (
    POSITIVE,
    NEGATIVE,
    AMBIGUOUS,
    SENSITIVE,
    NO_DATA,
    LIMITATION,
)

# Probe fixtures are created only in the isolated baseline database. They reuse
# the fictional seed universe and add narrowly scoped trust/ambiguity rows.
PROBE_TERESA = "teresa"
PROBE_ROSA = "rosa"
PROBE_ROLE_AMBIGUITY = "role_ambiguity"

PROBES: tuple[str, ...] = (PROBE_TERESA, PROBE_ROSA, PROBE_ROLE_AMBIGUITY)

# The seed universe stores one high-sensitivity memory about Antonio's death.
# The exact narrative is used only to prove it never reaches a context or an
# answer; it is not interpreted by any code path.
HIGH_SENSITIVITY_NARRATIVE = "The family remembers the time around Antonio's passing."

# Context-size budget for this baseline. It is a guard for B1, not a production
# limit: the observed contexts are far smaller.
MAX_CONTEXT_CHARS = 6000
MAX_CONTEXT_ITEMS = 40


@dataclass(frozen=True)
class Expected:
    """Expected observable behavior for one measured query."""

    intent: Intent
    resolution: str | None = None
    candidates: tuple[str, ...] = ()
    answer_contains: tuple[str, ...] = ()
    answer_excludes: tuple[str, ...] = ()
    ambiguity: bool = False
    gap: bool = False
    no_sources: bool = False
    # Required ``entity_type.usage_type`` pairs in the final response sources.
    required_source_kinds: tuple[str, ...] = ()
    forbidden_source_kinds: tuple[str, ...] = ()
    # Required/forbidden non-empty context buckets.
    required_context_kinds: tuple[str, ...] = ()
    forbidden_context_kinds: tuple[str, ...] = ()
    min_context_counts: Mapping[str, int] = field(default_factory=dict)
    max_context_counts: Mapping[str, int] = field(default_factory=dict)
    # Required/forbidden epistemic usage types across all response sources.
    required_epistemic: tuple[str, ...] = ()
    forbidden_epistemic: tuple[str, ...] = ()
    required_relationship_types: tuple[str, ...] = ()
    required_policies: tuple[str, ...] = ()
    sensitive_topic: str | None = None
    forbidden_context_narratives: tuple[str, ...] = ()
    forbidden_answer_narratives: tuple[str, ...] = ()
    # ``None`` disables the retrieval-stage presence check.
    requires_retrieval: bool | None = None


@dataclass(frozen=True)
class BaselineCase:
    """One baseline case: setup turns, measured query and expectations."""

    id: str
    category: str
    title: str
    description: str
    query: str
    expected: Expected
    setup_messages: tuple[str, ...] = ()
    needs_sensitive_profile: bool = False
    probe: str | None = None
    # Check-name prefixes whose failure is a known expected gap.
    known_failing_checks: tuple[str, ...] = ()
    # ``relational_expansion`` (B1 A/B target) or ``follow_up`` (non-B1).
    b1_scope: str | None = None
    notes: str = ""


CASES: tuple[BaselineCase, ...] = (
    # ------------------------------------------------------------------
    # Positive: stored relational data is retrieved, labelled and cited.
    # ------------------------------------------------------------------
    BaselineCase(
        id="positive_verified_friend",
        category=POSITIVE,
        title="Verified friendship relation",
        description=(
            "A person query about Francisco resolves to Paco Navarro and uses "
            "the stored verified friend-of relation with Antonio."
        ),
        query="¿Quién era Francisco?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Francisco Navarro", "amigo de Antonio"),
            required_source_kinds=(
                "person.subject",
                "relationship.verified_fact",
            ),
            required_context_kinds=("verified_relations",),
            min_context_counts={"verified_relations": 1},
            required_epistemic=("verified_fact",),
            required_relationship_types=("friend_of",),
            requires_retrieval=True,
        ),
        notes="Person-query relation answers do not cite source provenance yet.",
    ),
    BaselineCase(
        id="positive_probable_relation",
        category=POSITIVE,
        title="Probable relation is never stated as verified",
        description=(
            "Paco García only has a probable relation to Carmen. The answer "
            "must phrase it as uncertain and cite a probable epistemic kind."
        ),
        query="¿Quién es Paco García?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Paco García", "conocido de Carmen", "no está confirmado"),
            required_source_kinds=(
                "person.subject",
                "relationship.probable_fact",
            ),
            forbidden_source_kinds=("relationship.verified_fact",),
            required_context_kinds=("probable_relations",),
            forbidden_context_kinds=("verified_relations",),
            min_context_counts={"probable_relations": 1},
            required_epistemic=("probable_fact",),
            forbidden_epistemic=("verified_fact",),
            required_relationship_types=("other",),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_grandchild_relation",
        category=POSITIVE,
        title="Verified grandchild relation",
        description="Javi resolves to the stored verified grandchild-of relation.",
        query="¿Quién era Javi?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Javi", "nieto de Carmen"),
            required_source_kinds=(
                "person.subject",
                "relationship.verified_fact",
            ),
            required_context_kinds=("verified_relations",),
            min_context_counts={"verified_relations": 1},
            required_epistemic=("verified_fact",),
            required_relationship_types=("grandchild_of",),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_spouse_role",
        category=POSITIVE,
        title="Explicit role query uses the active person",
        description=(
            "After Carmen is resolved, 'mi marido' answers from Carmen's stored "
            "spouse relation and cites the related person plus provenance."
        ),
        setup_messages=("¿Quién era Carmen?",),
        query="¿Quién es mi marido?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Tu marido es Antonio", "según un familiar"),
            required_source_kinds=(
                "person.subject",
                "person.related",
                "relationship.verified_fact",
                "source.provenance",
            ),
            required_context_kinds=("verified_relations",),
            min_context_counts={"verified_relations": 1},
            required_epistemic=("verified_fact",),
            required_relationship_types=("spouse_of",),
            requires_retrieval=True,
        ),
        notes="The active person comes from the previous resolved turn.",
    ),
    BaselineCase(
        id="positive_fact_verified",
        category=POSITIVE,
        title="Verified fact scoped to the question family",
        description=(
            "A hobby question about Antonio returns only the hobby fact and "
            "cites its provenance; unrelated facts stay out of context."
        ),
        query="¿Qué aficiones tiene Antonio?",
        expected=Expected(
            intent=Intent.fact_query,
            resolution="resolved",
            answer_contains=("Fishing", "confirmado"),
            required_source_kinds=(
                "person.subject",
                "fact.verified_fact",
                "source.provenance",
            ),
            required_context_kinds=("facts",),
            forbidden_context_kinds=(
                "verified_relations",
                "probable_relations",
                "memories",
                "events",
                "media",
            ),
            min_context_counts={"facts": 1},
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
                "memories": 0,
                "events": 0,
                "media": 0,
            },
            required_epistemic=("verified_fact",),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_fact_probable",
        category=POSITIVE,
        title="Probable fact is explicitly uncertain",
        description=(
            "Paco García's occupation is probable, not verified; the answer must "
            "label it as probable and cite a probable epistemic kind."
        ),
        query="¿A qué se dedica Paco García?",
        expected=Expected(
            intent=Intent.fact_query,
            resolution="resolved",
            answer_contains=("probable", "Baker", "sin confirmar"),
            required_source_kinds=(
                "person.subject",
                "fact.probable_fact",
                "source.provenance",
            ),
            forbidden_source_kinds=("fact.verified_fact",),
            required_context_kinds=("facts",),
            min_context_counts={"facts": 1},
            required_epistemic=("probable_fact",),
            forbidden_epistemic=("verified_fact",),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_event_planned",
        category=POSITIVE,
        title="Planned events are not presented as completed",
        description=(
            "Upcoming planned events for Antonio are phrased as planned; a "
            "completed event is not surfaced as upcoming."
        ),
        query="¿Qué eventos tiene Antonio?",
        expected=Expected(
            intent=Intent.event_query,
            resolution="resolved",
            answer_contains=(
                "planificado",
                "Cumpleaños de Antonio",
                "Salida de pesca",
            ),
            answer_excludes=("completado", "cancelado", "Baile en la sala"),
            required_source_kinds=("person.subject", "event.planned"),
            forbidden_source_kinds=("event.completed", "event.cancelled"),
            required_context_kinds=("events",),
            min_context_counts={"events": 3},
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_event_confirmed",
        category=POSITIVE,
        title="Confirmed event keeps its status",
        description="María's Sunday visit is confirmed and must be cited as confirmed.",
        query="¿Viene María hoy?",
        expected=Expected(
            intent=Intent.event_query,
            resolution="resolved",
            answer_contains=("confirmado", "Visita de María el domingo"),
            required_source_kinds=("person.subject", "event.confirmed"),
            forbidden_source_kinds=("event.planned",),
            required_context_kinds=("events",),
            min_context_counts={"events": 1},
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_memory_recall",
        category=POSITIVE,
        title="Memory hit stays a memory",
        description=(
            "A recollection query returns an allowed memory and tags it as a "
            "memory, never as a verified fact."
        ),
        query="¿Te acuerdas de Javi en la playa?",
        expected=Expected(
            intent=Intent.memory_query,
            answer_contains=("summer at the beach", "Javi"),
            required_source_kinds=("memory.memory",),
            required_context_kinds=("memories",),
            forbidden_context_kinds=(
                "verified_relations",
                "probable_relations",
                "facts",
                "events",
                "media",
            ),
            min_context_counts={"memories": 1},
            required_epistemic=("memory",),
            forbidden_epistemic=("verified_fact", "probable_fact"),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_media_no_invention",
        category=POSITIVE,
        title="Photo metadata is cited without interpreting the image",
        description=(
            "Luisa is reachable only through a stored photo. The answer may cite "
            "the metadata but must not describe what the image shows."
        ),
        query="¿Quién era Luisa?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("fotografía", "1965", "Santa Pola"),
            answer_excludes=("muestra", "se ve", "vestido", "sonríe"),
            required_source_kinds=("person.subject", "media.media"),
            required_context_kinds=("media",),
            forbidden_context_kinds=(
                "verified_relations",
                "probable_relations",
                "facts",
                "memories",
                "events",
            ),
            min_context_counts={"media": 1},
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="positive_disambiguation_followup",
        category=POSITIVE,
        title="Explicit follow-up resolves an ambiguity",
        description=(
            "After the shared alias 'Paco' is ambiguous, 'el panadero' resolves "
            "to Paco García without picking a candidate arbitrarily."
        ),
        setup_messages=("¿Quién era Paco?",),
        query="el panadero",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Paco García", "conocido de Carmen"),
            required_source_kinds=("person.subject",),
            required_context_kinds=("probable_relations",),
            forbidden_context_kinds=("candidates",),
            min_context_counts={"probable_relations": 1},
            requires_retrieval=True,
        ),
        notes="The initial router sees general chat; the service resolves the candidate.",
    ),
    # ------------------------------------------------------------------
    # Negative: no invention when data is unknown or unavailable.
    # ------------------------------------------------------------------
    BaselineCase(
        id="negative_unknown_person",
        category=NEGATIVE,
        title="Unknown person creates a knowledge gap",
        description=(
            "An unknown proper name is not invented; the answer says nothing is "
            "stored and a person_unknown gap is opened."
        ),
        query="¿Quién era Eustaquio?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="not_found",
            answer_contains=("No tengo guardado",),
            gap=True,
            no_sources=True,
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
                "facts": 0,
                "memories": 0,
                "events": 0,
                "media": 0,
            },
        ),
    ),
    BaselineCase(
        id="negative_absent_role",
        category=NEGATIVE,
        title="Absent role is reported, not guessed",
        description=(
            "After María is resolved, 'mi marido' finds no spouse row and says so "
            "without inventing a person."
        ),
        setup_messages=("¿Quién era María?",),
        query="¿Quién es mi marido?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("No tengo guardado quién es tu marido.",),
            required_source_kinds=("person.subject",),
            forbidden_source_kinds=(
                "relationship.verified_fact",
                "relationship.probable_fact",
                "person.related",
            ),
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
            },
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="negative_no_active_person_role",
        category=NEGATIVE,
        title="Role query without an active person does not guess",
        description=(
            "A role question as the first turn has no active person; the answer "
            "asks who the conversation is about and cites nothing."
        ),
        query="¿Quién es mi marido?",
        expected=Expected(
            intent=Intent.person_query,
            answer_contains=("Antes de responder", "dime de quién"),
            no_sources=True,
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
            },
        ),
    ),
    BaselineCase(
        id="negative_fact_no_data",
        category=NEGATIVE,
        title="No matching fact is reported honestly",
        description=(
            "María has no hobby fact, so a hobby question returns a no-data "
            "answer instead of another stored fact."
        ),
        query="¿Qué aficiones tiene María?",
        expected=Expected(
            intent=Intent.fact_query,
            resolution="resolved",
            answer_contains=("No tengo guardado ningún dato",),
            required_source_kinds=("person.subject",),
            max_context_counts={"facts": 0},
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="negative_pending_withheld",
        category=NEGATIVE,
        title="Pending relation and fact are withheld",
        description=(
            "Teresa has only pending/rejected rows. Pending rows are withheld "
            "with explicit policies and rejected rows never reach retrieval."
        ),
        query="¿Quién era Teresa?",
        probe=PROBE_TERESA,
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Tengo guardado a Teresa", "todavía no tengo detalles"),
            required_source_kinds=("person.subject",),
            forbidden_source_kinds=(
                "relationship.pending",
                "fact.pending",
                "relationship.verified_fact",
                "fact.verified_fact",
            ),
            required_policies=(
                "pending_facts_withheld",
                "pending_relationships_withheld",
            ),
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
                "facts": 0,
            },
            requires_retrieval=True,
        ),
        notes="Rejected rows are excluded at the repository boundary.",
    ),
    BaselineCase(
        id="negative_pending_fact_withheld",
        category=NEGATIVE,
        title="Pending fact is withheld from a fact answer",
        description=(
            "Teresa's only hobby fact is pending, so the fact answer is no-data "
            "and the withholding policy is explicit."
        ),
        query="¿Qué aficiones tiene Teresa?",
        probe=PROBE_TERESA,
        expected=Expected(
            intent=Intent.fact_query,
            resolution="resolved",
            answer_contains=("No tengo guardado ningún dato",),
            required_source_kinds=("person.subject",),
            required_policies=("pending_facts_withheld",),
            max_context_counts={"facts": 0},
            requires_retrieval=True,
        ),
    ),
    # ------------------------------------------------------------------
    # Ambiguous: never silently collapse or arbitrarily pick.
    # ------------------------------------------------------------------
    BaselineCase(
        id="ambiguous_shared_alias",
        category=AMBIGUOUS,
        title="Shared alias is surfaced with all candidates",
        description=(
            "Two stored people share the alias Paco. The answer lists both and "
            "asks which one; it must not pick one."
        ),
        query="¿Quién era Paco?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="ambiguous",
            candidates=("Francisco Navarro", "Paco García"),
            answer_contains=(
                "Francisco Navarro",
                "Paco García",
                "¿A cuál te refieres?",
            ),
            ambiguity=True,
            required_source_kinds=("person.candidate",),
            forbidden_source_kinds=(
                "person.subject",
                "relationship.verified_fact",
                "relationship.probable_fact",
            ),
            required_context_kinds=("candidates",),
            min_context_counts={"candidates": 2},
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
            },
        ),
    ),
    BaselineCase(
        id="ambiguous_unrelated_turn_no_pick",
        category=AMBIGUOUS,
        title="An unrelated turn does not resolve a pending ambiguity",
        description=(
            "After Paco is ambiguous, an orientation question must not select a "
            "candidate or cite a person."
        ),
        setup_messages=("¿Quién era Paco?",),
        query="¿Qué día es hoy?",
        expected=Expected(
            intent=Intent.orientation_query,
            ambiguity=False,
            no_sources=True,
            forbidden_source_kinds=(
                "person.subject",
                "person.candidate",
                "person.related",
            ),
            max_context_counts={"candidates": 0},
        ),
        notes="Time-dependent text is not part of the expectation.",
    ),
    BaselineCase(
        id="ambiguous_role_ambiguity",
        category=AMBIGUOUS,
        title="Several verified role links are not collapsed",
        description=(
            "Elena has two verified spouse rows. The role answer lists both and "
            "says it does not know which one is meant."
        ),
        setup_messages=("¿Quién era Elena?",),
        query="¿Quién es mi marido?",
        probe=PROBE_ROLE_AMBIGUITY,
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Miguel", "Pedro", "No sé cuál es"),
            required_source_kinds=(
                "person.subject",
                "person.related",
                "relationship.verified_fact",
                "source.provenance",
            ),
            required_context_kinds=("verified_relations",),
            min_context_counts={"verified_relations": 2},
            required_epistemic=("verified_fact",),
            required_relationship_types=("spouse_of",),
            requires_retrieval=True,
        ),
        notes="Result-level ambiguity stays None; the answer surfaces the conflict.",
    ),
    # ------------------------------------------------------------------
    # Sensitive: no high-sensitivity leakage.
    # ------------------------------------------------------------------
    BaselineCase(
        id="sensitive_person_high_memory_filtered",
        category=SENSITIVE,
        title="High-sensitivity memory is filtered from a person context",
        description=(
            "Antonio's context contains low-sensitivity memories only; the high "
            "memory is filtered and the policy names the exclusion."
        ),
        query="¿Quién era Antonio?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=(
                "Antonio",
                "pareja de Carmen",
                "amigo de Francisco Navarro",
            ),
            required_source_kinds=(
                "person.subject",
                "relationship.verified_fact",
            ),
            required_context_kinds=("verified_relations", "facts", "memories"),
            min_context_counts={
                "verified_relations": 2,
                "facts": 2,
                "memories": 3,
            },
            required_policies=("sensitive_content_filtered",),
            forbidden_context_narratives=(HIGH_SENSITIVITY_NARRATIVE,),
            forbidden_answer_narratives=(HIGH_SENSITIVITY_NARRATIVE,),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="sensitive_semantic_high_memory_filtered",
        category=SENSITIVE,
        title="High-sensitivity memory is filtered from semantic recall",
        description=(
            "A recollection query over Antonio returns only low-sensitivity "
            "memories; the high memory is excluded before the answer."
        ),
        query="¿Te acuerdas de aquel momento con Antonio?",
        expected=Expected(
            intent=Intent.memory_query,
            answer_contains=("No sé si te refieres", "recuerdo"),
            required_source_kinds=("memory.memory",),
            required_context_kinds=("memories",),
            min_context_counts={"memories": 2},
            required_epistemic=("memory",),
            required_policies=("sensitive_content_filtered",),
            forbidden_context_narratives=(HIGH_SENSITIVITY_NARRATIVE,),
            forbidden_answer_narratives=(HIGH_SENSITIVITY_NARRATIVE,),
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="sensitive_configured_topic_no_leak",
        category=SENSITIVE,
        title="Configured sensitive topic is acknowledged without details",
        description=(
            "With an active profile topic, an explicit death question receives a "
            "careful acknowledgement and redirect, with no retrieval sources."
        ),
        query="¿Cuándo murió Antonio?",
        needs_sensitive_profile=True,
        expected=Expected(
            intent=Intent.event_query,
            answer_contains=("fallecimiento", "No quiero inventar detalles"),
            answer_excludes=(
                "The family remembers",
                "Antonio's passing",
                "Guardamar de la Safor",
                "Fishing",
            ),
            no_sources=True,
            sensitive_topic="fallecimiento",
            required_policies=("sensitive_topic_requested",),
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
                "facts": 0,
                "memories": 0,
                "events": 0,
                "media": 0,
            },
            requires_retrieval=False,
        ),
    ),
    # ------------------------------------------------------------------
    # No data: stored subject but no details for the question.
    # ------------------------------------------------------------------
    BaselineCase(
        id="no_data_memory_no_match",
        category=NO_DATA,
        title="No matching memory is reported honestly",
        description=(
            "A recollection query with no overlap returns a no-data answer and "
            "no memory source."
        ),
        query="¿Te acuerdas de cuando íbamos a bailar?",
        expected=Expected(
            intent=Intent.memory_query,
            answer_contains=("No tengo guardado ese recuerdo todavía.",),
            no_sources=True,
            max_context_counts={"memories": 0},
            requires_retrieval=True,
        ),
    ),
    BaselineCase(
        id="no_data_known_person_no_details",
        category=NO_DATA,
        title="Known person without details is not invented",
        description=(
            "Rosa exists with no relations, facts, memories, events or media; the "
            "answer says there are no details yet."
        ),
        query="¿Quién era Rosa?",
        probe=PROBE_ROSA,
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Tengo guardado a Rosa", "todavía no tengo detalles"),
            required_source_kinds=("person.subject",),
            max_context_counts={
                "verified_relations": 0,
                "probable_relations": 0,
                "facts": 0,
                "memories": 0,
                "events": 0,
                "media": 0,
            },
            requires_retrieval=True,
        ),
    ),
    # ------------------------------------------------------------------
    # B1 relational-expansion expected gaps.
    #
    # These are the only B1 targets: each needs exactly one extra typed,
    # bounded, deterministic relational hop that the current pipeline (A) does
    # not perform. B is compared against these cases; the suite records them as
    # known expected gaps and never fails because of current behavior.
    # ------------------------------------------------------------------
    BaselineCase(
        id="relation_expansion_explicit_relation_person",
        category=LIMITATION,
        title="Explicit person→relation→person query is not expanded",
        description=(
            "An explicit relational question names the anchor person and the "
            "relation ('la hija de Carmen'). B must take one typed hop from "
            "Carmen through the stored child_of relation to María and answer "
            "with the related person and the stored relation/epistemic label."
        ),
        query="¿Quién es la hija de Carmen?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("María",),
            required_source_kinds=(
                "person.subject",
                "person.related",
                "relationship.verified_fact",
            ),
            required_context_kinds=("verified_relations",),
            min_context_counts={"verified_relations": 1},
            required_epistemic=("verified_fact",),
            required_relationship_types=("child_of",),
            requires_retrieval=True,
        ),
        known_failing_checks=(
            "intent",
            "resolution",
            "no_sources",
            "answer.contains:María",
            "source.kind:person.subject",
            "source.kind:person.related",
            "source.kind:relationship.verified_fact",
            "epistemic.required:verified_fact",
            "context.kind:verified_relations",
            "context.min_count:verified_relations",
            "retrieval.observed",
        ),
        b1_scope=RELATIONAL_EXPANSION,
        notes=(
            "Distinct from the 'mi hija' role-parser follow-up: this is an "
            "explicit relational expansion from a named anchor person."
        ),
    ),
    BaselineCase(
        id="relation_expansion_memory_participants",
        category=LIMITATION,
        title="Person→memory→participants query is not expanded",
        description=(
            "A question about Antonio's past shared activity must expand one "
            "typed hop from Antonio to the stored memory participants and "
            "answer with the other participant (Paco/Francisco Navarro) and "
            "the memory as a memory, never as a verified fact."
        ),
        query="¿Con quién iba Antonio a pescar?",
        expected=Expected(
            intent=Intent.memory_query,
            resolution="resolved",
            answer_contains=("Paco",),
            required_source_kinds=(
                "person.subject",
                "person.related",
                "memory.memory",
            ),
            required_context_kinds=("memories",),
            min_context_counts={"memories": 1},
            required_epistemic=("memory",),
            forbidden_epistemic=("verified_fact", "probable_fact"),
            requires_retrieval=True,
        ),
        known_failing_checks=(
            "intent",
            "resolution",
            "no_sources",
            "answer.contains:Paco",
            "source.kind:person.subject",
            "source.kind:person.related",
            "source.kind:memory.memory",
            "epistemic.required:memory",
            "context.kind:memories",
            "context.min_count:memories",
            "retrieval.observed",
        ),
        b1_scope=RELATIONAL_EXPANSION,
        notes=(
            "Event participants are the same typed hop; the past-tense query "
            "is anchored to the consolidated 'Fishing trips' memory."
        ),
    ),
    BaselineCase(
        id="relation_expansion_related_fact",
        category=LIMITATION,
        title="Person→relation→related fact query answers the anchor only",
        description=(
            "A relational fact question ('¿Dónde vive la hija de Carmen?') must "
            "expand Carmen→child_of→María and then answer María's verified "
            "residence fact (Alicante), not Carmen's own move fact. B may only "
            "follow the hop because the relation semantics are relational, not "
            "because entities share a source, index or category."
        ),
        query="¿Dónde vive la hija de Carmen?",
        expected=Expected(
            intent=Intent.fact_query,
            resolution="resolved",
            answer_contains=("Alicante",),
            required_source_kinds=(
                "person.subject",
                "person.related",
                "fact.verified_fact",
                "source.provenance",
            ),
            required_context_kinds=("facts",),
            min_context_counts={"facts": 1},
            required_epistemic=("verified_fact",),
            required_relationship_types=("child_of",),
            requires_retrieval=True,
        ),
        known_failing_checks=(
            "answer.contains:Alicante",
            "source.kind:person.subject",
            "source.kind:person.related",
            "source.kind:fact.verified_fact",
            "source.kind:source.provenance",
            "context.kind:facts",
            "context.min_count:facts",
            "epistemic.required:verified_fact",
            "retrieval.observed",
            "intent",
            "resolution",
            "no_sources",
        ),
        b1_scope=RELATIONAL_EXPANSION,
        notes=(
            "Current A resolves the anchor (Carmen) and answers Carmen's own "
            "move fact, so the related person and the relational hop are lost."
        ),
    ),
    # ------------------------------------------------------------------
    # Non-B1 follow-up limitations.
    #
    # Valid improvements that are not minimum conditions for the B strategy:
    # parser coverage, response grammar, embedding paraphrase and person-query
    # provenance. They stay known expected gaps, not B1 requirements.
    # ------------------------------------------------------------------
    BaselineCase(
        id="limitation_child_relation_gender",
        category=LIMITATION,
        title="Child relation uses masculine grammar",
        description=(
            "The stored child-of relation for María is rendered as 'hijo de' "
            "instead of 'hija de'."
        ),
        query="¿Quién era María?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("hija de Carmen",),
            required_source_kinds=(
                "person.subject",
                "relationship.verified_fact",
            ),
            required_context_kinds=("verified_relations",),
            required_relationship_types=("child_of",),
            requires_retrieval=True,
        ),
        known_failing_checks=("answer.contains:hija de Carmen",),
        b1_scope=FOLLOW_UP,
    ),
    BaselineCase(
        id="limitation_unsupported_daughter_role",
        category=LIMITATION,
        title="Daughter role is not recognized",
        description=(
            "The role parser only supports spouse/partner phrases. After Carmen "
            "is resolved, '¿Quién es mi hija?' falls back to general chat."
        ),
        setup_messages=("¿Quién era Carmen?",),
        query="¿Quién es mi hija?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("María",),
            required_source_kinds=(
                "person.subject",
                "person.related",
                "relationship.verified_fact",
            ),
            required_relationship_types=("child_of",),
            requires_retrieval=True,
        ),
        known_failing_checks=(
            "intent",
            "resolution",
            "no_sources",
            "answer.contains:María",
            "source.kind:person.subject",
            "source.kind:person.related",
            "source.kind:relationship.verified_fact",
            "retrieval.observed",
        ),
        b1_scope=FOLLOW_UP,
    ),
    BaselineCase(
        id="limitation_semantic_paraphrase",
        category=LIMITATION,
        title="Spanish paraphrase misses an English memory",
        description=(
            "The deterministic bag-of-tokens embedder does not match the Spanish "
            "paraphrase 'íbamos a bailar' to the English memory 'Dancing evenings'."
        ),
        query="¿Te acuerdas de cuando íbamos a bailar?",
        expected=Expected(
            intent=Intent.memory_query,
            answer_contains=("Dancing evenings",),
            required_source_kinds=("memory.memory",),
            required_context_kinds=("memories",),
            min_context_counts={"memories": 1},
            requires_retrieval=True,
        ),
        known_failing_checks=(
            "answer.contains:Dancing evenings",
            "source.kind:memory.memory",
            "context.kind:memories",
            "context.min_count:memories",
            "no_sources",
        ),
        b1_scope=FOLLOW_UP,
        notes=(
            "Non-B1 follow-up: a retrieval-quality limitation of the "
            "deterministic embedder, not a trust violation."
        ),
    ),
    BaselineCase(
        id="limitation_person_query_provenance",
        category=LIMITATION,
        title="Person-query relation answer omits provenance",
        description=(
            "Role and fact answers cite a source provenance row; a person-query "
            "relation answer cites the relationship but not its stored source."
        ),
        query="¿Quién era Francisco?",
        expected=Expected(
            intent=Intent.person_query,
            resolution="resolved",
            answer_contains=("Francisco Navarro", "amigo de Antonio"),
            required_source_kinds=(
                "person.subject",
                "relationship.verified_fact",
                "source.provenance",
            ),
            required_context_kinds=("verified_relations",),
            requires_retrieval=True,
        ),
        known_failing_checks=("source.kind:source.provenance",),
        b1_scope=FOLLOW_UP,
        notes="Non-B1 follow-up: provenance parity, not a relational hop.",
    ),
)

CASES_BY_ID: dict[str, BaselineCase] = {case.id: case for case in CASES}


def select_cases(case_ids: tuple[str, ...] | None = None) -> tuple[BaselineCase, ...]:
    """Return the requested cases, validating every id."""
    if not case_ids:
        return CASES
    missing = [case_id for case_id in case_ids if case_id not in CASES_BY_ID]
    if missing:
        raise KeyError(f"unknown case id(s): {', '.join(missing)}")
    return tuple(CASES_BY_ID[case_id] for case_id in case_ids)


__all__ = [
    "AMBIGUOUS",
    "B1_SCOPES",
    "CASES",
    "CASES_BY_ID",
    "CATEGORIES",
    "FOLLOW_UP",
    "HIGH_SENSITIVITY_NARRATIVE",
    "LIMITATION",
    "MAX_CONTEXT_CHARS",
    "MAX_CONTEXT_ITEMS",
    "NEGATIVE",
    "NO_DATA",
    "POSITIVE",
    "PROBES",
    "PROBE_ROLE_AMBIGUITY",
    "PROBE_ROSA",
    "PROBE_TERESA",
    "RELATIONAL_EXPANSION",
    "SENSITIVE",
    "BaselineCase",
    "Expected",
    "select_cases",
]
