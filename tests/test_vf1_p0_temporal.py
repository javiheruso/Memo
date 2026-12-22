"""VF1-P0 closed event temporal interpretation tests (pure, non-DB).

Covers only the approved VF1-P0 expansion: explicit `hoy`, `mañana` and
`pasado mañana` relative-day qualifiers interpreted against the validated UTC
code clock and original `Event.start_at`. Explicit clock times (including
`17h30`), numeric/word/dotted dates (`22.12.26`), weekdays/months,
recurring/week/day-period cues (`cada`, `todas las`, `siempre`, adverbs),
offsets (`en una semana`, `hace una semana`, `un día de estos`, `en un rato`,
`próximamente`), `a media mañana`, contradictory, non-UTC/unknown timezone and
mismatched-day cases fail closed without corrupting the subject term; event
status, sensitivity, provenance, participants and admission are preserved.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.domain.answer_contract import (
    AnswerDecision,
    AnswerReason,
    ParticipantRole,
    RelevanceState,
)
from app.domain.enums import (
    EventStatus,
    Intent,
    SensitivityLevel,
    SourceType,
)
from app.domain.evidence_metadata import RetrievalOrigin
from app.relational.connections import ConnectionKind
from app.relational.retriever import AuthorizedScope
from app.retrieval.context_builder import AnswerContext, EventItem
from app.retrieval.entity_resolver import PersonCandidate, ResolutionKind
from app.retrieval.intent_router import IntentRouter
from app.retrieval.query_descriptor import (
    APPROVED_EVENT_TEMPORAL_SCOPE,
    APPROVED_EVENT_TIMEZONE,
    RequestClass,
    TemporalDayQualifier,
    TemporalScope,
)
from app.retrieval.relevance import (
    RelevanceRequest,
    classify_event_relevance,
    select_event_evidence,
)
from app.services.admission import EvidenceAdmission
from app.services.answer_contract_builder import (
    AnswerContractBuilder,
    AnswerContractBuildInput,
    ContractEvidenceRecord,
)

PILAR = uuid.UUID("00000000-0000-0000-0000-000000000601")
OTHER = uuid.UUID("00000000-0000-0000-0000-000000000602")
SOURCE = uuid.UUID("00000000-0000-0000-0000-000000000620")
EVENT = uuid.UUID("00000000-0000-0000-0000-000000000610")
VF1_NOW = datetime(2026, 12, 22, 7, 32, tzinfo=UTC)
NOON = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
APPROVED_STATUSES = (EventStatus.planned, EventStatus.confirmed)


def _source() -> SimpleNamespace:
    return SimpleNamespace(
        id=SOURCE,
        person_id=None,
        source_type=SourceType.calendar,
        description="calendario familiar",
    )


def _event(
    *,
    start_at: datetime,
    title: str = "Visita de Pilar",
    status: EventStatus = EventStatus.confirmed,
    sensitivity: SensitivityLevel | None = SensitivityLevel.low,
    participants: tuple[ParticipantRole, ...] | None = None,
    source_id: uuid.UUID | None = SOURCE,
    entity_id: uuid.UUID = EVENT,
) -> tuple[EventItem, ContractEvidenceRecord]:
    source = _source() if source_id is not None else None
    if participants is None:
        participants = (ParticipantRole(PILAR, "participant"),)
    record = SimpleNamespace(
        id=entity_id,
        title=title,
        start_at=start_at,
        status=status,
        sensitivity_level=sensitivity,
        source_id=source_id,
        source=source,
        people=[
            SimpleNamespace(person_id=participant.person_id, role=participant.role)
            for participant in participants
        ],
    )
    item = EventItem(
        entity_id=entity_id,
        title=title,
        start_at=start_at,
        status=status,
        participants=participants,
        source_id=source_id,
        source_type=(str(source.source_type.value) if source is not None else None),
        source_label=source.description if source is not None else None,
        sensitivity_level=sensitivity,
        retrieval_origin=RetrievalOrigin.structured,
    )
    return item, ContractEvidenceRecord(item=item, record=record)


def _request(
    scope: TemporalScope,
    *,
    now: datetime | None = NOON,
) -> RelevanceRequest:
    return RelevanceRequest(
        intent=Intent.event_query,
        request_class=RequestClass.event_upcoming,
        temporal_scope=scope,
        dialogue_subject_id=PILAR,
        claim_subject_id=PILAR,
        now=now,
    )


def _scope(
    qualifier: TemporalDayQualifier | None,
    *,
    timezone_name: str | None = APPROVED_EVENT_TIMEZONE,
) -> TemporalScope:
    return TemporalScope(
        upcoming=True,
        allowed_statuses=APPROVED_STATUSES,
        day_qualifier=qualifier,
        timezone_name=timezone_name,
    )


def _admission() -> EvidenceAdmission:
    scope = AuthorizedScope(
        allowed_kinds=frozenset(ConnectionKind),
        allowed_relationship_types=frozenset({"friend_of"}),
        allowed_roles=frozenset({"participant"}),
        authorized_person_ids=frozenset({PILAR}),
    )
    return EvidenceAdmission(scope)


def _contract_context(
    scope: TemporalScope,
    item: EventItem,
    *,
    now: datetime = NOON,
) -> AnswerContext:
    return AnswerContext(
        intent=Intent.event_query,
        term="Pilar",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(PILAR, "Pilar"),
        request_class=RequestClass.event_upcoming,
        temporal_scope=scope,
        dialogue_subject_id=PILAR,
        claim_subject_id=PILAR,
        events=[item],
        now=now,
    )


def _build_contract(
    context: AnswerContext,
    record: ContractEvidenceRecord,
):
    return AnswerContractBuilder().build(
        AnswerContractBuildInput(
            context=context,
            admission=_admission(),
            evidence=(record,),
            people=(SimpleNamespace(id=PILAR, display_name="Pilar"),),
        )
    )


def test_event_relative_day_routes_use_closed_temporal_scope() -> None:
    router = IntentRouter()
    cases = {
        "¿Viene Pilar hoy?": TemporalDayQualifier.today,
        "¿Viene Pilar mañana?": TemporalDayQualifier.tomorrow,
        "¿Viene Pilar pasado mañana?": TemporalDayQualifier.day_after_tomorrow,
        "¿Viene Pilar por la mañana?": TemporalDayQualifier.unsupported,
        "¿Viene Pilar mañana por la mañana?": TemporalDayQualifier.ambiguous,
        "¿Viene Pilar el domingo?": TemporalDayQualifier.unsupported,
        "¿Viene Pilar esta semana?": TemporalDayQualifier.unsupported,
        "¿Viene Pilar hoy o mañana?": TemporalDayQualifier.ambiguous,
        "¿Viene Pilar mañana y pasado mañana?": TemporalDayQualifier.ambiguous,
    }
    for message, expected in cases.items():
        route = router.route(message)
        assert route.intent is Intent.event_query
        assert route.term == "Pilar"
        assert route.temporal_scope is not None
        assert route.temporal_scope.day_qualifier is expected
        assert route.temporal_scope.timezone_name == APPROVED_EVENT_TIMEZONE

    no_qualifier = router.route("¿Cuándo viene Pilar?")
    assert no_qualifier.intent is Intent.event_query
    assert no_qualifier.term == "Pilar"
    assert no_qualifier.temporal_scope == APPROVED_EVENT_TEMPORAL_SCOPE


def test_vf1_p0_original_tomorrow_does_not_substitute_later_event() -> None:
    route = IntentRouter().route("¿Viene Pilar mañana?")
    assert route.temporal_scope is not None
    assert route.temporal_scope.day_qualifier is TemporalDayQualifier.tomorrow

    later, later_record = _event(
        start_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC),
        title="Visita de Pilar el sábado",
    )
    request = _request(route.temporal_scope, now=VF1_NOW)
    assert classify_event_relevance(later, request) is RelevanceState.irrelevant
    assert select_event_evidence((later,), request, now=VF1_NOW) == ()

    contract = _build_contract(
        _contract_context(route.temporal_scope, later, now=VF1_NOW),
        later_record,
    )
    assert contract.decision is AnswerDecision.abstain
    assert contract.reason is AnswerReason.no_data
    assert contract.units == ()
    assert contract.source_refs == ()


def test_event_today_tomorrow_day_after_and_later_event_boundaries() -> None:
    events = {
        "today_past": _event(start_at=datetime(2026, 12, 22, 8, 0, tzinfo=UTC)),
        "today_future": _event(start_at=datetime(2026, 12, 22, 18, 0, tzinfo=UTC)),
        "tomorrow_start": _event(start_at=datetime(2026, 12, 23, 0, 0, tzinfo=UTC)),
        "day_after_end": _event(
            start_at=datetime(2026, 12, 24, 23, 59, 59, tzinfo=UTC)
        ),
        "later": _event(start_at=datetime(2026, 12, 26, 12, 0, tzinfo=UTC)),
    }
    today = _request(_scope(TemporalDayQualifier.today))
    tomorrow = _request(_scope(TemporalDayQualifier.tomorrow))
    day_after = _request(_scope(TemporalDayQualifier.day_after_tomorrow))

    assert (
        classify_event_relevance(events["today_past"][0], today)
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(events["today_future"][0], today)
        is RelevanceState.relevant
    )
    assert (
        classify_event_relevance(events["tomorrow_start"][0], today)
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(events["tomorrow_start"][0], tomorrow)
        is RelevanceState.relevant
    )
    assert (
        classify_event_relevance(events["day_after_end"][0], tomorrow)
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(events["day_after_end"][0], day_after)
        is RelevanceState.relevant
    )
    assert (
        classify_event_relevance(events["later"][0], tomorrow)
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(events["later"][0], day_after)
        is RelevanceState.irrelevant
    )

    selected = select_event_evidence(
        tuple(item for item, _ in events.values()),
        tomorrow,
        now=NOON,
    )
    assert [item.entity_id for item in selected] == [
        events["tomorrow_start"][0].entity_id
    ]


def test_event_relative_day_midnight_and_dst_calendar_boundaries() -> None:
    near_midnight = datetime(2026, 12, 22, 23, 59, 59, tzinfo=UTC)
    still_today, _ = _event(
        start_at=datetime(2026, 12, 22, 23, 59, 59, 500000, tzinfo=UTC)
    )
    next_day, _ = _event(start_at=datetime(2026, 12, 23, 0, 0, tzinfo=UTC))
    day_after, _ = _event(start_at=datetime(2026, 12, 24, 0, 0, tzinfo=UTC))
    today = _request(_scope(TemporalDayQualifier.today), now=near_midnight)
    tomorrow = _request(_scope(TemporalDayQualifier.tomorrow), now=near_midnight)
    day_after_request = _request(
        _scope(TemporalDayQualifier.day_after_tomorrow), now=near_midnight
    )
    assert classify_event_relevance(still_today, today) is RelevanceState.relevant
    assert classify_event_relevance(next_day, today) is RelevanceState.irrelevant
    assert classify_event_relevance(next_day, tomorrow) is RelevanceState.relevant
    assert classify_event_relevance(day_after, tomorrow) is RelevanceState.irrelevant
    assert (
        classify_event_relevance(day_after, day_after_request)
        is RelevanceState.relevant
    )

    # UTC calendar-day windows are unaffected by a DST-transition date and by
    # non-UTC/unknown timezones, which fail closed instead of shifting days.
    dst_now = datetime(2026, 3, 29, 0, 30, tzinfo=UTC)
    dst_event, _ = _event(start_at=datetime(2026, 3, 30, 23, 59, tzinfo=UTC))
    dst_request = _request(_scope(TemporalDayQualifier.tomorrow), now=dst_now)
    assert classify_event_relevance(dst_event, dst_request) is RelevanceState.relevant

    unknown_tz = _request(_scope(TemporalDayQualifier.tomorrow, timezone_name=None))
    non_utc_tz = _request(
        _scope(TemporalDayQualifier.tomorrow, timezone_name="Europe/Madrid")
    )
    non_utc_now = _request(
        _scope(TemporalDayQualifier.tomorrow),
        now=datetime(2026, 12, 22, 12, 0, tzinfo=timezone(timedelta(hours=2))),
    )
    naive_now = _request(
        _scope(TemporalDayQualifier.tomorrow), now=NOON.replace(tzinfo=None)
    )
    assert (
        classify_event_relevance(next_day, unknown_tz) is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(next_day, non_utc_tz) is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(next_day, non_utc_now) is RelevanceState.indeterminate
    )
    assert classify_event_relevance(next_day, naive_now) is RelevanceState.indeterminate


def test_event_ambiguous_unsupported_and_unknown_timezone_fail_closed() -> None:
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for scope in (
        _scope(TemporalDayQualifier.ambiguous),
        _scope(TemporalDayQualifier.unsupported),
        _scope(TemporalDayQualifier.unknown_timezone),
        _scope(TemporalDayQualifier.tomorrow, timezone_name=None),
    ):
        assert (
            classify_event_relevance(event, _request(scope))
            is RelevanceState.indeterminate
        )

    router = IntentRouter()
    for message in (
        "¿Viene Pilar hoy o mañana?",
        "¿Viene Pilar por la mañana?",
        "¿Viene Pilar el domingo?",
        "¿Viene Pilar esta semana?",
    ):
        route = router.route(message)
        scope = route.temporal_scope
        assert scope is not None
        assert scope.day_qualifier not in (
            TemporalDayQualifier.today,
            TemporalDayQualifier.tomorrow,
            TemporalDayQualifier.day_after_tomorrow,
        )
        assert (
            classify_event_relevance(event, _request(scope))
            is RelevanceState.indeterminate
        )


def test_event_time_of_day_variants_fail_closed_and_do_not_mean_tomorrow() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar por la mañana?",
        "¿Viene Pilar de la mañana?",
        "¿Viene Pilar en la mañana?",
        "¿Viene Pilar a la mañana?",
        "¿Viene Pilar por la tarde?",
        "¿Viene Pilar de la tarde?",
        "¿Viene Pilar en la tarde?",
        "¿Viene Pilar de la noche?",
        "¿Viene Pilar por la noche?",
        "¿Viene Pilar tarde?",
        "¿Viene Pilar noche?",
        "¿Viene Pilar esta mañana?",
        "¿Viene Pilar esta tarde?",
        "¿Viene Pilar esta noche?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message

    tomorrow = router.route("¿Viene Pilar mañana?")
    assert tomorrow.temporal_scope is not None
    assert tomorrow.temporal_scope.day_qualifier is TemporalDayQualifier.tomorrow
    for message in (
        "¿Viene Pilar mañana por la mañana?",
        "¿Viene Pilar mañana por la tarde?",
        "¿Viene Pilar mañana de la noche?",
    ):
        route = router.route(message)
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.ambiguous, (
            message
        )


def test_event_word_form_dates_and_month_forms_fail_closed() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar el veintidós de diciembre?",
        "¿Viene Pilar el veintidós?",
        "¿Viene Pilar el primero de enero?",
        "¿Viene Pilar en diciembre?",
        "¿Viene Pilar en mayo?",
        "¿Viene Pilar este marzo?",
        "¿Viene Pilar diciembre?",
        "¿Viene Pilar en 2027?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_clock_times_fail_closed_and_do_not_corrupt_subject() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar a las 17:00?",
        "¿Viene Pilar a las 5?",
        "¿Viene Pilar 17:00?",
        "¿Viene Pilar a las doce?",
        "¿Viene Pilar a las doce y media?",
        "¿Viene Pilar las doce?",
        "¿Viene Pilar a las cinco?",
        "¿Viene Pilar a la una?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message

    for message in (
        "¿Viene Pilar mañana a las 17:00?",
        "¿Viene Pilar hoy a las doce?",
    ):
        route = router.route(message)
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.ambiguous, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_numeric_and_bare_day_word_dates_fail_closed() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar el 22?",
        "¿Viene Pilar el día 22?",
        "¿Viene Pilar el día veintidós?",
        "¿Viene Pilar veintidós?",
        "¿Viene Pilar el 22 de diciembre?",
        "¿Viene Pilar 22 de diciembre?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_recurring_week_and_day_period_cues_fail_closed() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar los fines de semana?",
        "¿Viene Pilar todos los días?",
        "¿Viene Pilar entre semana?",
        "¿Viene Pilar cada día?",
        "¿Viene Pilar a primera hora?",
        "¿Viene Pilar de día?",
        "¿Viene Pilar dentro de dos días?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_final_audit_recurring_periodic_forms_fail_closed() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar cada semana?",
        "¿Viene Pilar cada mes?",
        "¿Viene Pilar cada año?",
        "¿Viene Pilar cada tarde?",
        "¿Viene Pilar cada mañana?",
        "¿Viene Pilar cada noche?",
        "¿Viene Pilar todas las semanas?",
        "¿Viene Pilar todos los meses?",
        "¿Viene Pilar todos los años?",
        "¿Viene Pilar todas las tardes?",
        "¿Viene Pilar todas las mañanas?",
        "¿Viene Pilar todas las noches?",
        "¿Viene Pilar el fin de semana?",
        "¿Viene Pilar siempre?",
        "¿Viene Pilar semanalmente?",
        "¿Viene Pilar diariamente?",
        "¿Viene Pilar mensualmente?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_final_audit_offsets_clock_and_dotted_date_fail_closed() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar en una semana?",
        "¿Viene Pilar hace una semana?",
        "¿Viene Pilar un día de estos?",
        "¿Viene Pilar en un rato?",
        "¿Viene Pilar próximamente?",
        "¿Viene Pilar a las 17h30?",
        "¿Viene Pilar 17h30?",
        "¿Viene Pilar el 22.12.26?",
        "¿Viene Pilar 22.12.26?",
        "¿Viene Pilar a media mañana?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert route.temporal_scope.day_qualifier is not TemporalDayQualifier.tomorrow
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message

    for message in (
        "¿Viene Pilar mañana a las 17h30?",
        "¿Viene Pilar hoy 17h30?",
        "¿Viene Pilar pasado mañana a las 17h30?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.ambiguous, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_weekdays_and_day_weekday_contradictions_fail_closed() -> None:
    router = IntentRouter()
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    for message in (
        "¿Viene Pilar lunes?",
        "¿Viene Pilar el lunes?",
        "¿Viene Pilar este domingo?",
        "¿Viene Pilar el próximo lunes?",
        "¿Viene Pilar domingo?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.unsupported, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message

    for message in (
        "¿Viene Pilar mañana lunes?",
        "¿Viene Pilar hoy domingo?",
        "¿Viene Pilar pasado mañana martes?",
    ):
        route = router.route(message)
        assert route.intent is Intent.event_query, message
        assert route.term == "Pilar", message
        assert route.temporal_scope is not None, message
        assert route.temporal_scope.day_qualifier is TemporalDayQualifier.ambiguous, (
            message
        )
        assert (
            classify_event_relevance(event, _request(route.temporal_scope))
            is RelevanceState.indeterminate
        ), message


def test_event_timezone_and_clock_fail_closed_without_day_qualifier() -> None:
    event, _ = _event(start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC))
    base_scope = TemporalScope(upcoming=True, allowed_statuses=APPROVED_STATUSES)
    assert base_scope.day_qualifier is None
    assert base_scope.timezone_name == APPROVED_EVENT_TIMEZONE
    assert (
        classify_event_relevance(event, _request(base_scope)) is RelevanceState.relevant
    )

    non_utc_scope = TemporalScope(
        upcoming=True,
        allowed_statuses=APPROVED_STATUSES,
        timezone_name="Europe/Madrid",
    )
    unknown_scope = TemporalScope(
        upcoming=True,
        allowed_statuses=APPROVED_STATUSES,
        timezone_name=None,
    )
    assert non_utc_scope.day_qualifier is None
    assert unknown_scope.day_qualifier is None
    assert (
        classify_event_relevance(event, _request(non_utc_scope))
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(event, _request(unknown_scope))
        is RelevanceState.indeterminate
    )

    non_utc_now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    naive_now = NOON.replace(tzinfo=None)
    assert (
        classify_event_relevance(
            event, _request(APPROVED_EVENT_TEMPORAL_SCOPE, now=non_utc_now)
        )
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(
            event, _request(APPROVED_EVENT_TEMPORAL_SCOPE, now=naive_now)
        )
        is RelevanceState.indeterminate
    )
    non_utc_event, _ = _event(
        start_at=datetime(2026, 12, 23, 10, 0, tzinfo=timezone(timedelta(hours=2)))
    )
    assert (
        classify_event_relevance(non_utc_event, _request(base_scope))
        is RelevanceState.indeterminate
    )


def test_event_temporal_match_preserves_status_sensitivity_provenance() -> None:
    request = _request(_scope(TemporalDayQualifier.tomorrow))
    start = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    assert (
        classify_event_relevance(_event(start_at=start)[0], request)
        is RelevanceState.relevant
    )
    for status in (EventStatus.cancelled, EventStatus.completed):
        assert (
            classify_event_relevance(_event(start_at=start, status=status)[0], request)
            is RelevanceState.irrelevant
        )
    assert (
        classify_event_relevance(
            _event(start_at=start, sensitivity=SensitivityLevel.high)[0], request
        )
        is RelevanceState.irrelevant
    )
    assert (
        classify_event_relevance(_event(start_at=start, sensitivity=None)[0], request)
        is RelevanceState.indeterminate
    )
    assert (
        classify_event_relevance(_event(start_at=start, source_id=None)[0], request)
        is RelevanceState.indeterminate
    )
    foreign_event, _ = _event(
        start_at=start,
        participants=(ParticipantRole(OTHER, "participant"),),
    )
    assert classify_event_relevance(foreign_event, request) is RelevanceState.irrelevant


def test_event_admission_rejects_revoked_unauthorized_and_cancelled_rows() -> None:
    admission = _admission()
    source_id = SOURCE

    def row(**overrides: Any) -> SimpleNamespace:
        values = {
            "status": EventStatus.confirmed,
            "sensitivity_level": SensitivityLevel.low,
            "source_id": source_id,
            "source": SimpleNamespace(id=source_id, person_id=None),
            "people": [SimpleNamespace(person_id=PILAR, role="participant")],
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    assert admission.admit_event(row()) is True
    # Revoked/unclassified sensitivity and unauthorized participants fail.
    assert admission.admit_event(row(sensitivity_level=None)) is False
    assert admission.admit_event(row(sensitivity_level=SensitivityLevel.high)) is False
    assert (
        admission.admit_event(
            row(people=[SimpleNamespace(person_id=OTHER, role="participant")])
        )
        is False
    )
    assert admission.admit_event(row(status=EventStatus.cancelled)) is False
    assert (
        admission.admit_event(
            row(source=SimpleNamespace(id=source_id, person_id=OTHER))
        )
        is False
    )


def test_event_title_mismatch_validates_original_start_at() -> None:
    tomorrow = _request(_scope(TemporalDayQualifier.tomorrow))
    title_says_saturday, _ = _event(
        start_at=datetime(2026, 12, 23, 10, 0, tzinfo=UTC),
        title="Visita de Pilar el sábado",
    )
    title_says_tomorrow, _ = _event(
        start_at=datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
        title="Visita de Pilar mañana",
    )
    assert (
        classify_event_relevance(title_says_saturday, tomorrow)
        is RelevanceState.relevant
    )
    assert (
        classify_event_relevance(title_says_tomorrow, tomorrow)
        is RelevanceState.irrelevant
    )


def test_temporal_scope_closed_validation() -> None:
    with pytest.raises(ValueError, match="upcoming"):
        TemporalScope(
            upcoming=False,
            day_qualifier=TemporalDayQualifier.today,
        )
    with pytest.raises(ValueError):
        TemporalScope(upcoming=True)
    with pytest.raises(ValueError, match="timezone_name"):
        TemporalScope(
            upcoming=True,
            allowed_statuses=APPROVED_STATUSES,
            day_qualifier=TemporalDayQualifier.today,
            timezone_name=" ",
        )
    with pytest.raises(ValueError):
        TemporalScope(
            upcoming=True,
            allowed_statuses=APPROVED_STATUSES,
            day_qualifier="not-a-qualifier",  # type: ignore[arg-type]
        )
