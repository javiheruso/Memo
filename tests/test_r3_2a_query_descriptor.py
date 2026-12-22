"""R3.2a typed query descriptor propagation tests (pure, non-DB).

Importing ``ConversationService`` transitively imports ``app.core.config``,
whose module-level ``Settings()`` reads ``.env`` from the current working
directory. To leave the repository ``.env`` untouched, app imports run in an
empty temporary directory with ambient ``MEMO_*`` variables removed and both
restored immediately after import. Run with ``--noconftest``.
"""

from __future__ import annotations

import dataclasses
import os
import tempfile
import uuid

import pytest

_ORIGINAL_CWD = os.getcwd()
_ORIGINAL_MEMO_ENV = {
    key: os.environ.pop(key) for key in tuple(os.environ) if key.startswith("MEMO_")
}
_ISOLATED_IMPORT_DIR = tempfile.TemporaryDirectory(prefix="memo-r3-2a-import-")
os.chdir(_ISOLATED_IMPORT_DIR.name)
try:
    from app.domain.enums import EventStatus, Intent, MediaType
    from app.llm.deterministic import DeterministicResponder
    from app.retrieval.context_builder import AnswerContext, ContextBuilder
    from app.retrieval.entity_resolver import (
        PersonCandidate,
        Resolution,
        ResolutionKind,
    )
    from app.retrieval.intent_router import IntentRouter, RouteResult
    from app.retrieval.query_descriptor import (
        APPROVED_EVENT_TEMPORAL_SCOPE,
        APPROVED_EVENT_TIMEZONE,
        APPROVED_OVERVIEW_MEDIA_SCOPE,
        FactContinuationCheck,
        FactContinuationStatus,
        MediaScope,
        PersonQueryMode,
        RequestClass,
        SubjectOrigin,
        TemporalDayQualifier,
        TemporalScope,
    )
    from app.retrieval.relational_plan import parse_relational_plan
    from app.retrieval.relevance import RelevanceRequest
    from app.services import conversation as conversation_module
finally:
    os.chdir(_ORIGINAL_CWD)
    os.environ.update(_ORIGINAL_MEMO_ENV)
    _ISOLATED_IMPORT_DIR.cleanup()


SUBJECT = uuid.UUID("00000000-0000-0000-0000-000000000301")
OTHER = uuid.UUID("00000000-0000-0000-0000-000000000302")


def test_router_distinguishes_direct_identity_and_overview() -> None:
    router = IntentRouter()
    direct = router.route("¿Quién es Elena?")
    assert direct.intent is Intent.person_query
    assert direct.term == "Elena"
    assert direct.person_query_mode is PersonQueryMode.direct_identification
    assert direct.request_class is RequestClass.direct_identification
    assert direct.subject_origin is SubjectOrigin.explicit
    assert direct.media_scope is None

    overview = router.route("Háblame de Elena")
    assert overview.intent is Intent.person_query
    assert overview.term == "Elena"
    assert overview.person_query_mode is PersonQueryMode.overview
    assert overview.request_class is RequestClass.person_overview
    assert overview.subject_origin is SubjectOrigin.explicit
    assert overview.media_scope == APPROVED_OVERVIEW_MEDIA_SCOPE
    assert overview.media_scope is not None
    assert overview.media_scope.media_types == (MediaType.photo,)
    assert overview.media_scope.primary_only is True


def test_router_preserves_explicit_and_inherited_subject_origin() -> None:
    router = IntentRouter()
    explicit_fact = router.route("¿Qué le gusta a Elena?")
    assert explicit_fact.request_class is RequestClass.topic_fact
    assert explicit_fact.subject_origin is SubjectOrigin.explicit

    fact_follow_up = router.route_fact_follow_up("¿Y de comer?")
    assert fact_follow_up is not None
    assert fact_follow_up.request_class is RequestClass.fact_continuation
    assert fact_follow_up.subject_origin is SubjectOrigin.inherited

    possessive = router.route_possessive_follow_up("Háblame sobre su infancia")
    assert possessive is not None
    assert possessive.request_class is RequestClass.fact_continuation
    assert possessive.subject_origin is SubjectOrigin.inherited

    pronoun_direct = router.route_pronoun_follow_up("¿Quién es ella?")
    assert pronoun_direct is not None
    assert pronoun_direct.person_query_mode is PersonQueryMode.direct_identification
    assert pronoun_direct.subject_origin is SubjectOrigin.inherited

    pronoun_overview = router.route_pronoun_follow_up("Háblame de ese")
    assert pronoun_overview is not None
    assert pronoun_overview.person_query_mode is PersonQueryMode.overview
    assert pronoun_overview.subject_origin is SubjectOrigin.inherited

    relationship_role = router.route("¿Quién es mi marido?")
    assert relationship_role.request_class is RequestClass.relationship_role
    assert relationship_role.subject_origin is SubjectOrigin.inherited
    assert relationship_role.relationship_types == ("spouse_of",)
    assert relationship_role.relation_label == "marido"


def test_event_route_carries_approved_temporal_scope() -> None:
    route = IntentRouter().route("¿Viene María hoy?")
    assert route.intent is Intent.event_query
    assert route.request_class is RequestClass.event_upcoming
    assert route.subject_origin is SubjectOrigin.explicit
    assert route.temporal_scope == TemporalScope(
        upcoming=True,
        allowed_statuses=(EventStatus.planned, EventStatus.confirmed),
        day_qualifier=TemporalDayQualifier.today,
        timezone_name=APPROVED_EVENT_TIMEZONE,
    )
    assert route.temporal_scope.day_qualifier is TemporalDayQualifier.today

    no_qualifier = IntentRouter().route("¿Cuándo viene María?")
    assert no_qualifier.temporal_scope == APPROVED_EVENT_TEMPORAL_SCOPE


def test_relational_plan_descriptor_reaches_context_and_relevance_request() -> None:
    plan = parse_relational_plan("¿Dónde vive la hija de Carmen?")
    assert plan is not None
    route = conversation_module._relational_plan_route(plan)
    assert route.intent is Intent.fact_query
    assert route.request_class is RequestClass.related_fact
    assert route.relational_pattern == "related_fact"
    assert route.fact_types == plan.fact_types
    assert route.relationship_types == ("child_of",)
    assert route.query_relationship_types == ("parent_of",)
    assert route.relation_label == plan.role_label == "la hija"
    assert route.subject_origin is SubjectOrigin.explicit

    context = conversation_module._apply_route_descriptor(
        AnswerContext(
            intent=Intent.fact_query,
            person=PersonCandidate(id=SUBJECT, display_name="María"),
            relational_pattern="related_fact",
            related_people=[PersonCandidate(id=OTHER, display_name="Carmen")],
        ),
        route,
    )
    assert context.request_class is RequestClass.related_fact
    assert context.relational_pattern == "related_fact"
    assert context.fact_types == plan.fact_types
    assert context.relationship_types == ("child_of",)
    assert context.query_relationship_types == ("parent_of",)
    assert context.relation_label == plan.role_label
    assert context.dialogue_subject_id == SUBJECT
    assert context.claim_subject_id == SUBJECT
    assert context.subject_origin is SubjectOrigin.explicit

    request = RelevanceRequest.from_context(context)
    assert request.request_class is RequestClass.related_fact
    assert request.fact_types == plan.fact_types
    assert request.relationship_types == ("child_of",)
    assert request.query_relationship_types == ("parent_of",)
    assert request.relation_label == plan.role_label
    assert request.dialogue_subject_id == SUBJECT
    assert request.claim_subject_id == SUBJECT

    from_route = RelevanceRequest.from_route(route, claim_subject_id=SUBJECT)
    assert from_route.request_class is RequestClass.related_fact
    assert from_route.fact_types == plan.fact_types
    assert from_route.relationship_types == ("child_of",)
    assert from_route.query_relationship_types == ("parent_of",)
    assert from_route.relation_label == plan.role_label


def test_memory_activity_descriptor_reaches_context_and_relevance_request() -> None:
    plan = parse_relational_plan("¿Con quién iba Antonio a pescar?")
    assert plan is not None
    route = conversation_module._relational_plan_route(plan)
    assert route.request_class is RequestClass.memory_participant_activity
    assert route.activity == "pescar"
    assert route.relational_pattern == "memory_participant_activity"

    context = conversation_module._apply_route_descriptor(
        AnswerContext(
            intent=Intent.memory_query,
            person=PersonCandidate(id=SUBJECT, display_name="Antonio"),
            relational_pattern="memory_participant_activity",
        ),
        route,
    )
    assert context.activity == "pescar"
    assert context.request_class is RequestClass.memory_participant_activity
    assert context.dialogue_subject_id == SUBJECT
    assert context.claim_subject_id == SUBJECT
    request = RelevanceRequest.from_context(context)
    assert request.activity == "pescar"
    assert request.relational_pattern == "memory_participant_activity"
    assert request.request_class is RequestClass.memory_participant_activity


def test_relation_person_claim_subject_is_not_inferred_from_anchor() -> None:
    context = AnswerContext(
        intent=Intent.person_query,
        person=PersonCandidate(id=SUBJECT, display_name="Carmen"),
        relational_pattern="relation_person",
    )
    route = RouteResult(
        intent=Intent.person_query,
        relational_pattern="relation_person",
        request_class=RequestClass.relation_person,
        relationship_types=("child_of",),
        query_relationship_types=("parent_of",),
        subject_origin=SubjectOrigin.explicit,
    )
    applied = conversation_module._apply_route_descriptor(context, route)
    assert applied.dialogue_subject_id == SUBJECT
    assert applied.claim_subject_id is None


@pytest.mark.parametrize(
    ("text", "expected_class"),
    [
        ("¿Quién es la hija de Paco?", RequestClass.relation_person),
        (
            "¿Con quién iba Paco a pescar?",
            RequestClass.memory_participant_activity,
        ),
        ("¿Dónde vive la hija de Paco?", RequestClass.related_fact),
    ],
)
async def test_ambiguous_relational_anchor_preserves_candidate_clarification(
    text: str, expected_class: RequestClass
) -> None:
    plan = parse_relational_plan(text)
    assert plan is not None
    route = conversation_module._relational_plan_route(plan)
    assert route.request_class is expected_class

    candidates = [
        PersonCandidate(id=SUBJECT, display_name="Paco Navarro"),
        PersonCandidate(id=OTHER, display_name="Paco García"),
    ]
    anchor_resolution = Resolution(
        kind=ResolutionKind.ambiguous,
        term=plan.anchor_term,
        candidates=candidates,
    )
    context = ContextBuilder().build_from_resolution(
        anchor_resolution, Intent(plan.intent_name)
    )
    applied = conversation_module._apply_route_descriptor(
        context, route, resolution=anchor_resolution
    )

    assert applied.resolution is ResolutionKind.ambiguous
    assert applied.candidates == candidates
    # Renderer-facing relational fields stay untouched; additive descriptor
    # data still propagates for later contract/relevance consumers.
    assert applied.relational_pattern is None
    assert applied.relation_label is None
    assert applied.request_class is expected_class
    assert applied.fact_types == route.fact_types
    assert applied.relationship_types == route.relationship_types
    assert applied.query_relationship_types == route.query_relationship_types
    assert applied.activity == route.activity

    request = RelevanceRequest.from_context(applied)
    assert request.request_class is expected_class
    assert request.relational_pattern is None
    assert request.relation_label is None
    assert request.dialogue_subject_id is None
    assert request.claim_subject_id is None

    response = await DeterministicResponder().respond(applied)
    assert "¿A cuál te refieres?" in response.text
    for candidate in candidates:
        assert candidate.display_name in response.text
    assert {
        (source.entity_type, source.entity_id, source.usage_type)
        for source in response.sources
    } == {
        ("person", SUBJECT, "candidate"),
        ("person", OTHER, "candidate"),
    }


def test_media_scope_and_cited_sources_propagate_compatibly() -> None:
    router = IntentRouter()
    media_route = router.route("¿Qué fotos tienes de María?")
    media_context = conversation_module._apply_route_descriptor(
        AnswerContext(intent=media_route.intent),
        media_route,
    )
    assert media_context.request_class is RequestClass.media_metadata
    assert media_context.media_scope == MediaScope.explicit_metadata((MediaType.photo,))
    media_request = RelevanceRequest.from_route(media_route)
    assert media_request.media_scope == media_context.media_scope
    assert media_request.request_class is RequestClass.media_metadata

    cited_one = uuid.uuid4()
    cited_two = uuid.uuid4()
    check = FactContinuationCheck(
        status=FactContinuationStatus.valid,
        subject_person_id=SUBJECT,
        cited_fact_ids=(cited_one, cited_two),
        revalidated_fact_ids=(cited_one, cited_two),
    )
    route = RouteResult(
        intent=Intent.fact_query,
        request_class=RequestClass.accepted_offer_fact,
        subject_origin=SubjectOrigin.inherited,
        dialogue_subject_id=SUBJECT,
        claim_subject_id=SUBJECT,
        cited_source_ids=(cited_one, cited_two),
        revalidated_source_ids=(cited_one, cited_two),
        fact_continuation_check=check,
    )
    context = conversation_module._apply_route_descriptor(
        AnswerContext(intent=Intent.fact_query),
        route,
    )
    assert context.cited_source_ids == (cited_one, cited_two)
    assert context.revalidated_source_ids == (cited_one, cited_two)
    assert context.fact_continuation_check == check
    assert context.subject_origin is SubjectOrigin.inherited
    assert context.dialogue_subject_id == SUBJECT
    assert context.claim_subject_id == SUBJECT
    request = RelevanceRequest.from_context(context)
    assert request.cited_source_ids == (cited_one, cited_two)
    assert request.revalidated_source_ids == (cited_one, cited_two)
    assert request.fact_continuation_check == check
    assert request.subject_origin is SubjectOrigin.inherited
    assert request.dialogue_subject_id == SUBJECT


def test_descriptor_types_are_compatible_immutable_and_closed() -> None:
    legacy_route = RouteResult(intent=Intent.general_chat)
    assert legacy_route.request_class is None
    assert legacy_route.fact_types == ()
    assert legacy_route.cited_source_ids == ()
    legacy_context = AnswerContext(intent=Intent.general_chat)
    assert legacy_context.request_class is None
    assert legacy_context.semantic_only is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        legacy_route.request_class = RequestClass.media_metadata  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        legacy_context.request_class = RequestClass.media_metadata  # type: ignore[misc]

    # Invalid descriptor values fail closed.
    with pytest.raises(ValueError):
        RouteResult(intent=Intent.person_query, request_class="not-a-class")
    with pytest.raises(TypeError):
        RelevanceRequest(cited_source_ids=("not-a-uuid",))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        FactContinuationCheck(status=FactContinuationStatus.valid)
    with pytest.raises(ValueError):
        TemporalScope(upcoming=True)
    assert APPROVED_OVERVIEW_MEDIA_SCOPE.kind.value == "overview_primary_photo"
