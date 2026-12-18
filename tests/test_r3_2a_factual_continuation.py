"""R3.2a accepted-offer factual continuation evidence tests (pure, non-DB).

Importing ``ConversationService`` transitively imports ``app.core.config``,
whose module-level ``Settings()`` reads ``.env`` from the current working
directory. App imports therefore run in an empty temporary directory with
ambient ``MEMO_*`` variables removed and both restored immediately after
import. No database, service runtime, model or provider is used. Run with
``--noconftest``.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

_ORIGINAL_CWD = os.getcwd()
_ORIGINAL_MEMO_ENV = {
    key: os.environ.pop(key) for key in tuple(os.environ) if key.startswith("MEMO_")
}
_ISOLATED_IMPORT_DIR = tempfile.TemporaryDirectory(prefix="memo-r3-2a-import-")
os.chdir(_ISOLATED_IMPORT_DIR.name)
try:
    from app.domain.answer_contract import RelevanceState
    from app.domain.conversation_window import (
        ConversationWindow,
        SourceSnapshot,
        TurnSnapshot,
    )
    from app.domain.enums import FactStatus, Intent, SensitivityLevel
    from app.retrieval.context_builder import ContextBuilder
    from app.retrieval.intent_router import IntentRouter
    from app.retrieval.query_descriptor import (
        FactContinuationCheck,
        FactContinuationStatus,
        RequestClass,
        evaluate_fact_continuation,
    )
    from app.retrieval.relevance import (
        RelevanceRequest,
        classify_fact_relevance,
    )
    from app.services.conversation import ConversationService
finally:
    os.chdir(_ORIGINAL_CWD)
    os.environ.update(_ORIGINAL_MEMO_ENV)
    _ISOLATED_IMPORT_DIR.cleanup()


SUBJECT = uuid.UUID("00000000-0000-0000-0000-000000000401")
OTHER = uuid.UUID("00000000-0000-0000-0000-000000000402")
SOURCE_ID = uuid.UUID("00000000-0000-0000-0000-000000000403")


def _person(person_id: uuid.UUID, name: str) -> SimpleNamespace:
    return SimpleNamespace(id=person_id, display_name=name)


def _fact(
    fact_id: uuid.UUID,
    subject_id: uuid.UUID | None,
    *,
    status: FactStatus = FactStatus.verified,
    fact_type: str = "hobby",
) -> SimpleNamespace:
    source = SimpleNamespace(source_type="family_member", description="familia")
    return SimpleNamespace(
        id=fact_id,
        subject_person_id=subject_id,
        related_person_id=None,
        fact_type=fact_type,
        value_text="Pesca",
        place_text=None,
        status=status,
        sensitivity_level=SensitivityLevel.low,
        source_id=SOURCE_ID,
        source=source,
    )


def _window(sources: tuple[SourceSnapshot, ...]) -> ConversationWindow:
    turn = TurnSnapshot(
        message_id=uuid.uuid4(),
        speaker="assistant",
        text="¿Quieres saber más?",
        intent=Intent.fact_query.value,
        created_at=datetime.now(UTC),
        sources=sources,
    )
    return ConversationWindow(conversation_id=uuid.uuid4(), turns=(turn,))


class _FactsRepository:
    def __init__(self, facts: list[SimpleNamespace]) -> None:
        self._facts = {fact.id: fact for fact in facts}
        self.calls: list[uuid.UUID] = []

    async def get(self, fact_id: uuid.UUID):
        self.calls.append(fact_id)
        return self._facts.get(fact_id)


class _Admission:
    def __init__(self, denied_fact_ids: set[uuid.UUID] | None = None) -> None:
        self._denied = denied_fact_ids or set()

    def admit_fact(self, fact) -> bool:
        return fact is not None and fact.id not in self._denied

    def admit_person_data(self, data):
        return data


def _service(
    facts: list[SimpleNamespace],
    persons: dict[uuid.UUID, SimpleNamespace],
    *,
    denied: set[uuid.UUID] | None = None,
):
    service = object.__new__(ConversationService)
    service._router = IntentRouter()
    service._admission = _Admission(denied)
    service._facts = _FactsRepository(facts)
    service._memory_repo = None
    service._context_builder = ContextBuilder()
    authorized_calls: list[uuid.UUID | None] = []

    async def _authorized_person(person_id):
        authorized_calls.append(person_id)
        return persons.get(person_id)

    service._authorized_person = _authorized_person
    return service, authorized_calls


def test_evaluate_fact_continuation_closed_statuses() -> None:
    same_a = _fact(uuid.uuid4(), SUBJECT)
    same_b = _fact(uuid.uuid4(), SUBJECT)
    valid = evaluate_fact_continuation((same_a.id, same_b.id), [same_a, same_b])
    assert valid == FactContinuationCheck(
        status=FactContinuationStatus.valid,
        subject_person_id=SUBJECT,
        cited_fact_ids=(same_a.id, same_b.id),
        revalidated_fact_ids=(same_a.id, same_b.id),
    )

    other = _fact(uuid.uuid4(), OTHER)
    mixed = evaluate_fact_continuation((same_a.id, other.id), [same_a, other])
    assert mixed.status is FactContinuationStatus.mixed_subjects
    assert mixed.subject_person_id is None

    missing_owner = _fact(uuid.uuid4(), None)
    absent = evaluate_fact_continuation((missing_owner.id,), [missing_owner])
    assert absent.status is FactContinuationStatus.missing_ownership

    revoked = evaluate_fact_continuation(
        (same_a.id,),
        [],
        revoked_or_unauthorized_ids=(same_a.id,),
    )
    assert revoked.status is FactContinuationStatus.revoked_or_unauthorized

    incomplete = evaluate_fact_continuation(
        (same_a.id, same_b.id),
        [same_a],
        incomplete_source_ids=(same_b.id,),
    )
    assert incomplete.status is FactContinuationStatus.incomplete_sources

    no_evidence = evaluate_fact_continuation((), [])
    assert no_evidence.status is FactContinuationStatus.no_evidence


async def test_same_subject_fact_continuation_transports_valid_check() -> None:
    fact_a = _fact(uuid.uuid4(), SUBJECT)
    fact_b = _fact(uuid.uuid4(), SUBJECT)
    sources = (
        SourceSnapshot("fact", fact_a.id, "verified_fact"),
        SourceSnapshot("fact", fact_b.id, "verified_fact"),
    )
    service, authorized_calls = _service(
        [fact_a, fact_b],
        {SUBJECT: _person(SUBJECT, "Elena")},
    )
    continuation = await service._accepted_offer_continuation(
        "Cuéntame", _window(sources), ()
    )
    assert continuation is not None
    assert continuation.no_stored_data is False
    assert continuation.context is not None
    check = continuation.route.fact_continuation_check
    assert check is not None
    assert check.status is FactContinuationStatus.valid
    assert check.subject_person_id == SUBJECT
    assert continuation.route.request_class is RequestClass.accepted_offer_fact
    assert continuation.route.cited_source_ids == (fact_a.id, fact_b.id)
    assert continuation.route.revalidated_source_ids == (fact_a.id, fact_b.id)
    context = continuation.context
    assert context.fact_continuation_check == check
    assert context.dialogue_subject_id == SUBJECT
    assert context.claim_subject_id == SUBJECT
    assert context.cited_source_ids == (fact_a.id, fact_b.id)
    assert context.revalidated_source_ids == (fact_a.id, fact_b.id)
    assert len(context.facts) == 2
    # No N+1: each cited fact is reloaded once and the subject once.
    assert service._facts.calls == [fact_a.id, fact_b.id]
    assert authorized_calls == [SUBJECT]

    request = RelevanceRequest.from_context(context)
    assert request.fact_continuation_check == check
    assert all(
        classify_fact_relevance(item, request) is RelevanceState.relevant
        for item in context.facts
    )


async def test_mixed_subject_continuation_is_not_relevant_and_keeps_reply_path() -> (
    None
):
    fact_a = _fact(uuid.uuid4(), SUBJECT)
    fact_b = _fact(uuid.uuid4(), OTHER)
    sources = (
        SourceSnapshot("fact", fact_a.id, "verified_fact"),
        SourceSnapshot("fact", fact_b.id, "verified_fact"),
    )
    service, _ = _service(
        [fact_a, fact_b],
        {
            SUBJECT: _person(SUBJECT, "Elena"),
            OTHER: _person(OTHER, "Rosa"),
        },
    )
    continuation = await service._accepted_offer_continuation(
        "Sí", _window(sources), ()
    )
    assert continuation is not None
    assert continuation.no_stored_data is False
    assert continuation.context is not None
    check = continuation.route.fact_continuation_check
    assert check is not None
    assert check.status is FactContinuationStatus.mixed_subjects
    # Existing reply-context construction is unchanged: the first subject is
    # still the context person and both cited facts are present.
    assert continuation.context.person is not None
    assert continuation.context.person.id == SUBJECT
    assert len(continuation.context.facts) == 2
    assert continuation.context.fact_continuation_check == check
    assert continuation.context.dialogue_subject_id is None
    assert continuation.context.claim_subject_id is None

    request = RelevanceRequest.from_context(continuation.context)
    assert request.request_class is RequestClass.accepted_offer_fact
    assert all(
        classify_fact_relevance(item, request) is RelevanceState.indeterminate
        for item in continuation.context.facts
    )


async def test_revoked_or_unauthorized_cited_fact_is_transported() -> None:
    fact_a = _fact(uuid.uuid4(), SUBJECT)
    fact_b = _fact(uuid.uuid4(), SUBJECT)
    sources = (
        SourceSnapshot("fact", fact_a.id, "verified_fact"),
        SourceSnapshot("fact", fact_b.id, "verified_fact"),
    )
    service, _ = _service(
        [fact_a, fact_b],
        {SUBJECT: _person(SUBJECT, "Elena")},
        denied={fact_b.id},
    )
    continuation = await service._accepted_offer_continuation(
        "Cuéntame", _window(sources), ()
    )
    assert continuation is not None
    assert continuation.context is not None
    check = continuation.route.fact_continuation_check
    assert check is not None
    assert check.status is FactContinuationStatus.revoked_or_unauthorized
    assert continuation.context.fact_continuation_check == check
    assert len(continuation.context.facts) == 1
    request = RelevanceRequest.from_context(continuation.context)
    assert (
        classify_fact_relevance(continuation.context.facts[0], request)
        is RelevanceState.indeterminate
    )

    all_revoked_service, _ = _service(
        [fact_a],
        {SUBJECT: _person(SUBJECT, "Elena")},
        denied={fact_a.id},
    )
    revoked = await all_revoked_service._accepted_offer_continuation(
        "Sí",
        _window((SourceSnapshot("fact", fact_a.id, "verified_fact"),)),
        (),
    )
    assert revoked is not None
    assert revoked.no_stored_data is True
    assert revoked.context is None
    assert revoked.route.request_class is RequestClass.accepted_offer_no_data
    assert revoked.route.fact_continuation_check is not None
    assert (
        revoked.route.fact_continuation_check.status
        is FactContinuationStatus.revoked_or_unauthorized
    )
    assert revoked.route.cited_source_ids == (fact_a.id,)


async def test_missing_ownership_and_incomplete_sources_are_transported() -> None:
    ownership_missing = _fact(uuid.uuid4(), None)
    service, _ = _service([ownership_missing], {})
    continuation = await service._accepted_offer_continuation(
        "Cuéntame",
        _window((SourceSnapshot("fact", ownership_missing.id, "verified_fact"),)),
        (),
    )
    assert continuation is not None
    assert continuation.no_stored_data is True
    check = continuation.route.fact_continuation_check
    assert check is not None
    assert check.status is FactContinuationStatus.missing_ownership
    assert check.subject_person_id is None

    present = _fact(uuid.uuid4(), SUBJECT)
    missing = uuid.uuid4()
    incomplete_service, _ = _service([present], {SUBJECT: _person(SUBJECT, "Elena")})
    incomplete = await incomplete_service._accepted_offer_continuation(
        "Sí",
        _window(
            (
                SourceSnapshot("fact", present.id, "verified_fact"),
                SourceSnapshot("fact", missing, "verified_fact"),
            )
        ),
        (),
    )
    assert incomplete is not None
    assert incomplete.context is not None
    incomplete_check = incomplete.route.fact_continuation_check
    assert incomplete_check is not None
    assert incomplete_check.status is FactContinuationStatus.incomplete_sources
    assert incomplete_check.cited_fact_ids == (present.id, missing)
    assert incomplete.context.fact_continuation_check == incomplete_check


async def test_accepted_offer_without_fact_evidence_keeps_no_stored_data_path() -> None:
    service, _ = _service([], {})
    continuation = await service._accepted_offer_continuation(
        "Cuéntame", _window(()), ()
    )
    assert continuation is not None
    assert continuation.no_stored_data is True
    assert continuation.route.request_class is RequestClass.accepted_offer_no_data
    assert continuation.route.cited_source_ids == ()
    assert continuation.route.fact_continuation_check is None
