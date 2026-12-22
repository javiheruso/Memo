import difflib
import logging
import re
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.claims.base import ClaimExtractor
from app.claims.contradiction import (
    ContradictionDetector,
    DeterministicContradictionDetector,
)
from app.claims.deterministic import DeterministicClaimExtractor
from app.claims.grouping import ClaimGrouper, DeterministicClaimGrouper
from app.domain.answer_contract import (
    AbstainCopyVariant,
    AnswerContract,
    AnswerContractError,
    AnswerDecision,
    AnswerReason,
    ContractCopyInputs,
    PersonDisplay,
    QueryCopyClass,
    SensitiveCopyVariant,
    SocialCopyVariant,
)
from app.domain.conversation_context import (
    DEFAULT_RESPONDER_HISTORY_TURNS,
    DEFAULT_RESPONDER_MAX_HISTORY_CHARS,
    ConversationStyle,
    ConversationTurn,
    bound_conversation_history,
)
from app.domain.conversation_window import ConversationWindow, TurnSnapshot
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    FactStatus,
    Intent,
    MediaType,
    RelationshipStatus,
    SensitivityLevel,
)
from app.domain.provisional_referent import (
    ProvisionalReferent,
    project_provisional_referent,
    surfaces_match,
)
from app.embeddings.base import Embedder
from app.llm.base import Responder, Response
from app.llm.contract_renderer import (
    ContractResponse,
    render_safety_suppression,
    render_with_fallback,
)
from app.llm.interpreter import (
    DEFAULT_INTERPRETER_HISTORY_TURNS,
    DEFAULT_INTERPRETER_MAX_HISTORY_CHARS,
    DEFAULT_INTERPRETER_MAX_INPUT_CHARS,
    Interpreter,
    InterpreterHistoryTurn,
    bound_interpreter_history,
)
from app.llm.prompt_builder import allowed_sources
from app.models import ConversationProfile, KnowledgeGap, Person
from app.policies.positive_topics import (
    context_topic_grounding,
    contract_topic_grounding,
    is_open_topic_request,
    may_offer_positive_topics,
    mentioned_topics,
    positive_topic_violation,
)
from app.policies.sensitive_topics import (
    SPONTANEOUS_SUPPRESSION_REPLY,
    SensitiveTopic,
    SensitiveTopicEvaluation,
    answer_leaks_blocked_topic,
    apply_to_context,
    evaluate,
    matches_topic,
)
from app.policies.trust import (
    epistemic_kind_for_fact,
    epistemic_kind_for_relationship,
    filter_sensitive_memories,
    is_answerable_fact_status,
)
from app.relational.connections import ConnectionKind
from app.relational.retriever import (
    AuthorizedScope,
    ParticipantDomain,
    RelationalRetriever,
    RetrievalBudget,
    RetrievalOperation,
    RetrievalTarget,
    StructuredQuery,
    TargetResolution,
)
from app.repositories.conversation import (
    ConversationAccessDenied,
    ConversationRepository,
    ResponseSourceRef,
)
from app.repositories.event import EventRepository
from app.repositories.fact import FactRepository
from app.repositories.knowledge_gap import KnowledgeGapRepository
from app.repositories.media import MediaRepository
from app.repositories.memory import MemoryRepository
from app.repositories.person import PersonRepository
from app.repositories.profile import ConversationProfileRepository
from app.repositories.relationship import RelationshipRepository
from app.repositories.source import SourceRepository
from app.retrieval.context_builder import (
    AnswerContext,
    ContextBuilder,
    EventItem,
    FactItem,
    MediaItem,
    MemoryItem,
    RelationshipItem,
    RetrievalOrigin,
)
from app.retrieval.disambiguation import DisambiguationResolver
from app.retrieval.entity_resolver import (
    EntityResolver,
    PersonCandidate,
    Resolution,
    ResolutionKind,
)
from app.retrieval.fact_topics import FactTopic, fact_matches_topic
from app.retrieval.intent_router import IntentRouter, RouteResult
from app.retrieval.interpreter_verifier import (
    InterpreterVerifier,
    VerifiedInterpreterRoute,
)
from app.retrieval.memory_recall import (
    analyze_memory_recall_request,
    build_memory_recall_query_descriptor,
)
from app.retrieval.query_descriptor import (
    APPROVED_OVERVIEW_MEDIA_SCOPE,
    FactContinuationCheck,
    FactContinuationStatus,
    MemoryRecallAmbiguityReason,
    MemoryRecallQueryDescriptor,
    PersonQueryMode,
    RequestClass,
    SubjectOrigin,
    evaluate_fact_continuation,
)
from app.retrieval.relational_plan import (
    RelationalPattern,
    RelationalPlan,
    parse_relational_plan,
)
from app.retrieval.relationship_roles import RelationshipRoleQuery
from app.retrieval.semantic_retriever import (
    SemanticRetriever,
    SemanticSearchResult,
)
from app.retrieval.structured_retriever import PersonData, StructuredRetriever
from app.services.admission import AdmissionUnavailableError, EvidenceAdmission
from app.services.answer_contract_builder import (
    AnswerContractBuilder,
    AnswerContractBuilderError,
    AnswerContractBuildInput,
    ContractEvidenceRecord,
)
from app.services.claim_ingestion import ClaimIngestionService
from app.services.relational_adapter import adapt_memory_participants

logger = logging.getLogger(__name__)

_GENERAL_REPLY = "Estoy aquí para conversar. Cuéntame de qué te apetece hablar."
_TOPIC_SUGGESTIONS = (
    "Podemos hablar del tiempo, de la comida o de lo que tú prefieras.",
    "¿Y si hablamos de música o de alguna película que te guste?",
    "Podemos hablar de recetas, de viajes o de lo que te apetezca.",
)
_THANKS = re.compile(r"\b(?:gracias|te lo agradezco)\b", re.IGNORECASE)
_FAREWELL = re.compile(
    r"\b(?:adi[oó]s|hasta luego|hasta pronto|nos vemos)\b", re.IGNORECASE
)
_INVENT_MEMORY_REQUEST = re.compile(
    r"\b(?:inv[eé]ntate|inventa(?:te|r|s|e)?|invento)\b[^.!?]*\brecuerd",
    re.IGNORECASE,
)
_DO_YOU_KNOW = re.compile(
    r"^\s*[¿¡]?\s*(?:t[uú]\s+)?(?:sabes|sabe)\s+"
    r"(?:si|qu[eé]|qui[eé]n|cu[aá]ndo|d[oó]nde|c[oó]mo)\b",
    re.IGNORECASE,
)
_TOPIC_REJECTION = re.compile(
    r"\b(?:no\s+me\s+(?:apetece|gusta|interesa)|prefiero\s+no|"
    r"no\s+quiero|dejemos|cambiemos\s+de\s+tema|otro\s+tema)\b",
    re.IGNORECASE,
)
_AFFIRMATION = re.compile(
    r"^\s*[¡¿]?\s*(?:s[íi]|claro|vale|de acuerdo|perfecto|bueno|ok|okey|ajá|aja)\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(
    r"^\s*[¡¿]?\s*(?:no|nada|para nada|ni hablar)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_PERSONAL_COMMENT = re.compile(
    r"\b(?:me|mi|mis|estoy|tengo|quiero|siento|creo|necesito|prefiero|he)\b",
    re.IGNORECASE,
)


def _loaded_field(record: Any, name: str) -> Any:
    """Read a loaded record field without triggering async lazy I/O."""
    if record is None:
        return None
    try:
        state = sa_inspect(record)
    except Exception:  # noqa: BLE001 - plain records/tests use __dict__
        data = getattr(record, "__dict__", None)
        if isinstance(data, dict) and name in data:
            return data[name]
        return getattr(record, name, None)
    unloaded = getattr(state, "unloaded", ())
    if name in unloaded:
        return None
    try:
        return getattr(record, name, None)
    except Exception:  # noqa: BLE001 - fail closed on unreadable field
        return None


@dataclass
class _ContractEvidenceCapture:
    """Pairs already-retrieved original records with context units.

    Populated only from records the existing retrieval paths already loaded
    after admission/sensitivity filtering. It performs no query of its own.
    """

    records: dict[tuple[str, uuid.UUID], Any] = field(default_factory=dict)
    people: dict[uuid.UUID, Any] = field(default_factory=dict)

    def add_person(self, record: Any) -> None:
        if record is None:
            return
        person_id = _loaded_field(record, "id")
        display_name = _loaded_field(record, "display_name")
        if (
            isinstance(person_id, uuid.UUID)
            and isinstance(display_name, str)
            and display_name.strip()
        ):
            self.people.setdefault(person_id, record)

    def add_record(self, kind: str, record: Any) -> None:
        if record is None:
            return
        entity_id = _loaded_field(record, "id")
        if not isinstance(entity_id, uuid.UUID):
            return
        self.records[(kind, entity_id)] = record
        if kind == "relationship":
            self.add_person(_loaded_field(record, "person_a"))
            self.add_person(_loaded_field(record, "person_b"))
        elif kind == "fact":
            self.add_person(_loaded_field(record, "related_person"))
        elif kind in ("memory", "event", "media"):
            for participant in _loaded_field(record, "people") or ():
                self.add_person(_loaded_field(participant, "person"))


def _contract_item_kind(item: Any) -> str:
    if isinstance(item, RelationshipItem):
        return "relationship"
    if isinstance(item, FactItem):
        return "fact"
    if isinstance(item, MemoryItem):
        return "memory"
    if isinstance(item, EventItem):
        return "event"
    if isinstance(item, MediaItem):
        return "media"
    raise TypeError("unsupported AnswerContext evidence item")


def _topic_suggestion_index(history: tuple[ConversationTurn, ...]) -> int:
    previous = [turn.text for turn in history if turn.role == "assistant"]
    for index, candidate in enumerate(_TOPIC_SUGGESTIONS):
        if not any(
            difflib.SequenceMatcher(None, candidate.lower(), text.lower()).ratio()
            >= 0.9
            for text in previous
        ):
            return index
    return 0


def _social_contract_hints(
    *,
    message: str | None,
    history: tuple[ConversationTurn, ...],
    style: ConversationStyle | None,
) -> tuple[
    AnswerReason,
    SocialCopyVariant,
    str | None,
    tuple[str, ...],
    int | None,
]:
    text = (message or "").strip()
    if _THANKS.search(text):
        return AnswerReason.thanks, SocialCopyVariant.thanks, None, (), None
    if _FAREWELL.search(text):
        return AnswerReason.farewell, SocialCopyVariant.farewell, None, (), None
    if _INVENT_MEMORY_REQUEST.search(text):
        return (
            AnswerReason.general_chat,
            SocialCopyVariant.invented_memory_refusal,
            None,
            (),
            None,
        )
    if (
        style is not None
        and style.positive_topics
        and not _TOPIC_REJECTION.search(text)
    ):
        chosen = mentioned_topics(text, style.positive_topics)
        if chosen:
            return (
                AnswerReason.general_chat,
                SocialCopyVariant.general_greeting,
                chosen[0],
                tuple(style.positive_topics),
                None,
            )
    if is_open_topic_request(text):
        return (
            AnswerReason.general_chat,
            SocialCopyVariant.topic_suggestion,
            None,
            (),
            _topic_suggestion_index(history),
        )
    if _DO_YOU_KNOW.search(text):
        return (
            AnswerReason.general_chat,
            SocialCopyVariant.do_you_know,
            None,
            (),
            None,
        )
    if _TOPIC_REJECTION.search(text):
        return (
            AnswerReason.general_chat,
            SocialCopyVariant.topic_rejection,
            None,
            (),
            None,
        )
    if _AFFIRMATION.search(text):
        return AnswerReason.general_chat, SocialCopyVariant.affirmation, None, (), None
    if _NEGATION.search(text):
        return AnswerReason.general_chat, SocialCopyVariant.negation, None, (), None
    if _PERSONAL_COMMENT.search(text):
        return (
            AnswerReason.general_chat,
            SocialCopyVariant.personal_comment,
            None,
            (),
            None,
        )
    if history:
        return AnswerReason.general_chat, SocialCopyVariant.continuation, None, (), None
    return (
        AnswerReason.general_chat,
        SocialCopyVariant.general_greeting,
        None,
        (),
        None,
    )


def _projection_allowed_roles(
    admission: EvidenceAdmission | None,
) -> frozenset[str] | None:
    scope = getattr(admission, "scope", None)
    roles = getattr(scope, "allowed_roles", None)
    if roles is None:
        roles = getattr(admission, "allowed_roles", None)
    if not isinstance(roles, frozenset) or not roles:
        return None
    if any(not isinstance(role, str) or not role.strip() for role in roles):
        return None
    return roles


def _projection_person_authorized(
    admission: EvidenceAdmission | None, person_id: uuid.UUID | None
) -> bool:
    if admission is None or not isinstance(person_id, uuid.UUID):
        return False
    scope = getattr(admission, "scope", None)
    authorized_ids = getattr(scope, "authorized_person_ids", None)
    if isinstance(authorized_ids, frozenset) and person_id not in authorized_ids:
        return False
    authorize = getattr(admission, "person_authorized", None)
    if not callable(authorize):
        return False
    try:
        return authorize(person_id) is True
    except (AttributeError, TypeError, ValueError):
        return False


def _memory_participant_role(memory: object, person_id: uuid.UUID) -> str | None:
    for participant in getattr(memory, "people", ()) or ():
        if getattr(participant, "person_id", None) != person_id:
            continue
        role = getattr(participant, "role", None)
        if isinstance(role, str) and role.strip():
            return role
        return None
    return None


def _memory_projection_display(
    *,
    admission: EvidenceAdmission | None,
    allowed_roles: frozenset[str] | None,
    memory: object,
    target: object,
    target_person_id: uuid.UUID,
    anchor_person_id: uuid.UUID,
) -> PersonDisplay | None:
    if (
        admission is None
        or allowed_roles is None
        or target_person_id == anchor_person_id
        or getattr(target, "id", None) != target_person_id
        or not _projection_person_authorized(admission, target_person_id)
    ):
        return None
    role = _memory_participant_role(memory, target_person_id)
    if role is None or role not in allowed_roles:
        return None
    try:
        return PersonDisplay(target_person_id, getattr(target, "display_name", None))
    except (AnswerContractError, TypeError):
        return None


def _log_interpreter_failure(exc: Exception) -> None:
    """Log only the failure category; never conversation or model text."""
    logger.warning(
        "interpreter verification failed; keeping deterministic routing (category=%s)",
        type(exc).__name__,
    )


_OFFER_MARKERS = re.compile(
    r"\b(?:podemos|puedo|quieres|quiere|te\s+gustar[íi]a|te\s+apetece|"
    r"te\s+interesa|si\s+quieres|te\s+cuento|hablamos\s+de)\b",
    re.IGNORECASE,
)


def _with_grounded_subject(
    context: AnswerContext, sources: list[ResponseSourceRef]
) -> list[ResponseSourceRef]:
    """Keep the verified answer subject citable for pronoun continuity.

    A generative responder may cite the relation, fact or memory it paraphrased
    and forget the person the answer is about. A later "¿Y él?"/"¿Y ella?"
    resolves the person from the previous assistant turn's ``subject`` source,
    so a person/fact answer must always carry its verified subject even when the
    model omitted it. The subject is part of the answer, so this stays truthful;
    it is never invented, because it comes from the resolved ``AnswerContext``.
    """
    person = context.person
    if (
        person is None
        or not sources
        or context.intent
        not in (
            Intent.person_query,
            Intent.fact_query,
        )
    ):
        return sources
    if any(
        source.entity_type == "person" and source.entity_id == person.id
        for source in sources
    ):
        return sources
    return [
        *sources,
        ResponseSourceRef(
            entity_type="person",
            entity_id=person.id,
            usage_type="subject",
        ),
    ]


def _apply_route_descriptor(
    context: AnswerContext,
    route: RouteResult,
    resolution: Resolution | None = None,
) -> AnswerContext:
    """Propagate original producer descriptor fields onto the context.

    Existing behavior is untouched: only the additive descriptor fields are
    copied from the already-produced route (and its verified resolution/context
    subject) into the context. Caller-supplied ids are not authorization proof.
    """
    check = route.fact_continuation_check or context.fact_continuation_check
    preserve_renderer_fields = context.resolution is ResolutionKind.ambiguous or bool(
        context.candidates
    )
    if preserve_renderer_fields:
        # Ambiguous/candidate contexts are rendered as a clarification. Their
        # existing relational_pattern/relation_label are renderer-facing and
        # must not be overwritten by additive route descriptor metadata.
        relational_pattern = context.relational_pattern
        relation_label = context.relation_label
    else:
        relational_pattern = route.relational_pattern or context.relational_pattern
        relation_label = route.relation_label or context.relation_label
    dialogue_id = route.dialogue_subject_id or context.dialogue_subject_id
    check_invalid = (
        check is not None and check.status is not FactContinuationStatus.valid
    )
    if dialogue_id is None and not check_invalid:
        person = None
        if resolution is not None:
            person = resolution.person
        if person is None:
            person = context.person
        if person is not None:
            dialogue_id = person.id
    claim_id = route.claim_subject_id or context.claim_subject_id
    if (
        claim_id is None
        and dialogue_id is not None
        and relational_pattern != RelationalPattern.relation_person.value
    ):
        claim_id = dialogue_id
    return replace(
        context,
        relational_pattern=relational_pattern,
        relation_label=relation_label,
        fact_topic=route.fact_topic or context.fact_topic,
        request_class=route.request_class or context.request_class,
        person_query_mode=route.person_query_mode or context.person_query_mode,
        activity=route.activity if route.activity is not None else context.activity,
        fact_types=route.fact_types or context.fact_types,
        relationship_types=route.relationship_types or context.relationship_types,
        query_relationship_types=(
            route.query_relationship_types or context.query_relationship_types
        ),
        allowed_roles=(
            route.allowed_roles
            if route.allowed_roles is not None
            else context.allowed_roles
        ),
        dialogue_subject_id=dialogue_id,
        claim_subject_id=claim_id,
        subject_origin=route.subject_origin or context.subject_origin,
        cited_source_ids=route.cited_source_ids or context.cited_source_ids,
        revalidated_source_ids=(
            route.revalidated_source_ids or context.revalidated_source_ids
        ),
        fact_continuation_check=check,
        temporal_scope=route.temporal_scope or context.temporal_scope,
        media_scope=route.media_scope or context.media_scope,
        memory_recall_descriptor=(
            route.memory_recall_descriptor
            if route.memory_recall_descriptor is not None
            else context.memory_recall_descriptor
        ),
        semantic_only=route.semantic_only or context.semantic_only,
    )


def _relational_plan_route(plan: RelationalPlan) -> RouteResult:
    """Preserve original relational-plan descriptor fields on a RouteResult."""
    request_class = {
        RelationalPattern.relation_person: RequestClass.relation_person,
        RelationalPattern.memory_participant_activity: (
            RequestClass.memory_participant_activity
        ),
        RelationalPattern.related_fact: RequestClass.related_fact,
    }[plan.pattern]
    return RouteResult(
        intent=Intent(plan.intent_name),
        term=plan.anchor_term,
        fact_topic=plan.fact_topic,
        relational_pattern=plan.pattern.value,
        request_class=request_class,
        activity=plan.activity,
        fact_types=plan.fact_types,
        relationship_types=plan.target_relationship_types,
        query_relationship_types=plan.query_relationship_types,
        relation_label=plan.role_label,
        subject_origin=SubjectOrigin.explicit,
        semantic_only=False,
    )


def _with_carried_subject_sources(
    route: RouteResult,
    subject: Person,
    window: ConversationWindow | None,
) -> RouteResult:
    """Attach the prior turn's cited/revalidated subject ids to a follow-up."""
    cited: tuple[uuid.UUID, ...] = ()
    if window is not None:
        turn = window.latest_assistant_turn
        if turn is not None:
            cited = tuple(source.entity_id for source in turn.sources)
    revalidated = (subject.id,) if subject.id in cited else ()
    return replace(
        route,
        dialogue_subject_id=subject.id,
        cited_source_ids=cited,
        revalidated_source_ids=revalidated,
    )


def _term_looks_like_proper_name(term: str | None) -> bool:
    """True when a term keeps at least one capitalized letter.

    STT transcripts are lowercase by nature, so a lowercase term that matches
    no stored person is not a reliable identity reference. The service keeps
    that turn conversational instead of opening a knowledge gap for what may be
    an ordinary word. Proper-cased explicit lookups keep the existing gap
    behavior.
    """
    return bool(term) and any(char.isupper() for char in term)


def _turn_is_offer(text: str) -> bool:
    """True when an assistant turn asked or offered something.

    A question mark or a generic offer phrase is the signal; the exact topic
    words are never interpreted here.
    """
    return "?" in text or "¿" in text or _OFFER_MARKERS.search(text) is not None


def _recent_turns_touch_sensitive(turns, topics: tuple[SensitiveTopic, ...]) -> bool:
    if not topics:
        return False
    return any(
        matches_topic(turn.text, topic) for turn in turns[-2:] for topic in topics
    )


def _without_source_ids(data: PersonData, excluded: set[uuid.UUID]) -> PersonData:
    """Drop entities already presented by the previous assistant turn."""
    return replace(
        data,
        relationships=[item for item in data.relationships if item.id not in excluded],
        facts=[item for item in data.facts if item.id not in excluded],
        memories=[item for item in data.memories if item.id not in excluded],
        events=[item for item in data.events if item.id not in excluded],
        media=[item for item in data.media if item.id not in excluded],
    )


def _topics_from_profile(
    profile: ConversationProfile | None,
) -> tuple[SensitiveTopic, ...]:
    if profile is None:
        return ()
    return tuple(
        SensitiveTopic(
            topic=topic.topic,
            handling=topic.handling,
            triggers=tuple(topic.triggers or ()),
        )
        for topic in profile.sensitive_topics
    )


def _style_from_profile(
    profile: ConversationProfile | None,
    *,
    offer_positive_topics: bool,
) -> ConversationStyle | None:
    """Return only the verified profile style sent to a responder."""
    if profile is None:
        return None
    return ConversationStyle(
        preferred_name=profile.preferred_name,
        conversational_style=profile.conversational_style,
        positive_topics=tuple(profile.positive_topics or ()),
        offer_positive_topics=offer_positive_topics,
    )


def _may_offer_profile_topics(
    positive_topics: tuple[str, ...],
    message: str,
    window: ConversationWindow | None,
    intent: Intent,
) -> bool:
    prior_turn_texts = tuple(turn.text for turn in window.turns) if window else ()
    return may_offer_positive_topics(
        topics=positive_topics,
        message=message,
        prior_turn_texts=prior_turn_texts,
        intent=intent,
    )


# Only conversational turns can contribute candidate claims. Retrieval intents
# (person/memory/event/orientation queries) ask the system for information; the
# user's declarative statements live in general chat.
_INGEST_INTENTS = {Intent.general_chat, Intent.unknown}

# A user can accept an offer the assistant made without any stored entity
# behind it. The reply is a stable, honest no-data statement: it never repeats
# the offer and never implies that projects or records exist.
_NO_STORED_CONTINUATION_REPLY = (
    "No tengo nada guardado sobre eso todavía. No quiero inventar detalles."
)
UNAVAILABLE_RESPONSE_TEXT = "No tengo información sobre eso."
_UNAVAILABLE_RESPONSE_TEXT = UNAVAILABLE_RESPONSE_TEXT


# A provisional, user-introduced referent can share a surface name with a
# registered person. When that happens, an explicit lookup must not silently
# select the registered person; the service asks one concise identity question
# instead, without retrieving, citing or opening a knowledge gap.
def _provisional_identity_clarification(referent: ProvisionalReferent) -> str:
    description = f", tu {referent.description}" if referent.description else ""
    # For a name, repeat it so the two possible identities are explicit. For an
    # expression-only surface ("mi vecina") that would read awkwardly, so ask
    # about "esa persona" instead.
    starts_with_article = referent.surface.casefold().startswith(
        ("mi ", "una ", "la ", "un ")
    )
    if starts_with_article:
        return (
            f"Para no confundirme: antes me hablaste de "
            f"{referent.surface}{description}. ¿Te refieres a esa persona o a "
            "otra?"
        )
    return (
        f"Para no confundirme: antes me hablaste de "
        f"{referent.surface}{description}. ¿Te refieres a esa "
        f"{referent.surface} o a otra persona?"
    )


_SOURCE_ENTITY_TYPES = frozenset(
    {"person", "relationship", "fact", "memory", "event", "media", "source"}
)
_EVIDENCE_ENTITY_TYPES = frozenset({"fact", "relationship", "memory", "event", "media"})
_PERSON_USAGE_TYPES = frozenset({"subject", "related", "candidate"})
_EVENT_CONTRACT_STATUSES = frozenset(
    {EventStatus.planned.value, EventStatus.confirmed.value}
)
_MEDIA_TYPE_VALUES = frozenset(media_type.value for media_type in MediaType)


def _enum_string(value: Any) -> str | None:
    if value is None:
        return None
    raw = getattr(value, "value", value)
    return raw if isinstance(raw, str) else None


@dataclass(frozen=True, slots=True)
class _AuthorizedTurnSource:
    entity_type: str
    entity_id: uuid.UUID
    usage_type: str | None
    record: Any


class _StoredSourceAuthorizer:
    """Revalidates persisted response sources against one fresh admission.

    Persisted metadata proves entity type, entity id, usage/role, record
    existence, current state/confidence/sensitivity/ownership/provenance and
    the turn-level presence of the record's required persons/participants and
    provenance source. It cannot prove per-claim unit-to-dependency links,
    the original contract decision/reason, or categories that were never
    persisted; those guarantees remain explicit schema limitations.
    """

    def __init__(self, session: AsyncSession, admission: EvidenceAdmission | None):
        self._admission = admission
        self._people = PersonRepository(session)
        self._relationships = RelationshipRepository(session)
        self._facts = FactRepository(session)
        self._memory_repo = MemoryRepository(session)
        self._events = EventRepository(session)
        self._media = MediaRepository(session)
        self._sources = SourceRepository(session)

    @staticmethod
    def _normalize_sources(
        sources,
    ) -> tuple[tuple[str, uuid.UUID, str | None], ...] | None:
        if sources is None:
            return None
        try:
            items = tuple(sources)
        except TypeError:
            return None
        normalized: list[tuple[str, uuid.UUID, str | None]] = []
        seen: set[tuple[str, uuid.UUID]] = set()
        for source in items:
            entity_type = getattr(source, "entity_type", None)
            entity_id = getattr(source, "entity_id", None)
            usage_type = getattr(source, "usage_type", None)
            if (
                not isinstance(entity_type, str)
                or entity_type not in _SOURCE_ENTITY_TYPES
            ):
                return None
            if not isinstance(entity_id, uuid.UUID):
                return None
            if usage_type is not None and not isinstance(usage_type, str):
                return None
            key = (entity_type, entity_id)
            if key in seen:
                return None
            seen.add(key)
            normalized.append((entity_type, entity_id, usage_type))
        return tuple(normalized)

    @staticmethod
    def _source_shape_authorized(
        normalized: tuple[tuple[str, uuid.UUID, str | None], ...],
    ) -> bool:
        for entity_type, _entity_id, usage_type in normalized:
            if entity_type == "person":
                if usage_type not in _PERSON_USAGE_TYPES:
                    return False
            elif entity_type == "source":
                if usage_type != "provenance":
                    return False
            elif entity_type in ("fact", "relationship"):
                if usage_type not in (
                    EpistemicKind.verified_fact.value,
                    EpistemicKind.probable_fact.value,
                ):
                    return False
            elif entity_type == "memory":
                if usage_type != "memory":
                    return False
            elif entity_type == "event":
                if usage_type not in _EVENT_CONTRACT_STATUSES:
                    return False
            elif entity_type == "media" and usage_type != "media":
                return False
        candidate_ids = [
            entity_id
            for entity_type, entity_id, usage_type in normalized
            if entity_type == "person" and usage_type == "candidate"
        ]
        # A clarification contract persists only its validated candidate
        # person references; a partial/mixed turn is never contract-derived.
        if candidate_ids and (
            len(candidate_ids) != len(normalized) or len(candidate_ids) < 2
        ):
            return False
        subject_ids = [
            entity_id
            for entity_type, entity_id, usage_type in normalized
            if entity_type == "person" and usage_type == "subject"
        ]
        return len(subject_ids) <= 1

    async def _authorize_source(
        self,
        entity_type: str,
        entity_id: uuid.UUID,
        usage_type: str | None,
        *,
        allow_probable_downgrade: bool,
    ) -> _AuthorizedTurnSource | None:
        if self._admission is None:
            return None
        if entity_type == "person":
            person = await self._people.get(entity_id)
            if person is None or not self._admission.person_authorized(
                getattr(person, "id", None)
            ):
                return None
            display_name = getattr(person, "display_name", None)
            if not isinstance(display_name, str) or not display_name.strip():
                return None
            return _AuthorizedTurnSource(entity_type, entity_id, usage_type, person)
        if entity_type == "source":
            stored_source = await self._sources.get(entity_id)
            if stored_source is None or not self._admission.admit_source_record(
                stored_source
            ):
                return None
            return _AuthorizedTurnSource(
                entity_type, entity_id, usage_type, stored_source
            )
        if entity_type == "relationship":
            relationship = await self._relationships.get(entity_id)
            if relationship is None or not self._admission.admit_relationship(
                relationship
            ):
                return None
            status = _enum_string(getattr(relationship, "status", None))
            if status not in (
                RelationshipStatus.verified.value,
                RelationshipStatus.probable.value,
            ):
                return None
            expected_usage = epistemic_kind_for_relationship(
                RelationshipStatus(status)
            ).value
            if usage_type != expected_usage:
                return None
            return _AuthorizedTurnSource(
                entity_type, entity_id, usage_type, relationship
            )
        if entity_type == "fact":
            fact = await self._facts.get(entity_id)
            if fact is None or not self._admission.admit_fact(fact):
                return None
            status = _enum_string(getattr(fact, "status", None))
            if status not in (
                FactStatus.verified.value,
                FactStatus.probable.value,
            ):
                return None
            expected_usage = epistemic_kind_for_fact(FactStatus(status)).value
            if usage_type == expected_usage:
                pass
            elif (
                status == FactStatus.verified.value
                and usage_type == EpistemicKind.probable_fact.value
                and allow_probable_downgrade
            ):
                # A verified stored fact legitimately persists probable_fact
                # only through a probable related_fact identification hop.
                pass
            else:
                return None
            return _AuthorizedTurnSource(entity_type, entity_id, usage_type, fact)
        if entity_type == "memory":
            memory = await self._memory_repo.get(entity_id)
            if memory is None or not self._admission.admit_memory(memory):
                return None
            if usage_type != "memory":
                return None
            return _AuthorizedTurnSource(entity_type, entity_id, usage_type, memory)
        if entity_type == "event":
            event = await self._events.get(entity_id)
            if event is None or not self._admission.admit_event(event):
                return None
            status = _enum_string(getattr(event, "status", None))
            if status not in _EVENT_CONTRACT_STATUSES:
                return None
            if usage_type != status:
                return None
            return _AuthorizedTurnSource(entity_type, entity_id, usage_type, event)
        if entity_type == "media":
            media = await self._media.get(entity_id)
            if media is None or not self._admission.admit_media(media):
                return None
            media_type = _enum_string(getattr(media, "media_type", None))
            if (
                media_type is None
                or media_type.strip().lower() not in _MEDIA_TYPE_VALUES
            ):
                return None
            if usage_type != "media":
                return None
            return _AuthorizedTurnSource(entity_type, entity_id, usage_type, media)
        return None

    @staticmethod
    def _turn_closure_authorized(
        validated: Mapping[tuple[str, uuid.UUID], _AuthorizedTurnSource],
    ) -> bool:
        entries = tuple(validated.values())
        person_entries = [entry for entry in entries if entry.entity_type == "person"]
        evidence_entries = [
            entry for entry in entries if entry.entity_type in _EVIDENCE_ENTITY_TYPES
        ]
        source_entries = [entry for entry in entries if entry.entity_type == "source"]
        candidate_entries = [
            entry for entry in person_entries if entry.usage_type == "candidate"
        ]
        if candidate_entries:
            return (
                all(
                    entry.entity_type == "person" and entry.usage_type == "candidate"
                    for entry in entries
                )
                and len(candidate_entries) >= 2
            )
        if not evidence_entries:
            if not entries:
                return True
            return (
                len(entries) == 1
                and entries[0].entity_type == "person"
                and entries[0].usage_type == "subject"
            )

        evidence_types = {entry.entity_type for entry in evidence_entries}
        if len(evidence_types) > 1 and evidence_types != {"fact", "relationship"}:
            return False
        if evidence_types == {"fact", "relationship"}:
            relationship_count = sum(
                1 for entry in evidence_entries if entry.entity_type == "relationship"
            )
            if relationship_count != 1:
                return False

        person_usage = {entry.entity_id: entry.usage_type for entry in person_entries}
        subject_ids = [
            entry.entity_id for entry in person_entries if entry.usage_type == "subject"
        ]
        if len(subject_ids) > 1:
            return False
        subject_id = subject_ids[0] if subject_ids else None

        required_person_ids: set[uuid.UUID] = set()
        required_source_ids: set[uuid.UUID] = set()
        fact_entries: list[_AuthorizedTurnSource] = []
        relationship_entries: list[_AuthorizedTurnSource] = []
        for entry in evidence_entries:
            record = entry.record
            source_id = getattr(record, "source_id", None)
            if not isinstance(source_id, uuid.UUID):
                return False
            required_source_ids.add(source_id)
            if entry.entity_type == "fact":
                fact_entries.append(entry)
                subject_person_id = getattr(record, "subject_person_id", None)
                if not isinstance(subject_person_id, uuid.UUID):
                    return False
                required_person_ids.add(subject_person_id)
                related_person_id = getattr(record, "related_person_id", None)
                if related_person_id is not None:
                    if not isinstance(related_person_id, uuid.UUID):
                        return False
                    required_person_ids.add(related_person_id)
            elif entry.entity_type == "relationship":
                relationship_entries.append(entry)
                person_a_id = getattr(record, "person_a_id", None)
                person_b_id = getattr(record, "person_b_id", None)
                if (
                    not isinstance(person_a_id, uuid.UUID)
                    or not isinstance(person_b_id, uuid.UUID)
                    or person_a_id == person_b_id
                ):
                    return False
                required_person_ids.update({person_a_id, person_b_id})
            else:
                people = list(getattr(record, "people", ()) or ())
                if not people:
                    return False
                participant_ids: list[uuid.UUID] = []
                for participant in people:
                    person_id = getattr(participant, "person_id", None)
                    if not isinstance(person_id, uuid.UUID):
                        return False
                    participant_ids.append(person_id)
                if len(set(participant_ids)) != len(participant_ids):
                    return False
                required_person_ids.update(participant_ids)

        if set(person_usage) != required_person_ids:
            return False
        if subject_id is not None and subject_id not in required_person_ids:
            return False
        for person_id, usage_type in person_usage.items():
            if person_id == subject_id:
                if usage_type != "subject":
                    return False
            elif usage_type != "related":
                return False

        if fact_entries or relationship_entries:
            if subject_id is None:
                return False
            for entry in fact_entries:
                if getattr(entry.record, "subject_person_id", None) != subject_id:
                    return False
            for entry in relationship_entries:
                endpoints = {
                    getattr(entry.record, "person_a_id", None),
                    getattr(entry.record, "person_b_id", None),
                }
                if subject_id not in endpoints:
                    return False
        if (
            any(entry.entity_type in ("event", "media") for entry in evidence_entries)
            and subject_id is None
        ):
            return False

        if fact_entries and relationship_entries:
            hop_usage = relationship_entries[0].usage_type
            for entry in fact_entries:
                status = _enum_string(getattr(entry.record, "status", None))
                if status == FactStatus.verified.value:
                    expected_usage = (
                        EpistemicKind.probable_fact.value
                        if hop_usage == EpistemicKind.probable_fact.value
                        else EpistemicKind.verified_fact.value
                    )
                    if entry.usage_type != expected_usage:
                        return False

        persisted_source_ids = {entry.entity_id for entry in source_entries}
        return persisted_source_ids == required_source_ids

    async def source_authorized(self, source) -> bool:
        if self._admission is None:
            return True
        normalized = self._normalize_sources((source,))
        if normalized is None or not self._source_shape_authorized(normalized):
            return False
        entity_type, entity_id, usage_type = normalized[0]
        allow_downgrade = (
            entity_type == "fact" and usage_type == EpistemicKind.probable_fact.value
        )
        return (
            await self._authorize_source(
                entity_type,
                entity_id,
                usage_type,
                allow_probable_downgrade=allow_downgrade,
            )
            is not None
        )

    async def turn_sources_authorized(
        self,
        sources,
        cache: dict[Any, _AuthorizedTurnSource | None] | None = None,
    ) -> bool:
        if self._admission is None:
            return True
        normalized = self._normalize_sources(sources)
        if normalized is None or not self._source_shape_authorized(normalized):
            return False
        allow_downgrade = any(
            entity_type == "relationship"
            and usage_type == EpistemicKind.probable_fact.value
            for entity_type, _entity_id, usage_type in normalized
        )
        validated: dict[tuple[str, uuid.UUID], _AuthorizedTurnSource] = {}
        for entity_type, entity_id, usage_type in normalized:
            key = (
                entity_type,
                entity_id,
                usage_type,
                allow_downgrade if entity_type == "fact" else False,
            )
            if cache is not None and key in cache:
                authorized = cache[key]
            else:
                authorized = await self._authorize_source(
                    entity_type,
                    entity_id,
                    usage_type,
                    allow_probable_downgrade=allow_downgrade,
                )
                if cache is not None:
                    cache[key] = authorized
            if authorized is None:
                return False
            validated[(entity_type, entity_id)] = authorized
        return self._turn_closure_authorized(validated)


async def stored_sources_authorized(
    session: AsyncSession,
    admission: EvidenceAdmission | None,
    sources,
) -> bool:
    """Return True only when every persisted response source still authorizes."""
    if admission is None:
        return True
    authorizer = _StoredSourceAuthorizer(session, admission)
    return await authorizer.turn_sources_authorized(sources)


@dataclass(frozen=True)
class _Continuation:
    """Verified continuation of an accepted offer.

    ``no_stored_data`` is a fail-closed path: the service returns a fixed
    honest reply without calling the responder, so a generative model cannot
    restart the offer/acceptance loop.
    """

    route: RouteResult
    context: AnswerContext | None = None
    resolution: Resolution | None = None
    follow_up_topic: str | None = None
    no_stored_data: bool = False


@dataclass(frozen=True)
class ChatResult:
    conversation_id: uuid.UUID
    intent: Intent
    answer: str
    sources: list[ResponseSourceRef] = field(default_factory=list)
    ambiguity: Resolution | None = None
    gap: KnowledgeGap | None = None
    gap_created: bool = False


class ConversationService:
    """Orchestrates the baseline query pipeline end to end.

    Flow: intent routing -> entity resolution -> structured retrieval /
    semantic memory retrieval -> context building (policies) -> response ->
    one atomic persistence unit for the user message, assistant reply, response
    sources and any turn-derived knowledge gap. On conversational turns,
    candidate claims are then extracted from the stored user message and
    persisted append-only outside that unit, without changing the response.
    """

    def __init__(
        self,
        session: AsyncSession,
        responder: Responder,
        embedder: Embedder,
        claim_extractor: ClaimExtractor | None = None,
        claim_grouper: ClaimGrouper | None = None,
        claim_contradiction_detector: ContradictionDetector | None = None,
        interpreter: Interpreter | None = None,
        authorized_scope: AuthorizedScope | None = None,
        authorized_subject_id: uuid.UUID | None = None,
        authorized_profile_id: uuid.UUID | None = None,
    ) -> None:
        self._session = session
        self._admission: EvidenceAdmission | None = None
        if authorized_scope is not None:
            try:
                self._admission = EvidenceAdmission(
                    authorized_scope,
                    subject_person_id=authorized_subject_id,
                    profile_id=authorized_profile_id,
                )
            except AdmissionUnavailableError:
                raise
            except Exception as exc:
                raise AdmissionUnavailableError(
                    "Protected admission could not be constructed"
                ) from exc
        self._router = IntentRouter()
        self._people = PersonRepository(session)
        self._resolver = EntityResolver(self._people)
        self._memory_repo = MemoryRepository(session)
        self._facts = FactRepository(session)
        self._relationships = RelationshipRepository(session)
        self._events = EventRepository(session)
        self._media = MediaRepository(session)
        self._sources = SourceRepository(session)
        self._source_authorizer = _StoredSourceAuthorizer(session, self._admission)
        self._structured_retriever = StructuredRetriever(
            person_repo=self._people,
            relationship_repo=self._relationships,
            fact_repo=self._facts,
            memory_repo=self._memory_repo,
            event_repo=self._events,
            media_repo=self._media,
        )
        self._semantic_retriever = SemanticRetriever(
            embedder=embedder,
            memory_repo=self._memory_repo,
        )
        self._context_builder = ContextBuilder()
        self._responder = responder
        self._conversations = ConversationRepository(session)
        self._disambiguation = DisambiguationResolver(PersonRepository(session))
        self._gaps = KnowledgeGapRepository(session)
        self._profiles = ConversationProfileRepository(session)
        self._interpreter = interpreter
        self._interpreter_verifier = InterpreterVerifier(self._resolver)
        self._claim_extractor = claim_extractor or DeterministicClaimExtractor()
        self._claim_ingestion = ClaimIngestionService(
            session,
            grouper=claim_grouper or DeterministicClaimGrouper(),
            contradiction_detector=(
                claim_contradiction_detector or DeterministicContradictionDetector()
            ),
        )

    @asynccontextmanager
    async def _turn_transaction(self) -> AsyncIterator[None]:
        """Make the turn's persistence atomic.

        The user message, assistant response, response sources and any gap
        derived from the turn are written without intermediate commits and
        committed together. If any step raises, the whole turn is rolled back,
        so a stored user message can never exist without its reply (or an
        assistant reply without its sources). Claim ingestion is intentionally
        outside this boundary: it is fail-safe and independently persisted
        after the turn, as the domain documents.
        """
        try:
            yield
            await self._conversations.commit_turn()
        except Exception:
            await self._conversations.rollback_turn()
            raise

    async def validate_profile_authorization(self) -> None:
        """Fail closed before side-effectful work (such as STT) when unauthorized."""
        await self._require_authorized_profile()

    async def _require_authorized_profile(self) -> ConversationProfile | None:
        profile = await self._profiles.get_active()
        if self._admission is not None and not self._admission.admit_profile(profile):
            raise AdmissionUnavailableError(
                "Protected conversation profile is unavailable"
            )
        return profile

    async def handle_user_message(
        self,
        text: str,
        conversation_id: uuid.UUID | None = None,
        *,
        owner_session_id: str | None = None,
    ) -> ChatResult:
        route = self._router.route(text)
        capture = _ContractEvidenceCapture() if self._admission is not None else None
        relational_plan = (
            parse_relational_plan(text) if self._admission is not None else None
        )
        if relational_plan is not None:
            route = _relational_plan_route(relational_plan)
        lookup_requested = (
            self._router.is_personal_lookup_request(text) or relational_plan is not None
        )
        profile = await self._require_authorized_profile()
        sensitive_topics = _topics_from_profile(profile)
        sensitive_evaluation = evaluate(text, sensitive_topics)
        positive_topics = (
            tuple(profile.positive_topics or ()) if profile is not None else ()
        )

        # Load the bounded continuity snapshot before the write unit. This keeps
        # the optional interpreter network call outside the turn transaction,
        # and every later continuity decision derives from this same snapshot.
        window = await self._load_turn_window(conversation_id, owner_session_id)
        if self._admission is not None and window is not None:
            window = await self._revalidate_window(window)
        responder_history = self._responder_history(window, sensitive_topics)
        provisional_referent = self._project_provisional_referent(
            window, text, sensitive_topics
        )
        # A disambiguation turn is a person query, never an offer opportunity.
        style = _style_from_profile(profile, offer_positive_topics=False)

        interpreter_route: VerifiedInterpreterRoute | None = None
        if self._should_interpret(text, route, window, sensitive_evaluation):
            interpreter_route = await self._interpret(text, window, sensitive_topics)

        async with self._turn_transaction():
            conversation = await self._conversations.get_or_create(
                conversation_id,
                owner_session_id=owner_session_id,
                commit=False,
            )
            if window is None:
                window = ConversationWindow(conversation_id=conversation.id)

            pending = window.pending_person_candidates()
            if pending and (
                lookup_requested or self._router.is_candidate_selection(text)
            ):
                person = await self._disambiguation.resolve(text, pending)
                if person is not None and (
                    self._admission is not None
                    and not self._admission.person_authorized(person.id)
                ):
                    person = None
                if person is not None:
                    return await self._disambiguation_turn(
                        conversation.id,
                        text,
                        person,
                        sensitive_evaluation,
                        positive_topics,
                        history=responder_history,
                        style=style,
                    )

            # A short acceptance ("sí", "claro", "cuéntame", "ese mismo") or a
            # topic selection ("sobre costura") only means something when the
            # immediately previous assistant turn offered or asked something.
            # The continuation is always built from stored sources cited by
            # that turn, never from the offer text itself.
            continuation: _Continuation | None = None
            if route.intent in (Intent.general_chat, Intent.unknown):
                continuation = await self._accepted_offer_continuation(
                    text, window, sensitive_topics, capture=capture
                )

            # Elliptical follow-ups ("¿Y de comer?", "¿Y dónde vivió?") keep the
            # subject of the immediately previous resolved fact answer. The
            # repository refuses to carry a subject across any other intent or
            # an ambiguous answer, so this never guesses after unrelated turns
            # or multiple candidate persons.
            follow_up_resolution: Resolution | None = None
            follow_up_topic: str | None = None
            missing_subject_follow_up = False
            interpreter_applied = False
            if continuation is None and route.intent in (
                Intent.general_chat,
                Intent.event_query,
            ):
                follow_up_route = self._router.route_fact_follow_up(text)
                if follow_up_route is not None:
                    subject_id = window.last_fact_subject()
                    if subject_id is not None:
                        subject = await self._authorized_person(subject_id)
                        if subject is not None:
                            if capture is not None:
                                capture.add_person(subject)
                            follow_up_resolution = Resolution.from_people(
                                subject.display_name, [subject]
                            )
                            route = _with_carried_subject_sources(
                                follow_up_route, subject, window
                            )
                    if self._admission is not None and follow_up_resolution is None:
                        missing_subject_follow_up = True
                else:
                    # Possessive follow-ups ("Háblame sobre su infancia") keep
                    # the immediately previous resolved person, whether that
                    # answer was a person or fact query. The repository returns
                    # None after unrelated or ambiguous turns, so no subject
                    # leaks into a new topic.
                    possessive_route = self._router.route_possessive_follow_up(text)
                    if possessive_route is not None:
                        subject_id = window.last_resolved_person()
                        if subject_id is not None:
                            subject = await self._authorized_person(subject_id)
                            if subject is not None:
                                if capture is not None:
                                    capture.add_person(subject)
                                follow_up_resolution = Resolution.from_people(
                                    subject.display_name, [subject]
                                )
                                follow_up_topic = possessive_route.follow_up_topic
                                route = _with_carried_subject_sources(
                                    possessive_route, subject, window
                                )
                        if self._admission is not None and follow_up_resolution is None:
                            missing_subject_follow_up = True
                    else:
                        # Pronoun follow-ups ("¿Y ella?", "¿Qué sabes de él?")
                        # also need an immediately previous resolved person.
                        # After an ambiguous or unrelated turn there is none, so
                        # the turn stays conversational and nothing leaks.
                        pronoun_route = self._router.route_pronoun_follow_up(text)
                        if pronoun_route is not None:
                            subject_id = window.last_resolved_person()
                            if subject_id is not None:
                                subject = await self._authorized_person(subject_id)
                                if subject is not None:
                                    if capture is not None:
                                        capture.add_person(subject)
                                    follow_up_resolution = Resolution.from_people(
                                        subject.display_name, [subject]
                                    )
                                    route = _with_carried_subject_sources(
                                        pronoun_route, subject, window
                                    )
                            if (
                                self._admission is not None
                                and follow_up_resolution is None
                            ):
                                missing_subject_follow_up = True

            if self._admission is not None and missing_subject_follow_up:
                # A recognised follow-up with no safe dialogue subject asks one
                # bounded clarification. Keep the historical intent and never
                # retrieve, resolve, cite or open a gap from the failed carry.
                route = RouteResult(
                    intent=route.intent,
                    request_class=route.request_class,
                )

            # Only a turn the deterministic router and carry-over rules left
            # unresolved may use the verified interpreter route. The explicit
            # follow-up above always wins.
            if (
                continuation is None
                and interpreter_route is not None
                and follow_up_resolution is None
                and not (self._admission is not None and missing_subject_follow_up)
                and lookup_requested
                and route.intent in (Intent.general_chat, Intent.unknown)
            ):
                admitted_interpreter_resolution = self._admit_resolution(
                    interpreter_route.resolution
                )
                if admitted_interpreter_resolution.kind is not ResolutionKind.not_found:
                    if capture is not None:
                        for record in interpreter_route.resolution_records:
                            capture.add_person(record)
                    route = interpreter_route.route
                    follow_up_resolution = admitted_interpreter_resolution
                    follow_up_topic = interpreter_route.route.follow_up_topic
                    interpreter_applied = True

            # A provisional referent that shares its surface with a registered
            # person makes an explicit lookup genuinely ambiguous. Ask one
            # identity question instead of silently selecting the registered
            # person, and do not retrieve, cite or open a knowledge gap.
            # The internal resolution check only decides whether a registered
            # conflict exists; it is not used to answer or cite anything.
            conflict = None
            if relational_plan is None:
                conflict = await self._provisional_conflict_resolution(
                    route, provisional_referent, lookup_requested
                )
            if conflict is not None and provisional_referent is not None:
                return await self._provisional_conflict_turn(
                    conversation.id,
                    text,
                    route,
                    provisional_referent,
                    sensitive_evaluation=sensitive_evaluation,
                    positive_topics=positive_topics,
                    history=responder_history,
                    style=style,
                )

            resolution: Resolution | None = None
            context: AnswerContext
            if relational_plan is not None:
                context, resolution = await self._relational_context(
                    relational_plan, capture=capture
                )
            elif continuation is not None:
                route = continuation.route
                context = continuation.context or AnswerContext(intent=route.intent)
                if continuation.context is not None:
                    context = replace(context, accepted_offer=True)
                resolution = continuation.resolution
                follow_up_topic = continuation.follow_up_topic
            elif route.relationship_role is not None:
                context = await self._relationship_query_context(
                    route.relationship_role, window, capture=capture
                )
            elif route.intent == Intent.memory_query:
                descriptor = await self._resolve_memory_recall_descriptor(text, capture)
                if descriptor is not None:
                    route = replace(route, memory_recall_descriptor=descriptor)
                semantic = await self._search_semantic_memories(text)
                if capture is not None:
                    for hit in semantic.hits:
                        capture.add_record("memory", hit.memory)
                context = self._context_builder.build_from_semantic_memories(
                    semantic, term=route.term
                )
            elif route.intent in (
                Intent.person_query,
                Intent.event_query,
                Intent.fact_query,
            ) and (route.term or follow_up_resolution):
                if follow_up_resolution is None and not lookup_requested:
                    # Defensive boundary: a narrative or self-disclosure term
                    # never reaches entity resolution.
                    route = RouteResult(intent=Intent.general_chat)
                    context = AnswerContext(intent=route.intent)
                else:
                    resolution = follow_up_resolution or await self._resolve_term(
                        route.term, capture
                    )
                    resolution = self._admit_resolution(resolution)
                    if (
                        follow_up_resolution is None
                        and resolution.kind == ResolutionKind.not_found
                        and not _term_looks_like_proper_name(route.term)
                    ):
                        # A lowercase STT term that matches no stored person is
                        # not a reliable identity reference. Keep the turn
                        # conversational and open no knowledge gap.
                        route = RouteResult(intent=Intent.general_chat)
                        resolution = None
                        context = AnswerContext(intent=route.intent)
                    elif resolution.kind == ResolutionKind.resolved:
                        if route.intent == Intent.fact_query:
                            data = await self._structured_retriever.retrieve_facts(
                                resolution.person.id,
                                topic=route.fact_topic or FactTopic.general,
                            )
                        else:
                            data = await self._structured_retriever.retrieve(
                                resolution.person.id
                            )
                        context = self._build_person_context(
                            data,
                            resolution,
                            intent=route.intent,
                            capture=capture,
                        )
                    else:
                        context = self._context_builder.build_from_resolution(
                            resolution, route.intent
                        )
            else:
                context = AnswerContext(intent=route.intent, term=route.term)

            if follow_up_topic is not None:
                context = replace(context, follow_up_topic=follow_up_topic)

            context = _apply_route_descriptor(context, route, resolution=resolution)
            context = apply_to_context(
                context, sensitive_evaluation, positive_topics=positive_topics
            )
            if (
                provisional_referent is not None
                and not (self._admission is not None and missing_subject_follow_up)
                and route.intent in (Intent.general_chat, Intent.unknown)
                and context.sensitive_topic_requested is None
            ):
                # Conversation-only hint. It is not an AnswerContext item and
                # never reaches allowed_sources or response_sources.
                context = replace(context, provisional_referent=provisional_referent)
            if self._admission is not None:
                # Protected route: one frozen contract, rendered only through
                # the contract renderer/fallback. No legacy responder and no
                # context-based source widening/reconstruction.
                answer_style = _style_from_profile(
                    profile,
                    offer_positive_topics=_may_offer_profile_topics(
                        positive_topics, text, window, route.intent
                    ),
                )
                answer = self._contract_answer(
                    context,
                    capture,
                    message=text,
                    history=responder_history,
                    style=answer_style,
                    sensitive_evaluation=sensitive_evaluation,
                    positive_topics=positive_topics,
                    missing_subject=missing_subject_follow_up,
                )
            elif continuation is not None and continuation.no_stored_data:
                # Fail closed: a generative responder must never be able to
                # turn a baseless offer into a repeated offer/acceptance loop.
                answer = Response(text=_NO_STORED_CONTINUATION_REPLY)
                answer = replace(
                    answer, sources=_with_grounded_subject(context, answer.sources)
                )
            else:
                style = _style_from_profile(
                    profile,
                    offer_positive_topics=_may_offer_profile_topics(
                        positive_topics, text, window, route.intent
                    ),
                )
                answer = await self._respond(
                    context,
                    sensitive_evaluation,
                    conversation.id,
                    message=text,
                    history=responder_history,
                    style=style,
                )
                answer = replace(
                    answer, sources=_with_grounded_subject(context, answer.sources)
                )

            user_message = await self._conversations.add_message(
                conversation.id,
                speaker="user",
                text=text,
                intent=route.intent.value,
                commit=False,
            )
            user_message_id = user_message.id
            assistant_message = await self._conversations.add_message(
                conversation.id,
                speaker="assistant",
                text=answer.text,
                intent=route.intent.value,
                commit=False,
            )
            if answer.sources:
                await self._conversations.add_response_sources(
                    assistant_message.id, answer.sources, commit=False
                )

            gap: KnowledgeGap | None = None
            gap_created = False
            # A verified interpreter route never reaches ``not_found`` (unknown
            # names are discarded), and this guard makes that invariant explicit:
            # an interpreter suggestion can never open a knowledge gap.
            if (
                relational_plan is None
                and route.relationship_role is None
                and not interpreter_applied
                and lookup_requested
                and context.resolution == ResolutionKind.not_found
                and route.term
                and _term_looks_like_proper_name(route.term)
            ):
                gap, gap_created = await self._gaps.upsert(
                    gap_type="person_unknown",
                    canonical_reference=route.term.lower(),
                    conversation_id=conversation.id,
                    description=f"User asked about unknown person '{route.term}'.",
                    commit=False,
                )

        # Claim ingestion is fail-safe and intentionally independent from the
        # turn transaction: failures are caught and can never undo the reply.
        if route.intent in _INGEST_INTENTS:
            await self._ingest_claims(text, conversation.id, user_message_id)

        return ChatResult(
            conversation_id=conversation.id,
            intent=route.intent,
            answer=answer.text,
            sources=answer.sources,
            ambiguity=(
                resolution
                if resolution is not None
                and resolution.kind == ResolutionKind.ambiguous
                else None
            ),
            gap=gap,
            gap_created=gap_created,
        )

    def _revoked_offer_continuation(
        self, cited_source_ids: tuple[uuid.UUID, ...]
    ) -> _Continuation:
        route = RouteResult(
            intent=Intent.memory_query,
            request_class=RequestClass.accepted_offer_memory,
            subject_origin=SubjectOrigin.inherited,
            cited_source_ids=cited_source_ids,
            revalidated_source_ids=(),
        )
        context = AnswerContext(
            intent=Intent.memory_query,
            request_class=RequestClass.accepted_offer_memory,
            subject_origin=SubjectOrigin.inherited,
            cited_source_ids=cited_source_ids,
            revalidated_source_ids=(),
        )
        return _Continuation(
            route=route,
            context=_apply_route_descriptor(context, route),
        )

    def _revoked_fact_continuation(
        self,
        cited_source_ids: tuple[uuid.UUID, ...],
        fact_check: FactContinuationCheck | None,
    ) -> _Continuation:
        route = RouteResult(
            intent=Intent.fact_query,
            request_class=RequestClass.accepted_offer_fact,
            subject_origin=SubjectOrigin.inherited,
            cited_source_ids=cited_source_ids,
            revalidated_source_ids=(),
            fact_continuation_check=fact_check,
        )
        context = AnswerContext(
            intent=Intent.fact_query,
            request_class=RequestClass.accepted_offer_fact,
            subject_origin=SubjectOrigin.inherited,
            cited_source_ids=cited_source_ids,
            revalidated_source_ids=(),
            fact_continuation_check=fact_check,
        )
        return _Continuation(
            route=route,
            context=_apply_route_descriptor(context, route),
        )

    async def _accepted_offer_continuation(
        self,
        text: str,
        window: ConversationWindow | None,
        sensitive_topics: tuple[SensitiveTopic, ...],
        *,
        capture: _ContractEvidenceCapture | None = None,
    ) -> _Continuation | None:
        """Continue a previous offer from stored sources, or fail closed.

        Continuation facts, memories and people come from the sources the
        previous answer actually cited. The offer text is not authority. When
        no cited source yields verified context, the caller returns an honest
        no-data reply without invoking a generative responder.
        """
        if window is None or not self._router.is_continuation_reply(text):
            return None
        if window.continuity_barrier:
            return self._revoked_offer_continuation(())
        # Strict immediate turn: the offer must be the latest persisted turn,
        # not an older assistant turn hidden behind a trailing user message.
        if not window.turns or window.turns[-1].speaker != "assistant":
            return None
        offer_turn = window.latest_assistant_turn
        if offer_turn is None or offer_turn.message_id != window.turns[-1].message_id:
            return None
        memory_continuation = offer_turn.intent == Intent.memory_query.value and bool(
            offer_turn.sources
        )
        if not (_turn_is_offer(offer_turn.text) or memory_continuation):
            return None
        # An ambiguity is unresolved until the person names a candidate; never
        # let an acceptance pick one of them.
        if window.pending_person_candidates():
            return None
        # Never carry an acceptance across a sensitive-topic boundary.
        if _recent_turns_touch_sensitive(window.turns, sensitive_topics):
            return None

        sources = offer_turn.sources
        excluded = {source.entity_id for source in sources}
        cited_source_ids = tuple(source.entity_id for source in sources)
        strict = isinstance(self._admission, EvidenceAdmission)
        if strict and not await self._source_authorizer.turn_sources_authorized(
            sources, {}
        ):
            return self._revoked_offer_continuation(cited_source_ids)

        memory_ids = [
            source.entity_id for source in sources if source.entity_type == "memory"
        ]
        if memory_ids:
            memories = []
            filtered = 0
            memory_invalid = False
            for memory_id in memory_ids:
                memory = await self._memory_repo.get(memory_id)
                if memory is None:
                    memory_invalid = True
                    continue
                if self._admission is not None and not self._admission.admit_memory(
                    memory
                ):
                    filtered += 1
                    memory_invalid = True
                    continue
                safe, blocked = filter_sensitive_memories([memory])
                filtered += len(blocked)
                if blocked or not safe:
                    memory_invalid = True
                memories.extend(safe)
            if strict and (memory_invalid or len(memories) != len(memory_ids)):
                return self._revoked_offer_continuation(cited_source_ids)
            if memories:
                if capture is not None:
                    for memory in memories:
                        capture.add_record("memory", memory)
                revalidated_ids = (
                    tuple(source.entity_id for source in sources)
                    if strict
                    else tuple(memory.id for memory in memories)
                )
                route = RouteResult(
                    intent=Intent.memory_query,
                    request_class=RequestClass.accepted_offer_memory,
                    subject_origin=SubjectOrigin.inherited,
                    cited_source_ids=cited_source_ids,
                    revalidated_source_ids=revalidated_ids,
                )
                context = self._context_builder.build_from_memories(
                    memories,
                    filtered_count=filtered,
                    retrieval_origin=RetrievalOrigin.continuation,
                )
                return _Continuation(
                    route=route,
                    context=_apply_route_descriptor(context, route),
                )

        fact_check: FactContinuationCheck | None = None
        fact_ids = [
            source.entity_id for source in sources if source.entity_type == "fact"
        ]
        if fact_ids:
            facts = []
            revoked_or_unauthorized_ids: list[uuid.UUID] = []
            missing_source_ids: list[uuid.UUID] = []
            for fact_id in fact_ids:
                fact = await self._facts.get(fact_id)
                if fact is None:
                    missing_source_ids.append(fact_id)
                    continue
                if not is_answerable_fact_status(fact.status):
                    revoked_or_unauthorized_ids.append(fact_id)
                    continue
                if self._admission is not None and not self._admission.admit_fact(fact):
                    revoked_or_unauthorized_ids.append(fact_id)
                    continue
                facts.append(fact)
            fact_check = evaluate_fact_continuation(
                fact_ids,
                facts,
                revoked_or_unauthorized_ids=revoked_or_unauthorized_ids,
                incomplete_source_ids=missing_source_ids,
            )
            if strict and (not fact_check.is_valid or len(facts) != len(fact_ids)):
                return self._revoked_fact_continuation(cited_source_ids, fact_check)
            if facts:
                if capture is not None:
                    for fact in facts:
                        capture.add_record("fact", fact)
                subject_id = (
                    fact_check.subject_person_id
                    if strict
                    else facts[0].subject_person_id
                )
                subject = (
                    await self._authorized_person(subject_id)
                    if subject_id is not None
                    else None
                )
                if subject is None and strict:
                    return self._revoked_fact_continuation(cited_source_ids, fact_check)
                if subject is not None:
                    if capture is not None:
                        capture.add_person(subject)
                    resolution = Resolution.from_people(subject.display_name, [subject])
                    revalidated_ids = (
                        tuple(source.entity_id for source in sources)
                        if strict
                        else tuple(fact.id for fact in facts)
                    )
                    route = RouteResult(
                        intent=Intent.fact_query,
                        term=subject.display_name,
                        fact_topic=FactTopic.general,
                        request_class=RequestClass.accepted_offer_fact,
                        subject_origin=SubjectOrigin.inherited,
                        dialogue_subject_id=fact_check.subject_person_id,
                        claim_subject_id=fact_check.subject_person_id,
                        cited_source_ids=cited_source_ids,
                        revalidated_source_ids=revalidated_ids,
                        fact_continuation_check=fact_check,
                    )
                    context = self._build_person_context(
                        PersonData(
                            person=subject,
                            relationships=[],
                            facts=facts,
                            memories=[],
                            events=[],
                            media=[],
                        ),
                        resolution,
                        intent=Intent.fact_query,
                        retrieval_origin=RetrievalOrigin.continuation,
                        capture=capture,
                    )
                    return _Continuation(
                        route=route,
                        context=_apply_route_descriptor(
                            context, route, resolution=resolution
                        ),
                        resolution=resolution,
                    )

        if strict:
            person_ids = [
                source.entity_id
                for source in sources
                if source.entity_type == "person" and source.usage_type == "subject"
            ]
            if len(person_ids) != 1:
                person_ids = []
        else:
            person_ids = [
                source.entity_id
                for source in sources
                if source.entity_type == "person" and source.usage_type == "subject"
            ] or [
                source.entity_id for source in sources if source.entity_type == "person"
            ]
        if person_ids:
            person = await self._authorized_person(person_ids[0])
            if person is not None:
                if capture is not None:
                    capture.add_person(person)
                data = await self._structured_retriever.retrieve(person.id)
                if self._admission is not None:
                    admitted_data = self._admission.admit_person_data(data)
                    data = admitted_data or PersonData(
                        person=person,
                        relationships=[],
                        facts=[],
                        memories=[],
                        events=[],
                        media=[],
                    )
                    data = _without_source_ids(data, excluded)
                else:
                    data = _without_source_ids(data, excluded)
                    safe_memories, _ = filter_sensitive_memories(data.memories)
                    data = replace(data, memories=safe_memories)
                if (
                    data.relationships
                    or data.facts
                    or data.memories
                    or data.events
                    or data.media
                ):
                    if capture is not None:
                        self._capture_person_data(capture, data)
                    resolution = Resolution.from_people(person.display_name, [person])
                    revalidated_ids = (
                        tuple(source.entity_id for source in sources)
                        if strict
                        else (person.id,)
                    )
                    route = RouteResult(
                        intent=Intent.person_query,
                        term=person.display_name,
                        request_class=RequestClass.accepted_offer_person,
                        person_query_mode=PersonQueryMode.overview,
                        media_scope=APPROVED_OVERVIEW_MEDIA_SCOPE,
                        subject_origin=SubjectOrigin.inherited,
                        dialogue_subject_id=person.id,
                        claim_subject_id=person.id,
                        cited_source_ids=cited_source_ids,
                        revalidated_source_ids=revalidated_ids,
                        fact_continuation_check=fact_check,
                    )
                    context = self._context_builder.build_from_person_data(
                        data,
                        resolution,
                        intent=Intent.person_query,
                        retrieval_origin=RetrievalOrigin.continuation,
                    )
                    return _Continuation(
                        route=route,
                        context=_apply_route_descriptor(
                            context, route, resolution=resolution
                        ),
                        resolution=resolution,
                    )

        # The offer itself is untrusted text, not a stored source. Without a
        # cited source there is no verified context to continue from.
        return _Continuation(
            route=RouteResult(
                intent=Intent.general_chat,
                request_class=RequestClass.accepted_offer_no_data,
                cited_source_ids=cited_source_ids,
                fact_continuation_check=fact_check,
            ),
            no_stored_data=True,
        )

    async def _load_turn_window(
        self,
        conversation_id: uuid.UUID | None,
        owner_session_id: str | None,
    ) -> ConversationWindow | None:
        """Load the bounded continuity snapshot before the write unit.

        ``None`` means there is no existing conversation to read: either a new
        conversation was requested, or a non-owned/missing id will be handled by
        ``get_or_create`` exactly as before. A foreign conversation raises the
        same access error as the existing ownership checks.
        """
        if conversation_id is None:
            return None
        window = await self._conversations.load_window(
            conversation_id, owner_session_id=owner_session_id
        )
        if window is None and owner_session_id is not None:
            raise ConversationAccessDenied
        return window

    def _lookup_term_for(self, text: str) -> str | None:
        """Return an explicit lookup term, or ``None`` for conversational text.

        Used only to decide whether a referral target changed. It never
        resolves, retrieves or persists anything.
        """
        if not text.strip() or not self._router.is_personal_lookup_request(text):
            return None
        route = self._router.route(text)
        if route.intent in (
            Intent.person_query,
            Intent.fact_query,
            Intent.event_query,
        ):
            return route.term
        return None

    def _project_provisional_referent(
        self,
        window: ConversationWindow | None,
        text: str,
        sensitive_topics: tuple[SensitiveTopic, ...],
    ) -> ProvisionalReferent | None:
        """Project the unverified referent for this turn from user turns only.

        The projection is pure and bounded by the existing window. Assistant
        text never participates, and an unresolved ambiguity blocks carry-over.
        """
        return project_provisional_referent(
            window,
            current_message=text,
            is_sensitive=lambda value: (
                evaluate(value, sensitive_topics).requested is not None
            ),
            ambiguity_pending=bool(
                window is not None and window.pending_person_candidates()
            ),
            lookup_term_for=self._lookup_term_for,
        )

    async def _provisional_conflict_resolution(
        self,
        route: RouteResult,
        referent: ProvisionalReferent | None,
        lookup_requested: bool,
    ) -> Resolution | None:
        """Return the registered resolution a provisional referent shadows.

        Only an explicit lookup of the same surface can conflict, and only when
        the normal resolver would actually select one registered person. An
        unknown name keeps its existing not-found/gap behavior, and an
        ambiguous name keeps the existing ambiguity behavior.
        """
        if (
            referent is None
            or not lookup_requested
            or not route.term
            or route.relationship_role is not None
            or route.intent
            not in (Intent.person_query, Intent.fact_query, Intent.event_query)
        ):
            return None
        if not surfaces_match(route.term, referent.surface):
            return None
        resolution = self._admit_resolution(await self._resolver.resolve(route.term))
        if resolution.kind != ResolutionKind.resolved or resolution.person is None:
            return None
        if (
            referent.verified_person_id is not None
            and referent.verified_person_id == resolution.person.id
        ):
            return None
        return resolution

    async def _provisional_conflict_turn(
        self,
        conversation_id: uuid.UUID,
        text: str,
        route: RouteResult,
        referent: ProvisionalReferent,
        *,
        sensitive_evaluation: SensitiveTopicEvaluation | None = None,
        positive_topics: tuple[str, ...] = (),
        history: tuple[ConversationTurn, ...] = (),
        style: ConversationStyle | None = None,
    ) -> ChatResult:
        """Ask one identity clarification without lookup, sources or a gap."""
        await self._conversations.add_message(
            conversation_id,
            speaker="user",
            text=text,
            intent=route.intent.value,
            commit=False,
        )
        sources: list[ResponseSourceRef] = []
        if self._admission is not None:
            context = AnswerContext(
                intent=route.intent,
                term=route.term,
                provisional_referent=referent,
            )
            if sensitive_evaluation is not None:
                context = apply_to_context(
                    context,
                    sensitive_evaluation,
                    positive_topics=positive_topics,
                )
            answer = self._contract_answer(
                context,
                _ContractEvidenceCapture(),
                message=text,
                history=history,
                style=style,
                sensitive_evaluation=sensitive_evaluation,
                positive_topics=positive_topics,
                identity_conflict=True,
            )
            answer_text = answer.text
            sources = answer.sources
        else:
            answer_text = _provisional_identity_clarification(referent)
        await self._conversations.add_message(
            conversation_id,
            speaker="assistant",
            text=answer_text,
            intent=route.intent.value,
            commit=False,
        )
        return ChatResult(
            conversation_id=conversation_id,
            intent=route.intent,
            answer=answer_text,
            sources=sources,
        )

    def _relational_abstain_context(
        self, plan: RelationalPlan, anchor: Person | None = None
    ) -> AnswerContext:
        return AnswerContext(
            intent=Intent(plan.intent_name),
            term=anchor.display_name if anchor is not None else plan.anchor_term,
            resolution=None,
            relational_pattern=plan.pattern.value,
            relation_label=plan.role_label,
            policies=[
                "relational_abstention: no relevant authorized evidence surfaced"
            ],
        )

    def _relational_admitted_relationship(self, relationship) -> bool:
        if self._admission is None or relationship is None:
            return False
        if not self._admission.admit_relationship(relationship):
            return False
        source = getattr(relationship, "source", None)
        return (
            relationship.source_id is not None
            and source is not None
            and getattr(source, "id", None) == relationship.source_id
            and self._admission.admit_source_record(source)
        )

    def _relational_admitted_fact(self, fact) -> bool:
        if self._admission is None or fact is None:
            return False
        if not self._admission.admit_fact(fact):
            return False
        source = getattr(fact, "source", None)
        return (
            fact.source_id is not None
            and source is not None
            and getattr(source, "id", None) == fact.source_id
            and self._admission.admit_source_record(source)
        )

    async def _relational_context(
        self,
        plan: RelationalPlan,
        *,
        capture: _ContractEvidenceCapture | None = None,
    ) -> tuple[AnswerContext, Resolution | None]:
        """Execute one typed B3.1 plan under the fresh productive admission."""
        if self._admission is None:  # defensive: only protected path calls this
            return self._relational_abstain_context(plan), None

        anchor_resolution = self._admit_resolution(
            await self._resolve_term(plan.anchor_term, capture)
        )
        if anchor_resolution.kind is ResolutionKind.ambiguous:
            return (
                self._context_builder.build_from_resolution(
                    anchor_resolution, Intent(plan.intent_name)
                ),
                anchor_resolution,
            )
        if (
            anchor_resolution.kind is not ResolutionKind.resolved
            or anchor_resolution.person is None
        ):
            return self._relational_abstain_context(plan), None

        anchor = await self._authorized_person(anchor_resolution.person.id)
        if anchor is None:
            return self._relational_abstain_context(plan), None
        if capture is not None:
            capture.add_person(anchor)

        if plan.pattern is RelationalPattern.relation_person:
            operation = RetrievalOperation.relation_person
            target = RetrievalTarget(
                relationship_types=frozenset(plan.query_relationship_types)
            )
        elif plan.pattern is RelationalPattern.memory_participant_activity:
            operation = RetrievalOperation.participants
            target = RetrievalTarget(participant_domain=ParticipantDomain.memory)
        else:
            if not plan.fact_types:
                return self._relational_abstain_context(plan, anchor), None
            operation = RetrievalOperation.related_fact
            target = RetrievalTarget(
                relationship_types=frozenset(plan.query_relationship_types),
                fact_types=frozenset(plan.fact_types),
            )

        # Always use the operation's fresh EvidenceAdmission scope, a finite
        # max_hops=1 budget and no diagnostics opt-in. Productive callers
        # already build a safe scope; disabling the laboratory-only defensive
        # flags here guarantees an injected/legacy scope can never widen the
        # relational read.
        query = StructuredQuery(
            operation=operation,
            anchors=(anchor.id,),
            target=target,
            scope=replace(
                self._admission.scope,
                allow_unclassified=False,
                explore_withheld=False,
                explore_above_threshold=False,
                authorized_diagnostics=False,
            ),
            budget=RetrievalBudget(max_hops=1),
        )
        report = await RelationalRetriever(self._session).retrieve(query)

        if plan.pattern is RelationalPattern.relation_person:
            return await self._relation_person_context(
                plan, anchor, report, capture=capture
            )
        if plan.pattern is RelationalPattern.memory_participant_activity:
            return await self._memory_participant_context(
                plan, anchor, report, capture=capture
            )
        return await self._related_fact_context(plan, anchor, report, capture=capture)

    async def _relation_person_context(
        self,
        plan: RelationalPlan,
        anchor: Person,
        report,
        *,
        capture: _ContractEvidenceCapture | None = None,
    ) -> tuple[AnswerContext, Resolution | None]:
        if (
            report.truncated
            or report.target_resolution
            in (
                TargetResolution.blocked,
                TargetResolution.not_found,
                TargetResolution.indeterminate,
            )
            or not report.evidence_authorized
        ):
            return self._relational_abstain_context(plan, anchor), None

        verified_items = []
        probable_items = []
        related_people: list[PersonCandidate] = []
        seen_targets: set[uuid.UUID] = set()
        for result in report.evidence_authorized:
            if getattr(result, "truncated", False):
                return self._relational_abstain_context(plan, anchor), None
            target_id = result.target_person_id
            if target_id == anchor.id:
                continue
            target = await self._authorized_person(target_id)
            if target is None:
                continue
            if capture is not None:
                capture.add_person(target)
            found = False
            for hop in result.path:
                if hop.kind is not ConnectionKind.relationship:
                    continue
                relationship = await self._relationships.get(
                    hop.evidence.backing_record_id
                )
                if not self._relational_admitted_relationship(relationship):
                    continue
                if capture is not None:
                    capture.add_record("relationship", relationship)
                if {relationship.person_a_id, relationship.person_b_id} != {
                    anchor.id,
                    target.id,
                }:
                    continue
                base_item = self._context_builder.relationship_item(
                    relationship,
                    target.id,
                    retrieval_origin=RetrievalOrigin.relational,
                )
                if (
                    plan.target_relationship_types
                    and base_item.relationship_type.value
                    not in plan.target_relationship_types
                ):
                    continue
                item = replace(
                    base_item,
                    other_display_name=target.display_name,
                    related_person_id=target.id,
                )
                if item.epistemic == EpistemicKind.verified_fact:
                    verified_items.append(item)
                else:
                    probable_items.append(item)
                found = True
            if found and target_id not in seen_targets:
                seen_targets.add(target_id)
                related_people.append(
                    PersonCandidate(id=target.id, display_name=target.display_name)
                )

        if not related_people or not (verified_items or probable_items):
            return self._relational_abstain_context(plan, anchor), None
        return (
            AnswerContext(
                intent=Intent.person_query,
                term=anchor.display_name,
                resolution=ResolutionKind.resolved,
                person=PersonCandidate(id=anchor.id, display_name=anchor.display_name),
                verified_relations=verified_items,
                probable_relations=probable_items,
                related_people=related_people,
                relational_pattern=plan.pattern.value,
                relation_label=plan.role_label,
            ),
            None,
        )

    async def _memory_participant_context(
        self,
        plan: RelationalPlan,
        anchor: Person,
        report,
        *,
        capture: _ContractEvidenceCapture | None = None,
    ) -> tuple[AnswerContext, Resolution | None]:
        if (
            report.truncated
            or report.target_resolution
            in (
                TargetResolution.blocked,
                TargetResolution.ambiguous,
                TargetResolution.not_found,
                TargetResolution.indeterminate,
            )
            or not report.evidence_authorized
        ):
            return self._relational_abstain_context(plan, anchor), None

        matches = await adapt_memory_participants(
            self._session,
            self._admission,
            report,
            anchor_person_id=anchor.id,
            activity=plan.activity,
        )
        if not matches:
            return self._relational_abstain_context(plan, anchor), None

        related_people: list[PersonCandidate] = []
        memories: list[MemoryItem] = []
        seen_targets: set[uuid.UUID] = set()
        memory_order: list[uuid.UUID] = []
        memory_records: dict[uuid.UUID, object] = {}
        projection_by_memory: dict[uuid.UUID, list[PersonDisplay]] = {}
        projection_seen: dict[uuid.UUID, set[uuid.UUID]] = {}
        allowed_roles = _projection_allowed_roles(self._admission)
        for match in matches:
            if match.target_person_id == anchor.id:
                continue
            target = await self._authorized_person(match.target_person_id)
            if target is None or getattr(target, "id", None) != match.target_person_id:
                continue
            if capture is not None:
                capture.add_person(target)
            if target.id not in seen_targets:
                seen_targets.add(target.id)
                related_people.append(
                    PersonCandidate(id=target.id, display_name=target.display_name)
                )
            for memory in match.memories:
                memory_id = getattr(memory, "id", None)
                if not isinstance(memory_id, uuid.UUID):
                    continue
                if memory_id not in memory_records:
                    if not self._admission.admit_memory(memory):
                        continue
                    memory_records[memory_id] = memory
                    if capture is not None:
                        capture.add_record("memory", memory)
                    memory_order.append(memory_id)
                    projection_by_memory[memory_id] = []
                    projection_seen[memory_id] = set()
                canonical_memory = memory_records[memory_id]
                if match.target_person_id in projection_seen[memory_id]:
                    continue
                display = _memory_projection_display(
                    admission=self._admission,
                    allowed_roles=allowed_roles,
                    memory=canonical_memory,
                    target=target,
                    target_person_id=match.target_person_id,
                    anchor_person_id=anchor.id,
                )
                if display is None:
                    continue
                projection_seen[memory_id].add(match.target_person_id)
                projection_by_memory[memory_id].append(display)
        for memory_id in memory_order:
            item = self._context_builder.memory_item(
                memory_records[memory_id],
                retrieval_origin=RetrievalOrigin.relational,
            )
            focused = tuple(projection_by_memory[memory_id])
            if focused:
                item = replace(item, verbalizable_participants=focused)
            memories.append(item)
        if not related_people or not memories:
            return self._relational_abstain_context(plan, anchor), None
        return (
            AnswerContext(
                intent=Intent.memory_query,
                term=anchor.display_name,
                resolution=ResolutionKind.resolved,
                person=PersonCandidate(id=anchor.id, display_name=anchor.display_name),
                memories=memories,
                related_people=related_people,
                relational_pattern=plan.pattern.value,
            ),
            None,
        )

    async def _related_fact_context(
        self,
        plan: RelationalPlan,
        anchor: Person,
        report,
        *,
        capture: _ContractEvidenceCapture | None = None,
    ) -> tuple[AnswerContext, Resolution | None]:
        if (
            report.truncated
            or report.target_resolution
            in (
                TargetResolution.blocked,
                TargetResolution.ambiguous,
                TargetResolution.not_found,
                TargetResolution.indeterminate,
            )
            or not report.evidence_authorized
        ):
            return self._relational_abstain_context(plan, anchor), None

        results = list(report.evidence_authorized)
        if len(results) != 1:
            return self._relational_abstain_context(plan, anchor), None
        result = results[0]
        if (
            result.truncated
            or result.target_resolution is not TargetResolution.resolved
        ):
            return self._relational_abstain_context(plan, anchor), None
        target_id = result.target_person_id
        if target_id == anchor.id:
            return self._relational_abstain_context(plan, anchor), None
        target = await self._authorized_person(target_id)
        if target is None:
            return self._relational_abstain_context(plan, anchor), None
        if capture is not None:
            capture.add_person(target)

        dependency_items = []
        for hop in result.path:
            if hop.kind is not ConnectionKind.relationship:
                continue
            relationship = await self._relationships.get(hop.evidence.backing_record_id)
            if not self._relational_admitted_relationship(relationship):
                continue
            if capture is not None:
                capture.add_record("relationship", relationship)
            if {relationship.person_a_id, relationship.person_b_id} != {
                anchor.id,
                target.id,
            }:
                continue
            item = self._context_builder.relationship_item(
                relationship,
                target.id,
                retrieval_origin=RetrievalOrigin.relational,
            )
            if (
                plan.target_relationship_types
                and item.relationship_type.value not in plan.target_relationship_types
            ):
                continue
            dependency_items.append(item)
        if not dependency_items:
            return self._relational_abstain_context(plan, anchor), None

        facts = []
        seen_facts: set[uuid.UUID] = set()
        for fact_evidence in result.fact_evidence:
            if fact_evidence.fact_id in seen_facts:
                continue
            fact = await self._facts.get(fact_evidence.fact_id)
            if not self._relational_admitted_fact(fact):
                continue
            if fact.subject_person_id != target.id:
                continue
            if plan.fact_types and fact.fact_type not in plan.fact_types:
                continue
            if plan.fact_topic is not None and not fact_matches_topic(
                fact.fact_type, topic=plan.fact_topic
            ):
                continue
            seen_facts.add(fact.id)
            if capture is not None:
                capture.add_record("fact", fact)
            facts.append(fact)
        if not facts:
            return self._relational_abstain_context(plan, anchor), None

        verified_items = [
            item
            for item in dependency_items
            if item.epistemic == EpistemicKind.verified_fact
        ]
        probable_items = [
            item
            for item in dependency_items
            if item.epistemic != EpistemicKind.verified_fact
        ]
        path_probable = bool(probable_items)
        fact_items = []
        for fact in facts:
            fact_item = self._context_builder.fact_item(
                fact,
                retrieval_origin=RetrievalOrigin.relational,
            )
            if path_probable and fact_item.epistemic == EpistemicKind.verified_fact:
                fact_item = replace(fact_item, epistemic=EpistemicKind.probable_fact)
            fact_items.append(fact_item)
        return (
            AnswerContext(
                intent=Intent.fact_query,
                term=target.display_name,
                resolution=ResolutionKind.resolved,
                person=PersonCandidate(id=target.id, display_name=target.display_name),
                related_people=[
                    PersonCandidate(id=anchor.id, display_name=anchor.display_name)
                ],
                verified_relations=verified_items,
                probable_relations=probable_items,
                facts=fact_items,
                relational_pattern=plan.pattern.value,
            ),
            None,
        )

    async def _relationship_query_context(
        self,
        role_query: RelationshipRoleQuery,
        window: ConversationWindow | None,
        *,
        capture: _ContractEvidenceCapture | None = None,
    ) -> AnswerContext:
        """Answer an explicit role question from the current active person.

        The active person is the subject of the immediately previous resolved
        person/fact turn. When there is none, the context has no subject and
        the responder explicitly avoids guessing. Relationships come from one
        person's stored rows only; rejected rows are filtered by the repository
        and pending rows are withheld by the context builder.
        """
        active_person_id = window.last_resolved_person() if window is not None else None
        if active_person_id is None:
            return self._context_builder.build_from_relationship_query(
                None, role_query.role, []
            )

        active_person = await self._authorized_person(active_person_id)
        if active_person is None:
            return self._context_builder.build_from_relationship_query(
                None, role_query.role, []
            )
        if capture is not None:
            capture.add_person(active_person)

        relationships = await self._relationships.for_person(active_person.id)
        if self._admission is not None:
            relationships = [
                relationship
                for relationship in relationships
                if self._admission.admit_relationship(relationship)
            ]
        if capture is not None:
            for relationship in relationships:
                capture.add_record("relationship", relationship)
        matching = [
            relationship
            for relationship in relationships
            if relationship.relationship_type in role_query.relationship_types
        ]
        return self._context_builder.build_from_relationship_query(
            active_person, role_query.role, matching
        )

    def _should_interpret(
        self,
        text: str,
        route: RouteResult,
        window: ConversationWindow | None,
        sensitive_evaluation: SensitiveTopicEvaluation,
    ) -> bool:
        """True only for an unresolved, safe, bounded conversational turn.

        Already-resolved deterministic routes, pending ambiguity, resolved
        carry-over, pronoun-only follow-ups, configured sensitive-topic
        requests, and empty or oversized text never reach the optional network
        call. A narrative or self-disclosure is not an explicit personal lookup
        either, so the interpreter is not asked to promote it into one.
        """
        if self._interpreter is None:
            return False
        if route.intent not in (Intent.general_chat, Intent.unknown):
            return False
        if not self._router.is_personal_lookup_request(text):
            return False
        max_input_chars = getattr(
            self._interpreter,
            "max_input_chars",
            DEFAULT_INTERPRETER_MAX_INPUT_CHARS,
        )
        normalized = text.strip()
        if not normalized or len(normalized) > max_input_chars:
            return False
        if sensitive_evaluation.requested is not None:
            return False

        # A pronoun-only follow-up is resolved from verified carry-over or
        # intentionally left conversational. It contains no name for the
        # interpreter to ground, so an interpreter call cannot help; skipping
        # it also prevents "él"/"ella" from being re-read as a person name.
        if self._router.route_pronoun_follow_up(normalized) is not None:
            return False

        if window is None:
            return True
        if window.pending_person_candidates():
            return False

        follow_up = self._router.route_fact_follow_up(normalized)
        if follow_up is not None:
            return window.last_fact_subject() is None
        possessive = self._router.route_possessive_follow_up(normalized)
        if possessive is not None:
            return window.last_resolved_person() is None
        return True

    def _responder_history(
        self,
        window: ConversationWindow | None,
        sensitive_topics: tuple[SensitiveTopic, ...],
    ) -> tuple[ConversationTurn, ...]:
        """Build a bounded, current-conversation-only, re-filtered history.

        Only role and text are carried. Turns matching any configured sensitive
        topic are dropped so a blocked topic never reaches a responder through
        conversational context, even though the transcript was already shown to
        the person. The snapshot never includes ids, sources or stored records,
        so no history item can become a fact or a source.
        """
        if window is None:
            return ()
        turns = [
            ConversationTurn(role=turn.speaker, text=turn.text)
            for turn in window.turns
            if turn.speaker in ("user", "assistant")
            and not any(matches_topic(turn.text, topic) for topic in sensitive_topics)
        ]
        return bound_conversation_history(
            turns,
            max_turns=DEFAULT_RESPONDER_HISTORY_TURNS,
            max_chars=DEFAULT_RESPONDER_MAX_HISTORY_CHARS,
        )

    def _interpreter_history(
        self,
        window: ConversationWindow | None,
        sensitive_topics: tuple[SensitiveTopic, ...],
    ) -> tuple[InterpreterHistoryTurn, ...]:
        """Build a bounded, current-conversation-only, re-filtered history.

        Only role and text are carried. Turns matching any configured sensitive
        topic are dropped again here, even though the transcript was already
        shown to the user.
        """
        if window is None or self._interpreter is None:
            return ()
        turns = [
            InterpreterHistoryTurn(role=turn.speaker, text=turn.text)
            for turn in window.turns
            if turn.speaker in ("user", "assistant")
            and not any(matches_topic(turn.text, topic) for topic in sensitive_topics)
        ]
        return bound_interpreter_history(
            turns,
            max_turns=getattr(
                self._interpreter,
                "history_turns",
                DEFAULT_INTERPRETER_HISTORY_TURNS,
            ),
            max_chars=getattr(
                self._interpreter,
                "max_history_chars",
                DEFAULT_INTERPRETER_MAX_HISTORY_CHARS,
            ),
        )

    async def _interpret(
        self,
        text: str,
        window: ConversationWindow | None,
        sensitive_topics: tuple[SensitiveTopic, ...],
    ) -> VerifiedInterpreterRoute | None:
        """Ask the interpreter once and verify its suggestion.

        Any provider, schema or verification failure returns ``None`` so the
        deterministic route handles the turn unchanged.
        """
        if self._interpreter is None:
            return None
        history = self._interpreter_history(window, sensitive_topics)
        try:
            suggestion = await self._interpreter.suggest(text.strip(), history=history)
        except Exception as exc:  # noqa: BLE001 - optional feature must fail closed
            _log_interpreter_failure(exc)
            return None
        if suggestion is None:
            return None
        try:
            return await self._interpreter_verifier.verify(suggestion, message=text)
        except Exception as exc:  # noqa: BLE001 - verification must fail closed
            _log_interpreter_failure(exc)
            return None

    async def _disambiguation_turn(
        self,
        conversation_id: uuid.UUID,
        text: str,
        person: Person,
        sensitive_evaluation: SensitiveTopicEvaluation,
        positive_topics: tuple[str, ...],
        *,
        history: tuple[ConversationTurn, ...] = (),
        style: ConversationStyle | None = None,
    ) -> ChatResult:
        """Answer a follow-up that selected one pending ambiguity candidate.

        The user is picking a person already listed by the previous assistant
        turn, not making a new query or a declarative statement, so neither
        claim ingestion nor a knowledge-gap upsert runs for this turn. The
        caller owns the turn transaction; this method never commits.
        """
        await self._conversations.add_message(
            conversation_id,
            speaker="user",
            text=text,
            intent=Intent.person_query.value,
            commit=False,
        )
        resolution = Resolution.from_people(person.display_name, [person])
        data = await self._structured_retriever.retrieve(person.id)
        if self._admission is not None:
            capture = _ContractEvidenceCapture()
            capture.add_person(person)
            context = self._build_person_context(
                data,
                resolution,
                intent=Intent.person_query,
                capture=capture,
            )
            context = _apply_route_descriptor(
                context,
                RouteResult(
                    intent=Intent.person_query,
                    term=person.display_name,
                    request_class=RequestClass.person_overview,
                    person_query_mode=PersonQueryMode.overview,
                    media_scope=APPROVED_OVERVIEW_MEDIA_SCOPE,
                    dialogue_subject_id=person.id,
                    claim_subject_id=person.id,
                    subject_origin=SubjectOrigin.explicit,
                ),
                resolution=resolution,
            )
            context = apply_to_context(
                context, sensitive_evaluation, positive_topics=positive_topics
            )
            answer = self._contract_answer(
                context,
                capture,
                message=text,
                history=history,
                style=style,
                sensitive_evaluation=sensitive_evaluation,
                positive_topics=positive_topics,
            )
        else:
            context = self._build_person_context(
                data, resolution, intent=Intent.person_query
            )
            context = apply_to_context(
                context, sensitive_evaluation, positive_topics=positive_topics
            )
            answer = await self._respond(
                context,
                sensitive_evaluation,
                conversation_id,
                message=text,
                history=history,
                style=style,
            )
            answer = replace(
                answer, sources=_with_grounded_subject(context, answer.sources)
            )
        assistant_message = await self._conversations.add_message(
            conversation_id,
            speaker="assistant",
            text=answer.text,
            intent=Intent.person_query.value,
            commit=False,
        )
        if answer.sources:
            await self._conversations.add_response_sources(
                assistant_message.id, answer.sources, commit=False
            )
        return ChatResult(
            conversation_id=conversation_id,
            intent=Intent.person_query,
            answer=answer.text,
            sources=answer.sources,
        )

    async def _resolve_term(
        self,
        term: str,
        capture: _ContractEvidenceCapture | None,
    ) -> Resolution:
        if capture is None:
            return await self._resolver.resolve(term)
        resolution, records = await self._resolver.resolve_with_records(term)
        for record in records:
            capture.add_person(record)
        return resolution

    def _capture_person_data(
        self,
        capture: _ContractEvidenceCapture,
        data: PersonData,
    ) -> None:
        capture.add_person(data.person)
        for relationship in data.relationships:
            capture.add_record("relationship", relationship)
        for fact in data.facts:
            capture.add_record("fact", fact)
        for memory in data.memories:
            capture.add_record("memory", memory)
        for event in data.events:
            capture.add_record("event", event)
        for media in data.media:
            capture.add_record("media", media)

    def _augment_capture_from_session(self, capture: _ContractEvidenceCapture) -> None:
        """Recover already-loaded Person records without issuing any query."""
        session = getattr(self, "_session", None)
        identity_map = getattr(session, "identity_map", None)
        if identity_map is None:
            return
        try:
            records = list(identity_map.values())
        except Exception:  # noqa: BLE001 - optional cache is best-effort
            return
        for record in records:
            if isinstance(record, Person):
                capture.add_person(record)

    def _contract_evidence_records(
        self,
        context: AnswerContext,
        capture: _ContractEvidenceCapture,
    ) -> tuple[ContractEvidenceRecord, ...]:
        records: list[ContractEvidenceRecord] = []
        seen: set[tuple[str, uuid.UUID]] = set()
        items = (
            *context.verified_relations,
            *context.probable_relations,
            *context.facts,
            *context.memories,
            *context.events,
            *context.media,
        )
        for item in items:
            kind = _contract_item_kind(item)
            key = (kind, item.entity_id)
            if key in seen:
                continue
            record = capture.records.get(key)
            if record is None:
                continue
            seen.add(key)
            records.append(ContractEvidenceRecord(item=item, record=record))
        return tuple(records)

    def _build_protected_contract(
        self,
        context: AnswerContext,
        capture: _ContractEvidenceCapture | None,
        *,
        message: str | None,
        history: tuple[ConversationTurn, ...],
        style: ConversationStyle | None,
        identity_conflict: bool = False,
        missing_subject: bool = False,
    ) -> AnswerContract:
        active_capture = capture or _ContractEvidenceCapture()
        self._augment_capture_from_session(active_capture)
        sensitive = (
            context.sensitive_topic_requested is not None
            or context.sensitive_topic_generic
        )
        sensitive_variant: SensitiveCopyVariant | None = None
        if sensitive:
            question = "?" in (message or "") or "¿" in (message or "")
            if context.sensitive_topic_generic:
                sensitive_variant = (
                    SensitiveCopyVariant.generic_question
                    if question
                    else SensitiveCopyVariant.generic_statement
                )
            else:
                sensitive_variant = (
                    SensitiveCopyVariant.requested_question
                    if question
                    else SensitiveCopyVariant.requested_statement
                )

        social_reason: AnswerReason | None = None
        social_variant: SocialCopyVariant | None = None
        selected_topic: str | None = None
        authorized_topics: tuple[str, ...] = ()
        topic_suggestion_variant: int | None = None
        if (
            context.intent is Intent.general_chat
            and not sensitive
            and context.request_class is not RequestClass.accepted_offer_no_data
            and context.request_class is not RequestClass.media_metadata
            and context.resolution is not ResolutionKind.ambiguous
            and not context.candidates
            and not identity_conflict
            and not missing_subject
        ):
            (
                social_reason,
                social_variant,
                selected_topic,
                authorized_topics,
                topic_suggestion_variant,
            ) = _social_contract_hints(message=message, history=history, style=style)

        abstain_reason: AnswerReason | None = None
        recall_descriptor = context.memory_recall_descriptor
        if (
            context.intent is Intent.memory_query
            and context.request_class is RequestClass.memory_recall
            and bool(context.memories)
            and not sensitive
            and context.resolution is not ResolutionKind.ambiguous
            and not context.candidates
            and not identity_conflict
            and (
                recall_descriptor is None
                or not isinstance(recall_descriptor, MemoryRecallQueryDescriptor)
                or not recall_descriptor.is_usable
            )
        ):
            abstain_reason = AnswerReason.indeterminate_relevance

        build_input = AnswerContractBuildInput(
            context=context,
            admission=self._admission,  # type: ignore[arg-type]
            evidence=self._contract_evidence_records(context, active_capture),
            people=tuple(active_capture.people.values()),
            social_reason=social_reason,
            social_variant=social_variant,
            sensitive_variant=sensitive_variant,
            abstain_reason=abstain_reason,
            identity_conflict=identity_conflict,
            missing_subject=missing_subject,
            topic_suggestion_variant=topic_suggestion_variant,
            authorized_positive_topics=authorized_topics,
            selected_positive_topic=selected_topic,
        )
        try:
            return AnswerContractBuilder().build(build_input)
        except (AnswerContractBuilderError, AnswerContractError, ValueError, TypeError):
            logger.warning(
                "contract construction failed; using fail-closed abstention "
                "(category=contract_builder_error)"
            )
            now = context.now
            if (
                not isinstance(now, datetime)
                or now.tzinfo is None
                or now.utcoffset() is None
            ):
                now = datetime.now(UTC)
            return AnswerContract(
                decision=AnswerDecision.abstain,
                reason=AnswerReason.unsupported_answer_class,
                copy_inputs=ContractCopyInputs(
                    query_class=QueryCopyClass.abstain,
                    abstain_variant=AbstainCopyVariant.unsupported_answer_class,
                ),
                now=now,
            )

    @staticmethod
    def _public_response_from_contract(
        contract: AnswerContract,
        rendered: ContractResponse,
    ) -> Response:
        del contract
        return Response(
            text=rendered.text,
            sources=[
                ResponseSourceRef(
                    entity_type=source.entity_type,
                    entity_id=source.entity_id,
                    usage_type=source.usage_type,
                )
                for source in rendered.sources
            ],
        )

    @staticmethod
    def _safety_suppressed_response(contract: AnswerContract) -> Response:
        rendered = render_safety_suppression(contract)
        return Response(text=rendered.text, sources=[])

    def _contract_answer(
        self,
        context: AnswerContext,
        capture: _ContractEvidenceCapture | None,
        *,
        message: str | None,
        history: tuple[ConversationTurn, ...],
        style: ConversationStyle | None,
        sensitive_evaluation: SensitiveTopicEvaluation | None,
        positive_topics: tuple[str, ...],
        identity_conflict: bool = False,
        missing_subject: bool = False,
    ) -> Response:
        del positive_topics
        contract = self._build_protected_contract(
            context,
            capture,
            message=message,
            history=history,
            style=style,
            identity_conflict=identity_conflict,
            missing_subject=missing_subject,
        )
        rendered = render_with_fallback(contract)
        response = self._public_response_from_contract(contract, rendered)
        if sensitive_evaluation is not None and answer_leaks_blocked_topic(
            response.text, sensitive_evaluation
        ):
            logger.warning(
                "contract-rendered output mentioned a blocked sensitive topic; "
                "replacing it with a safe reply (category=blocked_topic_guard)"
            )
            return self._safety_suppressed_response(contract)
        if (
            style is not None
            and style.positive_topics
            and context.sensitive_topic_requested is None
            and positive_topic_violation(
                answer=response.text,
                message=message or "",
                topics=style.positive_topics,
                offer_allowed=style.offer_positive_topics,
                grounded_text=contract_topic_grounding(contract),
            )
        ):
            logger.warning(
                "contract-rendered output broke the bounded positive-topic "
                "policy; replacing it with a safe reply "
                "(category=positive_topic_guard)"
            )
            return self._safety_suppressed_response(contract)
        return response

    async def _respond(
        self,
        context: AnswerContext,
        sensitive_evaluation: SensitiveTopicEvaluation,
        conversation_id: uuid.UUID,
        *,
        message: str | None = None,
        history: tuple[ConversationTurn, ...] = (),
        style: ConversationStyle | None = None,
    ) -> Response:
        """Run the responder and enforce non-initiation on its output.

        Context filtering already withholds blocked-topic items from a
        spontaneous turn. This final guard handles a responder that ignores the
        context or the prompt: if its text mentions a blocked topic anyway, the
        answer is replaced with a safe generic reply and its sources are
        dropped, so no trace of the topic reaches the person. Conversation
        history is passed separately from the facts/sources in ``context``.
        """
        answer = await self._responder.respond(
            context, message=message, history=history, style=style
        )
        if self._admission is not None:
            answer = self._validate_response_sources(answer, context)
        if answer_leaks_blocked_topic(answer.text, sensitive_evaluation):
            logger.warning(
                "responder output in conversation %s mentioned a blocked "
                "sensitive topic; replacing it with a safe reply",
                conversation_id,
            )
            return Response(text=SPONTANEOUS_SUPPRESSION_REPLY)
        if (
            style is not None
            and style.positive_topics
            and context.sensitive_topic_requested is None
            and positive_topic_violation(
                answer=answer.text,
                message=message or "",
                topics=style.positive_topics,
                offer_allowed=style.offer_positive_topics,
                grounded_text=context_topic_grounding(context),
            )
        ):
            logger.warning(
                "responder output in conversation %s broke the bounded "
                "positive-topic policy; replacing it with a safe reply",
                conversation_id,
            )
            return Response(text=SPONTANEOUS_SUPPRESSION_REPLY)
        return answer

    def _admit_resolution(self, resolution: Resolution) -> Resolution:
        if self._admission is None:
            return resolution
        return self._admission.admit_resolution(resolution)

    async def _authorized_person(self, person_id: uuid.UUID) -> Person | None:
        person = await self._people.get(person_id)
        if person is None:
            return None
        if self._admission is not None and not self._admission.person_authorized(
            person.id
        ):
            return None
        return person

    def _safe_unavailable_context(
        self, intent: Intent, term: str | None = None
    ) -> AnswerContext:
        return AnswerContext(
            intent=intent,
            term=term,
            resolution=ResolutionKind.not_found,
            policies=["authorization_unavailable: no stored data surfaced"],
        )

    def _build_person_context(
        self,
        data: PersonData,
        resolution: Resolution,
        *,
        intent: Intent,
        retrieval_origin: RetrievalOrigin = RetrievalOrigin.structured,
        capture: _ContractEvidenceCapture | None = None,
    ) -> AnswerContext:
        if self._admission is not None:
            admitted = self._admission.admit_person_data(data)
            if admitted is None:
                return self._safe_unavailable_context(intent, resolution.term)
            data = admitted
        if capture is not None:
            self._capture_person_data(capture, data)
        return self._context_builder.build_from_person_data(
            data,
            resolution,
            intent=intent,
            retrieval_origin=retrieval_origin,
        )

    async def _resolve_memory_recall_descriptor(
        self,
        text: str,
        capture: _ContractEvidenceCapture | None,
    ) -> MemoryRecallQueryDescriptor | None:
        """Derive one immutable recall descriptor with resolved participants."""
        if self._admission is None:
            return None
        analysis = analyze_memory_recall_request(text)
        if analysis.negated or analysis.unsupported_reason is not None:
            return build_memory_recall_query_descriptor(analysis)
        resolved_ids: list[uuid.UUID] = []
        resolved_indices: list[int] = []
        failure: MemoryRecallAmbiguityReason | None = None
        resolution_cache: dict[
            str, tuple[Resolution, Resolution, tuple[object, ...]]
        ] = {}
        for index, mention in enumerate(analysis.participant_mentions):
            cache_key = mention.term.casefold()
            cached = resolution_cache.get(cache_key)
            if cached is None:
                resolution, records = await self._resolver.resolve_with_records(
                    mention.term
                )
                admitted = self._admission.admit_resolution(resolution)
                resolution_cache[cache_key] = (resolution, admitted, records)
            else:
                resolution, admitted, records = cached
            if admitted.kind is ResolutionKind.resolved and admitted.person is not None:
                person_id = admitted.person.id
                if capture is not None:
                    for record in records:
                        if getattr(record, "id", None) == person_id:
                            capture.add_person(record)
                if person_id not in resolved_ids:
                    resolved_ids.append(person_id)
                resolved_indices.append(index)
                continue
            if (
                resolution.kind is ResolutionKind.resolved
                and admitted.kind is not ResolutionKind.resolved
            ):
                failure = MemoryRecallAmbiguityReason.unauthorized_participant
                break
            if resolution.kind is ResolutionKind.ambiguous:
                failure = MemoryRecallAmbiguityReason.ambiguous_participant
                break
            if mention.proper_name:
                failure = MemoryRecallAmbiguityReason.unresolved_participant
                break
        return build_memory_recall_query_descriptor(
            analysis,
            resolved_participant_ids=resolved_ids,
            resolved_mention_indices=resolved_indices,
            participant_failure=failure,
        )

    async def _search_semantic_memories(self, text: str) -> SemanticSearchResult:
        if self._admission is None:
            return await self._semantic_retriever.search(text)
        memory_filter = self._admission.memory_filter()
        result = await self._semantic_retriever.search(
            text,
            max_level=SensitivityLevel.low,
            memory_statuses=tuple(memory_filter.memory_statuses),
            authorized_person_ids=memory_filter.authorized_person_ids,
            allowed_roles=memory_filter.allowed_roles,
        )
        safe_hits = [
            hit for hit in result.hits if self._admission.admit_memory(hit.memory)
        ]
        return SemanticSearchResult(
            hits=safe_hits,
            filtered_count=result.filtered_count + (len(result.hits) - len(safe_hits)),
        )

    def _validate_response_sources(
        self, answer: Response, context: AnswerContext
    ) -> Response:
        allowed = allowed_sources(context)
        unauthorized = [
            source
            for source in answer.sources
            if (source.entity_type, str(source.entity_id)) not in allowed
        ]
        if unauthorized:
            logger.warning(
                "responder returned %d unauthorized source(s); replacing with "
                "a safe unavailable reply",
                len(unauthorized),
            )
            return Response(text=_UNAVAILABLE_RESPONSE_TEXT)
        normalized = [
            ResponseSourceRef(
                entity_type=source.entity_type,
                entity_id=source.entity_id,
                usage_type=allowed[(source.entity_type, str(source.entity_id))],
            )
            for source in answer.sources
        ]
        if context.relational_pattern == "related_fact":
            normalized = self._with_relational_dependencies(
                context, normalized, allowed
            )
        return replace(answer, sources=normalized)

    @staticmethod
    def _with_relational_dependencies(
        context: AnswerContext,
        sources: list[ResponseSourceRef],
        allowed: dict[tuple[str, str], str],
    ) -> list[ResponseSourceRef]:
        """Force the fact and relation-path dependencies to be persisted.

        ``related_fact`` continuity and later revocation checks depend on both
        the supporting relation hop and the target fact being stored as
        response sources. A generative responder can write a valid answer while
        citing only a subset, so the service appends every required dependency
        using the context-derived usage type instead of trusting omission.
        """
        merged = list(sources)
        seen = {(source.entity_type, str(source.entity_id)) for source in merged}

        def add(entity_type: str, entity_id) -> None:
            if entity_id is None:
                return
            key = (entity_type, str(entity_id))
            if key in seen:
                return
            usage = allowed.get(key)
            if usage is None:
                return
            seen.add(key)
            merged.append(
                ResponseSourceRef(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    usage_type=usage,
                )
            )

        if context.person is not None:
            add("person", context.person.id)
        for person in context.related_people:
            add("person", person.id)
        for item in context.facts:
            add("fact", item.entity_id)
            add("source", item.source_id)
        for item in (*context.verified_relations, *context.probable_relations):
            add("relationship", item.entity_id)
            add("person", item.related_person_id)
            add("source", item.source_id)
        return merged

    async def _source_authorized(self, source) -> bool:
        return await self._source_authorizer.source_authorized(source)

    async def _turn_sources_authorized(
        self,
        sources,
        cache: dict[Any, _AuthorizedTurnSource | None],
    ) -> bool:
        if self._admission is None:
            return True
        return await self._source_authorizer.turn_sources_authorized(sources, cache)

    async def _revalidate_window(
        self, window: ConversationWindow
    ) -> ConversationWindow:
        if self._admission is None:
            return window
        cache: dict[Any, _AuthorizedTurnSource | None] = {}
        kept: list[TurnSnapshot] = []
        continuity_barrier = False
        for turn in window.turns:
            if turn.speaker != "assistant":
                kept.append(turn)
                continue
            if await self._turn_sources_authorized(turn.sources, cache):
                kept.append(turn)
                continuity_barrier = False
                continue
            # Barrier: a turn with any invalid/revoked dependency is invalid
            # as a whole (no partial fragments), its text is never reused, and
            # all earlier turns are dropped so continuity cannot fall back to
            # an older subject/candidate/offer. Later turns after the barrier
            # may establish a fresh chain if they are independently valid.
            kept = []
            continuity_barrier = True
        return ConversationWindow(
            conversation_id=window.conversation_id,
            turns=tuple(kept),
            continuity_barrier=continuity_barrier,
        )

    async def _ingest_claims(
        self, text: str, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> None:
        """Persist and group candidate claims for a conversational user message.

        Fail-safe by design: any extraction, persistence or grouping error is
        caught and logged so it can never change the response behavior or break
        the turn. Claims are stored append-only as ``candidate``; nothing here
        promotes them to facts or memories, and a grouping failure leaves the
        claims persisted but ungrouped.
        """
        try:
            candidates = self._claim_extractor.extract(text)
            if candidates:
                await self._claim_ingestion.ingest(
                    candidates,
                    conversation_id=conversation_id,
                    message_id=message_id,
                )
        except Exception as exc:  # noqa: BLE001 - claim ingestion must fail safe
            # Keep the session usable for later work even when the independent
            # claim unit fails; rows committed before the failure stay durable.
            try:
                await self._session.rollback()
            except Exception:
                logger.exception(
                    "claim ingestion rollback failed after message %s", message_id
                )
            logger.warning(
                "claim ingestion (extraction/persistence/grouping) failed for "
                "message %s (%s); skipping ingestion",
                message_id,
                type(exc).__name__,
            )
