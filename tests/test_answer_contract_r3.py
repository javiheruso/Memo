"""R3.1 isolated AnswerContract core invariant tests.

These tests exercise only the pure domain types in
``app.domain.answer_contract``. They do not open a database, start services,
read ``.env``, call providers/models, or touch ambient integrations. Run with
``--noconftest`` to avoid the integration test harness's app/database imports.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest

from app.domain.answer_contract import (
    ALLOWED_REASONS_BY_DECISION,
    DECISION_PRECEDENCE,
    AbstainCopyVariant,
    AnswerContract,
    AnswerContractError,
    AnswerDecision,
    AnswerReason,
    ClarificationCandidate,
    ClarificationCopyVariant,
    ContinuityPolicy,
    ContractCopyInputs,
    ContractDependency,
    ContractSourceRef,
    DependencyCategory,
    EventDisplay,
    EventOwnership,
    EvidenceKind,
    EvidenceOrigin,
    EvidenceUnit,
    ExpressionMode,
    FactDisplay,
    FactOwnership,
    FollowUpTopic,
    MediaDisplay,
    MediaOwnership,
    MediaParticipant,
    MemoryDisplay,
    MemoryOwnership,
    ParticipantRole,
    PersonDisplay,
    Provenance,
    QueryCopyClass,
    RelationshipDisplay,
    RelationshipLabelCode,
    RelationshipOwnership,
    RelationshipRoleCode,
    RelevanceAudit,
    RelevanceState,
    SensitiveCopyVariant,
    SensitivityOutcome,
    SocialCopyVariant,
    UnitSensitivity,
    UntrustedClarificationCopy,
    UntrustedCopyText,
    VerifiedSubject,
    derive_dependencies,
    select_decision,
)
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    FactStatus,
    MediaType,
    MemoryStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
SUBJECT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
THIRD_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")
FACT_ID = uuid.UUID("00000000-0000-0000-0000-000000000010")
REL_ID = uuid.UUID("00000000-0000-0000-0000-000000000011")
MEMORY_ID = uuid.UUID("00000000-0000-0000-0000-000000000012")
EVENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000013")
MEDIA_ID = uuid.UUID("00000000-0000-0000-0000-000000000014")
SOURCE_ID = uuid.UUID("00000000-0000-0000-0000-000000000020")
SECOND_SOURCE_ID = uuid.UUID("00000000-0000-0000-0000-000000000021")
CARMEN_ID = uuid.UUID("00000000-0000-0000-0000-000000000030")
MARIA_ID = uuid.UUID("00000000-0000-0000-0000-000000000031")


def _subject(person_id: uuid.UUID = SUBJECT_ID, name: str = "Elena") -> VerifiedSubject:
    return VerifiedSubject(person_id=person_id, display_name=name)


def _sensitivity(
    level: SensitivityLevel = SensitivityLevel.low, admitted: bool = True
) -> UnitSensitivity:
    return UnitSensitivity(level=level, admitted=admitted)


def _provenance(
    source_id: uuid.UUID | None = SOURCE_ID,
    source_type: SourceType | None = SourceType.family_member,
    label: str | None = "family",
) -> Provenance:
    return Provenance(source_id=source_id, source_type=source_type, label=label)


def make_fact_unit(**overrides: Any) -> EvidenceUnit:
    values: dict[str, Any] = {
        "kind": EvidenceKind.fact,
        "entity_id": FACT_ID,
        "claim_subject_id": SUBJECT_ID,
        "claim_text": "Le gusta la música",
        "epistemic": EpistemicKind.verified_fact,
        "status": FactStatus.verified,
        "provenance": _provenance(),
        "ownership": FactOwnership(subject_person_id=SUBJECT_ID),
        "relevance": RelevanceState.relevant,
        "sensitivity": _sensitivity(),
        "authorized": True,
        "admitted": True,
        "origin": EvidenceOrigin.stored_record,
    }
    values.update(overrides)
    return EvidenceUnit(**values)


def make_memory_unit(**overrides: Any) -> EvidenceUnit:
    values: dict[str, Any] = {
        "kind": EvidenceKind.memory,
        "entity_id": MEMORY_ID,
        "claim_subject_id": SUBJECT_ID,
        "claim_text": "Recuerdo de pesca con su hijo",
        "epistemic": EpistemicKind.memory,
        "status": MemoryStatus.consolidated,
        "provenance": _provenance(),
        "ownership": MemoryOwnership(
            participants=(
                ParticipantRole(SUBJECT_ID, "resident"),
                ParticipantRole(OTHER_ID, "son"),
            )
        ),
        "relevance": RelevanceState.relevant,
        "sensitivity": _sensitivity(),
        "authorized": True,
        "admitted": True,
        "origin": EvidenceOrigin.stored_record,
    }
    values.update(overrides)
    return EvidenceUnit(**values)


def make_relationship_unit(**overrides: Any) -> EvidenceUnit:
    values: dict[str, Any] = {
        "kind": EvidenceKind.relationship,
        "entity_id": REL_ID,
        "claim_subject_id": SUBJECT_ID,
        "claim_text": "Es madre de Rosa",
        "epistemic": EpistemicKind.verified_fact,
        "status": RelationshipStatus.verified,
        "provenance": _provenance(),
        "ownership": RelationshipOwnership(
            person_a_id=SUBJECT_ID,
            person_b_id=OTHER_ID,
            relationship_type=RelationshipType.parent_of,
            oriented_from_person_id=SUBJECT_ID,
            oriented_to_person_id=OTHER_ID,
        ),
        "relevance": RelevanceState.relevant,
        "sensitivity": _sensitivity(),
        "authorized": True,
        "admitted": True,
        "origin": EvidenceOrigin.stored_record,
    }
    values.update(overrides)
    return EvidenceUnit(**values)


def make_event_unit(**overrides: Any) -> EvidenceUnit:
    values: dict[str, Any] = {
        "kind": EvidenceKind.event,
        "entity_id": EVENT_ID,
        "claim_subject_id": SUBJECT_ID,
        "claim_text": "Visita planificada al médico",
        "epistemic": EpistemicKind.verified_fact,
        "status": EventStatus.planned,
        "provenance": _provenance(source_id=None, source_type=None, label=None),
        "ownership": EventOwnership(
            participants=(
                ParticipantRole(SUBJECT_ID, "participant"),
                ParticipantRole(OTHER_ID, "companion"),
            )
        ),
        "relevance": RelevanceState.relevant,
        "sensitivity": _sensitivity(),
        "authorized": True,
        "admitted": True,
        "origin": EvidenceOrigin.stored_record,
    }
    values.update(overrides)
    return EvidenceUnit(**values)


def make_media_unit(**overrides: Any) -> EvidenceUnit:
    values: dict[str, Any] = {
        "kind": EvidenceKind.media,
        "entity_id": MEDIA_ID,
        "claim_subject_id": SUBJECT_ID,
        "claim_text": "Foto de familia de 1990",
        "epistemic": EpistemicKind.verified_fact,
        "status": None,
        "provenance": _provenance(source_id=None, source_type=None, label=None),
        "ownership": MediaOwnership(
            participants=(
                MediaParticipant(SUBJECT_ID, is_primary=True),
                MediaParticipant(OTHER_ID, is_primary=False),
            )
        ),
        "relevance": RelevanceState.relevant,
        "sensitivity": _sensitivity(),
        "authorized": True,
        "admitted": True,
        "origin": EvidenceOrigin.stored_record,
    }
    values.update(overrides)
    return EvidenceUnit(**values)


def make_relation_unit(
    *, dialogue_subject_id: uuid.UUID = CARMEN_ID, **overrides: Any
) -> EvidenceUnit:
    """Relationship Maria --child_of--> Carmen (Carmen is the dialogue anchor)."""

    if dialogue_subject_id == CARMEN_ID:
        ownership = RelationshipOwnership(
            person_a_id=CARMEN_ID,
            person_b_id=MARIA_ID,
            relationship_type=RelationshipType.parent_of,
            oriented_from_person_id=MARIA_ID,
            oriented_to_person_id=CARMEN_ID,
        )
        claim_subject_id = MARIA_ID
        claim_text = "María es la hija de Carmen"
    else:
        ownership = RelationshipOwnership(
            person_a_id=CARMEN_ID,
            person_b_id=MARIA_ID,
            relationship_type=RelationshipType.parent_of,
            oriented_from_person_id=CARMEN_ID,
            oriented_to_person_id=MARIA_ID,
        )
        claim_subject_id = CARMEN_ID
        claim_text = "Carmen es la madre de María"
    values: dict[str, Any] = {
        "kind": EvidenceKind.relationship,
        "entity_id": REL_ID,
        "claim_subject_id": claim_subject_id,
        "claim_text": claim_text,
        "epistemic": EpistemicKind.verified_fact,
        "status": RelationshipStatus.verified,
        "provenance": _provenance(),
        "ownership": ownership,
        "relevance": RelevanceState.relevant,
        "sensitivity": _sensitivity(),
        "authorized": True,
        "admitted": True,
        "origin": EvidenceOrigin.stored_record,
    }
    values.update(overrides)
    return EvidenceUnit(**values)


def make_record_level_memory_unit() -> EvidenceUnit:
    unit = make_memory_unit(
        claim_subject_id=None,
        claim_text="Carmen y Antonio iban a pescar.",
        ownership=MemoryOwnership(
            participants=(
                ParticipantRole(CARMEN_ID, "friend"),
                ParticipantRole(SUBJECT_ID, "friend"),
            )
        ),
    )
    return unit


def make_grounded_contract(**overrides: Any) -> AnswerContract:
    dialogue_subject = overrides.get("dialogue_subject", _subject())
    unit = overrides.get("unit", make_fact_unit())
    values: dict[str, Any] = {
        "decision": AnswerDecision.grounded,
        "reason": AnswerReason.grounded_fact,
        "dialogue_subject": dialogue_subject,
        "units": (unit,),
        "dependencies": derive_dependencies(
            dialogue_subject=dialogue_subject, units=(unit,)
        ),
        "now": NOW,
    }
    overrides = dict(overrides)
    overrides.pop("unit", None)
    values.update(overrides)
    return AnswerContract(**values)


def _assert_deep_immutable(value: Any, seen: set[int] | None = None) -> None:
    if seen is None:
        seen = set()
    if isinstance(value, (list, dict, set, bytearray)):
        pytest.fail(f"mutable collection reachable: {type(value)!r}")
    if isinstance(value, Mapping) and not isinstance(value, type):
        pytest.fail(f"mapping reachable: {type(value)!r}")
    object_id = id(value)
    if object_id in seen:
        return
    seen.add(object_id)
    if isinstance(value, tuple):
        for item in value:
            _assert_deep_immutable(item, seen)
        return
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        params = value.__dataclass_params__
        if not params.frozen:
            raise AssertionError(f"unfrozen dataclass reachable: {type(value)!r}")
        if getattr(type(value), "__slots__", None) is None:
            raise AssertionError(f"dataclass without slots: {type(value)!r}")
        for field in dataclasses.fields(value):
            _assert_deep_immutable(getattr(value, field.name), seen)


# --- Valid closed decisions -------------------------------------------------


def test_valid_grounded_decision_and_derived_sources() -> None:
    contract = make_grounded_contract()

    assert contract.decision is AnswerDecision.grounded
    assert contract.reason is AnswerReason.grounded_fact
    assert contract.dialogue_subject == _subject()
    assert contract.subject == _subject()
    assert contract.units == (make_fact_unit(),)
    assert contract.candidates == ()
    assert contract.source_refs == (
        ContractSourceRef("person", SUBJECT_ID, "subject"),
        ContractSourceRef("fact", FACT_ID, "verified_fact"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )
    assert contract.expression_allowed == (ExpressionMode.deterministic,)
    assert contract.now == NOW
    _assert_deep_immutable(contract)


def test_valid_grounded_person_without_units_and_orientation_clock() -> None:
    person_contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_person,
        dialogue_subject=_subject(),
        dependencies=(ContractDependency("person", SUBJECT_ID, "subject"),),
        now=NOW,
    )
    assert person_contract.units == ()
    assert person_contract.source_refs == (
        ContractSourceRef("person", SUBJECT_ID, "subject"),
    )

    clock_contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_clock,
        now=NOW,
    )
    assert clock_contract.units == ()
    assert clock_contract.dialogue_subject is None
    assert clock_contract.subject is None
    assert clock_contract.dependencies == ()
    assert clock_contract.source_refs == ()


def test_valid_abstain_decision_has_typed_reason_and_no_claims() -> None:
    contract = AnswerContract(
        decision=AnswerDecision.abstain,
        reason=AnswerReason.no_data,
        now=NOW,
    )
    assert contract.units == ()
    assert contract.candidates == ()
    assert contract.source_refs == ()
    assert contract.dependencies == ()

    for reason in (
        AnswerReason.unauthorized_access,
        AnswerReason.unavailable_access,
        AnswerReason.revoked_dependency,
        AnswerReason.irrelevant_evidence,
        AnswerReason.indeterminate_relevance,
        AnswerReason.unverified_ownership,
        AnswerReason.unsupported_answer_class,
        AnswerReason.not_found,
    ):
        contract = AnswerContract(
            decision=AnswerDecision.abstain, reason=reason, now=NOW
        )
        assert contract.reason is reason
        assert contract.units == ()
        assert contract.source_refs == ()


def test_valid_clarify_decision_carries_only_validated_candidates() -> None:
    candidates = (
        ClarificationCandidate(SUBJECT_ID, "Elena García"),
        ClarificationCandidate(OTHER_ID, "Elena López"),
    )
    contract = AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.ambiguous_person,
        candidates=candidates,
        dependencies=derive_dependencies(candidates=candidates),
        now=NOW,
    )
    assert contract.dialogue_subject is None
    assert contract.units == ()
    assert contract.source_refs == (
        ContractSourceRef("person", SUBJECT_ID, "candidate"),
        ContractSourceRef("person", OTHER_ID, "candidate"),
    )

    missing_subject = AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.missing_subject,
        now=NOW,
    )
    assert missing_subject.candidates == ()
    assert missing_subject.source_refs == ()


def test_valid_social_decision_has_no_personal_sources() -> None:
    for reason in (
        AnswerReason.greeting,
        AnswerReason.thanks,
        AnswerReason.farewell,
        AnswerReason.acknowledgement,
        AnswerReason.general_chat,
        AnswerReason.no_stored_data_social,
    ):
        contract = AnswerContract(
            decision=AnswerDecision.social,
            reason=reason,
            sensitivity=SensitivityOutcome(blocked_topics=("muerte",)),
            now=NOW,
        )
        assert contract.units == ()
        assert contract.dialogue_subject is None
        assert contract.source_refs == ()
        assert contract.dependencies == ()


def test_valid_sensitive_decision_preserves_topic_state_without_claims() -> None:
    contract = AnswerContract(
        decision=AnswerDecision.sensitive,
        reason=AnswerReason.sensitive_topic_requested,
        sensitivity=SensitivityOutcome(
            requested_topic="la muerte de Antonio",
            redirect_topic="costura",
            blocked_topics=("enfermedad",),
            withheld_count=2,
        ),
        now=NOW,
    )
    assert contract.units == ()
    assert contract.dialogue_subject is None
    assert contract.source_refs == ()
    assert contract.dependencies == ()
    assert contract.sensitivity.requested_topic == "la muerte de Antonio"
    assert contract.sensitivity.redirect_topic == "costura"
    assert contract.sensitivity.blocked_topics == ("enfermedad",)


@pytest.mark.parametrize(
    "make_contract",
    [
        lambda sensitivity: make_grounded_contract(sensitivity=sensitivity),
        lambda sensitivity: AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            sensitivity=sensitivity,
            now=NOW,
        ),
        lambda sensitivity: AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.missing_subject,
            sensitivity=sensitivity,
            now=NOW,
        ),
        lambda sensitivity: AnswerContract(
            decision=AnswerDecision.social,
            reason=AnswerReason.greeting,
            sensitivity=sensitivity,
            now=NOW,
        ),
    ],
    ids=["grounded", "abstain", "clarify", "social"],
)
@pytest.mark.parametrize(
    "sensitivity",
    [
        SensitivityOutcome(requested_topic="muerte"),
        SensitivityOutcome(generic_reference=True),
    ],
    ids=["requested_topic", "generic_reference"],
)
def test_sensitive_state_forces_sensitive_decision_at_construction(
    make_contract: Any, sensitivity: SensitivityOutcome
) -> None:
    with pytest.raises(AnswerContractError, match="sensitive request"):
        make_contract(sensitivity)


def test_sensitive_reason_and_generic_state_must_be_consistent() -> None:
    generic = AnswerContract(
        decision=AnswerDecision.sensitive,
        reason=AnswerReason.sensitive_topic_generic,
        sensitivity=SensitivityOutcome(generic_reference=True),
        now=NOW,
    )
    assert generic.reason is AnswerReason.sensitive_topic_generic
    assert generic.sensitivity.generic_reference is True
    assert generic.source_refs == ()

    neutral = AnswerContract(
        decision=AnswerDecision.sensitive,
        reason=AnswerReason.sensitive_topic_generic,
        sensitivity=SensitivityOutcome(
            requested_topic="un tema sensible", generic_reference=True
        ),
        now=NOW,
    )
    assert neutral.sensitivity.requested_topic == "un tema sensible"
    assert neutral.sensitivity.generic_reference is True

    with pytest.raises(AnswerContractError, match="generic_reference state"):
        AnswerContract(
            decision=AnswerDecision.sensitive,
            reason=AnswerReason.sensitive_topic_generic,
            sensitivity=SensitivityOutcome(requested_topic="muerte"),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="generic_reference state"):
        AnswerContract(
            decision=AnswerDecision.sensitive,
            reason=AnswerReason.sensitive_topic_requested,
            sensitivity=SensitivityOutcome(
                requested_topic="muerte", generic_reference=True
            ),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="explicit requested topic"):
        AnswerContract(
            decision=AnswerDecision.sensitive,
            reason=AnswerReason.sensitive_topic_generic,
            now=NOW,
        )


# --- Closed enum / reasoning / precedence invariants ------------------------


def test_closed_decisions_and_reasons_match_mapping() -> None:
    assert {decision.value for decision in AnswerDecision} == {
        "grounded",
        "abstain",
        "clarify",
        "social",
        "sensitive",
    }
    assert set(ALLOWED_REASONS_BY_DECISION) == set(AnswerDecision)
    assert isinstance(ALLOWED_REASONS_BY_DECISION, Mapping)
    with pytest.raises(TypeError):
        ALLOWED_REASONS_BY_DECISION[AnswerDecision.grounded] = frozenset()  # type: ignore[index]
    assert DECISION_PRECEDENCE == (
        AnswerDecision.sensitive,
        AnswerDecision.clarify,
        AnswerDecision.social,
        AnswerDecision.grounded,
        AnswerDecision.abstain,
    )


@pytest.mark.parametrize(
    "decision",
    [
        "grounded",
        "unknown",
        "free_generation",
    ],
)
def test_unknown_or_string_decision_is_rejected(decision: str) -> None:
    with pytest.raises(AnswerContractError, match="closed AnswerDecision"):
        AnswerContract(decision=decision, reason=AnswerReason.no_data, now=NOW)  # type: ignore[arg-type]


def test_reason_must_support_its_decision() -> None:
    with pytest.raises(AnswerContractError, match="does not support decision"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.greeting,
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="does not support decision"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.grounded_fact,
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="typed AnswerReason"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason="no_data",  # type: ignore[arg-type]
            now=NOW,
        )


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({}, AnswerDecision.abstain),
        ({"grounded": True}, AnswerDecision.grounded),
        ({"grounded": True, "social": True}, AnswerDecision.social),
        ({"social": True, "clarify": True}, AnswerDecision.clarify),
        (
            {"sensitive": True, "clarify": True, "social": True, "grounded": True},
            AnswerDecision.sensitive,
        ),
    ],
)
def test_decision_precedence_is_normative(
    flags: dict[str, bool], expected: AnswerDecision
) -> None:
    assert select_decision(**flags) is expected


def test_expression_modes_are_closed_and_deterministic_is_always_allowed() -> None:
    assert {mode.value for mode in ExpressionMode} == {
        "deterministic",
        "constrained_rewrite",
        "experimental_provider_adaptation",
    }
    assert "free_generation" not in {mode.value for mode in ExpressionMode}

    with pytest.raises(AnswerContractError, match="deterministic expression"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            expression_allowed=(ExpressionMode.constrained_rewrite,),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="closed ExpressionMode"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            expression_allowed=(ExpressionMode.deterministic, "free_generation"),  # type: ignore[arg-type]
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="must not repeat"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            expression_allowed=(
                ExpressionMode.deterministic,
                ExpressionMode.deterministic,
            ),
            now=NOW,
        )


def test_now_requires_utc_aware_clock() -> None:
    with pytest.raises(AnswerContractError, match="UTC clock"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            now=datetime.fromisoformat("2026-12-17T12:00:00"),
        )
    with pytest.raises(AnswerContractError, match="UTC clock"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone(timedelta(hours=2))),
        )


# --- Immutability and deep safety ------------------------------------------


def test_contract_is_frozen_everywhere_and_rejects_mutation() -> None:
    unit_fact = make_fact_unit()
    unit_memory = make_memory_unit()
    contract = make_grounded_contract(
        units=(unit_fact, unit_memory),
        dependencies=derive_dependencies(
            dialogue_subject=_subject(), units=(unit_fact, unit_memory)
        ),
    )
    _assert_deep_immutable(contract)

    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.decision = AnswerDecision.abstain  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.units += (unit_fact,)  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.units[0].claim_text = "mutated"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.units[1].ownership.participants[0].role = "mutated"  # type: ignore[misc,union-attr]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.units[0].provenance.source_id = OTHER_ID  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.dependencies[0].entity_id = OTHER_ID  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.source_refs[0].usage_type = "mutated"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.sensitivity.blocked_topics = ("x",)  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.continuity.required_dependencies = ()  # type: ignore[misc]
    with pytest.raises(TypeError):
        contract.source_refs[0] = ContractSourceRef("person", OTHER_ID)  # type: ignore[index]
    with pytest.raises(AttributeError):
        contract.source_refs.append(  # type: ignore[attr-defined]
            ContractSourceRef("person", OTHER_ID)
        )


def test_mutable_input_collections_are_copied_and_not_reachable() -> None:
    unit = make_fact_unit()
    units = [unit]
    blocked_topics = ["muerte"]
    dependencies = list(derive_dependencies(dialogue_subject=_subject(), units=(unit,)))
    expression_allowed = [ExpressionMode.deterministic]

    contract = make_grounded_contract(
        units=units,
        dependencies=dependencies,
        sensitivity=SensitivityOutcome(blocked_topics=blocked_topics),
        expression_allowed=expression_allowed,
    )
    units.append(make_memory_unit())
    blocked_topics.append("enfermedad")
    dependencies.clear()
    expression_allowed.append(ExpressionMode.constrained_rewrite)

    assert contract.units == (unit,)
    assert contract.dependencies
    assert contract.sensitivity.blocked_topics == ("muerte",)
    assert contract.expression_allowed == (ExpressionMode.deterministic,)
    _assert_deep_immutable(contract)


# --- Unit authorization, relevance, sensitivity, ownership ------------------


@pytest.mark.parametrize(
    "origin",
    [
        EvidenceOrigin.user_message,
        EvidenceOrigin.conversation_history,
        EvidenceOrigin.provisional_referent,
        EvidenceOrigin.assistant_prose,
    ],
)
def test_user_and_conversation_origins_never_become_evidence(
    origin: EvidenceOrigin,
) -> None:
    with pytest.raises(AnswerContractError, match="never confirmed evidence"):
        make_fact_unit(origin=origin)


def test_user_authored_claims_and_unknown_epistemics_are_rejected() -> None:
    for epistemic in (
        EpistemicKind.claim,
        EpistemicKind.unknown,
        EpistemicKind.policy,
    ):
        with pytest.raises(AnswerContractError, match="cannot be evidence units"):
            make_fact_unit(epistemic=epistemic)

    stored_dependency = make_fact_unit(origin=EvidenceOrigin.stored_dependency)
    assert stored_dependency.origin is EvidenceOrigin.stored_dependency


def test_unauthorized_unadmitted_and_non_relevant_units_fail_closed() -> None:
    with pytest.raises(AnswerContractError, match="unauthorized"):
        make_fact_unit(authorized=False)
    with pytest.raises(AnswerContractError, match="unadmitted"):
        make_fact_unit(admitted=False)
    with pytest.raises(AnswerContractError, match="only relevant"):
        make_fact_unit(relevance=RelevanceState.irrelevant)
    with pytest.raises(AnswerContractError, match="only relevant"):
        make_fact_unit(relevance=RelevanceState.indeterminate)


def test_sensitivity_must_be_admitted_and_high_sensitivity_is_withheld() -> None:
    with pytest.raises(AnswerContractError, match="sensitivity-admitted"):
        make_fact_unit(sensitivity=_sensitivity(admitted=False))
    with pytest.raises(AnswerContractError, match="high-sensitivity"):
        make_fact_unit(sensitivity=_sensitivity(SensitivityLevel.high))

    medium = make_fact_unit(
        sensitivity=_sensitivity(SensitivityLevel.medium, admitted=True)
    )
    assert medium.sensitivity.level is SensitivityLevel.medium
    assert medium.sensitivity.admitted is True


def test_relevance_audit_is_excluded_only_and_never_contributes_sources() -> None:
    audit = RelevanceAudit(
        EvidenceKind.fact,
        OTHER_ID,
        RelevanceState.irrelevant,
        reason="scope_mismatch",
    )
    contract = make_grounded_contract(audit=(audit,))
    assert audit not in contract.source_refs
    assert all(ref.entity_id != OTHER_ID for ref in contract.source_refs)

    with pytest.raises(AnswerContractError, match="irrelevant or indeterminate"):
        RelevanceAudit(EvidenceKind.fact, OTHER_ID, RelevanceState.relevant)
    with pytest.raises(AnswerContractError, match="must not overlap"):
        make_grounded_contract(
            audit=(
                RelevanceAudit(
                    EvidenceKind.fact, FACT_ID, RelevanceState.indeterminate
                ),
            )
        )


def test_fact_ownership_uses_subject_only_and_rejects_related_target() -> None:
    unit = make_fact_unit(
        ownership=FactOwnership(
            subject_person_id=SUBJECT_ID, related_person_id=OTHER_ID
        )
    )
    assert unit.ownership.owns_claim(SUBJECT_ID) is True
    assert unit.ownership.owns_claim(OTHER_ID) is False

    with pytest.raises(AnswerContractError, match="original-record ownership"):
        make_fact_unit(
            claim_subject_id=OTHER_ID,
            ownership=FactOwnership(
                subject_person_id=SUBJECT_ID, related_person_id=OTHER_ID
            ),
        )

    dependencies = derive_dependencies(dialogue_subject=_subject(), units=(unit,))
    assert ContractDependency("person", OTHER_ID, "related") in dependencies
    contract = make_grounded_contract(units=(unit,), dependencies=dependencies)
    assert ContractSourceRef("person", OTHER_ID, "related") in contract.source_refs


def test_cross_person_evidence_cannot_support_contract_subject_claim() -> None:
    unit = make_fact_unit(
        claim_subject_id=OTHER_ID,
        ownership=FactOwnership(subject_person_id=OTHER_ID),
    )
    dependencies = derive_dependencies(dialogue_subject=_subject(), units=(unit,))
    with pytest.raises(AnswerContractError, match="cross-person"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_fact,
            dialogue_subject=_subject(),
            units=(unit,),
            dependencies=dependencies,
            now=NOW,
        )


def test_relationship_ownership_preserves_orientation_and_both_endpoints() -> None:
    inverted = RelationshipOwnership(
        person_a_id=SUBJECT_ID,
        person_b_id=OTHER_ID,
        relationship_type=RelationshipType.parent_of,
        oriented_from_person_id=OTHER_ID,
        oriented_to_person_id=SUBJECT_ID,
    )
    assert inverted.oriented_relationship_type is RelationshipType.child_of
    assert inverted.owns_claim(OTHER_ID) is True
    assert inverted.owns_claim(SUBJECT_ID) is False

    unit = make_relationship_unit(
        claim_subject_id=OTHER_ID,
        ownership=inverted,
        claim_text="Es hija de Elena",
    )
    dependencies = derive_dependencies(
        dialogue_subject=_subject(OTHER_ID, "Rosa"), units=(unit,)
    )
    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_relationship,
        dialogue_subject=_subject(OTHER_ID, "Rosa"),
        units=(unit,),
        dependencies=dependencies,
        now=NOW,
    )
    assert ContractSourceRef("person", OTHER_ID, "subject") in contract.source_refs
    assert ContractSourceRef("person", SUBJECT_ID, "related") in contract.source_refs
    assert (
        ContractSourceRef("relationship", REL_ID, "verified_fact")
        in contract.source_refs
    )

    with pytest.raises(AnswerContractError, match="original-record ownership"):
        make_relationship_unit(
            claim_subject_id=SUBJECT_ID,
            ownership=inverted,
        )
    with pytest.raises(AnswerContractError, match="orientation"):
        RelationshipOwnership(
            person_a_id=SUBJECT_ID,
            person_b_id=OTHER_ID,
            relationship_type=RelationshipType.parent_of,
            oriented_from_person_id=SUBJECT_ID,
            oriented_to_person_id=THIRD_ID,
        )
    with pytest.raises(AnswerContractError, match="distinct endpoints"):
        RelationshipOwnership(
            person_a_id=SUBJECT_ID,
            person_b_id=SUBJECT_ID,
            relationship_type=RelationshipType.friend_of,
            oriented_from_person_id=SUBJECT_ID,
            oriented_to_person_id=SUBJECT_ID,
        )


def test_memory_event_media_ownership_keep_multiple_participants_and_roles() -> None:
    memory_unit = make_memory_unit()
    assert memory_unit.ownership.owns_claim(SUBJECT_ID)
    assert memory_unit.ownership.owns_claim(OTHER_ID)
    assert memory_unit.ownership.owns_claim(THIRD_ID) is False
    assert memory_unit.ownership.participants[0].role == "resident"
    assert memory_unit.ownership.participants[1].role == "son"

    event_unit = make_event_unit()
    assert event_unit.status is EventStatus.planned
    assert event_unit.ownership.participants[1] == ParticipantRole(
        OTHER_ID, "companion"
    )

    media_unit = make_media_unit()
    assert media_unit.metadata_only is True
    assert media_unit.ownership.participants[0].is_primary is True
    assert media_unit.ownership.participants[1].is_primary is False

    contract = make_grounded_contract(
        units=(memory_unit,),
        dependencies=derive_dependencies(
            dialogue_subject=_subject(), units=(memory_unit,)
        ),
    )
    assert ContractSourceRef("person", OTHER_ID, "related") in contract.source_refs
    assert ContractSourceRef("memory", MEMORY_ID, "memory") in contract.source_refs

    with pytest.raises(AnswerContractError, match="must not repeat"):
        MemoryOwnership(
            participants=(
                ParticipantRole(SUBJECT_ID, "a"),
                ParticipantRole(SUBJECT_ID, "b"),
            )
        )
    with pytest.raises(AnswerContractError, match="at least one"):
        EventOwnership(participants=())
    with pytest.raises(AnswerContractError, match="at least one"):
        MediaOwnership(participants=())
    with pytest.raises(AnswerContractError, match="must not repeat"):
        MediaOwnership(
            participants=(
                MediaParticipant(SUBJECT_ID, True),
                MediaParticipant(SUBJECT_ID, False),
            )
        )
    with pytest.raises(AnswerContractError, match="original-record ownership"):
        make_memory_unit(claim_subject_id=THIRD_ID)


# --- Status, confidence, provenance rules ----------------------------------


def test_fact_and_relationship_status_epistemic_integrity() -> None:
    with pytest.raises(AnswerContractError, match="pending and rejected facts"):
        make_fact_unit(status=FactStatus.pending)
    with pytest.raises(AnswerContractError, match="pending and rejected facts"):
        make_fact_unit(status=FactStatus.rejected)
    with pytest.raises(AnswerContractError, match="probable fact cannot be upgraded"):
        make_fact_unit(
            status=FactStatus.probable,
            epistemic=EpistemicKind.verified_fact,
        )
    probable = make_fact_unit(
        status=FactStatus.probable,
        epistemic=EpistemicKind.probable_fact,
    )
    assert probable.status is FactStatus.probable
    assert probable.epistemic is EpistemicKind.probable_fact

    # Existing policy allows downgrading a verified fact along a probable path.
    downgraded = make_fact_unit(
        status=FactStatus.verified,
        epistemic=EpistemicKind.probable_fact,
    )
    assert downgraded.status is FactStatus.verified
    assert downgraded.epistemic is EpistemicKind.probable_fact

    with pytest.raises(AnswerContractError, match="pending and rejected relationships"):
        make_relationship_unit(status=RelationshipStatus.pending)
    with pytest.raises(
        AnswerContractError, match="probable relationship cannot be upgraded"
    ):
        make_relationship_unit(
            status=RelationshipStatus.probable,
            epistemic=EpistemicKind.verified_fact,
        )
    probable_rel = make_relationship_unit(
        status=RelationshipStatus.probable,
        epistemic=EpistemicKind.probable_fact,
    )
    assert probable_rel.status is RelationshipStatus.probable


def test_memory_event_and_media_status_epistemic_integrity() -> None:
    with pytest.raises(AnswerContractError, match="EpistemicKind.memory"):
        make_memory_unit(epistemic=EpistemicKind.verified_fact)
    memory = make_memory_unit(status=MemoryStatus.recurring)
    assert memory.status is MemoryStatus.recurring
    assert memory.epistemic is EpistemicKind.memory

    with pytest.raises(AnswerContractError, match="media is metadata-only"):
        make_media_unit(status=EventStatus.planned)
    with pytest.raises(AnswerContractError, match="events keep"):
        make_event_unit(epistemic=EpistemicKind.memory)
    event = make_event_unit(status=EventStatus.confirmed)
    assert event.status is EventStatus.confirmed
    assert event.status_value == "confirmed"


def test_provenance_is_preserved_and_missing_provenance_is_never_inferred() -> None:
    no_provenance = make_fact_unit(provenance=Provenance())
    deps = derive_dependencies(dialogue_subject=_subject(), units=(no_provenance,))
    assert all(dependency.entity_type != "source" for dependency in deps)
    contract = make_grounded_contract(units=(no_provenance,), dependencies=deps)
    assert all(ref.entity_type != "source" for ref in contract.source_refs)

    preserved = make_fact_unit(
        provenance=Provenance(
            source_id=SOURCE_ID,
            source_type=SourceType.document,
            label="cuaderno",
        )
    )
    assert preserved.provenance.source_type is SourceType.document
    assert preserved.provenance.label == "cuaderno"
    deps = derive_dependencies(dialogue_subject=_subject(), units=(preserved,))
    assert ContractDependency("source", SOURCE_ID, "provenance") in deps

    with pytest.raises(AnswerContractError, match="source_type must be one of"):
        Provenance(source_type="not_a_source")  # type: ignore[arg-type]


# --- Dependencies, source truth, fallback boundary --------------------------


def test_grounded_dependencies_require_complete_exact_closure() -> None:
    unit = make_fact_unit()
    required = derive_dependencies(dialogue_subject=_subject(), units=(unit,))

    with pytest.raises(AnswerContractError, match="complete required"):
        make_grounded_contract(units=(unit,), dependencies=required[:-1])
    with pytest.raises(AnswerContractError, match="complete required"):
        make_grounded_contract(
            units=(unit,),
            dependencies=(*required, ContractDependency("person", THIRD_ID, "related")),
        )
    with pytest.raises(AnswerContractError, match="must not repeat"):
        make_grounded_contract(
            units=(unit,),
            dependencies=(*required, required[0]),
        )


def test_source_refs_are_contract_derived_and_responder_cannot_replace_them() -> None:
    contract = make_grounded_contract()
    with pytest.raises(TypeError):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_fact,
            dialogue_subject=_subject(),
            units=(make_fact_unit(),),
            dependencies=derive_dependencies(
                dialogue_subject=_subject(), units=(make_fact_unit(),)
            ),
            source_refs=(),  # type: ignore[call-arg]
            now=NOW,
        )

    assert contract.validate_source_refs(contract.source_refs) == contract.source_refs

    # Add, remove, invent, duplicate or alter usage: all fail closed.
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(
            (*contract.source_refs, ContractSourceRef("person", THIRD_ID, "related"))
        )
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(contract.source_refs[:-1])
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(
            (
                ContractSourceRef("person", SUBJECT_ID, "subject"),
                ContractSourceRef("fact", OTHER_ID, "verified_fact"),
            )
        )
    with pytest.raises(AnswerContractError, match="duplicate"):
        contract.validate_source_refs(
            (contract.source_refs[0], contract.source_refs[0])
        )
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(
            (
                ContractSourceRef("person", SUBJECT_ID, "candidate"),
                *contract.source_refs[1:],
            )
        )


def test_fallback_can_only_consume_the_same_frozen_contract_sources() -> None:
    excluded_fact_id = OTHER_ID
    audit = RelevanceAudit(
        EvidenceKind.fact,
        excluded_fact_id,
        RelevanceState.indeterminate,
        reason="lexical_non_match",
    )
    contract = make_grounded_contract(audit=(audit,))
    original_refs = contract.source_refs

    with pytest.raises(AnswerContractError):
        contract.validate_source_refs(
            (
                *contract.source_refs,
                ContractSourceRef("fact", excluded_fact_id, "verified_fact"),
            )
        )
    # Failed expression validation leaves the same frozen contract available
    # to the contract-only fallback.
    assert contract.source_refs == original_refs
    assert contract.validate_source_refs(original_refs) == original_refs
    assert all(ref.entity_id != excluded_fact_id for ref in contract.source_refs)


def test_abstain_source_policy_allows_only_explicit_subject_dependency() -> None:
    unit = make_fact_unit()
    with pytest.raises(AnswerContractError, match="cannot carry claims"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            units=(unit,),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="cannot carry claims"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            candidates=(ClarificationCandidate(SUBJECT_ID, "Elena"),),
            now=NOW,
        )

    subject_only = AnswerContract(
        decision=AnswerDecision.abstain,
        reason=AnswerReason.no_data,
        dialogue_subject=_subject(),
        dependencies=(ContractDependency("person", SUBJECT_ID, "subject"),),
        now=NOW,
    )
    assert subject_only.source_refs == (
        ContractSourceRef("person", SUBJECT_ID, "subject"),
    )

    without_source = AnswerContract(
        decision=AnswerDecision.abstain,
        reason=AnswerReason.no_data,
        dialogue_subject=_subject(),
        now=NOW,
    )
    assert without_source.source_refs == ()

    with pytest.raises(AnswerContractError, match="abstain sources"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.unauthorized_access,
            dialogue_subject=_subject(),
            dependencies=(ContractDependency("person", OTHER_ID, "related"),),
            now=NOW,
        )


def test_clarify_and_multiperson_contract_rules_fail_closed() -> None:
    with pytest.raises(AnswerContractError, match="several validated candidates"):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.ambiguous_person,
            candidates=(ClarificationCandidate(SUBJECT_ID, "Elena"),),
            dependencies=derive_dependencies(
                candidates=(ClarificationCandidate(SUBJECT_ID, "Elena"),)
            ),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="cannot introduce candidate"):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.missing_subject,
            candidates=(ClarificationCandidate(SUBJECT_ID, "Elena"),),
            dependencies=derive_dependencies(
                candidates=(ClarificationCandidate(SUBJECT_ID, "Elena"),)
            ),
            now=NOW,
        )
    with pytest.raises(
        AnswerContractError, match="cannot carry claims or a chosen subject"
    ):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.missing_subject,
            dialogue_subject=_subject(),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="only validated candidate"):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.identity_conflict,
            dependencies=(ContractDependency("person", OTHER_ID, "related"),),
            now=NOW,
        )

    identity_conflict = AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.identity_conflict,
        now=NOW,
    )
    assert identity_conflict.source_refs == ()


def test_social_sensitive_and_continuity_boundaries_fail_closed() -> None:
    with pytest.raises(AnswerContractError, match="social contracts cannot carry"):
        AnswerContract(
            decision=AnswerDecision.social,
            reason=AnswerReason.greeting,
            units=(make_fact_unit(),),
            dependencies=derive_dependencies(
                dialogue_subject=_subject(), units=(make_fact_unit(),)
            ),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="sensitive request"):
        AnswerContract(
            decision=AnswerDecision.social,
            reason=AnswerReason.greeting,
            sensitivity=SensitivityOutcome(requested_topic="muerte"),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="explicit requested topic"):
        AnswerContract(
            decision=AnswerDecision.sensitive,
            reason=AnswerReason.sensitive_topic_requested,
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="sensitive contracts cannot carry"):
        AnswerContract(
            decision=AnswerDecision.sensitive,
            reason=AnswerReason.sensitive_topic_requested,
            sensitivity=SensitivityOutcome(requested_topic="muerte"),
            dialogue_subject=_subject(),
            now=NOW,
        )

    contract = make_grounded_contract(
        continuity=ContinuityPolicy(
            may_establish_subject=True,
            may_continue_topic=True,
            required_dependencies=(
                ContractDependency("person", SUBJECT_ID, "subject"),
                ContractDependency("fact", FACT_ID, "verified_fact"),
                ContractDependency("source", SOURCE_ID, "provenance"),
            ),
        )
    )
    assert contract.continuity.may_establish_subject is True

    with pytest.raises(AnswerContractError, match="subset"):
        make_grounded_contract(
            continuity=ContinuityPolicy(
                may_establish_subject=True,
                required_dependencies=(
                    ContractDependency("person", THIRD_ID, "related"),
                ),
            )
        )
    with pytest.raises(AnswerContractError, match="subject dependency"):
        make_grounded_contract(
            continuity=ContinuityPolicy(
                may_establish_subject=True,
                required_dependencies=(
                    ContractDependency("fact", FACT_ID, "verified_fact"),
                ),
            )
        )
    with pytest.raises(AnswerContractError, match="cannot carry continuity"):
        AnswerContract(
            decision=AnswerDecision.social,
            reason=AnswerReason.greeting,
            continuity=ContinuityPolicy(may_establish_subject=True),
            now=NOW,
        )

    candidates = (
        ClarificationCandidate(SUBJECT_ID, "Elena García"),
        ClarificationCandidate(OTHER_ID, "Elena López"),
    )
    clarify = AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.ambiguous_person,
        candidates=candidates,
        dependencies=derive_dependencies(candidates=candidates),
        continuity=ContinuityPolicy(
            may_carry_candidates=True,
            required_dependencies=derive_dependencies(candidates=candidates),
        ),
        now=NOW,
    )
    assert clarify.continuity.may_carry_candidates is True

    with pytest.raises(AnswerContractError, match="candidate dependency"):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.ambiguous_person,
            candidates=candidates,
            dependencies=derive_dependencies(candidates=candidates),
            continuity=ContinuityPolicy(
                may_carry_candidates=True,
                required_dependencies=(
                    ContractDependency("person", SUBJECT_ID, "candidate"),
                ),
            ),
            now=NOW,
        )


# --- R3.1a dialogue subject, claim subject, display/copy, dependencies ------


def test_relation_person_separates_dialogue_subject_from_claim_subject() -> None:
    carmen = _subject(CARMEN_ID, "Carmen")
    unit = make_relation_unit()

    assert unit.claim_subject_id == MARIA_ID
    assert unit.ownership.owns_claim(MARIA_ID)
    assert unit.ownership.owns_claim(CARMEN_ID) is False
    assert unit.ownership.oriented_from_person_id == MARIA_ID
    assert unit.ownership.oriented_relationship_type is RelationshipType.child_of

    dependencies = derive_dependencies(dialogue_subject=carmen, units=(unit,))
    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_relationship,
        dialogue_subject=carmen,
        units=(unit,),
        dependencies=dependencies,
        now=NOW,
    )

    assert contract.dialogue_subject == carmen
    assert contract.subject == carmen
    assert contract.source_refs == (
        ContractSourceRef("person", CARMEN_ID, "subject"),
        ContractSourceRef("person", MARIA_ID, "related"),
        ContractSourceRef("relationship", REL_ID, "verified_fact"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )
    assert all(
        not (
            ref.entity_type == "person"
            and ref.entity_id == MARIA_ID
            and ref.usage_type == "subject"
        )
        for ref in contract.source_refs
    )

    category_by_key = {
        (
            dependency.entity_type,
            dependency.entity_id,
            dependency.usage_type,
        ): dependency.category
        for dependency in dependencies
    }
    assert (
        category_by_key[("person", CARMEN_ID, "subject")]
        is DependencyCategory.continuity_revocation
    )
    assert (
        category_by_key[("person", MARIA_ID, "related")]
        is DependencyCategory.identification
    )
    assert (
        category_by_key[("relationship", REL_ID, "verified_fact")]
        is DependencyCategory.verbalized_evidence
    )
    assert (
        category_by_key[("source", SOURCE_ID, "provenance")]
        is DependencyCategory.provenance
    )
    assert {dependency.category for dependency in dependencies} == frozenset(
        DependencyCategory
    )
    assert contract.validate_source_refs(contract.source_refs) == contract.source_refs
    _assert_deep_immutable(contract)


def test_relationship_orientation_and_cross_subject_limits_fail_closed() -> None:
    with pytest.raises(AnswerContractError, match="original-record ownership"):
        make_relationship_unit(
            claim_subject_id=MARIA_ID,
            ownership=RelationshipOwnership(
                person_a_id=CARMEN_ID,
                person_b_id=MARIA_ID,
                relationship_type=RelationshipType.parent_of,
                oriented_from_person_id=CARMEN_ID,
                oriented_to_person_id=MARIA_ID,
            ),
        )

    relation_unit = make_relation_unit()
    unrelated_dialogue = _subject(THIRD_ID, "Elena")
    dependencies = derive_dependencies(
        dialogue_subject=unrelated_dialogue, units=(relation_unit,)
    )
    with pytest.raises(AnswerContractError, match="cross-subject relationship"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_relationship,
            dialogue_subject=unrelated_dialogue,
            units=(relation_unit,),
            dependencies=dependencies,
            now=NOW,
        )

    fact_unit = make_fact_unit()
    cross_fact_dependencies = derive_dependencies(
        dialogue_subject=_subject(CARMEN_ID, "Carmen"), units=(fact_unit,)
    )
    with pytest.raises(AnswerContractError, match="cross-person"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_fact,
            dialogue_subject=_subject(CARMEN_ID, "Carmen"),
            units=(fact_unit,),
            dependencies=cross_fact_dependencies,
            now=NOW,
        )

    memory_unit = make_memory_unit()
    unrelated = _subject(CARMEN_ID, "Carmen")
    memory_dependencies = derive_dependencies(
        dialogue_subject=unrelated, units=(memory_unit,)
    )
    with pytest.raises(AnswerContractError, match="cross-subject evidence"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_memory,
            dialogue_subject=unrelated,
            units=(memory_unit,),
            dependencies=memory_dependencies,
            now=NOW,
        )


def test_grounded_dialogue_subject_requirements_fail_closed() -> None:
    fact_unit = make_fact_unit()
    fact_dependencies = derive_dependencies(units=(fact_unit,))
    with pytest.raises(AnswerContractError, match="person-directed"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_fact,
            units=(fact_unit,),
            dependencies=fact_dependencies,
            now=NOW,
        )

    with pytest.raises(AnswerContractError, match="verified dialogue subject"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_person,
            now=NOW,
        )

    memory_unit = make_memory_unit()
    memory_dependencies = derive_dependencies(units=(memory_unit,))
    with pytest.raises(AnswerContractError, match="person-directed"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_memory,
            units=(memory_unit,),
            dependencies=memory_dependencies,
            now=NOW,
        )


def test_none_claim_subject_is_limited_to_complete_multi_owner_evidence() -> None:
    memory_unit = make_record_level_memory_unit()
    assert memory_unit.claim_subject_id is None
    assert memory_unit.record_level_claim is True
    dependencies = derive_dependencies(units=(memory_unit,))
    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_memory,
        dialogue_subject=None,
        units=(memory_unit,),
        dependencies=dependencies,
        continuity=ContinuityPolicy(
            may_continue_topic=True,
            required_dependencies=dependencies,
        ),
        now=NOW,
    )
    assert contract.dialogue_subject is None
    assert contract.source_refs == (
        ContractSourceRef("person", CARMEN_ID, "related"),
        ContractSourceRef("person", SUBJECT_ID, "related"),
        ContractSourceRef("memory", MEMORY_ID, "memory"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )
    assert all(
        not (ref.entity_type == "person" and ref.usage_type == "subject")
        for ref in contract.source_refs
    )
    assert contract.continuity.may_continue_topic is True

    event_unit = make_event_unit(claim_subject_id=None)
    event_contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_event,
        units=(event_unit,),
        dependencies=derive_dependencies(units=(event_unit,)),
        now=NOW,
    )
    assert event_contract.dialogue_subject is None

    media_unit = make_media_unit(claim_subject_id=None)
    media_contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_media,
        units=(media_unit,),
        dependencies=derive_dependencies(units=(media_unit,)),
        now=NOW,
    )
    assert media_contract.dialogue_subject is None

    with pytest.raises(AnswerContractError, match="required for fact and relationship"):
        make_fact_unit(claim_subject_id=None)
    with pytest.raises(AnswerContractError, match="required for fact and relationship"):
        make_relationship_unit(claim_subject_id=None)
    single_participant_memory = make_memory_unit(
        claim_subject_id=None,
        ownership=MemoryOwnership(
            participants=(ParticipantRole(SUBJECT_ID, "friend"),)
        ),
    )
    assert single_participant_memory.record_level_claim is True
    single_dependencies = derive_dependencies(units=(single_participant_memory,))
    with pytest.raises(
        AnswerContractError, match="single-participant record-level memory"
    ):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_memory,
            dialogue_subject=None,
            units=(single_participant_memory,),
            dependencies=single_dependencies,
            now=NOW,
        )
    single_recall_contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_memory,
        dialogue_subject=None,
        units=(single_participant_memory,),
        dependencies=single_dependencies,
        copy_inputs=ContractCopyInputs(query_class=QueryCopyClass.memory_recall),
        continuity=ContinuityPolicy(
            may_continue_topic=True,
            required_dependencies=single_dependencies,
        ),
        now=NOW,
    )
    assert single_recall_contract.source_refs == (
        ContractSourceRef("person", SUBJECT_ID, "related"),
        ContractSourceRef("memory", MEMORY_ID, "memory"),
        ContractSourceRef("source", SOURCE_ID, "provenance"),
    )
    with pytest.raises(AnswerContractError, match="multi-participant"):
        make_event_unit(
            claim_subject_id=None,
            ownership=EventOwnership(
                participants=(ParticipantRole(SUBJECT_ID, "participant"),)
            ),
        )
    with pytest.raises(AnswerContractError, match="multi-participant"):
        make_media_unit(
            claim_subject_id=None,
            ownership=MediaOwnership(
                participants=(MediaParticipant(SUBJECT_ID, True),)
            ),
        )


def test_unit_display_snapshots_are_typed_immutable_and_consistent() -> None:
    elena = PersonDisplay(SUBJECT_ID, "Elena")
    rosa = PersonDisplay(OTHER_ID, "Rosa")
    tercero = PersonDisplay(THIRD_ID, "Tercero")
    carmen = PersonDisplay(CARMEN_ID, "Carmen")
    maria = PersonDisplay(MARIA_ID, "María")

    fact = make_fact_unit(
        ownership=FactOwnership(
            subject_person_id=SUBJECT_ID, related_person_id=OTHER_ID
        ),
        display=FactDisplay(related_person=rosa),
    )
    assert fact.display == FactDisplay(related_person=rosa)

    relation = make_relation_unit(
        display=RelationshipDisplay(
            other_person=maria,
            person_a=carmen,
            person_b=maria,
            role_code=RelationshipRoleCode.pareja,
            label_code=RelationshipLabelCode.child_of,
        )
    )
    assert relation.display.other_person == maria  # type: ignore[union-attr]
    assert relation.display.role_code is RelationshipRoleCode.pareja  # type: ignore[union-attr]
    assert relation.display.label_code is RelationshipLabelCode.child_of  # type: ignore[union-attr]

    memory = make_memory_unit(
        display=MemoryDisplay(title="Tardes de pesca", participants=(elena,))
    )
    assert memory.display.title == "Tardes de pesca"  # type: ignore[union-attr]

    event = make_event_unit(
        display=EventDisplay(
            title="Visita",
            start_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            participants=(elena,),
        )
    )
    assert event.display.start_at.year == 2026  # type: ignore[union-attr]

    media = make_media_unit(
        display=MediaDisplay(
            media_type=MediaType.photo,
            approx_date=date(1990, 1, 1),
            place_text="Santa Pola",
            participants=(elena,),
        )
    )
    assert media.display.media_type is MediaType.photo  # type: ignore[union-attr]
    assert media.display.approx_date == date(1990, 1, 1)  # type: ignore[union-attr]

    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_relationship,
        dialogue_subject=_subject(CARMEN_ID, "Carmen"),
        units=(relation,),
        dependencies=derive_dependencies(
            dialogue_subject=_subject(CARMEN_ID, "Carmen"), units=(relation,)
        ),
        now=NOW,
    )
    _assert_deep_immutable(contract)
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.units[0].display.other_person = elena  # type: ignore[misc,union-attr]
    with pytest.raises(dataclasses.FrozenInstanceError):
        media.display.place_text = "otra"  # type: ignore[misc,union-attr]

    with pytest.raises(AnswerContractError, match="display must be a"):
        make_fact_unit(display=MemoryDisplay())
    with pytest.raises(AnswerContractError, match="fact display related"):
        make_fact_unit(display=FactDisplay(related_person=rosa))
    with pytest.raises(AnswerContractError, match="relationship display people"):
        make_relation_unit(display=RelationshipDisplay(other_person=rosa))
    with pytest.raises(AnswerContractError, match="unit display participants"):
        make_memory_unit(display=MemoryDisplay(participants=(tercero,)))
    with pytest.raises(AnswerContractError, match="unit display participants"):
        make_media_unit(
            display=MediaDisplay(media_type=MediaType.photo, participants=(tercero,))
        )
    with pytest.raises(AnswerContractError, match="UTC datetime"):
        EventDisplay(
            title="Visita",
            start_at=datetime.fromisoformat("2026-12-20T12:00:00"),
        )
    with pytest.raises(AnswerContractError, match="at least one"):
        RelationshipDisplay()
    with pytest.raises(AnswerContractError, match="both endpoint"):
        RelationshipDisplay(other_person=maria, person_a=carmen)


def test_copy_inputs_closed_codes_and_trusted_untrusted_boundary() -> None:
    copy_inputs = ContractCopyInputs(
        query_class=QueryCopyClass.relation_person,
        route_term="Eustaquio",
        follow_up_topic=FollowUpTopic.food,
        relationship_role=RelationshipRoleCode.pareja,
        relationship_label=RelationshipLabelCode.child_of,
    )
    carmen = _subject(CARMEN_ID, "Carmen")
    relation = make_relation_unit()
    dependencies = derive_dependencies(dialogue_subject=carmen, units=(relation,))
    base = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_relationship,
        dialogue_subject=carmen,
        units=(relation,),
        dependencies=dependencies,
        now=NOW,
    )
    with_copy = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_relationship,
        dialogue_subject=carmen,
        units=(relation,),
        dependencies=dependencies,
        copy_inputs=copy_inputs,
        now=NOW,
    )
    assert with_copy.copy == copy_inputs
    assert with_copy.copy_inputs.clarification_query_term == "Eustaquio"
    assert with_copy.dependencies == base.dependencies
    assert with_copy.source_refs == base.source_refs
    assert with_copy.audit == base.audit
    _assert_deep_immutable(with_copy)
    with pytest.raises(dataclasses.FrozenInstanceError):
        with_copy.copy_inputs.route_term = "otro"  # type: ignore[misc]

    with pytest.raises(AnswerContractError, match="query_class must be one of"):
        ContractCopyInputs(query_class="free_form")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        FollowUpTopic("not_a_topic")
    with pytest.raises(ValueError):
        SocialCopyVariant("free_form_copy")
    with pytest.raises(AnswerContractError, match="must be one of"):
        ContractCopyInputs(relationship_role="abuelo")  # type: ignore[arg-type]
    with pytest.raises(AnswerContractError, match="must be a string"):
        ContractCopyInputs(route_term=UntrustedCopyText("María"))  # type: ignore[arg-type]
    with pytest.raises(AnswerContractError, match="bounded copy"):
        ContractCopyInputs(route_term="x" * 121)
    with pytest.raises(AnswerContractError, match="control characters"):
        ContractCopyInputs(route_term="María\nCarmen")
    with pytest.raises(AnswerContractError, match="must be a string"):
        ContractCopyInputs(
            positive_topic_label=UntrustedCopyText("la costura")  # type: ignore[arg-type]
        )

    untrusted = UntrustedClarificationCopy(surface="María", description="mi vecina")
    clarify = AnswerContract(
        decision=AnswerDecision.clarify,
        reason=AnswerReason.identity_conflict,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.identity_conflict,
            clarification_variant=ClarificationCopyVariant.identity_conflict,
            untrusted_clarification=untrusted,
        ),
        now=NOW,
    )
    assert clarify.copy_inputs.untrusted_clarification == untrusted
    assert untrusted.trusted is False
    assert untrusted.copy_only is True
    assert clarify.units == ()
    assert clarify.dependencies == ()
    assert clarify.source_refs == ()
    assert clarify.audit == ()
    _assert_deep_immutable(clarify)

    with pytest.raises(AnswerContractError, match="untrusted clarification"):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.missing_subject,
            copy_inputs=ContractCopyInputs(untrusted_clarification=untrusted),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="untrusted clarification"):
        make_grounded_contract(
            copy_inputs=ContractCopyInputs(untrusted_clarification=untrusted)
        )

    social = AnswerContract(
        decision=AnswerDecision.social,
        reason=AnswerReason.greeting,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.social,
            social_variant=SocialCopyVariant.greeting,
            topic_suggestion_variant=1,
            positive_topic_label="la costura",
        ),
        now=NOW,
    )
    assert social.copy_inputs.social_variant is SocialCopyVariant.greeting
    sensitive = AnswerContract(
        decision=AnswerDecision.sensitive,
        reason=AnswerReason.sensitive_topic_requested,
        sensitivity=SensitivityOutcome(requested_topic="la muerte"),
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.sensitive,
            sensitive_variant=SensitiveCopyVariant.requested_question,
        ),
        now=NOW,
    )
    assert sensitive.copy_inputs.sensitive_variant is (
        SensitiveCopyVariant.requested_question
    )
    abstain = AnswerContract(
        decision=AnswerDecision.abstain,
        reason=AnswerReason.no_data,
        copy_inputs=ContractCopyInputs(
            query_class=QueryCopyClass.fact_topic,
            abstain_variant=AbstainCopyVariant.follow_up_topic_no_data,
            follow_up_topic=FollowUpTopic.childhood,
        ),
        now=NOW,
    )
    assert abstain.copy_inputs.abstain_variant is (
        AbstainCopyVariant.follow_up_topic_no_data
    )

    with pytest.raises(AnswerContractError, match="social copy variants"):
        make_grounded_contract(
            copy_inputs=ContractCopyInputs(social_variant=SocialCopyVariant.greeting)
        )
    with pytest.raises(AnswerContractError, match="sensitive copy variants"):
        make_grounded_contract(
            copy_inputs=ContractCopyInputs(
                sensitive_variant=SensitiveCopyVariant.generic_question
            )
        )
    with pytest.raises(AnswerContractError, match="abstain copy variants"):
        make_grounded_contract(
            copy_inputs=ContractCopyInputs(abstain_variant=AbstainCopyVariant.no_data)
        )
    with pytest.raises(AnswerContractError, match="clarification copy"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            copy_inputs=ContractCopyInputs(
                clarification_variant=ClarificationCopyVariant.missing_subject
            ),
            now=NOW,
        )
    with pytest.raises(AnswerContractError, match="must be a string"):
        PersonDisplay(CARMEN_ID, UntrustedCopyText("Carmen"))  # type: ignore[arg-type]
    with pytest.raises(AnswerContractError, match="must be a string"):
        make_fact_unit(claim_text=UntrustedCopyText("María"))  # type: ignore[arg-type]
    with pytest.raises(AnswerContractError, match="must be a string"):
        Provenance(label=UntrustedCopyText("fuente"))  # type: ignore[arg-type]
    with pytest.raises(AnswerContractError, match="index from 0 to 2"):
        ContractCopyInputs(topic_suggestion_variant=3)


def test_provenance_dependencies_are_mandatory_and_categories_are_closed() -> None:
    carmen = _subject(CARMEN_ID, "Carmen")
    unit = make_relation_unit()
    required = derive_dependencies(dialogue_subject=carmen, units=(unit,))
    provenance_dependency = ContractDependency(
        "source", SOURCE_ID, "provenance", category=DependencyCategory.provenance
    )
    assert provenance_dependency in required
    assert provenance_dependency.categories == frozenset(
        {DependencyCategory.provenance}
    )
    assert provenance_dependency.dependency_category is DependencyCategory.provenance

    without_provenance = tuple(
        dependency for dependency in required if dependency != provenance_dependency
    )
    with pytest.raises(AnswerContractError, match="complete required"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_relationship,
            dialogue_subject=carmen,
            units=(unit,),
            dependencies=without_provenance,
            now=NOW,
        )

    wrong_category = ContractDependency(
        "source",
        SOURCE_ID,
        "provenance",
        category=DependencyCategory.identification,
    )
    wrong_dependencies = tuple(
        wrong_category if dependency.entity_type == "source" else dependency
        for dependency in required
    )
    with pytest.raises(AnswerContractError, match="complete required"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_relationship,
            dialogue_subject=carmen,
            units=(unit,),
            dependencies=wrong_dependencies,
            now=NOW,
        )

    with pytest.raises(AnswerContractError, match="category must be one of"):
        ContractDependency(
            "source",
            SOURCE_ID,
            "provenance",
            category="invented",  # type: ignore[arg-type]
        )

    with pytest.raises(AnswerContractError, match="same evidence entity"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_fact,
            dialogue_subject=_subject(),
            units=(make_fact_unit(), make_fact_unit()),
            dependencies=derive_dependencies(
                dialogue_subject=_subject(),
                units=(make_fact_unit(), make_fact_unit()),
            ),
            now=NOW,
        )

    assert derive_dependencies(subject=carmen, units=(unit,)) == required
    with pytest.raises(AnswerContractError, match="must not disagree"):
        derive_dependencies(
            dialogue_subject=carmen,
            subject=_subject(CARMEN_ID, "Otra Carmen"),
            units=(unit,),
        )


def test_duplicate_candidates_and_source_ref_subject_boundary_fail_closed() -> None:
    candidates = (
        ClarificationCandidate(SUBJECT_ID, "Elena García"),
        ClarificationCandidate(SUBJECT_ID, "Elena López"),
    )
    with pytest.raises(AnswerContractError, match="must not repeat a person"):
        AnswerContract(
            decision=AnswerDecision.clarify,
            reason=AnswerReason.ambiguous_person,
            candidates=candidates,
            dependencies=derive_dependencies(candidates=candidates),
            now=NOW,
        )

    carmen = _subject(CARMEN_ID, "Carmen")
    unit = make_relation_unit()
    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_relationship,
        dialogue_subject=carmen,
        units=(unit,),
        dependencies=derive_dependencies(dialogue_subject=carmen, units=(unit,)),
        now=NOW,
    )
    forged_sources = (
        ContractSourceRef("person", MARIA_ID, "subject"),
        ContractSourceRef("person", CARMEN_ID, "related"),
    )
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(forged_sources)
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(
            (*contract.source_refs, ContractSourceRef("person", MARIA_ID, "subject"))
        )
    with pytest.raises(AnswerContractError, match="exactly match"):
        contract.validate_source_refs(contract.source_refs[:-1])


# --- Compatibility ----------------------------------------------------------


def test_response_source_ref_and_public_context_response_compatibility() -> None:
    # Imported lazily inside the test; no database/session/provider is touched.
    from app.domain.enums import Intent
    from app.llm.base import Response
    from app.repositories.conversation import ResponseSourceRef
    from app.retrieval.context_builder import AnswerContext

    contract = make_grounded_contract()
    compatible_sources = [
        ResponseSourceRef(
            entity_type=ref.entity_type,
            entity_id=ref.entity_id,
            usage_type=ref.usage_type,
        )
        for ref in contract.source_refs
    ]
    response = Response(text="texto", sources=compatible_sources)
    context = AnswerContext(intent=Intent.general_chat)

    assert response.text == "texto"
    assert response.sources == compatible_sources
    assert context.intent is Intent.general_chat
    assert [field.name for field in dataclasses.fields(ContractSourceRef)] == [
        field.name for field in dataclasses.fields(ResponseSourceRef)
    ]
    assert contract.validate_source_refs(compatible_sources) == contract.source_refs
    # The public response/context shapes were not replaced by the contract type.
    assert isinstance(response.sources[0], ResponseSourceRef)
    assert not isinstance(response, AnswerContract)
    assert not isinstance(context, AnswerContract)
