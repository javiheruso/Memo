"""R3.1c closed relational linguistic presentation tests (pure, non-DB).

Run with ``--noconftest``. Imports run behind the reusable R1 pre-import gate in
an empty temporary working directory with ambient ``MEMO_*`` variables removed
and restored. No database, service, ``.env``, model or provider is accessed.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from tests.r1_test_gate import r1_pre_import_gate

with r1_pre_import_gate() as R1_GATE_STATE:
    from app.domain.answer_contract import (
        AnswerContract,
        AnswerContractError,
        AnswerDecision,
        AnswerReason,
        ContractCopyInputs,
        ContractSourceRef,
        EvidenceKind,
        EvidenceUnit,
        FactOwnership,
        PersonDisplay,
        Provenance,
        QueryCopyClass,
        RelationalLinguisticArticle,
        RelationalLinguisticGender,
        RelationalLinguisticLexeme,
        RelationalLinguisticNumber,
        RelationalLinguisticPresentation,
        RelationshipLabelCode,
        RelevanceState,
        UnitSensitivity,
        derive_dependencies,
    )
    from app.domain.enums import (
        EpistemicKind,
        FactStatus,
        Intent,
        RelationshipStatus,
        RelationshipType,
        SensitivityLevel,
        SourceType,
        invert_relationship_type,
    )
    from app.domain.evidence_metadata import RetrievalOrigin
    from app.relational.connections import ConnectionKind
    from app.relational.retriever import AuthorizedScope
    from app.retrieval.context_builder import (
        AnswerContext,
        FactItem,
        RelationshipItem,
    )
    from app.retrieval.entity_resolver import PersonCandidate, ResolutionKind
    from app.retrieval.fact_topics import FactTopic
    from app.retrieval.query_descriptor import RequestClass
    from app.retrieval.relational_plan import (
        _ROLE_SPECS,
        parse_relational_plan,
    )
    from app.services.admission import EvidenceAdmission
    from app.services.answer_contract_builder import (
        AnswerContractBuilder,
        AnswerContractBuildInput,
        ContractEvidenceRecord,
    )


NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
CARMEN = uuid.UUID("00000000-0000-0000-0000-000000000101")
MARIA = uuid.UUID("00000000-0000-0000-0000-000000000102")
ANTONIO = uuid.UUID("00000000-0000-0000-0000-000000000103")
SOURCE = uuid.UUID("00000000-0000-0000-0000-000000000120")
SOURCE2 = uuid.UUID("00000000-0000-0000-0000-000000000121")
REL_ID = uuid.UUID("00000000-0000-0000-0000-000000000110")
FACT_ID = uuid.UUID("00000000-0000-0000-0000-000000000111")

# All 34 closed lexemes from the existing relational parser vocabulary. Each
# case carries canonical canvas article + lexeme, expected grammatical
# gender/number, the semantic RelationshipLabelCode the builder derives and a
# compatible oriented RelationshipType.
LEXEME_CASES: tuple[
    tuple[
        str,
        RelationalLinguisticLexeme,
        RelationalLinguisticGender,
        RelationalLinguisticNumber,
        RelationshipLabelCode,
        RelationshipType,
    ],
    ...,
] = (
    (
        "el hijo",
        RelationalLinguisticLexeme.hijo,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.child_of,
        RelationshipType.child_of,
    ),
    (
        "la hija",
        RelationalLinguisticLexeme.hija,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.child_of,
        RelationshipType.child_of,
    ),
    (
        "los hijos",
        RelationalLinguisticLexeme.hijos,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.child_of,
        RelationshipType.child_of,
    ),
    (
        "las hijas",
        RelationalLinguisticLexeme.hijas,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.child_of,
        RelationshipType.child_of,
    ),
    (
        "el progenitor",
        RelationalLinguisticLexeme.progenitor,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.parent_of,
        RelationshipType.parent_of,
    ),
    (
        "la progenitora",
        RelationalLinguisticLexeme.progenitora,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.parent_of,
        RelationshipType.parent_of,
    ),
    (
        "la madre",
        RelationalLinguisticLexeme.madre,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.parent_of,
        RelationshipType.parent_of,
    ),
    (
        "el padre",
        RelationalLinguisticLexeme.padre,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.parent_of,
        RelationshipType.parent_of,
    ),
    (
        "las madres",
        RelationalLinguisticLexeme.madres,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.parent_of,
        RelationshipType.parent_of,
    ),
    (
        "los padres",
        RelationalLinguisticLexeme.padres,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.parent_of,
        RelationshipType.parent_of,
    ),
    (
        "el abuelo",
        RelationalLinguisticLexeme.abuelo,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.grandparent_of,
        RelationshipType.grandparent_of,
    ),
    (
        "la abuela",
        RelationalLinguisticLexeme.abuela,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.grandparent_of,
        RelationshipType.grandparent_of,
    ),
    (
        "los abuelos",
        RelationalLinguisticLexeme.abuelos,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.grandparent_of,
        RelationshipType.grandparent_of,
    ),
    (
        "las abuelas",
        RelationalLinguisticLexeme.abuelas,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.grandparent_of,
        RelationshipType.grandparent_of,
    ),
    (
        "el nieto",
        RelationalLinguisticLexeme.nieto,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.grandchild_of,
        RelationshipType.grandchild_of,
    ),
    (
        "la nieta",
        RelationalLinguisticLexeme.nieta,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.grandchild_of,
        RelationshipType.grandchild_of,
    ),
    (
        "los nietos",
        RelationalLinguisticLexeme.nietos,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.grandchild_of,
        RelationshipType.grandchild_of,
    ),
    (
        "las nietas",
        RelationalLinguisticLexeme.nietas,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.grandchild_of,
        RelationshipType.grandchild_of,
    ),
    (
        "el hermano",
        RelationalLinguisticLexeme.hermano,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.sibling_of,
        RelationshipType.sibling_of,
    ),
    (
        "la hermana",
        RelationalLinguisticLexeme.hermana,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.sibling_of,
        RelationshipType.sibling_of,
    ),
    (
        "los hermanos",
        RelationalLinguisticLexeme.hermanos,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.sibling_of,
        RelationshipType.sibling_of,
    ),
    (
        "las hermanas",
        RelationalLinguisticLexeme.hermanas,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.sibling_of,
        RelationshipType.sibling_of,
    ),
    (
        "el esposo",
        RelationalLinguisticLexeme.esposo,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.spouse_of,
        RelationshipType.spouse_of,
    ),
    (
        "la esposa",
        RelationalLinguisticLexeme.esposa,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.spouse_of,
        RelationshipType.spouse_of,
    ),
    (
        "el marido",
        RelationalLinguisticLexeme.marido,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.spouse_of,
        RelationshipType.spouse_of,
    ),
    (
        "la mujer",
        RelationalLinguisticLexeme.mujer,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.spouse_of,
        RelationshipType.spouse_of,
    ),
    (
        "el cónyuge",
        RelationalLinguisticLexeme.conyuge,
        RelationalLinguisticGender.common,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.spouse_of,
        RelationshipType.spouse_of,
    ),
    (
        "los cónyuges",
        RelationalLinguisticLexeme.conyuges,
        RelationalLinguisticGender.common,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.spouse_of,
        RelationshipType.spouse_of,
    ),
    (
        "la pareja",
        RelationalLinguisticLexeme.pareja,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.partner_of,
        RelationshipType.spouse_of,
    ),
    (
        "las parejas",
        RelationalLinguisticLexeme.parejas,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.partner_of,
        RelationshipType.spouse_of,
    ),
    (
        "el amigo",
        RelationalLinguisticLexeme.amigo,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.friend_of,
        RelationshipType.friend_of,
    ),
    (
        "la amiga",
        RelationalLinguisticLexeme.amiga,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.singular,
        RelationshipLabelCode.friend_of,
        RelationshipType.friend_of,
    ),
    (
        "los amigos",
        RelationalLinguisticLexeme.amigos,
        RelationalLinguisticGender.masculine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.friend_of,
        RelationshipType.friend_of,
    ),
    (
        "las amigas",
        RelationalLinguisticLexeme.amigas,
        RelationalLinguisticGender.feminine,
        RelationalLinguisticNumber.plural,
        RelationshipLabelCode.friend_of,
        RelationshipType.friend_of,
    ),
)


def _people() -> tuple[SimpleNamespace, ...]:
    return (
        SimpleNamespace(id=CARMEN, display_name="Carmen"),
        SimpleNamespace(id=MARIA, display_name="María"),
        SimpleNamespace(id=ANTONIO, display_name="Antonio"),
    )


def _source(source_id: uuid.UUID = SOURCE, label: str = "family") -> SimpleNamespace:
    return SimpleNamespace(
        id=source_id,
        person_id=None,
        source_type=SourceType.family_member,
        description=label,
    )


def _admission() -> EvidenceAdmission:
    scope = AuthorizedScope(
        allowed_kinds=frozenset(ConnectionKind),
        allowed_relationship_types=frozenset(
            value.value
            for value in RelationshipType
            if value is not RelationshipType.other
        ),
        allowed_roles=frozenset({"participant", "friend", "family"}),
        authorized_person_ids=frozenset({CARMEN, MARIA, ANTONIO}),
    )
    return EvidenceAdmission(scope)


def _relationship(
    *,
    oriented_type: RelationshipType = RelationshipType.child_of,
    status: RelationshipStatus = RelationshipStatus.verified,
    epistemic: EpistemicKind | None = None,
    source_id: uuid.UUID = SOURCE,
    related_person_id: uuid.UUID = MARIA,
    other_display_name: str = "María",
) -> tuple[RelationshipItem, ContractEvidenceRecord]:
    source = _source(source_id)
    stored_type = invert_relationship_type(oriented_type)
    if epistemic is None:
        epistemic = (
            EpistemicKind.verified_fact
            if status is RelationshipStatus.verified
            else EpistemicKind.probable_fact
        )
    record = SimpleNamespace(
        id=REL_ID,
        person_a_id=CARMEN,
        person_b_id=MARIA,
        relationship_type=stored_type,
        status=status,
        sensitivity_level=SensitivityLevel.low,
        source_id=source_id,
        source=source,
    )
    item = RelationshipItem(
        entity_id=REL_ID,
        other_display_name=other_display_name,
        relationship_type=oriented_type,
        status=status,
        epistemic=epistemic,
        related_person_id=related_person_id,
        source_id=source_id,
        source_type=str(source.source_type.value),
        source_label=source.description,
        person_a_id=CARMEN,
        person_b_id=MARIA,
        stored_relationship_type=stored_type,
        oriented_relationship_type=oriented_type,
        oriented_from_person_id=MARIA,
        oriented_to_person_id=CARMEN,
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=RetrievalOrigin.structured,
    )
    return item, ContractEvidenceRecord(item=item, record=record)


def _fact(
    *,
    subject_person_id: uuid.UUID = MARIA,
    text: str = "Es arquitecta",
    fact_type: str = "profesion",
    source_id: uuid.UUID = SOURCE,
) -> tuple[FactItem, ContractEvidenceRecord]:
    source = _source(source_id)
    record = SimpleNamespace(
        id=FACT_ID,
        subject_person_id=subject_person_id,
        related_person_id=None,
        fact_type=fact_type,
        value_text=text,
        place_text=None,
        status=FactStatus.verified,
        sensitivity_level=SensitivityLevel.low,
        source_id=source_id,
        source=source,
    )
    item = FactItem(
        entity_id=FACT_ID,
        text=text,
        status=FactStatus.verified.value,
        epistemic=EpistemicKind.verified_fact,
        fact_type=fact_type,
        source_id=source_id,
        source_type=str(source.source_type.value),
        source_label=source.description,
        subject_person_id=subject_person_id,
        related_person_id=None,
        sensitivity_level=SensitivityLevel.low,
        retrieval_origin=RetrievalOrigin.structured,
    )
    return item, ContractEvidenceRecord(item=item, record=record)


def _build(
    context: AnswerContext,
    records: list[ContractEvidenceRecord] | tuple[ContractEvidenceRecord, ...] = (),
) -> AnswerContract:
    return AnswerContractBuilder().build(
        AnswerContractBuildInput(
            context=context,
            admission=_admission(),
            evidence=tuple(records),
            people=_people(),
        )
    )


def _relation_person_contract(
    label: str,
    *,
    oriented_type: RelationshipType | None = None,
    probable: bool = False,
) -> AnswerContract:
    plan = parse_relational_plan(f"¿Quién es {label} de Carmen?")
    assert plan is not None
    target_types = tuple(
        RelationshipType(value) for value in plan.target_relationship_types
    )
    chosen_type = oriented_type or target_types[0]
    status = RelationshipStatus.probable if probable else RelationshipStatus.verified
    item, record = _relationship(oriented_type=chosen_type, status=status)
    context = AnswerContext(
        intent=Intent.person_query,
        term="Carmen",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(CARMEN, "Carmen"),
        verified_relations=[] if probable else [item],
        probable_relations=[item] if probable else [],
        related_people=[PersonCandidate(MARIA, "María")],
        relational_pattern="relation_person",
        relation_label=label,
        request_class=RequestClass.relation_person,
        relationship_types=tuple(value.value for value in target_types),
        query_relationship_types=tuple(plan.query_relationship_types),
        dialogue_subject_id=CARMEN,
        claim_subject_id=None,
        now=NOW,
    )
    return _build(context, [record])


def _related_fact_contract(label: str = "la hija") -> AnswerContract:
    plan = parse_relational_plan(f"¿A qué se dedica {label} de Carmen?")
    assert plan is not None
    hop, hop_record = _relationship(
        oriented_type=RelationshipType.child_of,
        source_id=SOURCE2,
        related_person_id=CARMEN,
        other_display_name="Carmen",
    )
    fact_item, fact_record = _fact()
    context = AnswerContext(
        intent=Intent.fact_query,
        term="María",
        resolution=ResolutionKind.resolved,
        request_class=RequestClass.related_fact,
        relational_pattern="related_fact",
        relation_label=plan.role_label,
        fact_topic=FactTopic.occupation,
        fact_types=plan.fact_types,
        relationship_types=plan.target_relationship_types,
        query_relationship_types=plan.query_relationship_types,
        dialogue_subject_id=MARIA,
        claim_subject_id=MARIA,
        related_people=[PersonCandidate(CARMEN, "Carmen")],
        verified_relations=[hop],
        facts=[fact_item],
        now=NOW,
    )
    return _build(context, [hop_record, fact_record])


def _stable_contract_fields(contract: AnswerContract) -> tuple[Any, ...]:
    return (
        contract.decision,
        contract.reason,
        contract.dialogue_subject,
        contract.units,
        contract.candidates,
        contract.dependencies,
        contract.sensitivity,
        contract.continuity,
        contract.expression_allowed,
        contract.now,
        contract.audit,
        contract.identification_dependencies,
        contract.source_refs,
    )


def test_r1_gate_evidence_and_parser_vocabulary_parity() -> None:
    evidence = R1_GATE_STATE.evidence()
    assert evidence["db_access_allowed"] is False
    assert evidence["isolated_environment_applied"] is True
    parser_labels = {spec.label for spec in _ROLE_SPECS.values()}
    assert parser_labels == {member.value for member in RelationalLinguisticLexeme}
    assert {case[1].value for case in LEXEME_CASES} == parser_labels


@pytest.mark.parametrize(
    (
        "phrase",
        "lexeme",
        "gender",
        "number",
        "label_code",
        "oriented_type",
    ),
    LEXEME_CASES,
)
def test_all_parser_lexemes_build_closed_presentation_and_ground_contract(
    phrase: str,
    lexeme: RelationalLinguisticLexeme,
    gender: RelationalLinguisticGender,
    number: RelationalLinguisticNumber,
    label_code: RelationshipLabelCode,
    oriented_type: RelationshipType,
) -> None:
    article, lexeme_text = phrase.split(" ", 1)
    presentation = RelationalLinguisticPresentation.from_lexeme(
        lexeme_text,
        label_code=label_code,
        article=article,
    )
    assert presentation.article is RelationalLinguisticArticle(article)
    assert presentation.lexeme is lexeme
    assert presentation.grammatical_gender is gender
    assert presentation.grammatical_number is number
    assert presentation.label_code is label_code
    assert presentation.supports_relationship_type(oriented_type)

    contract = _relation_person_contract(phrase, oriented_type=oriented_type)
    assert contract.decision is AnswerDecision.grounded
    assert contract.copy_inputs.relationship_label is label_code
    assert contract.copy_inputs.relational_presentation == presentation
    assert contract.units[0].kind is EvidenceKind.relationship
    assert contract.dialogue_subject == PersonDisplay(CARMEN, "Carmen")
    assert contract.units[0].claim_subject_id == MARIA


def test_articleless_pronouns_common_gender_and_pareja_both_orientations() -> None:
    articleless = _relation_person_contract("hija")
    presentation = articleless.copy_inputs.relational_presentation
    assert presentation is not None
    assert presentation.article is None
    assert presentation.lexeme is RelationalLinguisticLexeme.hija
    assert presentation.label_code is RelationshipLabelCode.child_of

    for article in ("el", "la"):
        common = RelationalLinguisticPresentation.from_lexeme(
            "cónyuge",
            label_code=RelationshipLabelCode.spouse_of,
            article=article,
        )
        assert common.grammatical_gender is RelationalLinguisticGender.common
        assert common.article is RelationalLinguisticArticle(article)

    for oriented_type in (RelationshipType.spouse_of, RelationshipType.partner_of):
        partner = _relation_person_contract("la pareja", oriented_type=oriented_type)
        partner_presentation = partner.copy_inputs.relational_presentation
        assert partner_presentation is not None
        assert partner_presentation.label_code is RelationshipLabelCode.partner_of
        assert partner_presentation.supports_relationship_type(oriented_type)
        assert partner.copy_inputs.relationship_label is (
            RelationshipLabelCode.partner_of
        )


def test_inverse_relations_preserve_parser_orientation_and_subjects() -> None:
    daughter = _relation_person_contract(
        "la hija", oriented_type=RelationshipType.child_of
    )
    mother = _relation_person_contract(
        "la madre", oriented_type=RelationshipType.parent_of
    )
    daughter_presentation = daughter.copy_inputs.relational_presentation
    mother_presentation = mother.copy_inputs.relational_presentation
    assert daughter_presentation is not None
    assert mother_presentation is not None
    assert daughter_presentation.lexeme is RelationalLinguisticLexeme.hija
    assert mother_presentation.lexeme is RelationalLinguisticLexeme.madre
    assert daughter_presentation.label_code is RelationshipLabelCode.child_of
    assert mother_presentation.label_code is RelationshipLabelCode.parent_of
    assert daughter.units[0].ownership.oriented_relationship_type is (
        RelationshipType.child_of
    )
    assert mother.units[0].ownership.oriented_relationship_type is (
        RelationshipType.parent_of
    )
    # Presentation changes neither subjects nor orientation.
    assert daughter.dialogue_subject == mother.dialogue_subject
    assert daughter.units[0].claim_subject_id == mother.units[0].claim_subject_id
    assert daughter.units[0].ownership.oriented_from_person_id == MARIA
    assert mother.units[0].ownership.oriented_from_person_id == MARIA


def test_presentation_does_not_change_sources_dependencies_confidence_or_audit() -> (
    None
):
    verified = _relation_person_contract("la hija")
    verified_without = dataclasses.replace(
        verified,
        copy_inputs=dataclasses.replace(
            verified.copy_inputs, relational_presentation=None
        ),
    )
    assert verified.copy_inputs.relational_presentation is not None
    assert verified_without.copy_inputs.relational_presentation is None
    assert _stable_contract_fields(verified) == _stable_contract_fields(
        verified_without
    )
    assert verified.source_refs == verified_without.source_refs
    assert verified.dependencies == verified_without.dependencies
    assert verified.effective_epistemic_for_unit(REL_ID) is (
        verified_without.effective_epistemic_for_unit(REL_ID)
    )
    assert verified.audit == verified_without.audit

    probable = _relation_person_contract("la hija", probable=True)
    probable_without = dataclasses.replace(
        probable,
        copy_inputs=dataclasses.replace(
            probable.copy_inputs, relational_presentation=None
        ),
    )
    probable_presentation = probable.copy_inputs.relational_presentation
    assert probable_presentation is not None
    assert probable_presentation.label_code is RelationshipLabelCode.child_of
    assert _stable_contract_fields(probable) == _stable_contract_fields(
        probable_without
    )
    assert probable.effective_epistemic_for_unit(REL_ID) is (
        EpistemicKind.probable_fact
    )
    assert (
        ContractSourceRef("relationship", REL_ID, "probable_fact")
        in probable.source_refs
    )
    assert (
        ContractSourceRef("relationship", REL_ID, "verified_fact")
        not in probable.source_refs
    )


def test_related_fact_propagates_presentation_without_structural_change() -> None:
    contract = _related_fact_contract("la hija")
    presentation = contract.copy_inputs.relational_presentation
    assert contract.decision is AnswerDecision.grounded
    assert contract.reason is AnswerReason.grounded_fact
    assert presentation is not None
    assert presentation.lexeme is RelationalLinguisticLexeme.hija
    assert presentation.article is RelationalLinguisticArticle.la
    assert presentation.label_code is RelationshipLabelCode.child_of
    assert [unit.kind for unit in contract.units] == [EvidenceKind.fact]
    assert len(contract.identification_dependencies) == 1
    assert (
        contract.identification_dependencies[0].ownership.oriented_relationship_type
        is RelationshipType.child_of
    )
    assert contract.source_refs == (
        ContractSourceRef("person", MARIA, "subject"),
        ContractSourceRef("fact", FACT_ID, "verified_fact"),
        ContractSourceRef("source", SOURCE, "provenance"),
        ContractSourceRef("person", CARMEN, "related"),
        ContractSourceRef("relationship", REL_ID, "verified_fact"),
        ContractSourceRef("source", SOURCE2, "provenance"),
    )

    without = dataclasses.replace(
        contract,
        copy_inputs=dataclasses.replace(
            contract.copy_inputs, relational_presentation=None
        ),
    )
    assert _stable_contract_fields(contract) == _stable_contract_fields(without)


def test_contradictory_hija_hijo_same_hop_are_presentation_only() -> None:
    daughter = _relation_person_contract("la hija")
    son = _relation_person_contract("el hijo")
    daughter_presentation = daughter.copy_inputs.relational_presentation
    son_presentation = son.copy_inputs.relational_presentation
    assert daughter_presentation is not None
    assert son_presentation is not None
    assert daughter_presentation.lexeme is RelationalLinguisticLexeme.hija
    assert son_presentation.lexeme is RelationalLinguisticLexeme.hijo
    assert daughter_presentation.grammatical_gender is (
        RelationalLinguisticGender.feminine
    )
    assert son_presentation.grammatical_gender is (RelationalLinguisticGender.masculine)
    assert daughter_presentation.label_code is RelationshipLabelCode.child_of
    assert son_presentation.label_code is RelationshipLabelCode.child_of

    # Both queries retrieve the same semantic child_of hop. No verified gender
    # distinction exists in stored evidence, and presentation data cannot
    # manufacture one: evidence, sources, dependencies, confidence and subjects
    # are identical.
    assert _stable_contract_fields(daughter) == _stable_contract_fields(son)
    assert daughter.copy_inputs.relationship_label is (
        son.copy_inputs.relationship_label
    )
    assert daughter.units[0].ownership == son.units[0].ownership
    assert daughter.dialogue_subject == son.dialogue_subject
    assert daughter.units[0].claim_subject_id == son.units[0].claim_subject_id
    field_names = {field.name for field in dataclasses.fields(daughter_presentation)}
    assert not (field_names & {"person_id", "display_name", "name", "gender_verified"})


def test_missing_and_tampered_incompatible_builder_labels_omit_presentation() -> None:
    # Missing label keeps the old constructor-compatible contract.
    plan = parse_relational_plan("¿Quién es la hija de Carmen?")
    assert plan is not None
    item, record = _relationship()
    base_context = AnswerContext(
        intent=Intent.person_query,
        term="Carmen",
        resolution=ResolutionKind.resolved,
        person=PersonCandidate(CARMEN, "Carmen"),
        verified_relations=[item],
        related_people=[PersonCandidate(MARIA, "María")],
        relational_pattern="relation_person",
        request_class=RequestClass.relation_person,
        relationship_types=("child_of",),
        query_relationship_types=("parent_of",),
        dialogue_subject_id=CARMEN,
        claim_subject_id=None,
        now=NOW,
    )
    without_label = _build(base_context, [record])
    assert without_label.decision is AnswerDecision.grounded
    assert without_label.copy_inputs.relationship_label is None
    assert without_label.copy_inputs.relational_presentation is None

    tampered_labels = (
        "la madre",
        "la hijo",
        "inventada",
        "la hija de Carmen",
        "mi hija",
        "el/la hija",
        123,
        "",
        None,
    )
    baseline_fields = _stable_contract_fields(without_label)
    for raw_label in tampered_labels:
        context = dataclasses.replace(base_context, relation_label=raw_label)
        contract = _build(context, [record])
        assert contract.decision is AnswerDecision.grounded
        assert contract.copy_inputs.relational_presentation is None
        assert _stable_contract_fields(contract) == baseline_fields


def test_core_rejects_tampered_incompatible_and_missing_context_presentation() -> None:
    presentation = RelationalLinguisticPresentation.from_lexeme(
        "hija", label_code=RelationshipLabelCode.child_of, article="la"
    )
    # Frozen/slotted deep immutability.
    assert dataclasses.is_dataclass(presentation)
    assert presentation.__dataclass_params__.frozen
    assert not hasattr(presentation, "__dict__")
    with pytest.raises(dataclasses.FrozenInstanceError):
        presentation.lexeme = RelationalLinguisticLexeme.hijo  # type: ignore[misc]
    assert all(
        not isinstance(getattr(presentation, field.name), (list, dict, set))
        for field in dataclasses.fields(presentation)
    )

    # Invalid lexeme/gender/number/article/label tampering fails closed.
    with pytest.raises(AnswerContractError, match="grammatical_gender"):
        RelationalLinguisticPresentation(
            label_code=RelationshipLabelCode.child_of,
            lexeme=RelationalLinguisticLexeme.hija,
            grammatical_gender=RelationalLinguisticGender.masculine,
            grammatical_number=RelationalLinguisticNumber.singular,
            article=RelationalLinguisticArticle.la,
        )
    with pytest.raises(AnswerContractError, match="grammatical_number"):
        RelationalLinguisticPresentation(
            label_code=RelationshipLabelCode.child_of,
            lexeme=RelationalLinguisticLexeme.hija,
            grammatical_gender=RelationalLinguisticGender.feminine,
            grammatical_number=RelationalLinguisticNumber.plural,
            article=RelationalLinguisticArticle.la,
        )
    with pytest.raises(AnswerContractError, match="article number"):
        RelationalLinguisticPresentation(
            label_code=RelationshipLabelCode.child_of,
            lexeme=RelationalLinguisticLexeme.hijas,
            grammatical_gender=RelationalLinguisticGender.feminine,
            grammatical_number=RelationalLinguisticNumber.plural,
            article=RelationalLinguisticArticle.la,
        )
    with pytest.raises(AnswerContractError, match="article gender"):
        RelationalLinguisticPresentation(
            label_code=RelationshipLabelCode.child_of,
            lexeme=RelationalLinguisticLexeme.hija,
            grammatical_gender=RelationalLinguisticGender.feminine,
            grammatical_number=RelationalLinguisticNumber.singular,
            article=RelationalLinguisticArticle.el,
        )
    with pytest.raises(AnswerContractError, match="incompatible"):
        RelationalLinguisticPresentation(
            label_code=RelationshipLabelCode.parent_of,
            lexeme=RelationalLinguisticLexeme.hija,
            grammatical_gender=RelationalLinguisticGender.feminine,
            grammatical_number=RelationalLinguisticNumber.singular,
            article=RelationalLinguisticArticle.la,
        )
    with pytest.raises(AnswerContractError, match="semantic label other"):
        RelationalLinguisticPresentation.from_lexeme(
            "hija", label_code=RelationshipLabelCode.other
        )
    with pytest.raises(ValueError):
        RelationalLinguisticLexeme("daughter")
    with pytest.raises(AnswerContractError, match="must be a"):
        ContractCopyInputs(relational_presentation={"lexeme": "hija"})  # type: ignore[arg-type]
    with pytest.raises(AnswerContractError, match="must match"):
        ContractCopyInputs(
            relationship_label=RelationshipLabelCode.parent_of,
            relational_presentation=presentation,
        )
    with pytest.raises(AnswerContractError, match="must be one of"):
        RelationalLinguisticPresentation.from_lexeme("daughter", label_code="child_of")

    # Presentation is automatically tied to semantic RelationshipLabelCode
    # when the caller supplies only the presentation.
    copy = ContractCopyInputs(relational_presentation=presentation)
    assert copy.relationship_label is presentation.label_code

    # Incompatible oriented unit evidence fails closed at contract level.
    contract = _relation_person_contract("la hija")
    incompatible = RelationalLinguisticPresentation.from_lexeme(
        "madre", label_code=RelationshipLabelCode.parent_of, article="la"
    )
    with pytest.raises(
        AnswerContractError, match="incompatible with the oriented relationship type"
    ):
        dataclasses.replace(
            contract,
            copy_inputs=dataclasses.replace(
                contract.copy_inputs,
                relationship_label=RelationshipLabelCode.parent_of,
                relational_presentation=incompatible,
            ),
        )

    # Non-grounded contracts and grounded contracts without oriented
    # relationship evidence cannot carry the presentation.
    with pytest.raises(AnswerContractError, match="requires a grounded relationship"):
        AnswerContract(
            decision=AnswerDecision.abstain,
            reason=AnswerReason.no_data,
            copy_inputs=ContractCopyInputs(relational_presentation=presentation),
            now=NOW,
        )
    subject = PersonDisplay(MARIA, "María")
    fact_unit = EvidenceUnit(
        kind=EvidenceKind.fact,
        entity_id=FACT_ID,
        claim_subject_id=MARIA,
        claim_text="Es arquitecta",
        epistemic=EpistemicKind.verified_fact,
        status=FactStatus.verified,
        provenance=Provenance(
            source_id=SOURCE,
            source_type=SourceType.family_member,
            label="family",
        ),
        ownership=FactOwnership(subject_person_id=MARIA),
        relevance=RelevanceState.relevant,
        sensitivity=UnitSensitivity(level=SensitivityLevel.low, admitted=True),
        authorized=True,
        admitted=True,
    )
    dependencies = derive_dependencies(dialogue_subject=subject, units=(fact_unit,))
    with pytest.raises(
        AnswerContractError, match="requires oriented relationship evidence"
    ):
        AnswerContract(
            decision=AnswerDecision.grounded,
            reason=AnswerReason.grounded_fact,
            dialogue_subject=subject,
            units=(fact_unit,),
            dependencies=dependencies,
            copy_inputs=ContractCopyInputs(relational_presentation=presentation),
            now=NOW,
        )


def test_old_constructors_remain_compatible_and_semantic_code_is_kept() -> None:
    copy_default = ContractCopyInputs()
    assert copy_default.relational_presentation is None
    copy_semantic = ContractCopyInputs(
        relationship_label=RelationshipLabelCode.child_of
    )
    assert copy_semantic.relationship_label is RelationshipLabelCode.child_of
    assert copy_semantic.relational_presentation is None

    # Positional compatibility for pre-R3.1c ContractCopyInputs fields.
    copy_positional = ContractCopyInputs(
        QueryCopyClass.relation_person,
        None,
        None,
        None,
        RelationshipLabelCode.child_of,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    assert copy_positional.relationship_label is RelationshipLabelCode.child_of
    assert copy_positional.relational_presentation is None

    old_contract = AnswerContract(
        decision=AnswerDecision.abstain,
        reason=AnswerReason.no_data,
        now=NOW,
    )
    assert old_contract.copy_inputs.relational_presentation is None

    presentation_contract = _relation_person_contract("la hija")
    assert presentation_contract.copy_inputs.relationship_label is (
        RelationshipLabelCode.child_of
    )
    assert presentation_contract.copy_inputs.relational_presentation is not None
    assert presentation_contract.copy_inputs.relational_presentation.label_code is (
        presentation_contract.copy_inputs.relationship_label
    )
    # No verified gender is inferred from display names.
    assert presentation_contract.units[0].display.other_person == PersonDisplay(
        MARIA, "María"
    )
