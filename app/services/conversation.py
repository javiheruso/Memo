import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.claims.base import ClaimExtractor
from app.claims.contradiction import (
    ContradictionDetector,
    DeterministicContradictionDetector,
)
from app.claims.deterministic import DeterministicClaimExtractor
from app.claims.grouping import ClaimGrouper, DeterministicClaimGrouper
from app.domain.answer_contract import AnswerContractError, PersonDisplay
from app.domain.conversation_context import (
    DEFAULT_RESPONDER_HISTORY_TURNS,
    DEFAULT_RESPONDER_MAX_HISTORY_CHARS,
    ConversationStyle,
    ConversationTurn,
    bound_conversation_history,
)
from app.domain.conversation_window import ConversationWindow, TurnSnapshot
from app.domain.enums import EpistemicKind, Intent, SensitivityLevel
from app.domain.provisional_referent import (
    ProvisionalReferent,
    project_provisional_referent,
    surfaces_match,
)
from app.embeddings.base import Embedder
from app.llm.base import Responder, Response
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
    may_offer_positive_topics,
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
    MemoryItem,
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
from app.retrieval.query_descriptor import (
    FactContinuationCheck,
    FactContinuationStatus,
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
from app.services.claim_ingestion import ClaimIngestionService
from app.services.relational_adapter import adapt_memory_participants

logger = logging.getLogger(__name__)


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


class _StoredSourceAuthorizer:
    """Revalidates persisted response sources against one fresh admission."""

    def __init__(self, session: AsyncSession, admission: EvidenceAdmission | None):
        self._admission = admission
        self._people = PersonRepository(session)
        self._relationships = RelationshipRepository(session)
        self._facts = FactRepository(session)
        self._memory_repo = MemoryRepository(session)
        self._events = EventRepository(session)
        self._media = MediaRepository(session)
        self._sources = SourceRepository(session)

    async def source_authorized(self, source) -> bool:
        if self._admission is None:
            return True
        entity_type = source.entity_type
        entity_id = source.entity_id
        if not isinstance(entity_id, uuid.UUID):
            return False
        if entity_type == "person":
            person = await self._people.get(entity_id)
            return self._admission.person_authorized(
                person.id if person is not None else None
            )
        if entity_type == "relationship":
            relationship = await self._relationships.get(entity_id)
            return self._admission.admit_relationship(relationship)
        if entity_type == "fact":
            fact = await self._facts.get(entity_id)
            return self._admission.admit_fact(fact)
        if entity_type == "memory":
            memory = await self._memory_repo.get(entity_id)
            return self._admission.admit_memory(memory)
        if entity_type == "event":
            event = await self._events.get(entity_id)
            return self._admission.admit_event(event)
        if entity_type == "media":
            media = await self._media.get(entity_id)
            if media is None:
                return False
            if self._admission.admit_media(media):
                return True
            if list(getattr(media, "people", ()) or ()):
                return False
            subject_id = self._admission.subject_person_id
            if subject_id is None:
                return False
            subject = await self._people.get(subject_id)
            if subject is None:
                return False
            return self._admission.admit_media(
                media,
                subject_person_id=subject_id,
                primary_media_id=subject.primary_media_id,
            )
        if entity_type == "source":
            stored_source = await self._sources.get(entity_id)
            return self._admission.admit_source_record(stored_source)
        return False


async def stored_sources_authorized(
    session: AsyncSession,
    admission: EvidenceAdmission | None,
    sources,
) -> bool:
    """Return True only when every persisted response source still authorizes."""
    if admission is None:
        return True
    authorizer = _StoredSourceAuthorizer(session, admission)
    cache: dict[tuple[str, uuid.UUID], bool] = {}
    for source in sources:
        key = (source.entity_type, source.entity_id)
        if key not in cache:
            cache[key] = await authorizer.source_authorized(source)
        if not cache[key]:
            return False
    return True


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
                    text, window, sensitive_topics
                )

            # Elliptical follow-ups ("¿Y de comer?", "¿Y dónde vivió?") keep the
            # subject of the immediately previous resolved fact answer. The
            # repository refuses to carry a subject across any other intent or
            # an ambiguous answer, so this never guesses after unrelated turns
            # or multiple candidate persons.
            follow_up_resolution: Resolution | None = None
            follow_up_topic: str | None = None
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
                            follow_up_resolution = Resolution.from_people(
                                subject.display_name, [subject]
                            )
                            route = _with_carried_subject_sources(
                                follow_up_route, subject, window
                            )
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
                                follow_up_resolution = Resolution.from_people(
                                    subject.display_name, [subject]
                                )
                                follow_up_topic = possessive_route.follow_up_topic
                                route = _with_carried_subject_sources(
                                    possessive_route, subject, window
                                )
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
                                    follow_up_resolution = Resolution.from_people(
                                        subject.display_name, [subject]
                                    )
                                    route = _with_carried_subject_sources(
                                        pronoun_route, subject, window
                                    )

            # Only a turn the deterministic router and carry-over rules left
            # unresolved may use the verified interpreter route. The explicit
            # follow-up above always wins.
            if (
                continuation is None
                and interpreter_route is not None
                and follow_up_resolution is None
                and lookup_requested
                and route.intent in (Intent.general_chat, Intent.unknown)
            ):
                admitted_interpreter_resolution = self._admit_resolution(
                    interpreter_route.resolution
                )
                if admitted_interpreter_resolution.kind is not ResolutionKind.not_found:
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
                    conversation.id, text, route, provisional_referent
                )

            resolution: Resolution | None = None
            context: AnswerContext
            if relational_plan is not None:
                context, resolution = await self._relational_context(relational_plan)
            elif continuation is not None:
                route = continuation.route
                context = continuation.context or AnswerContext(intent=route.intent)
                if continuation.context is not None:
                    context = replace(context, accepted_offer=True)
                resolution = continuation.resolution
                follow_up_topic = continuation.follow_up_topic
            elif route.relationship_role is not None:
                context = await self._relationship_query_context(
                    route.relationship_role, window
                )
            elif route.intent == Intent.memory_query:
                semantic = await self._search_semantic_memories(text)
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
                    resolution = follow_up_resolution or await self._resolver.resolve(
                        route.term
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
                            data, resolution, intent=route.intent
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
                and route.intent in (Intent.general_chat, Intent.unknown)
                and context.sensitive_topic_requested is None
            ):
                # Conversation-only hint. It is not an AnswerContext item and
                # never reaches allowed_sources or response_sources.
                context = replace(context, provisional_referent=provisional_referent)
            if continuation is not None and continuation.no_stored_data:
                # Fail closed: a generative responder must never be able to
                # turn a baseless offer into a repeated offer/acceptance loop.
                answer = Response(text=_NO_STORED_CONTINUATION_REPLY)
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
            if self._admission is not None:
                answer = self._validate_response_sources(answer, context)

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

    async def _accepted_offer_continuation(
        self,
        text: str,
        window: ConversationWindow | None,
        sensitive_topics: tuple[SensitiveTopic, ...],
    ) -> _Continuation | None:
        """Continue a previous offer from stored sources, or fail closed.

        Continuation facts, memories and people come from the sources the
        previous answer actually cited. The offer text is not authority. When
        no cited source yields verified context, the caller returns an honest
        no-data reply without invoking a generative responder.
        """
        if window is None or not self._router.is_continuation_reply(text):
            return None
        offer_turn = window.latest_assistant_turn
        if offer_turn is None:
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

        memory_ids = [
            source.entity_id for source in sources if source.entity_type == "memory"
        ]
        if memory_ids:
            memories = []
            filtered = 0
            for memory_id in memory_ids:
                memory = await self._memory_repo.get(memory_id)
                if memory is None:
                    continue
                if self._admission is not None and not self._admission.admit_memory(
                    memory
                ):
                    filtered += 1
                    continue
                safe, blocked = filter_sensitive_memories([memory])
                filtered += len(blocked)
                memories.extend(safe)
            if memories:
                route = RouteResult(
                    intent=Intent.memory_query,
                    request_class=RequestClass.accepted_offer_memory,
                    subject_origin=SubjectOrigin.inherited,
                    cited_source_ids=cited_source_ids,
                    revalidated_source_ids=tuple(memory.id for memory in memories),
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
            if facts:
                subject = await self._authorized_person(facts[0].subject_person_id)
                if subject is not None:
                    resolution = Resolution.from_people(subject.display_name, [subject])
                    route = RouteResult(
                        intent=Intent.fact_query,
                        term=subject.display_name,
                        fact_topic=FactTopic.general,
                        request_class=RequestClass.accepted_offer_fact,
                        subject_origin=SubjectOrigin.inherited,
                        dialogue_subject_id=fact_check.subject_person_id,
                        claim_subject_id=fact_check.subject_person_id,
                        cited_source_ids=cited_source_ids,
                        revalidated_source_ids=tuple(fact.id for fact in facts),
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
                    )
                    return _Continuation(
                        route=route,
                        context=_apply_route_descriptor(
                            context, route, resolution=resolution
                        ),
                        resolution=resolution,
                    )

        person_ids = [
            source.entity_id
            for source in sources
            if source.entity_type == "person" and source.usage_type == "subject"
        ] or [source.entity_id for source in sources if source.entity_type == "person"]
        if person_ids:
            person = await self._authorized_person(person_ids[0])
            if person is not None:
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
                    resolution = Resolution.from_people(person.display_name, [person])
                    route = RouteResult(
                        intent=Intent.person_query,
                        term=person.display_name,
                        request_class=RequestClass.accepted_offer_person,
                        subject_origin=SubjectOrigin.inherited,
                        dialogue_subject_id=person.id,
                        claim_subject_id=person.id,
                        cited_source_ids=cited_source_ids,
                        revalidated_source_ids=(person.id,),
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
    ) -> ChatResult:
        """Ask one identity clarification without lookup, sources or a gap."""
        await self._conversations.add_message(
            conversation_id,
            speaker="user",
            text=text,
            intent=route.intent.value,
            commit=False,
        )
        answer = _provisional_identity_clarification(referent)
        await self._conversations.add_message(
            conversation_id,
            speaker="assistant",
            text=answer,
            intent=route.intent.value,
            commit=False,
        )
        return ChatResult(
            conversation_id=conversation_id,
            intent=route.intent,
            answer=answer,
            sources=[],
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
        self, plan: RelationalPlan
    ) -> tuple[AnswerContext, Resolution | None]:
        """Execute one typed B3.1 plan under the fresh productive admission."""
        if self._admission is None:  # defensive: only protected path calls this
            return self._relational_abstain_context(plan), None

        anchor_resolution = self._admit_resolution(
            await self._resolver.resolve(plan.anchor_term)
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
            return await self._relation_person_context(plan, anchor, report)
        if plan.pattern is RelationalPattern.memory_participant_activity:
            return await self._memory_participant_context(plan, anchor, report)
        return await self._related_fact_context(plan, anchor, report)

    async def _relation_person_context(
        self, plan: RelationalPlan, anchor: Person, report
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
            found = False
            for hop in result.path:
                if hop.kind is not ConnectionKind.relationship:
                    continue
                relationship = await self._relationships.get(
                    hop.evidence.backing_record_id
                )
                if not self._relational_admitted_relationship(relationship):
                    continue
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
        self, plan: RelationalPlan, anchor: Person, report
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
        self, plan: RelationalPlan, anchor: Person, report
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

        dependency_items = []
        for hop in result.path:
            if hop.kind is not ConnectionKind.relationship:
                continue
            relationship = await self._relationships.get(hop.evidence.backing_record_id)
            if not self._relational_admitted_relationship(relationship):
                continue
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

        relationships = await self._relationships.for_person(active_person.id)
        if self._admission is not None:
            relationships = [
                relationship
                for relationship in relationships
                if self._admission.admit_relationship(relationship)
            ]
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
        if self._admission is not None:
            answer = self._validate_response_sources(answer, context)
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
    ) -> AnswerContext:
        if self._admission is not None:
            admitted = self._admission.admit_person_data(data)
            if admitted is None:
                return self._safe_unavailable_context(intent, resolution.term)
            data = admitted
        return self._context_builder.build_from_person_data(
            data,
            resolution,
            intent=intent,
            retrieval_origin=retrieval_origin,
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
        cache: dict[tuple[str, uuid.UUID], bool],
    ) -> bool:
        for source in sources:
            key = (source.entity_type, source.entity_id)
            if key not in cache:
                cache[key] = await self._source_authorized(source)
            if not cache[key]:
                return False
        return True

    async def _revalidate_window(
        self, window: ConversationWindow
    ) -> ConversationWindow:
        if self._admission is None:
            return window
        cache: dict[tuple[str, uuid.UUID], bool] = {}
        kept: list[TurnSnapshot] = []
        for turn in window.turns:
            if turn.speaker == "assistant" and not await self._turn_sources_authorized(
                turn.sources, cache
            ):
                if kept and kept[-1].speaker == "user":
                    kept.pop()
                continue
            kept.append(turn)
        return ConversationWindow(
            conversation_id=window.conversation_id,
            turns=tuple(kept),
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
