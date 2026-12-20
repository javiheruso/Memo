"""R3.1b nonverbal relational identification dependency tests.

These tests exercise only pure domain contract values. They do not open a
database, start services, read ``.env``, call providers/models, or touch
ambient integrations. Run with ``--noconftest``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.domain.answer_contract import (
    AnswerContract,
    AnswerContractError,
    AnswerDecision,
    AnswerReason,
    ContractDependency,
    ContractSourceRef,
    DependencyCategory,
    EvidenceKind,
    EvidenceUnit,
    FactOwnership,
    PersonDisplay,
    Provenance,
    RelatedFactIdentificationPlan,
    RelationalIdentificationDependency,
    RelationshipOwnership,
    RelevanceState,
    UnitSensitivity,
    derive_dependencies,
)
from app.domain.enums import (
    EpistemicKind,
    FactStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
MARIA_ID = uuid.UUID("00000000-0000-0000-0000-000000000031")
CARMEN_ID = uuid.UUID("00000000-0000-0000-0000-000000000030")
THIRD_ID = uuid.UUID("00000000-0000-0000-0000-000000000032")
FACT_ID = uuid.UUID("00000000-0000-0000-0000-000000000010")
REL_ID = uuid.UUID("00000000-0000-0000-0000-000000000011")
SECOND_REL_ID = uuid.UUID("00000000-0000-0000-0000-000000000012")
FACT_SOURCE_ID = uuid.UUID("00000000-0000-0000-0000-000000000020")
REL_SOURCE_ID = uuid.UUID("00000000-0000-0000-0000-000000000021")


def _maria() -> PersonDisplay:
    return PersonDisplay(MARIA_ID, "María")


def _carmen() -> PersonDisplay:
    return PersonDisplay(CARMEN_ID, "Carmen")


def _provenance(source_id: uuid.UUID | None = FACT_SOURCE_ID) -> Provenance:
    return Provenance(
        source_id=source_id,
        source_type=SourceType.family_member,
        label="family",
    )


def _sensitivity(
    level: SensitivityLevel = SensitivityLevel.low, admitted: bool = True
) -> UnitSensitivity:
    return UnitSensitivity(level=level, admitted=admitted)


def _fact_unit(
    *,
    entity_id: uuid.UUID = FACT_ID,
    claim_subject_id: uuid.UUID | None = MARIA_ID,
    subject_person_id: uuid.UUID = MARIA_ID,
    claim_text: str = "Trabaja como arquitecta",
    epistemic: EpistemicKind = EpistemicKind.verified_fact,
    status: FactStatus = FactStatus.verified,
    provenance: Provenance | None = None,
) -> EvidenceUnit:
    return EvidenceUnit(
        kind=EvidenceKind.fact,
        entity_id=entity_id,
        claim_subject_id=claim_subject_id,
        claim_text=claim_text,
        epistemic=epistemic,
        status=status,
        provenance=provenance if provenance is not None else _provenance(),
        ownership=FactOwnership(subject_person_id=subject_person_id),
        relevance=RelevanceState.relevant,
        sensitivity=_sensitivity(),
        authorized=True,
        admitted=True,
    )


def _ownership(
    *,
    stored_type: RelationshipType = RelationshipType.parent_of,
    person_a_id: uuid.UUID = CARMEN_ID,
    person_b_id: uuid.UUID = MARIA_ID,
    oriented_from: uuid.UUID = MARIA_ID,
    oriented_to: uuid.UUID = CARMEN_ID,
) -> RelationshipOwnership:
    return RelationshipOwnership(
        person_a_id=person_a_id,
        person_b_id=person_b_id,
        relationship_type=stored_type,
        oriented_from_person_id=oriented_from,
        oriented_to_person_id=oriented_to,
    )


def _plan(
    *,
    anchor_person_id: uuid.UUID = CARMEN_ID,
    target_person_id: uuid.UUID = MARIA_ID,
    relationship_types: tuple[RelationshipType, ...] = (RelationshipType.child_of,),
) -> RelatedFactIdentificationPlan:
    return RelatedFactIdentificationPlan(
        anchor_person_id=anchor_person_id,
        target_person_id=target_person_id,
        relationship_types=relationship_types,
    )


def _dependency(**overrides: Any) -> RelationalIdentificationDependency:
    values: dict[str, Any] = {
        "entity_id": REL_ID,
        "ownership": _ownership(),
        "status": RelationshipStatus.verified,
        "epistemic": EpistemicKind.verified_fact,
        "provenance": _provenance(REL_SOURCE_ID),
        "sensitivity": _sensitivity(),
        "plan": _plan(),
        "dependent_unit_ids": (FACT_ID,),
        "authorized": True,
        "relevance": RelevanceState.relevant,
    }
    values.update(overrides)
    return RelationalIdentificationDependency(**values)


def _contract(
    unit: EvidenceUnit,
    dependency: RelationalIdentificationDependency,
    *,
    dialogue_subject: PersonDisplay | None = None,
    dependencies: tuple[ContractDependency, ...] | None = None,
    **overrides: Any,
) -> AnswerContract:
    subject = dialogue_subject if dialogue_subject is not None else _maria()
    if dependencies is None:
        dependencies = derive_dependencies(
            dialogue_subject=subject,
            units=(unit,),
            identification_dependencies=(dependency,),
        )
    values: dict[str, Any] = {
        "decision": AnswerDecision.grounded,
        "reason": AnswerReason.grounded_fact,
        "dialogue_subject": subject,
        "units": (unit,),
        "dependencies": dependencies,
        "identification_dependencies": (dependency,),
        "now": NOW,
    }
    values.update(overrides)
    return AnswerContract(**values)


def test_related_fact_scenario_grounds_fact_with_nonverbal_relationship_hop() -> None:
    """Mandatory core proof for ``¿A qué se dedica la hija de Carmen?``.

    The amended immutable contract is constructed directly (no builder and no
    retrieval/service imports): María's professional fact is the sole
    verbalizable unit and the María→Carmen ``child_of`` hop is a valid
    nonverbal identification dependency.
    """
    fact_unit = _fact_unit()
    dependency = _dependency()
    dependencies = derive_dependencies(
        dialogue_subject=_maria(),
        units=(fact_unit,),
        identification_dependencies=(dependency,),
    )
    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_fact,
        dialogue_subject=_maria(),
        units=(fact_unit,),
        dependencies=dependencies,
        identification_dependencies=(dependency,),
        now=NOW,
    )

    # María's professional fact is the sole verbalizable/claimable unit.
    assert contract.decision is AnswerDecision.grounded
    assert contract.reason is AnswerReason.grounded_fact
    assert contract.dialogue_subject == _maria()
    assert contract.units == (fact_unit,)
    assert len(contract.units) == 1
    unit = contract.units[0]
    assert unit.kind is EvidenceKind.fact
    assert unit.claim_subject_id == MARIA_ID
    assert unit.ownership.owns_claim(MARIA_ID) is True
    assert all(item.kind is not EvidenceKind.relationship for item in contract.units)

    # The María-Carmen relationship is a nonverbal identification dependency,
    # never an EvidenceUnit or renderer/LLM factual content.
    assert not isinstance(dependency, EvidenceUnit)
    assert dependency.is_claimable is False
    assert dependency.verbalizable is False
    assert "claim_text" not in {field.name for field in dataclasses.fields(dependency)}
    assert dependency not in contract.units
    assert contract.identification_dependencies == (dependency,)
    assert dependency.plan == _plan(
        anchor_person_id=CARMEN_ID, target_person_id=MARIA_ID
    )
    assert dependency.ownership.oriented_from_person_id == MARIA_ID
    assert dependency.ownership.oriented_to_person_id == CARMEN_ID
    assert dependency.ownership.oriented_relationship_type is (
        RelationshipType.child_of
    )
    assert dependency.dependent_unit_ids == (FACT_ID,)
    assert dependency.provenance.source_id == REL_SOURCE_ID

    # Dialogue subject and claim subject are preserved as María; Carmen is the
    # related anchor and never promoted.
    assert contract.dialogue_subject.person_id == MARIA_ID
    assert unit.claim_subject_id == contract.dialogue_subject.person_id

    assert contract.source_refs == (
        ContractSourceRef("person", MARIA_ID, "subject"),
        ContractSourceRef("fact", FACT_ID, "verified_fact"),
        ContractSourceRef("source", FACT_SOURCE_ID, "provenance"),
        ContractSourceRef("person", CARMEN_ID, "related"),
        ContractSourceRef("relationship", REL_ID, "verified_fact"),
        ContractSourceRef("source", REL_SOURCE_ID, "provenance"),
    )
    assert contract.validate_source_refs(contract.source_refs) == contract.source_refs

    categories = {
        (item.entity_type, item.entity_id, item.usage_type): item.category
        for item in contract.dependencies
    }
    assert categories[("person", MARIA_ID, "subject")] is (
        DependencyCategory.continuity_revocation
    )
    assert categories[("fact", FACT_ID, "verified_fact")] is (
        DependencyCategory.verbalized_evidence
    )
    assert categories[("person", CARMEN_ID, "related")] is (
        DependencyCategory.identification
    )
    assert categories[("relationship", REL_ID, "verified_fact")] is (
        DependencyCategory.identification
    )
    assert categories[("source", REL_SOURCE_ID, "provenance")] is (
        DependencyCategory.provenance
    )
    assert contract.effective_epistemic_for_unit(FACT_ID) is (
        EpistemicKind.verified_fact
    )


def test_identification_values_are_immutable_and_freeze_input_collections() -> None:
    raw_types = [RelationshipType.child_of]
    raw_dependent = [FACT_ID]
    raw_dependencies = [_dependency()]
    plan = RelatedFactIdentificationPlan(
        anchor_person_id=CARMEN_ID,
        target_person_id=MARIA_ID,
        relationship_types=raw_types,  # type: ignore[arg-type]
    )
    dependency = _dependency(
        plan=plan,
        dependent_unit_ids=raw_dependent,  # type: ignore[arg-type]
    )
    raw_types.append(RelationshipType.parent_of)
    raw_dependent.append(SECOND_REL_ID)
    fact_unit = _fact_unit()
    contract = _contract(
        fact_unit,
        dependency,
        identification_dependencies=raw_dependencies,  # type: ignore[arg-type]
    )
    raw_dependencies.append(_dependency(entity_id=SECOND_REL_ID))

    assert plan.relationship_types == (RelationshipType.child_of,)
    assert dependency.dependent_unit_ids == (FACT_ID,)
    assert contract.identification_dependencies == (dependency,)
    assert isinstance(contract.identification_dependencies, tuple)
    assert isinstance(dependency.ownership, RelationshipOwnership)
    assert dataclasses.is_dataclass(dependency)
    assert dependency.__dataclass_params__.frozen
    assert plan.__dataclass_params__.frozen
    with pytest.raises(dataclasses.FrozenInstanceError):
        dependency.authorized = False  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        plan.anchor_person_id = MARIA_ID  # type: ignore[misc]
    with pytest.raises(AttributeError):
        dependency.dependent_unit_ids.append(FACT_ID)  # type: ignore[attr-defined]
    with pytest.raises(dataclasses.FrozenInstanceError):
        contract.identification_dependencies = ()  # type: ignore[misc]


def test_probable_relationship_downgrades_dependent_fact_and_never_upgrades() -> None:
    # A probable hop reduces a stored-verified fact's effective epistemic to
    # probable_fact (the stored status remains verified, as in production).
    probable_hop = _dependency(
        status=RelationshipStatus.probable,
        epistemic=EpistemicKind.probable_fact,
    )
    downgraded_unit = _fact_unit(
        epistemic=EpistemicKind.probable_fact,
        status=FactStatus.verified,
    )
    contract = _contract(downgraded_unit, probable_hop)
    assert contract.decision is AnswerDecision.grounded
    assert contract.effective_epistemic_for_unit(FACT_ID) is (
        EpistemicKind.probable_fact
    )
    assert contract.units[0].epistemic is EpistemicKind.probable_fact
    assert contract.units[0].status is FactStatus.verified
    assert any(
        ref.entity_type == "relationship"
        and ref.entity_id == REL_ID
        and ref.usage_type == "probable_fact"
        for ref in contract.source_refs
    )

    # A verified hop never upgrades an already-probable fact.
    verified_hop = _dependency()
    probable_unit = _fact_unit(
        epistemic=EpistemicKind.probable_fact,
        status=FactStatus.probable,
    )
    not_upgraded = _contract(probable_unit, verified_hop)
    assert not_upgraded.effective_epistemic_for_unit(FACT_ID) is (
        EpistemicKind.probable_fact
    )
    assert not_upgraded.units[0].epistemic is EpistemicKind.probable_fact
    assert any(
        ref.entity_type == "relationship"
        and ref.entity_id == REL_ID
        and ref.usage_type == "verified_fact"
        for ref in not_upgraded.source_refs
    )

    # A probable hop cannot leave the dependent fact declared verified_fact.
    verified_unit = _fact_unit()
    with pytest.raises(AnswerContractError, match="probable relationship must reduce"):
        _contract(verified_unit, probable_hop)

    # A probable relationship cannot itself be declared verified_fact.
    with pytest.raises(
        AnswerContractError, match="probable relationship cannot be upgraded"
    ):
        _dependency(
            status=RelationshipStatus.probable,
            epistemic=EpistemicKind.verified_fact,
        )


def test_identification_dependency_rejects_invalid_ownership_plan_and_fields() -> None:
    with pytest.raises(AnswerContractError, match="requires RelationshipOwnership"):
        _dependency(ownership=FactOwnership(subject_person_id=MARIA_ID))
    with pytest.raises(
        AnswerContractError, match="requires a RelatedFactIdentificationPlan"
    ):
        _dependency(plan={"anchor_person_id": CARMEN_ID})
    with pytest.raises(AnswerContractError, match="must be a UUID"):
        _dependency(entity_id="not-a-uuid")

    # Endpoint/orientation/type contradictions.
    with pytest.raises(AnswerContractError, match="plan target must match"):
        _dependency(
            ownership=_ownership(
                stored_type=RelationshipType.parent_of,
                person_a_id=CARMEN_ID,
                person_b_id=MARIA_ID,
                oriented_from=CARMEN_ID,
                oriented_to=MARIA_ID,
            ),
            plan=_plan(relationship_types=(RelationshipType.parent_of,)),
        )
    with pytest.raises(AnswerContractError, match="plan anchor must match"):
        _dependency(plan=_plan(anchor_person_id=THIRD_ID))
    with pytest.raises(AnswerContractError, match="must match the identifying"):
        _dependency(plan=_plan(relationship_types=(RelationshipType.parent_of,)))
    with pytest.raises(AnswerContractError, match="relationship type other"):
        _dependency(
            ownership=_ownership(
                stored_type=RelationshipType.other,
                oriented_from=MARIA_ID,
                oriented_to=CARMEN_ID,
            ),
            plan=_plan(relationship_types=(RelationshipType.other,)),
        )

    # Plan validation.
    with pytest.raises(AnswerContractError, match="distinct anchor and target"):
        _plan(anchor_person_id=MARIA_ID, target_person_id=MARIA_ID)
    with pytest.raises(AnswerContractError, match="requires relationship types"):
        _plan(relationship_types=())
    with pytest.raises(AnswerContractError, match="must not repeat a type"):
        _plan(
            relationship_types=(
                RelationshipType.child_of,
                RelationshipType.child_of,
            )
        )
    with pytest.raises(AnswerContractError, match="cannot use relationship type other"):
        _plan(relationship_types=(RelationshipType.other,))

    # Status and epistemic confidence contradictions.
    with pytest.raises(AnswerContractError, match="pending and rejected"):
        _dependency(status=RelationshipStatus.pending)
    with pytest.raises(AnswerContractError, match="pending and rejected"):
        _dependency(status=RelationshipStatus.rejected)
    with pytest.raises(AnswerContractError, match="verified/probable epistemology"):
        _dependency(epistemic=EpistemicKind.claim)
    with pytest.raises(AnswerContractError, match="status and epistemic confidence"):
        _dependency(
            status=RelationshipStatus.verified,
            epistemic=EpistemicKind.probable_fact,
        )

    # Provenance and sensitivity.
    with pytest.raises(AnswerContractError, match="must be a Provenance"):
        _dependency(provenance="source")
    with pytest.raises(AnswerContractError, match="stored provenance source_id"):
        _dependency(provenance=_provenance(None))
    with pytest.raises(AnswerContractError, match="must be a UnitSensitivity"):
        _dependency(sensitivity=SensitivityLevel.low)
    with pytest.raises(AnswerContractError, match="sensitivity-admitted"):
        _dependency(sensitivity=_sensitivity(admitted=False))
    with pytest.raises(AnswerContractError, match="high-sensitivity relationships"):
        _dependency(sensitivity=_sensitivity(level=SensitivityLevel.high))

    # Authorization/relevance and dependent-unit linkage.
    with pytest.raises(AnswerContractError, match="unauthorized identification"):
        _dependency(authorized=False)
    with pytest.raises(AnswerContractError, match="must be a boolean"):
        _dependency(authorized=1)
    with pytest.raises(AnswerContractError, match="only relevant identification"):
        _dependency(relevance=RelevanceState.irrelevant)
    with pytest.raises(AnswerContractError, match="only relevant identification"):
        _dependency(relevance=RelevanceState.indeterminate)
    with pytest.raises(AnswerContractError, match="at least one dependent unit"):
        _dependency(dependent_unit_ids=())
    with pytest.raises(AnswerContractError, match="must not repeat a unit"):
        _dependency(dependent_unit_ids=(FACT_ID, FACT_ID))
    with pytest.raises(AnswerContractError, match="must be a UUID"):
        _dependency(dependent_unit_ids=("fact",))
    with pytest.raises(AnswerContractError, match="cannot be a claimable dependent"):
        _dependency(entity_id=FACT_ID, dependent_unit_ids=(FACT_ID,))


def test_contract_rejects_orphan_duplicate_mismatched_and_claimable_links() -> None:
    fact_unit = _fact_unit()
    dependency = _dependency()

    # Orphan link: dependent fact is not among selected units.
    orphan = _dependency(dependent_unit_ids=(uuid.UUID(int=99),))
    with pytest.raises(AnswerContractError, match="must link to a selected fact unit"):
        derive_dependencies(
            dialogue_subject=_maria(),
            units=(fact_unit,),
            identification_dependencies=(orphan,),
        )

    # Duplicate relationship identity.
    with pytest.raises(AnswerContractError, match="must not repeat a relationship"):
        derive_dependencies(
            dialogue_subject=_maria(),
            units=(fact_unit,),
            identification_dependencies=(dependency, dependency),
        )

    # Two contradictory hops linking the same fact unit.
    second_dependency = _dependency(entity_id=SECOND_REL_ID)
    with pytest.raises(
        AnswerContractError, match="cannot link to multiple identification"
    ):
        derive_dependencies(
            dialogue_subject=_maria(),
            units=(fact_unit,),
            identification_dependencies=(dependency, second_dependency),
        )

    # The hop must never be present as a claimable EvidenceUnit.
    collision_fact = _fact_unit(entity_id=REL_ID)
    with pytest.raises(
        AnswerContractError, match="must not be a claimable evidence unit"
    ):
        derive_dependencies(
            dialogue_subject=_maria(),
            units=(fact_unit, collision_fact),
            identification_dependencies=(dependency,),
        )

    # The plan target must preserve the dialogue subject.
    reversed_dependency = _dependency(
        ownership=_ownership(
            stored_type=RelationshipType.parent_of,
            person_a_id=CARMEN_ID,
            person_b_id=MARIA_ID,
            oriented_from=CARMEN_ID,
            oriented_to=MARIA_ID,
        ),
        plan=_plan(
            anchor_person_id=MARIA_ID,
            target_person_id=CARMEN_ID,
            relationship_types=(RelationshipType.parent_of,),
        ),
    )
    with pytest.raises(
        AnswerContractError, match="plan target must match the dialogue subject"
    ):
        derive_dependencies(
            dialogue_subject=_maria(),
            units=(fact_unit,),
            identification_dependencies=(reversed_dependency,),
        )

    # Dependent fact claim subject cannot diverge from the dialogue subject.
    with pytest.raises(AnswerContractError, match="cross-person evidence"):
        _contract(
            fact_unit,
            _dependency(
                dependent_unit_ids=(FACT_ID,),
                plan=_plan(
                    anchor_person_id=MARIA_ID,
                    target_person_id=CARMEN_ID,
                    relationship_types=(RelationshipType.parent_of,),
                ),
                ownership=_ownership(
                    stored_type=RelationshipType.parent_of,
                    person_a_id=CARMEN_ID,
                    person_b_id=MARIA_ID,
                    oriented_from=CARMEN_ID,
                    oriented_to=MARIA_ID,
                ),
            ),
            dialogue_subject=_carmen(),
        )

    # A non-grounded contract cannot carry identification dependencies.
    with pytest.raises(
        AnswerContractError,
        match="only grounded related-fact contracts may carry identification",
    ):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            identification_dependencies=(dependency,),
            now=NOW,
        )

    # A clock-grounded contract cannot carry identification dependencies.
    with pytest.raises(AnswerContractError, match="clock-grounded answers carry"):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_clock,
            identification_dependencies=(dependency,),
            now=NOW,
        )

    # A related-fact identification dependency requires grounded_fact.
    with pytest.raises(AnswerContractError, match="require a grounded_fact contract"):
        _contract(
            fact_unit,
            dependency,
            reason=AnswerReason.grounded_evidence,
        )


def test_dependency_closure_and_sources_require_mandatory_provenance() -> None:
    fact_unit = _fact_unit()
    dependency = _dependency()
    required = derive_dependencies(
        dialogue_subject=_maria(),
        units=(fact_unit,),
        identification_dependencies=(dependency,),
    )
    relationship_dependency = ContractDependency(
        entity_type="relationship",
        entity_id=REL_ID,
        usage_type="verified_fact",
        category=DependencyCategory.identification,
    )
    relationship_source = ContractDependency(
        entity_type="source",
        entity_id=REL_SOURCE_ID,
        usage_type="provenance",
        category=DependencyCategory.provenance,
    )
    assert relationship_dependency in required
    assert relationship_source in required

    without_relationship = tuple(
        item for item in required if item != relationship_dependency
    )
    with pytest.raises(AnswerContractError, match="grounded dependencies must match"):
        _contract(fact_unit, dependency, dependencies=without_relationship)

    without_relationship_source = tuple(
        item for item in required if item != relationship_source
    )
    with pytest.raises(AnswerContractError, match="grounded dependencies must match"):
        _contract(fact_unit, dependency, dependencies=without_relationship_source)

    wrong_category = ContractDependency(
        entity_type="relationship",
        entity_id=REL_ID,
        usage_type="verified_fact",
        category=DependencyCategory.verbalized_evidence,
    )
    tampered = tuple(
        wrong_category if item == relationship_dependency else item for item in required
    )
    with pytest.raises(AnswerContractError, match="grounded dependencies must match"):
        _contract(fact_unit, dependency, dependencies=tampered)

    injected = (
        *required,
        ContractDependency(
            entity_type="relationship",
            entity_id=SECOND_REL_ID,
            usage_type="verified_fact",
            category=DependencyCategory.identification,
        ),
    )
    with pytest.raises(AnswerContractError, match="grounded dependencies must match"):
        _contract(fact_unit, dependency, dependencies=injected)


def _contract_tuple_order_payload(contract: AnswerContract) -> dict[str, Any]:
    return {
        "units": [
            [unit.kind.value, str(unit.entity_id), unit.claim_text]
            for unit in contract.units
        ],
        "dependent_unit_ids": [
            str(unit_id)
            for dependency in contract.identification_dependencies
            for unit_id in dependency.dependent_unit_ids
        ],
        "dependencies": [
            [
                dependency.entity_type,
                str(dependency.entity_id),
                dependency.usage_type,
                dependency.category.value,
            ]
            for dependency in contract.dependencies
        ],
        "source_refs": [
            [ref.entity_type, str(ref.entity_id), ref.usage_type]
            for ref in contract.source_refs
        ],
    }


def test_multi_target_related_fact_tuple_order_is_stable_across_hash_and_processes(
    tmp_path: Path,
) -> None:
    second_fact_id = uuid.UUID("00000000-0000-0000-0000-000000000013")
    second_source_id = uuid.UUID("00000000-0000-0000-0000-000000000022")
    first_unit = _fact_unit(
        entity_id=FACT_ID,
        claim_text="Es arquitecta",
        provenance=_provenance(FACT_SOURCE_ID),
    )
    second_unit = _fact_unit(
        entity_id=second_fact_id,
        claim_text="Vive en Santa Pola",
        provenance=_provenance(second_source_id),
    )
    dependency = _dependency(dependent_unit_ids=(FACT_ID, second_fact_id))
    units = (first_unit, second_unit)
    dependencies = derive_dependencies(
        dialogue_subject=_maria(),
        units=units,
        identification_dependencies=(dependency,),
    )
    contract = AnswerContract(
        decision=AnswerDecision.grounded,
        reason=AnswerReason.grounded_fact,
        dialogue_subject=_maria(),
        units=units,
        dependencies=dependencies,
        identification_dependencies=(dependency,),
        now=NOW,
    )

    assert [unit.entity_id for unit in contract.units] == [FACT_ID, second_fact_id]
    assert contract.identification_dependencies[0].dependent_unit_ids == (
        FACT_ID,
        second_fact_id,
    )
    expected_source_refs = (
        ContractSourceRef("person", MARIA_ID, "subject"),
        ContractSourceRef("fact", FACT_ID, "verified_fact"),
        ContractSourceRef("source", FACT_SOURCE_ID, "provenance"),
        ContractSourceRef("fact", second_fact_id, "verified_fact"),
        ContractSourceRef("source", second_source_id, "provenance"),
        ContractSourceRef("person", CARMEN_ID, "related"),
        ContractSourceRef("relationship", REL_ID, "verified_fact"),
        ContractSourceRef("source", REL_SOURCE_ID, "provenance"),
    )
    assert contract.source_refs == expected_source_refs
    expected_payload = _contract_tuple_order_payload(contract)
    assert [entry[:2] for entry in expected_payload["dependencies"]] == [
        ["person", str(MARIA_ID)],
        ["fact", str(FACT_ID)],
        ["source", str(FACT_SOURCE_ID)],
        ["fact", str(second_fact_id)],
        ["source", str(second_source_id)],
        ["person", str(CARMEN_ID)],
        ["relationship", str(REL_ID)],
        ["source", str(REL_SOURCE_ID)],
    ]

    repo_root = Path(__file__).resolve().parents[1]
    script = f"""
import json
import uuid
from datetime import UTC, datetime
from app.domain.answer_contract import (
    AnswerContract,
    AnswerDecision,
    AnswerReason,
    EvidenceKind,
    EvidenceUnit,
    FactOwnership,
    PersonDisplay,
    Provenance,
    RelatedFactIdentificationPlan,
    RelationalIdentificationDependency,
    RelationshipOwnership,
    RelevanceState,
    UnitSensitivity,
    derive_dependencies,
)
from app.domain.enums import (
    EpistemicKind,
    FactStatus,
    RelationshipStatus,
    RelationshipType,
    SensitivityLevel,
    SourceType,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
MARIA = uuid.UUID({str(MARIA_ID)!r})
CARMEN = uuid.UUID({str(CARMEN_ID)!r})
FACT_1 = uuid.UUID({str(FACT_ID)!r})
FACT_2 = uuid.UUID({str(second_fact_id)!r})
REL = uuid.UUID({str(REL_ID)!r})
SOURCE_1 = uuid.UUID({str(FACT_SOURCE_ID)!r})
SOURCE_2 = uuid.UUID({str(second_source_id)!r})
REL_SOURCE = uuid.UUID({str(REL_SOURCE_ID)!r})


def provenance(source_id):
    return Provenance(
        source_id=source_id,
        source_type=SourceType.family_member,
        label="family",
    )


def sensitivity():
    return UnitSensitivity(level=SensitivityLevel.low, admitted=True)


def fact_unit(entity_id, claim_text, source_id):
    return EvidenceUnit(
        kind=EvidenceKind.fact,
        entity_id=entity_id,
        claim_subject_id=MARIA,
        claim_text=claim_text,
        epistemic=EpistemicKind.verified_fact,
        status=FactStatus.verified,
        provenance=provenance(source_id),
        ownership=FactOwnership(subject_person_id=MARIA),
        relevance=RelevanceState.relevant,
        sensitivity=sensitivity(),
        authorized=True,
        admitted=True,
    )


units = (
    fact_unit(FACT_1, "Es arquitecta", SOURCE_1),
    fact_unit(FACT_2, "Vive en Santa Pola", SOURCE_2),
)
subject = PersonDisplay(MARIA, "María")
ownership = RelationshipOwnership(
    person_a_id=CARMEN,
    person_b_id=MARIA,
    relationship_type=RelationshipType.parent_of,
    oriented_from_person_id=MARIA,
    oriented_to_person_id=CARMEN,
)
plan = RelatedFactIdentificationPlan(
    anchor_person_id=CARMEN,
    target_person_id=MARIA,
    relationship_types=(RelationshipType.child_of,),
)
dependency = RelationalIdentificationDependency(
    entity_id=REL,
    ownership=ownership,
    status=RelationshipStatus.verified,
    epistemic=EpistemicKind.verified_fact,
    provenance=provenance(REL_SOURCE),
    sensitivity=sensitivity(),
    plan=plan,
    dependent_unit_ids=(FACT_1, FACT_2),
    authorized=True,
    relevance=RelevanceState.relevant,
)
dependencies = derive_dependencies(
    dialogue_subject=subject,
    units=units,
    identification_dependencies=(dependency,),
)
contract = AnswerContract(
    decision=AnswerDecision.grounded,
    reason=AnswerReason.grounded_fact,
    dialogue_subject=subject,
    units=units,
    dependencies=dependencies,
    identification_dependencies=(dependency,),
    now=NOW,
)
payload = {{
    "units": [
        [unit.kind.value, str(unit.entity_id), unit.claim_text]
        for unit in contract.units
    ],
    "dependent_unit_ids": [
        str(unit_id)
        for dependency in contract.identification_dependencies
        for unit_id in dependency.dependent_unit_ids
    ],
    "dependencies": [
        [
            dependency.entity_type,
            str(dependency.entity_id),
            dependency.usage_type,
            dependency.category.value,
        ]
        for dependency in contract.dependencies
    ],
    "source_refs": [
        [ref.entity_type, str(ref.entity_id), ref.usage_type]
        for ref in contract.source_refs
    ],
}}
print(json.dumps(payload, sort_keys=True))
"""
    for seed in ("0", "1", "12345"):
        env = {
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": seed,
            "PYTHONPATH": str(repo_root),
        }
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stderr + result.stdout
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        assert payload == expected_payload
