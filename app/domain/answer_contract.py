"""Immutable internal answer contract core (R3.1 + isolated R3.1a adaptation).

This module defines the closed, frozen value types that describe what an
assistant answer may and may not say during one turn. R3.1a applies the R2.1
amendment: optional ``dialogue_subject`` is separated from per-unit
``claim_subject_id``, display/copy inputs are typed and immutable, dependency
categories and mandatory provenance are explicit, and only the dialogue subject
may carry ``person:subject`` source usage. It is deliberately pure:
there is no database access, retrieval, responder, provider, or persistence
code here. Construction is expected to happen in product code at the documented
answer boundary, after authorization, admission, sensitivity and relevance
evaluation have already produced validated decisions.

The contract is a closed decision system:

* ``grounded``: supported by validated evidence or the code-provided clock.
* ``abstain``: no claim is justified; a typed reason is required.
* ``clarify``: disambiguation or clarification is required before any claim.
* ``social``: non-personal conversational turn with no stored-data claims.
* ``sensitive``: the person explicitly raised a configured sensitive topic.

Relevant existing public enums are reused (``EpistemicKind``, status enums,
``RelationshipType``, ``SourceType``, ``SensitivityLevel``). Trust, admission,
sensitivity, relevance and continuity policy logic is not reimplemented here.

All collections reachable from a contract are immutable tuples and every value
type is a frozen, slotted dataclass. There are no reachable mutable lists,
dicts or sets, and no field can be assigned after construction.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import Any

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
    invert_relationship_type,
)


class AnswerContractError(ValueError):
    """Raised when a contract value violates an R3.1 invariant."""


class AnswerDecision(StrEnum):
    """Closed decision set. No other answer decision may be emitted."""

    grounded = "grounded"
    abstain = "abstain"
    clarify = "clarify"
    social = "social"
    sensitive = "sensitive"


class AnswerReason(StrEnum):
    """Typed reason code supporting exactly one closed decision."""

    # Grounded
    grounded_evidence = "grounded_evidence"
    grounded_person = "grounded_person"
    grounded_fact = "grounded_fact"
    grounded_relationship = "grounded_relationship"
    grounded_memory = "grounded_memory"
    grounded_event = "grounded_event"
    grounded_media = "grounded_media"
    grounded_clock = "grounded_clock"

    # Abstain subtypes
    no_data = "no_data"
    not_found = "not_found"
    irrelevant_evidence = "irrelevant_evidence"
    indeterminate_relevance = "indeterminate_relevance"
    unverified_ownership = "unverified_ownership"
    unavailable_access = "unavailable_access"
    unauthorized_access = "unauthorized_access"
    revoked_dependency = "revoked_dependency"
    unsupported_answer_class = "unsupported_answer_class"

    # Clarify subtypes
    ambiguous_person = "ambiguous_person"
    identity_conflict = "identity_conflict"
    missing_subject = "missing_subject"
    unintelligible_input = "unintelligible_input"

    # Social subtypes
    greeting = "greeting"
    thanks = "thanks"
    farewell = "farewell"
    acknowledgement = "acknowledgement"
    general_chat = "general_chat"
    no_stored_data_social = "no_stored_data_social"

    # Sensitive subtypes
    sensitive_topic_requested = "sensitive_topic_requested"
    sensitive_topic_generic = "sensitive_topic_generic"


_GROUNDED_REASONS = frozenset(
    {
        AnswerReason.grounded_evidence,
        AnswerReason.grounded_person,
        AnswerReason.grounded_fact,
        AnswerReason.grounded_relationship,
        AnswerReason.grounded_memory,
        AnswerReason.grounded_event,
        AnswerReason.grounded_media,
        AnswerReason.grounded_clock,
    }
)
_ABSTAIN_REASONS = frozenset(
    {
        AnswerReason.no_data,
        AnswerReason.not_found,
        AnswerReason.irrelevant_evidence,
        AnswerReason.indeterminate_relevance,
        AnswerReason.unverified_ownership,
        AnswerReason.unavailable_access,
        AnswerReason.unauthorized_access,
        AnswerReason.revoked_dependency,
        AnswerReason.unsupported_answer_class,
    }
)
_CLARIFY_REASONS = frozenset(
    {
        AnswerReason.ambiguous_person,
        AnswerReason.identity_conflict,
        AnswerReason.missing_subject,
        AnswerReason.unintelligible_input,
    }
)
_SOCIAL_REASONS = frozenset(
    {
        AnswerReason.greeting,
        AnswerReason.thanks,
        AnswerReason.farewell,
        AnswerReason.acknowledgement,
        AnswerReason.general_chat,
        AnswerReason.no_stored_data_social,
    }
)
_SENSITIVE_REASONS = frozenset(
    {
        AnswerReason.sensitive_topic_requested,
        AnswerReason.sensitive_topic_generic,
    }
)

ALLOWED_REASONS_BY_DECISION: Mapping[AnswerDecision, frozenset[AnswerReason]] = (
    MappingProxyType(
        {
            AnswerDecision.grounded: _GROUNDED_REASONS,
            AnswerDecision.abstain: _ABSTAIN_REASONS,
            AnswerDecision.clarify: _CLARIFY_REASONS,
            AnswerDecision.social: _SOCIAL_REASONS,
            AnswerDecision.sensitive: _SENSITIVE_REASONS,
        }
    )
)

# Normative decision precedence. The first applicable decision wins.
DECISION_PRECEDENCE: tuple[AnswerDecision, ...] = (
    AnswerDecision.sensitive,
    AnswerDecision.clarify,
    AnswerDecision.social,
    AnswerDecision.grounded,
    AnswerDecision.abstain,
)


class RelevanceState(StrEnum):
    """Closed three-state relevance classification."""

    relevant = "relevant"
    irrelevant = "irrelevant"
    indeterminate = "indeterminate"


class EvidenceKind(StrEnum):
    """Original record kind preserved by each claimable evidence unit."""

    fact = "fact"
    relationship = "relationship"
    memory = "memory"
    event = "event"
    media = "media"


class EvidenceOrigin(StrEnum):
    """Whether an item may become evidence.

    User-authored text, conversation history, provisional referents and
    assistant prose are represented explicitly so fail-closed validation can
    reject them instead of treating them as confirmed knowledge.
    """

    stored_record = "stored_record"
    stored_dependency = "stored_dependency"
    user_message = "user_message"
    conversation_history = "conversation_history"
    provisional_referent = "provisional_referent"
    assistant_prose = "assistant_prose"


_TRUSTED_EVIDENCE_ORIGINS = frozenset(
    {EvidenceOrigin.stored_record, EvidenceOrigin.stored_dependency}
)
_UNTRUSTED_EVIDENCE_ORIGINS = frozenset(
    {
        EvidenceOrigin.user_message,
        EvidenceOrigin.conversation_history,
        EvidenceOrigin.provisional_referent,
        EvidenceOrigin.assistant_prose,
    }
)


class ExpressionMode(StrEnum):
    """Permitted expression modes. Free generation is intentionally absent."""

    deterministic = "deterministic"
    constrained_rewrite = "constrained_rewrite"
    experimental_provider_adaptation = "experimental_provider_adaptation"


_DEFAULT_EXPRESSION_MODES: tuple[ExpressionMode, ...] = (ExpressionMode.deterministic,)


class DependencyCategory(StrEnum):
    """Closed dependency categories required by R2.1 section 6.1.

    The persisted source shape remains ``ResponseSourceRef``; this category is
    immutable contract metadata and never adds a persisted field.
    """

    verbalized_evidence = "verbalized_evidence"
    verbalized = "verbalized_evidence"
    identification = "identification"
    identification_dependency = "identification"
    provenance = "provenance"
    provenance_dependency = "provenance"
    continuity_revocation = "continuity_revocation"
    continuity = "continuity_revocation"


class QueryCopyClass(StrEnum):
    """Closed server-derived query/copy classes for contract-only rendering."""

    person_identity = "person_identity"
    identity = "person_identity"
    person_overview = "person_overview"
    overview = "person_overview"
    fact_topic = "fact_topic"
    fact = "fact_topic"
    fact_general = "fact_general"
    general_fact = "fact_general"
    event = "event"
    media = "media"
    memory_activity = "memory_activity"
    memory_recall = "memory_recall"
    relation_person = "relation_person"
    related_fact = "related_fact"
    relationship_role = "relationship_role"
    relationship = "relationship_role"
    continuation = "continuation"
    orientation = "orientation"
    not_found = "not_found"
    ambiguous_person = "ambiguous_person"
    ambiguous = "ambiguous_person"
    missing_subject = "missing_subject"
    unintelligible_input = "unintelligible_input"
    identity_conflict = "identity_conflict"
    clarification = "clarification"
    social = "social"
    sensitive = "sensitive"
    abstain = "abstain"


class FollowUpTopic(StrEnum):
    """Closed carry-topic code; the renderer owns the Spanish noun phrase."""

    preference = "preference"
    dislike = "dislike"
    hobby = "hobby"
    food = "food"
    drink = "drink"
    music = "music"
    childhood = "childhood"
    place = "place"
    occupation = "occupation"
    habit = "habit"
    belief = "belief"
    value = "value"
    conversation = "conversation"
    family = "family"
    general = "general"


class RelationshipLabelCode(StrEnum):
    """Closed relation-label code; values match existing relationship types."""

    parent_of = "parent_of"
    child_of = "child_of"
    grandparent_of = "grandparent_of"
    grandchild_of = "grandchild_of"
    sibling_of = "sibling_of"
    spouse_of = "spouse_of"
    partner_of = "partner_of"
    friend_of = "friend_of"
    other = "other"


class RelationshipRoleCode(StrEnum):
    """Closed role-query code from the existing parser vocabulary."""

    marido = "marido"
    esposo = "esposo"
    esposa = "esposa"
    mujer = "mujer"
    conyuge = "cónyuge"
    pareja = "pareja"

    @classmethod
    def _missing_(cls, value: object) -> RelationshipRoleCode | None:
        if isinstance(value, str) and value.strip().lower() == "conyuge":
            return cls.conyuge
        return None


class RelationalLinguisticArticle(StrEnum):
    """Closed Spanish article vocabulary captured by the relational parser."""

    el = "el"
    la = "la"
    los = "los"
    las = "las"


class RelationalLinguisticLexeme(StrEnum):
    """Closed Spanish relation lexeme vocabulary from ``relational_plan``.

    Values are the canonical parser labels. Accentless ``conyuge`` variants are
    accepted as aliases without introducing free-form text.
    """

    hijo = "hijo"
    hija = "hija"
    hijos = "hijos"
    hijas = "hijas"
    progenitor = "progenitor"
    progenitora = "progenitora"
    madre = "madre"
    padre = "padre"
    madres = "madres"
    padres = "padres"
    abuelo = "abuelo"
    abuela = "abuela"
    abuelos = "abuelos"
    abuelas = "abuelas"
    nieto = "nieto"
    nieta = "nieta"
    nietos = "nietos"
    nietas = "nietas"
    hermano = "hermano"
    hermana = "hermana"
    hermanos = "hermanos"
    hermanas = "hermanas"
    esposo = "esposo"
    esposa = "esposa"
    marido = "marido"
    mujer = "mujer"
    conyuge = "cónyuge"
    conyuges = "cónyuges"
    pareja = "pareja"
    parejas = "parejas"
    amigo = "amigo"
    amiga = "amiga"
    amigos = "amigos"
    amigas = "amigas"

    @classmethod
    def _missing_(cls, value: object) -> RelationalLinguisticLexeme | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip().lower()
        aliases = {
            "conyuge": cls.conyuge,
            "conyuges": cls.conyuges,
        }
        return aliases.get(normalized)


class RelationalLinguisticGender(StrEnum):
    """Grammatical gender of the closed relation lexeme (not person gender)."""

    masculine = "masculine"
    feminine = "feminine"
    common = "common"


class RelationalLinguisticNumber(StrEnum):
    """Grammatical number of the closed relation lexeme."""

    singular = "singular"
    plural = "plural"


_RELATIONAL_ARTICLE_SPECS: Mapping[
    RelationalLinguisticArticle,
    tuple[RelationalLinguisticGender, RelationalLinguisticNumber],
] = MappingProxyType(
    {
        RelationalLinguisticArticle.el: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
        ),
        RelationalLinguisticArticle.la: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
        ),
        RelationalLinguisticArticle.los: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
        ),
        RelationalLinguisticArticle.las: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
        ),
    }
)

_RELATIONAL_LEXEME_SPECS: Mapping[
    RelationalLinguisticLexeme,
    tuple[
        RelationalLinguisticGender,
        RelationalLinguisticNumber,
        tuple[RelationshipLabelCode, ...],
    ],
] = MappingProxyType(
    {
        RelationalLinguisticLexeme.hijo: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.child_of,),
        ),
        RelationalLinguisticLexeme.hija: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.child_of,),
        ),
        RelationalLinguisticLexeme.hijos: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.child_of,),
        ),
        RelationalLinguisticLexeme.hijas: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.child_of,),
        ),
        RelationalLinguisticLexeme.progenitor: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.parent_of,),
        ),
        RelationalLinguisticLexeme.progenitora: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.parent_of,),
        ),
        RelationalLinguisticLexeme.madre: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.parent_of,),
        ),
        RelationalLinguisticLexeme.padre: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.parent_of,),
        ),
        RelationalLinguisticLexeme.madres: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.parent_of,),
        ),
        RelationalLinguisticLexeme.padres: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.parent_of,),
        ),
        RelationalLinguisticLexeme.abuelo: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.grandparent_of,),
        ),
        RelationalLinguisticLexeme.abuela: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.grandparent_of,),
        ),
        RelationalLinguisticLexeme.abuelos: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.grandparent_of,),
        ),
        RelationalLinguisticLexeme.abuelas: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.grandparent_of,),
        ),
        RelationalLinguisticLexeme.nieto: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.grandchild_of,),
        ),
        RelationalLinguisticLexeme.nieta: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.grandchild_of,),
        ),
        RelationalLinguisticLexeme.nietos: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.grandchild_of,),
        ),
        RelationalLinguisticLexeme.nietas: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.grandchild_of,),
        ),
        RelationalLinguisticLexeme.hermano: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.sibling_of,),
        ),
        RelationalLinguisticLexeme.hermana: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.sibling_of,),
        ),
        RelationalLinguisticLexeme.hermanos: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.sibling_of,),
        ),
        RelationalLinguisticLexeme.hermanas: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.sibling_of,),
        ),
        RelationalLinguisticLexeme.esposo: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.spouse_of,),
        ),
        RelationalLinguisticLexeme.esposa: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.spouse_of,),
        ),
        RelationalLinguisticLexeme.marido: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.spouse_of,),
        ),
        RelationalLinguisticLexeme.mujer: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.spouse_of,),
        ),
        RelationalLinguisticLexeme.conyuge: (
            RelationalLinguisticGender.common,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.spouse_of,),
        ),
        RelationalLinguisticLexeme.conyuges: (
            RelationalLinguisticGender.common,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.spouse_of,),
        ),
        RelationalLinguisticLexeme.pareja: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (
                RelationshipLabelCode.spouse_of,
                RelationshipLabelCode.partner_of,
            ),
        ),
        RelationalLinguisticLexeme.parejas: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (
                RelationshipLabelCode.spouse_of,
                RelationshipLabelCode.partner_of,
            ),
        ),
        RelationalLinguisticLexeme.amigo: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.friend_of,),
        ),
        RelationalLinguisticLexeme.amiga: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.singular,
            (RelationshipLabelCode.friend_of,),
        ),
        RelationalLinguisticLexeme.amigos: (
            RelationalLinguisticGender.masculine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.friend_of,),
        ),
        RelationalLinguisticLexeme.amigas: (
            RelationalLinguisticGender.feminine,
            RelationalLinguisticNumber.plural,
            (RelationshipLabelCode.friend_of,),
        ),
    }
)


@dataclass(frozen=True, slots=True)
class RelationalLinguisticPresentation:
    """Closed, copy-only Spanish relational phrasing from authorized parsers.

    The representation preserves only the grammatical surface form of a
    relational query (optional article, closed lexeme, grammatical gender and
    number) plus the semantic ``RelationshipLabelCode`` it presents. It is
    presentation data, never evidence: it carries no person ids, names,
    endpoints, provenance or confidence, and it cannot infer a person's gender
    from a name or turn a user presupposition into a verified fact.
    """

    label_code: RelationshipLabelCode
    lexeme: RelationalLinguisticLexeme
    grammatical_gender: RelationalLinguisticGender
    grammatical_number: RelationalLinguisticNumber
    article: RelationalLinguisticArticle | None = None

    def __post_init__(self) -> None:
        if isinstance(self.label_code, RelationshipType):
            label_code = RelationshipLabelCode(self.label_code.value)
        else:
            label_code = _coerce_enum(
                RelationshipLabelCode, self.label_code, "label_code"
            )
        if label_code is RelationshipLabelCode.other:
            raise AnswerContractError(
                "relational linguistic presentation cannot use semantic label other"
            )
        object.__setattr__(self, "label_code", label_code)

        lexeme = _coerce_enum(RelationalLinguisticLexeme, self.lexeme, "lexeme")
        object.__setattr__(self, "lexeme", lexeme)
        gender = _coerce_enum(
            RelationalLinguisticGender,
            self.grammatical_gender,
            "grammatical_gender",
        )
        object.__setattr__(self, "grammatical_gender", gender)
        number = _coerce_enum(
            RelationalLinguisticNumber,
            self.grammatical_number,
            "grammatical_number",
        )
        object.__setattr__(self, "grammatical_number", number)

        expected_gender, expected_number, compatible_labels = _RELATIONAL_LEXEME_SPECS[
            lexeme
        ]
        if gender is not expected_gender:
            raise AnswerContractError(
                "relational linguistic presentation grammatical_gender "
                "does not match the closed lexeme vocabulary"
            )
        if number is not expected_number:
            raise AnswerContractError(
                "relational linguistic presentation grammatical_number "
                "does not match the closed lexeme vocabulary"
            )
        if label_code not in compatible_labels:
            raise AnswerContractError(
                "relational linguistic presentation label_code is incompatible "
                "with the closed lexeme vocabulary"
            )

        if self.article is not None:
            article = _coerce_enum(RelationalLinguisticArticle, self.article, "article")
            object.__setattr__(self, "article", article)
            article_gender, article_number = _RELATIONAL_ARTICLE_SPECS[article]
            if article_number is not number:
                raise AnswerContractError(
                    "relational linguistic presentation article number "
                    "must match the lexeme number"
                )
            if (
                expected_gender is not RelationalLinguisticGender.common
                and article_gender is not expected_gender
            ):
                raise AnswerContractError(
                    "relational linguistic presentation article gender "
                    "must match the lexeme grammatical gender"
                )

    @classmethod
    def from_lexeme(
        cls,
        lexeme: RelationalLinguisticLexeme | str,
        *,
        label_code: RelationshipLabelCode | RelationshipType | str,
        article: RelationalLinguisticArticle | str | None = None,
    ) -> RelationalLinguisticPresentation:
        """Build a presentation from the closed lexeme metadata table."""
        normalized_lexeme = _coerce_enum(RelationalLinguisticLexeme, lexeme, "lexeme")
        gender, number, _ = _RELATIONAL_LEXEME_SPECS[normalized_lexeme]
        return cls(
            label_code=label_code,
            lexeme=normalized_lexeme,
            grammatical_gender=gender,
            grammatical_number=number,
            article=article,
        )

    @property
    def compatible_label_codes(self) -> tuple[RelationshipLabelCode, ...]:
        return _RELATIONAL_LEXEME_SPECS[self.lexeme][2]

    @property
    def compatible_relationship_types(self) -> tuple[RelationshipType, ...]:
        return tuple(
            RelationshipType(code.value) for code in self.compatible_label_codes
        )

    def supports_relationship_type(
        self, relationship_type: RelationshipType | RelationshipLabelCode | str
    ) -> bool:
        if isinstance(relationship_type, (RelationshipLabelCode, RelationshipType)):
            value = relationship_type.value
        elif isinstance(relationship_type, str):
            value = relationship_type
        else:
            return False
        return value in {code.value for code in self.compatible_label_codes}


class SocialCopyVariant(StrEnum):
    """Closed social/non-personal copy variants."""

    general_greeting = "general_greeting"
    greeting = "general_greeting"
    thanks = "thanks"
    farewell = "farewell"
    acknowledgement = "acknowledgement"
    affirmation = "affirmation"
    negation = "negation"
    personal_comment = "personal_comment"
    continuation = "continuation"
    topic_suggestion = "topic_suggestion"
    topic_rejection = "topic_rejection"
    do_you_know = "do_you_know"
    invented_memory_refusal = "invented_memory_refusal"
    no_stored_data_continuation = "no_stored_data_continuation"


class SensitiveCopyVariant(StrEnum):
    """Closed sensitive copy variants (requested/generic x question/statement)."""

    requested_question = "requested_question"
    requested_statement = "requested_statement"
    generic_question = "generic_question"
    generic_statement = "generic_statement"


class AbstainCopyVariant(StrEnum):
    """Closed abstain copy variants derived from reason and query class."""

    no_data = "no_data"
    not_found = "not_found"
    irrelevant_evidence = "irrelevant_evidence"
    indeterminate_relevance = "indeterminate_relevance"
    unverified_ownership = "unverified_ownership"
    unavailable_access = "unavailable_access"
    unauthorized_access = "unauthorized_access"
    revoked_dependency = "revoked_dependency"
    unsupported_answer_class = "unsupported_answer_class"
    subject_only_no_data = "subject_only_no_data"
    follow_up_topic_no_data = "follow_up_topic_no_data"


class ClarificationCopyVariant(StrEnum):
    """Closed clarification copy variants."""

    ambiguous_person = "ambiguous_person"
    identity_conflict = "identity_conflict"
    missing_subject = "missing_subject"
    unintelligible_input = "unintelligible_input"


def _coerce_tuple(value: Any, field_name: str) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, bytearray, Mapping)):
        raise AnswerContractError(f"{field_name} must be an immutable sequence")
    if isinstance(value, tuple):
        return value
    try:
        return tuple(value)
    except TypeError as exc:
        raise AnswerContractError(
            f"{field_name} must be an immutable sequence"
        ) from exc


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise AnswerContractError(f"{field_name} must be a boolean")
    return value


def _require_uuid(value: Any, field_name: str) -> uuid.UUID:
    if not isinstance(value, uuid.UUID):
        raise AnswerContractError(f"{field_name} must be a UUID")
    return value


def _require_non_empty_str(value: Any, field_name: str, *, strip: bool = False) -> str:
    if not isinstance(value, str):
        raise AnswerContractError(f"{field_name} must be a string")
    if not value.strip():
        raise AnswerContractError(f"{field_name} must not be empty")
    return value.strip() if strip else value


def _require_optional_non_empty_str(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    return _require_non_empty_str(value, field_name)


def _require_trusted_display_name(value: Any, field_name: str) -> str:
    value = _require_non_empty_str(value, field_name)
    if len(value) > 200:
        raise AnswerContractError(f"{field_name} must be a bounded display name")
    if any(ord(char) < 32 for char in value):
        raise AnswerContractError(f"{field_name} must not contain control characters")
    return value


def _require_bounded_copy_text(
    value: Any, field_name: str, *, max_length: int = 120
) -> str:
    if not isinstance(value, str):
        raise AnswerContractError(f"{field_name} must be a string")
    if not value.strip():
        raise AnswerContractError(f"{field_name} must not be empty")
    if any(ord(char) < 32 for char in value):
        raise AnswerContractError(f"{field_name} must not contain control characters")
    normalized = value.strip()
    if len(normalized) > max_length:
        raise AnswerContractError(f"{field_name} must be a bounded copy value")
    return normalized


def _require_optional_bounded_copy_text(
    value: Any, field_name: str, *, max_length: int = 120
) -> str | None:
    if value is None:
        return None
    return _require_bounded_copy_text(value, field_name, max_length=max_length)


def _require_utc_datetime(value: Any, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise AnswerContractError(f"{field_name} must be a datetime value")
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise AnswerContractError(f"{field_name} must be a timezone-aware UTC datetime")
    return value


def _coerce_enum(enum_type: type[Enum], value: Any, field_name: str) -> Any:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(str(item.value) for item in enum_type)
        raise AnswerContractError(f"{field_name} must be one of: {allowed}") from exc


def _enum_value(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


@dataclass(frozen=True, slots=True)
class PersonDisplay:
    """Trusted stored/validated person identity used only for display."""

    person_id: uuid.UUID
    display_name: str

    def __post_init__(self) -> None:
        _require_uuid(self.person_id, "person_id")
        _require_trusted_display_name(self.display_name, "display_name")

    @property
    def is_trusted(self) -> bool:
        return True


# Read-only compatibility name from the original R3.1 core. It is the same
# immutable value type and carries no ownership authority by itself.
VerifiedSubject = PersonDisplay


@dataclass(frozen=True, slots=True)
class UntrustedCopyText:
    """Explicitly untrusted, copy-only text (never evidence or trusted copy)."""

    text: str

    def __post_init__(self) -> None:
        _require_bounded_copy_text(self.text, "text", max_length=240)

    @property
    def trusted(self) -> bool:
        return False

    @property
    def copy_only(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class UntrustedClarificationCopy:
    """Untrusted conversational referent surface/description for clarification.

    It is deliberately a distinct type from stored ``PersonDisplay`` names,
    unit factual fields and provenance labels. It can only enter a frozen
    clarification copy input and never contributes evidence, dependencies,
    sources, relevance or audit entries.
    """

    surface: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        _require_optional_bounded_copy_text(self.surface, "surface", max_length=200)
        _require_optional_bounded_copy_text(
            self.description, "description", max_length=200
        )
        if self.surface is None and self.description is None:
            raise AnswerContractError(
                "untrusted clarification copy requires a surface or description"
            )

    @property
    def trusted(self) -> bool:
        return False

    @property
    def copy_only(self) -> bool:
        return True


# Compatibility aliases for callers that use a shorter name.
UntrustedCopy = UntrustedCopyText
UntrustedReferentCopy = UntrustedClarificationCopy


@dataclass(frozen=True, slots=True)
class ClarificationCandidate:
    """Validated candidate reference used only for clarification decisions."""

    person_id: uuid.UUID
    display_name: str

    def __post_init__(self) -> None:
        _require_uuid(self.person_id, "person_id")
        _require_trusted_display_name(self.display_name, "display_name")

    @property
    def display(self) -> PersonDisplay:
        return PersonDisplay(self.person_id, self.display_name)


@dataclass(frozen=True, slots=True)
class ContractSourceRef:
    """Immutable ``ResponseSourceRef``-compatible truthful source reference."""

    entity_type: str
    entity_id: uuid.UUID
    usage_type: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.entity_type, "entity_type", strip=True)
        _require_uuid(self.entity_id, "entity_id")
        _require_optional_non_empty_str(self.usage_type, "usage_type")


def _default_dependency_category(
    entity_type: str, usage_type: str | None
) -> DependencyCategory:
    if entity_type == "source" or usage_type == "provenance":
        return DependencyCategory.provenance
    if entity_type == "person":
        if usage_type in ("subject", "candidate"):
            return DependencyCategory.continuity_revocation
        return DependencyCategory.identification
    return DependencyCategory.verbalized_evidence


@dataclass(frozen=True, slots=True)
class ContractDependency:
    """One entity or provenance source required by a claim or continuity carry.

    ``category`` is immutable contract metadata for the four R2.1 dependency
    categories. When omitted it is deterministically derived from entity type
    and usage; an explicit value still has to match the contract's required
    dependency closure.
    """

    entity_type: str
    entity_id: uuid.UUID
    usage_type: str | None = None
    category: DependencyCategory | None = None

    def __post_init__(self) -> None:
        _require_non_empty_str(self.entity_type, "entity_type", strip=True)
        _require_uuid(self.entity_id, "entity_id")
        _require_optional_non_empty_str(self.usage_type, "usage_type")
        if self.category is None:
            normalized = _default_dependency_category(self.entity_type, self.usage_type)
        else:
            normalized = _coerce_enum(DependencyCategory, self.category, "category")
        object.__setattr__(self, "category", normalized)

    @property
    def dependency_category(self) -> DependencyCategory:
        return self.category  # type: ignore[return-value]

    @property
    def categories(self) -> frozenset[DependencyCategory]:
        return frozenset({self.dependency_category})


@dataclass(frozen=True, slots=True)
class Provenance:
    """Preserved original provenance; missing values are never inferred."""

    source_id: uuid.UUID | None = None
    source_type: SourceType | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        if self.source_id is not None:
            _require_uuid(self.source_id, "source_id")
        if self.source_type is not None:
            source_type = _coerce_enum(SourceType, self.source_type, "source_type")
            object.__setattr__(self, "source_type", source_type)
        if self.label is not None:
            _require_non_empty_str(self.label, "label")


@dataclass(frozen=True, slots=True)
class ParticipantRole:
    """One memory/event participant with its preserved original role."""

    person_id: uuid.UUID
    role: str | None = None

    def __post_init__(self) -> None:
        _require_uuid(self.person_id, "person_id")
        _require_optional_non_empty_str(self.role, "role")


@dataclass(frozen=True, slots=True)
class MediaParticipant:
    """One media participant with its preserved primary flag."""

    person_id: uuid.UUID
    is_primary: bool = False

    def __post_init__(self) -> None:
        _require_uuid(self.person_id, "person_id")
        _require_bool(self.is_primary, "is_primary")


def _freeze_person_displays(people: Any, field_name: str) -> tuple[PersonDisplay, ...]:
    items = _coerce_tuple(people, field_name)
    seen: set[uuid.UUID] = set()
    for person in items:
        if not isinstance(person, PersonDisplay):
            raise AnswerContractError(
                f"{field_name} entries must be PersonDisplay values"
            )
        if person.person_id in seen:
            raise AnswerContractError(f"{field_name} must not repeat a person")
        seen.add(person.person_id)
    return items


@dataclass(frozen=True, slots=True)
class FactDisplay:
    """Display snapshot for stored fact content; factual text stays claim_text."""

    related_person: PersonDisplay | None = None

    def __post_init__(self) -> None:
        if self.related_person is not None and not isinstance(
            self.related_person, PersonDisplay
        ):
            raise AnswerContractError("related_person must be a PersonDisplay value")


@dataclass(frozen=True, slots=True)
class RelationshipDisplay:
    """Display snapshot for relationship copy without re-reading records."""

    other_person: PersonDisplay | None = None
    person_a: PersonDisplay | None = None
    person_b: PersonDisplay | None = None
    role_code: RelationshipRoleCode | None = None
    label_code: RelationshipLabelCode | None = None

    def __post_init__(self) -> None:
        for field_name in ("other_person", "person_a", "person_b"):
            value = getattr(self, field_name)
            if value is not None and not isinstance(value, PersonDisplay):
                raise AnswerContractError(f"{field_name} must be a PersonDisplay value")
        if self.role_code is not None:
            role = self._coerce_role_code(self.role_code)
            object.__setattr__(self, "role_code", role)
        if self.label_code is not None:
            if isinstance(self.label_code, RelationshipType):
                code = RelationshipLabelCode(self.label_code.value)
            else:
                code = _coerce_enum(
                    RelationshipLabelCode,
                    self.label_code,
                    "label_code",
                )
            object.__setattr__(self, "label_code", code)
        if (
            self.other_person is None
            and self.person_a is None
            and self.person_b is None
        ):
            raise AnswerContractError(
                "relationship display requires at least one person display"
            )
        if (self.person_a is None) != (self.person_b is None):
            raise AnswerContractError(
                "relationship display must keep both endpoint displays or neither"
            )

    @staticmethod
    def _coerce_role_code(value: Any) -> RelationshipRoleCode:
        if isinstance(value, RelationshipRoleCode):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "conyuge":
                normalized = "cónyuge"
            try:
                return RelationshipRoleCode(normalized)
            except ValueError as exc:
                allowed = ", ".join(member.value for member in RelationshipRoleCode)
                raise AnswerContractError(
                    f"role_code must be one of: {allowed}"
                ) from exc
        allowed = ", ".join(member.value for member in RelationshipRoleCode)
        raise AnswerContractError(f"role_code must be one of: {allowed}")


@dataclass(frozen=True, slots=True)
class MemoryDisplay:
    """Display snapshot for stored memory copy; narrative stays claim_text.

    ``verbalizable_participants`` is an optional per-memory projection of the
    admitted related participants whose names a future renderer may verbalize.
    It is metadata only: it never replaces the original participant list,
    ownership roles, dependencies, provenance or sources.
    """

    title: str | None = None
    participants: tuple[PersonDisplay, ...] = ()
    verbalizable_participants: tuple[PersonDisplay, ...] = ()

    def __post_init__(self) -> None:
        if self.title is not None:
            _require_non_empty_str(self.title, "title")
        participants = _freeze_person_displays(self.participants, "participants")
        object.__setattr__(self, "participants", participants)
        verbalizable = _freeze_person_displays(
            self.verbalizable_participants, "verbalizable_participants"
        )
        participants_by_id = {
            participant.person_id: participant for participant in participants
        }
        for projected in verbalizable:
            original = participants_by_id.get(projected.person_id)
            if original is None:
                raise AnswerContractError(
                    "memory verbalizable participants must be original record "
                    "participants"
                )
            if original != projected:
                raise AnswerContractError(
                    "memory verbalizable participant display must match the "
                    "original display"
                )
        object.__setattr__(self, "verbalizable_participants", verbalizable)

    @property
    def verbalizable_related_participants(self) -> tuple[PersonDisplay, ...]:
        """Compatibility alias for the per-memory verbalizable projection."""

        return self.verbalizable_participants


@dataclass(frozen=True, slots=True)
class EventDisplay:
    """Display snapshot for stored event copy with a UTC start time."""

    title: str
    start_at: datetime
    participants: tuple[PersonDisplay, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty_str(self.title, "title")
        start_at = _require_utc_datetime(self.start_at, "start_at")
        object.__setattr__(self, "start_at", start_at)
        participants = _freeze_person_displays(self.participants, "participants")
        object.__setattr__(self, "participants", participants)


@dataclass(frozen=True, slots=True)
class MediaDisplay:
    """Metadata-only media display snapshot; no image interpretation."""

    media_type: MediaType
    approx_date: date | None = None
    place_text: str | None = None
    participants: tuple[PersonDisplay, ...] = ()

    def __post_init__(self) -> None:
        media_type = _coerce_enum(MediaType, self.media_type, "media_type")
        object.__setattr__(self, "media_type", media_type)
        if self.approx_date is not None and not isinstance(self.approx_date, date):
            raise AnswerContractError("approx_date must be a date value")
        if isinstance(self.approx_date, datetime):
            raise AnswerContractError(
                "approx_date must be a date value, not a datetime"
            )
        if self.place_text is not None:
            place_text = _require_bounded_copy_text(
                self.place_text, "place_text", max_length=200
            )
            object.__setattr__(self, "place_text", place_text)
        participants = _freeze_person_displays(self.participants, "participants")
        object.__setattr__(self, "participants", participants)


@dataclass(frozen=True, slots=True)
class FactOwnership:
    """Fact ownership from the original record.

    ``subject_person_id`` is the owner/subject. ``related_person_id`` is only a
    target/reference and never becomes the owner by implication.
    """

    subject_person_id: uuid.UUID
    related_person_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        _require_uuid(self.subject_person_id, "subject_person_id")
        if self.related_person_id is not None:
            _require_uuid(self.related_person_id, "related_person_id")

    def owns_claim(self, person_id: uuid.UUID) -> bool:
        return person_id == self.subject_person_id


@dataclass(frozen=True, slots=True)
class RelationshipOwnership:
    """Oriented two-endpoint relationship ownership from the stored record."""

    person_a_id: uuid.UUID
    person_b_id: uuid.UUID
    relationship_type: RelationshipType
    oriented_from_person_id: uuid.UUID
    oriented_to_person_id: uuid.UUID

    def __post_init__(self) -> None:
        _require_uuid(self.person_a_id, "person_a_id")
        _require_uuid(self.person_b_id, "person_b_id")
        relationship_type = _coerce_enum(
            RelationshipType, self.relationship_type, "relationship_type"
        )
        object.__setattr__(self, "relationship_type", relationship_type)
        _require_uuid(self.oriented_from_person_id, "oriented_from_person_id")
        _require_uuid(self.oriented_to_person_id, "oriented_to_person_id")
        if self.person_a_id == self.person_b_id:
            raise AnswerContractError(
                "relationship ownership requires two distinct endpoints"
            )
        stored_pair = {self.person_a_id, self.person_b_id}
        oriented_pair = {
            self.oriented_from_person_id,
            self.oriented_to_person_id,
        }
        if oriented_pair != stored_pair or (
            self.oriented_from_person_id == self.oriented_to_person_id
        ):
            raise AnswerContractError(
                "relationship orientation must preserve the stored endpoints"
            )

    @property
    def oriented_relationship_type(self) -> RelationshipType:
        if self.oriented_from_person_id == self.person_a_id:
            return self.relationship_type
        return invert_relationship_type(self.relationship_type)

    def owns_claim(self, person_id: uuid.UUID) -> bool:
        # A claim about a relationship is oriented from the claimed subject.
        return person_id == self.oriented_from_person_id


def _validate_participant_roles(
    participants: tuple[ParticipantRole, ...], field_name: str
) -> None:
    if not participants:
        raise AnswerContractError(
            f"{field_name} must keep at least one original participant"
        )
    seen: set[uuid.UUID] = set()
    for participant in participants:
        if not isinstance(participant, ParticipantRole):
            raise AnswerContractError(
                f"{field_name} entries must be ParticipantRole values"
            )
        if participant.person_id in seen:
            raise AnswerContractError(f"{field_name} must not repeat a person")
        seen.add(participant.person_id)


@dataclass(frozen=True, slots=True)
class MemoryOwnership:
    """Structured memory ownership; participants and roles are never flattened."""

    participants: tuple[ParticipantRole, ...]

    def __post_init__(self) -> None:
        participants = _coerce_tuple(self.participants, "participants")
        _validate_participant_roles(participants, "participants")
        object.__setattr__(self, "participants", participants)

    def owns_claim(self, person_id: uuid.UUID) -> bool:
        return any(
            participant.person_id == person_id for participant in self.participants
        )


@dataclass(frozen=True, slots=True)
class EventOwnership:
    """Structured event ownership; participants and roles are never flattened."""

    participants: tuple[ParticipantRole, ...]

    def __post_init__(self) -> None:
        participants = _coerce_tuple(self.participants, "participants")
        _validate_participant_roles(participants, "participants")
        object.__setattr__(self, "participants", participants)

    def owns_claim(self, person_id: uuid.UUID) -> bool:
        return any(
            participant.person_id == person_id for participant in self.participants
        )


@dataclass(frozen=True, slots=True)
class MediaOwnership:
    """Structured media ownership preserving every participant and is_primary."""

    participants: tuple[MediaParticipant, ...]

    def __post_init__(self) -> None:
        participants = _coerce_tuple(self.participants, "participants")
        if not participants:
            raise AnswerContractError(
                "media ownership must keep at least one original participant"
            )
        seen: set[uuid.UUID] = set()
        for participant in participants:
            if not isinstance(participant, MediaParticipant):
                raise AnswerContractError(
                    "media participants must be MediaParticipant values"
                )
            if participant.person_id in seen:
                raise AnswerContractError("media participants must not repeat a person")
            seen.add(participant.person_id)
        object.__setattr__(self, "participants", participants)

    def owns_claim(self, person_id: uuid.UUID) -> bool:
        return any(
            participant.person_id == person_id for participant in self.participants
        )


EvidenceOwnership = (
    FactOwnership
    | RelationshipOwnership
    | MemoryOwnership
    | EventOwnership
    | MediaOwnership
)


@dataclass(frozen=True, slots=True)
class UnitSensitivity:
    """Sensitivity handling finalized before evidence enters the contract."""

    level: SensitivityLevel
    admitted: bool
    redacted: bool = False

    def __post_init__(self) -> None:
        level = _coerce_enum(SensitivityLevel, self.level, "level")
        object.__setattr__(self, "level", level)
        _require_bool(self.admitted, "admitted")
        _require_bool(self.redacted, "redacted")


@dataclass(frozen=True, slots=True)
class RelevanceAudit:
    """Non-citable audit metadata for excluded relevance classifications.

    Audit entries are never claimable units and never contribute source
    references or expression material.
    """

    entity_type: EvidenceKind
    entity_id: uuid.UUID
    state: RelevanceState
    reason: str | None = None

    def __post_init__(self) -> None:
        entity_type = _coerce_enum(EvidenceKind, self.entity_type, "entity_type")
        object.__setattr__(self, "entity_type", entity_type)
        _require_uuid(self.entity_id, "entity_id")
        state = _coerce_enum(RelevanceState, self.state, "state")
        if state not in (
            RelevanceState.irrelevant,
            RelevanceState.indeterminate,
        ):
            raise AnswerContractError(
                "relevance audit may retain only irrelevant or indeterminate items"
            )
        object.__setattr__(self, "state", state)
        _require_optional_non_empty_str(self.reason, "reason")


@dataclass(frozen=True, slots=True)
class RelatedFactIdentificationPlan:
    """Exact typed relationship plan identifying one nonverbal relation hop.

    Only the ``related_fact`` shape is representable: one target person reached
    from one distinct anchor person through an exact allowlist of oriented
    relationship types. ``other`` is never an identifying relationship type.
    """

    anchor_person_id: uuid.UUID
    target_person_id: uuid.UUID
    relationship_types: tuple[RelationshipType, ...]

    def __post_init__(self) -> None:
        _require_uuid(self.anchor_person_id, "anchor_person_id")
        _require_uuid(self.target_person_id, "target_person_id")
        if self.anchor_person_id == self.target_person_id:
            raise AnswerContractError(
                "related_fact identification plan requires distinct anchor and target"
            )
        raw_types = _coerce_tuple(self.relationship_types, "relationship_types")
        if not raw_types:
            raise AnswerContractError(
                "related_fact identification plan requires relationship types"
            )
        normalized: list[RelationshipType] = []
        seen: set[RelationshipType] = set()
        for value in raw_types:
            relationship_type = _coerce_enum(
                RelationshipType, value, "relationship_types"
            )
            if relationship_type is RelationshipType.other:
                raise AnswerContractError(
                    "related_fact identification plan cannot use relationship type other"
                )
            if relationship_type in seen:
                raise AnswerContractError(
                    "related_fact plan relationship_types must not repeat a type"
                )
            seen.add(relationship_type)
            normalized.append(relationship_type)
        object.__setattr__(self, "relationship_types", tuple(normalized))


@dataclass(frozen=True, slots=True)
class RelationalIdentificationDependency:
    """Nonverbal relationship hop supporting already-selected related-fact units.

    This is deliberately not an ``EvidenceUnit``: it has no claim text, display,
    factual payload or renderer/LLM content and is never added to
    ``AnswerContract.units``. It exists only to preserve the identifying
    relationship hop, its original-record ownership/orientation, confidence,
    sensitivity, provenance source and exact plan linkage as a supporting
    dependency and truthful source for one or more selected related-fact units.
    """

    entity_id: uuid.UUID
    ownership: RelationshipOwnership
    status: RelationshipStatus
    epistemic: EpistemicKind
    provenance: Provenance
    sensitivity: UnitSensitivity
    plan: RelatedFactIdentificationPlan
    dependent_unit_ids: tuple[uuid.UUID, ...]
    authorized: bool
    relevance: RelevanceState

    def __post_init__(self) -> None:
        _require_uuid(self.entity_id, "entity_id")
        if not isinstance(self.ownership, RelationshipOwnership):
            raise AnswerContractError(
                "identification dependency requires RelationshipOwnership"
            )
        if not isinstance(self.plan, RelatedFactIdentificationPlan):
            raise AnswerContractError(
                "identification dependency requires a RelatedFactIdentificationPlan"
            )

        status = _coerce_enum(RelationshipStatus, self.status, "status")
        from app.policies.trust import (
            epistemic_kind_for_relationship,
            is_answerable_relationship_status,
        )

        if not is_answerable_relationship_status(status):
            raise AnswerContractError(
                "pending and rejected relationships cannot identify a fact"
            )
        object.__setattr__(self, "status", status)

        epistemic = _coerce_enum(EpistemicKind, self.epistemic, "epistemic")
        object.__setattr__(self, "epistemic", epistemic)
        if epistemic not in (
            EpistemicKind.verified_fact,
            EpistemicKind.probable_fact,
        ):
            raise AnswerContractError(
                "identification dependency keeps verified/probable epistemology"
            )
        expected_epistemic = epistemic_kind_for_relationship(status)
        if epistemic is not expected_epistemic:
            if (
                expected_epistemic is EpistemicKind.probable_fact
                and epistemic is EpistemicKind.verified_fact
            ):
                raise AnswerContractError(
                    "a probable relationship cannot be upgraded to verified_fact"
                )
            raise AnswerContractError(
                "identification dependency status and epistemic confidence must agree"
            )

        orientation = self.ownership
        if orientation.relationship_type is RelationshipType.other or (
            orientation.oriented_relationship_type is RelationshipType.other
        ):
            raise AnswerContractError(
                "relationship type other cannot identify a related-fact dependency"
            )
        if self.plan.target_person_id != orientation.oriented_from_person_id:
            raise AnswerContractError(
                "identification plan target must match the oriented-from endpoint"
            )
        if self.plan.anchor_person_id != orientation.oriented_to_person_id:
            raise AnswerContractError(
                "identification plan anchor must match the oriented-to endpoint"
            )
        if {orientation.person_a_id, orientation.person_b_id} != {
            self.plan.anchor_person_id,
            self.plan.target_person_id,
        }:
            raise AnswerContractError(
                "identification plan endpoints must match original-record endpoints"
            )
        if orientation.oriented_relationship_type not in self.plan.relationship_types:
            raise AnswerContractError(
                "relationship type must match the identifying related-fact plan"
            )

        if not isinstance(self.provenance, Provenance):
            raise AnswerContractError("provenance must be a Provenance value")
        if self.provenance.source_id is None:
            raise AnswerContractError(
                "identification dependency requires stored provenance source_id"
            )

        sensitivity = self.sensitivity
        if not isinstance(sensitivity, UnitSensitivity):
            raise AnswerContractError("sensitivity must be a UnitSensitivity value")
        if not sensitivity.admitted:
            raise AnswerContractError(
                "identification dependency must be sensitivity-admitted"
            )
        if sensitivity.level is SensitivityLevel.high:
            raise AnswerContractError(
                "high-sensitivity relationships cannot identify a related-fact dependency"
            )

        raw_ids = _coerce_tuple(self.dependent_unit_ids, "dependent_unit_ids")
        if not raw_ids:
            raise AnswerContractError(
                "identification dependency requires at least one dependent unit"
            )
        dependent_ids: list[uuid.UUID] = []
        seen_ids: set[uuid.UUID] = set()
        for value in raw_ids:
            _require_uuid(value, "dependent_unit_ids entry")
            if value in seen_ids:
                raise AnswerContractError("dependent_unit_ids must not repeat a unit")
            seen_ids.add(value)
            dependent_ids.append(value)
        if self.entity_id in seen_ids:
            raise AnswerContractError(
                "identification dependency cannot be a claimable dependent unit"
            )
        object.__setattr__(self, "dependent_unit_ids", tuple(dependent_ids))

        _require_bool(self.authorized, "authorized")
        if not self.authorized:
            raise AnswerContractError(
                "unauthorized identification dependencies cannot enter a contract"
            )
        relevance = _coerce_enum(RelevanceState, self.relevance, "relevance")
        object.__setattr__(self, "relevance", relevance)
        if relevance is not RelevanceState.relevant:
            raise AnswerContractError(
                "only relevant identification dependencies may enter a contract"
            )

    @property
    def is_claimable(self) -> bool:
        return False

    @property
    def verbalizable(self) -> bool:
        return False

    @property
    def source_usage_type(self) -> str:
        return self.epistemic.value


@dataclass(frozen=True, slots=True)
class EvidenceUnit:
    """One validated, claimable evidence item for a grounded contract.

    Every ownership projection comes from the original record. A unit carries
    its relevance, confidence/epistemic kind, preserved status, provenance,
    sensitivity handling and explicit claim subject. Construction fails closed
    for unauthorized, irrelevant, unowned, sensitivity-blocked, untrusted or
    certainty-upgraded items.
    """

    kind: EvidenceKind
    entity_id: uuid.UUID
    claim_subject_id: uuid.UUID | None
    claim_text: str
    epistemic: EpistemicKind
    status: Any
    provenance: Provenance
    ownership: EvidenceOwnership
    relevance: RelevanceState
    sensitivity: UnitSensitivity
    authorized: bool
    admitted: bool
    origin: EvidenceOrigin = EvidenceOrigin.stored_record
    display: (
        FactDisplay
        | RelationshipDisplay
        | MemoryDisplay
        | EventDisplay
        | MediaDisplay
        | None
    ) = None

    def __post_init__(self) -> None:
        kind = _coerce_enum(EvidenceKind, self.kind, "kind")
        object.__setattr__(self, "kind", kind)
        _require_uuid(self.entity_id, "entity_id")
        if self.claim_subject_id is None:
            if kind in (EvidenceKind.fact, EvidenceKind.relationship):
                raise AnswerContractError(
                    "claim_subject_id is required for fact and relationship evidence"
                )
        else:
            _require_uuid(self.claim_subject_id, "claim_subject_id")
        _require_non_empty_str(self.claim_text, "claim_text")

        epistemic = _coerce_enum(EpistemicKind, self.epistemic, "epistemic")
        object.__setattr__(self, "epistemic", epistemic)
        if epistemic in (
            EpistemicKind.claim,
            EpistemicKind.unknown,
            EpistemicKind.policy,
        ):
            raise AnswerContractError(
                "claims, unknown values and policy entries cannot be evidence units"
            )

        origin = _coerce_enum(EvidenceOrigin, self.origin, "origin")
        object.__setattr__(self, "origin", origin)
        if (
            origin in _UNTRUSTED_EVIDENCE_ORIGINS
            or origin not in _TRUSTED_EVIDENCE_ORIGINS
        ):
            raise AnswerContractError(
                "user messages, history, provisional referents and assistant "
                "prose are never confirmed evidence"
            )

        _require_bool(self.authorized, "authorized")
        if not self.authorized:
            raise AnswerContractError(
                "unauthorized evidence cannot enter a claimable contract"
            )
        _require_bool(self.admitted, "admitted")
        if not self.admitted:
            raise AnswerContractError(
                "unadmitted evidence cannot enter a claimable contract"
            )

        relevance = _coerce_enum(RelevanceState, self.relevance, "relevance")
        object.__setattr__(self, "relevance", relevance)
        if relevance is not RelevanceState.relevant:
            raise AnswerContractError(
                "only relevant evidence may enter claimable contract units"
            )

        if not isinstance(self.provenance, Provenance):
            raise AnswerContractError("provenance must be a Provenance value")

        sensitivity = self.sensitivity
        if not isinstance(sensitivity, UnitSensitivity):
            raise AnswerContractError("sensitivity must be a UnitSensitivity value")
        if not sensitivity.admitted:
            raise AnswerContractError(
                "evidence must be sensitivity-admitted before entering units"
            )
        if sensitivity.level is SensitivityLevel.high:
            raise AnswerContractError(
                "high-sensitivity evidence must be withheld from contract units"
            )

        self._validate_kind_specific_fields(kind, epistemic)
        self._validate_ownership(kind)
        self._validate_display(kind)

    def _validate_kind_specific_fields(
        self, kind: EvidenceKind, epistemic: EpistemicKind
    ) -> None:
        if kind in (EvidenceKind.fact, EvidenceKind.relationship):
            if epistemic not in (
                EpistemicKind.verified_fact,
                EpistemicKind.probable_fact,
            ):
                raise AnswerContractError(
                    "facts and relationships keep verified/probable epistemology"
                )
            # Reuse the canonical trust policy for answerability and epistemic
            # mapping; the contract only adds the no-upgrade invariant.
            from app.policies.trust import (
                epistemic_kind_for_fact,
                epistemic_kind_for_relationship,
                is_answerable_fact_status,
                is_answerable_relationship_status,
            )

            if kind is EvidenceKind.fact:
                status = _coerce_enum(FactStatus, self.status, "status")
                object.__setattr__(self, "status", status)
                if not is_answerable_fact_status(status):
                    raise AnswerContractError(
                        "pending and rejected facts must be withheld"
                    )
                expected_epistemic = epistemic_kind_for_fact(status)
                if (
                    expected_epistemic is EpistemicKind.probable_fact
                    and epistemic is not expected_epistemic
                ):
                    raise AnswerContractError(
                        "a probable fact cannot be upgraded to verified_fact"
                    )
            else:
                status = _coerce_enum(RelationshipStatus, self.status, "status")
                object.__setattr__(self, "status", status)
                if not is_answerable_relationship_status(status):
                    raise AnswerContractError(
                        "pending and rejected relationships must be withheld"
                    )
                expected_epistemic = epistemic_kind_for_relationship(status)
                if (
                    expected_epistemic is EpistemicKind.probable_fact
                    and epistemic is not expected_epistemic
                ):
                    raise AnswerContractError(
                        "a probable relationship cannot be upgraded to verified_fact"
                    )
        elif kind is EvidenceKind.memory:
            status = _coerce_enum(MemoryStatus, self.status, "status")
            object.__setattr__(self, "status", status)
            if epistemic is not EpistemicKind.memory:
                raise AnswerContractError("memories must preserve EpistemicKind.memory")
        elif kind is EvidenceKind.event:
            status = _coerce_enum(EventStatus, self.status, "status")
            object.__setattr__(self, "status", status)
            if epistemic not in (
                EpistemicKind.verified_fact,
                EpistemicKind.probable_fact,
            ):
                raise AnswerContractError(
                    "events keep verified/probable epistemology and stored status"
                )
        elif kind is EvidenceKind.media:
            if self.status is not None:
                raise AnswerContractError(
                    "media is metadata-only and has no lifecycle status"
                )
            if epistemic not in (
                EpistemicKind.verified_fact,
                EpistemicKind.probable_fact,
            ):
                raise AnswerContractError(
                    "media metadata keeps verified/probable epistemology"
                )

    def _validate_ownership(self, kind: EvidenceKind) -> None:
        expected: type[Any] = {
            EvidenceKind.fact: FactOwnership,
            EvidenceKind.relationship: RelationshipOwnership,
            EvidenceKind.memory: MemoryOwnership,
            EvidenceKind.event: EventOwnership,
            EvidenceKind.media: MediaOwnership,
        }[kind]
        if not isinstance(self.ownership, expected):
            raise AnswerContractError(
                f"{kind.value} evidence requires {expected.__name__} ownership"
            )
        if self.claim_subject_id is None:
            if kind in (EvidenceKind.fact, EvidenceKind.relationship):
                raise AnswerContractError(
                    "claim_subject_id=None is forbidden for fact and "
                    "relationship evidence"
                )
            if kind is EvidenceKind.memory:
                if len(self.ownership.participants) < 1:
                    raise AnswerContractError(
                        "claim_subject_id=None memory requires complete original "
                        "participant ownership"
                    )
                return
            if len(self.ownership.participants) < 2:
                raise AnswerContractError(
                    "claim_subject_id=None is limited to complete "
                    "multi-participant memory, event and media ownership"
                )
            return
        if not self.ownership.owns_claim(self.claim_subject_id):
            raise AnswerContractError(
                "claim subject is not supported by the original-record ownership"
            )

    def _validate_display(self, kind: EvidenceKind) -> None:
        display = self.display
        if display is None:
            return
        expected_display: type[Any] = {
            EvidenceKind.fact: FactDisplay,
            EvidenceKind.relationship: RelationshipDisplay,
            EvidenceKind.memory: MemoryDisplay,
            EvidenceKind.event: EventDisplay,
            EvidenceKind.media: MediaDisplay,
        }[kind]
        if not isinstance(display, expected_display):
            raise AnswerContractError(
                f"{kind.value} display must be a {expected_display.__name__} value"
            )
        ownership = self.ownership
        if isinstance(display, FactDisplay):
            if display.related_person is not None and (
                not isinstance(ownership, FactOwnership)
                or ownership.related_person_id != display.related_person.person_id
            ):
                raise AnswerContractError(
                    "fact display related person must match original-record ownership"
                )
        elif isinstance(display, RelationshipDisplay):
            if not isinstance(ownership, RelationshipOwnership):
                return
            endpoints = {ownership.person_a_id, ownership.person_b_id}
            endpoint_displays = (
                display.other_person,
                display.person_a,
                display.person_b,
            )
            for person in endpoint_displays:
                if person is not None and person.person_id not in endpoints:
                    raise AnswerContractError(
                        "relationship display people must match original-record "
                        "endpoints"
                    )
        elif isinstance(display, MemoryDisplay | EventDisplay | MediaDisplay):
            participant_ids = {
                participant.person_id for participant in ownership.participants
            }
            for person in display.participants:
                if person.person_id not in participant_ids:
                    raise AnswerContractError(
                        "unit display participants must match original-record ownership"
                    )
            if isinstance(display, MemoryDisplay) and display.verbalizable_participants:
                role_by_id = {
                    participant.person_id: participant.role
                    for participant in ownership.participants
                }
                for projected in display.verbalizable_participants:
                    if not role_by_id.get(projected.person_id):
                        raise AnswerContractError(
                            "memory verbalizable participants require an original "
                            "non-null role"
                        )

    @property
    def metadata_only(self) -> bool:
        return self.kind is EvidenceKind.media

    @property
    def record_level_claim(self) -> bool:
        return self.claim_subject_id is None

    @property
    def status_value(self) -> str | None:
        if self.status is None:
            return None
        return _enum_value(self.status)

    @property
    def source_usage_type(self) -> str:
        if self.kind in (
            EvidenceKind.fact,
            EvidenceKind.relationship,
            EvidenceKind.memory,
        ):
            return self.epistemic.value
        if self.kind is EvidenceKind.event:
            return self.status_value or ""
        return "media"

    def required_dependencies(
        self, *, dialogue_subject_id: uuid.UUID | None = None
    ) -> tuple[ContractDependency, ...]:
        """Return the entity/provenance dependencies required by this unit.

        Person usage is relative to the contract's ``dialogue_subject`` only:
        a unit's ``claim_subject_id`` never becomes ``person:subject``.
        """
        dependencies: list[ContractDependency] = []

        def add_person(person_id: uuid.UUID | None) -> None:
            if person_id is None:
                return
            if dialogue_subject_id is not None and person_id == dialogue_subject_id:
                usage = "subject"
                category = DependencyCategory.continuity_revocation
            else:
                usage = "related"
                category = DependencyCategory.identification
            dependencies.append(
                ContractDependency(
                    entity_type="person",
                    entity_id=person_id,
                    usage_type=usage,
                    category=category,
                )
            )

        ownership = self.ownership
        if isinstance(ownership, FactOwnership):
            add_person(ownership.subject_person_id)
            add_person(ownership.related_person_id)
        elif isinstance(ownership, RelationshipOwnership):
            add_person(ownership.oriented_from_person_id)
            add_person(ownership.oriented_to_person_id)
        elif isinstance(ownership, MemoryOwnership | EventOwnership | MediaOwnership):
            for participant in ownership.participants:
                add_person(participant.person_id)

        dependencies.append(
            ContractDependency(
                entity_type=self.kind.value,
                entity_id=self.entity_id,
                usage_type=self.source_usage_type,
                category=DependencyCategory.verbalized_evidence,
            )
        )

        if self.provenance.source_id is not None:
            dependencies.append(
                ContractDependency(
                    entity_type="source",
                    entity_id=self.provenance.source_id,
                    usage_type="provenance",
                    category=DependencyCategory.provenance,
                )
            )
        return tuple(dependencies)


def _validate_dependency_sequence(
    dependencies: tuple[ContractDependency, ...], field_name: str
) -> tuple[ContractDependency, ...]:
    seen: set[tuple[str, uuid.UUID]] = set()
    for dependency in dependencies:
        if not isinstance(dependency, ContractDependency):
            raise AnswerContractError(
                f"{field_name} entries must be ContractDependency values"
            )
        key = (dependency.entity_type, dependency.entity_id)
        if key in seen:
            raise AnswerContractError(f"{field_name} must not repeat an entity")
        seen.add(key)
    return dependencies


def derive_dependencies(
    *,
    dialogue_subject: PersonDisplay | None = None,
    units: Sequence[EvidenceUnit] = (),
    candidates: Sequence[ClarificationCandidate] = (),
    subject: PersonDisplay | None = None,
    identification_dependencies: Sequence[RelationalIdentificationDependency] = (),
) -> tuple[ContractDependency, ...]:
    """Derive required dependencies from dialogue subject, units and candidates.

    The result preserves first-seen order and removes duplicate entities while
    keeping their truthful role relative to the dialogue subject: only the
    dialogue subject carries ``person:subject`` usage; every other person is
    ``related`` (or ``candidate`` for clarification candidates). A stored
    provenance ``source_id`` always contributes a mandatory provenance
    dependency.

    R3.1b adds only nonverbal relational identification dependencies: each one
    contributes its oriented endpoints, the relationship entity as an
    ``identification`` dependency with epistemic usage, and its mandatory
    stored provenance source. The relationship is never added as a claimable
    unit and must link exactly one or more selected fact units.
    """
    if subject is not None:
        if dialogue_subject is not None and subject != dialogue_subject:
            raise AnswerContractError("subject and dialogue_subject must not disagree")
        dialogue_subject = subject
    ordered: list[ContractDependency] = []
    seen: set[tuple[str, uuid.UUID]] = set()

    def add(dependency: ContractDependency) -> None:
        key = (dependency.entity_type, dependency.entity_id)
        if key in seen:
            return
        seen.add(key)
        ordered.append(dependency)

    dialogue_subject_id: uuid.UUID | None = None
    if dialogue_subject is not None:
        if not isinstance(dialogue_subject, PersonDisplay):
            raise AnswerContractError("dialogue_subject must be a PersonDisplay value")
        dialogue_subject_id = dialogue_subject.person_id
        add(
            ContractDependency(
                entity_type="person",
                entity_id=dialogue_subject.person_id,
                usage_type="subject",
                category=DependencyCategory.continuity_revocation,
            )
        )
    for candidate in _coerce_tuple(candidates, "candidates"):
        if not isinstance(candidate, ClarificationCandidate):
            raise AnswerContractError(
                "candidates must contain ClarificationCandidate values"
            )
        add(
            ContractDependency(
                entity_type="person",
                entity_id=candidate.person_id,
                usage_type="candidate",
                category=DependencyCategory.continuity_revocation,
            )
        )
    unit_items = _coerce_tuple(units, "units")
    fact_unit_ids: set[uuid.UUID] = set()
    unit_entity_ids: set[uuid.UUID] = set()
    for unit in unit_items:
        if not isinstance(unit, EvidenceUnit):
            raise AnswerContractError("units must contain EvidenceUnit values")
        unit_entity_ids.add(unit.entity_id)
        if unit.kind is EvidenceKind.fact:
            fact_unit_ids.add(unit.entity_id)
        for dependency in unit.required_dependencies(
            dialogue_subject_id=dialogue_subject_id
        ):
            add(dependency)

    raw_identification = _coerce_tuple(
        identification_dependencies, "identification_dependencies"
    )
    seen_identification_entities: set[uuid.UUID] = set()
    seen_dependent_units: set[uuid.UUID] = set()
    for dependency in raw_identification:
        if not isinstance(dependency, RelationalIdentificationDependency):
            raise AnswerContractError(
                "identification_dependencies must contain "
                "RelationalIdentificationDependency values"
            )
        if dependency.entity_id in seen_identification_entities:
            raise AnswerContractError(
                "identification_dependencies must not repeat a relationship"
            )
        seen_identification_entities.add(dependency.entity_id)
        if dependency.entity_id in unit_entity_ids:
            raise AnswerContractError(
                "identification dependency must not be a claimable evidence unit"
            )
        if dialogue_subject_id is None:
            raise AnswerContractError(
                "identification dependencies require a verified dialogue subject"
            )
        if dependency.plan.target_person_id != dialogue_subject_id:
            raise AnswerContractError(
                "identification plan target must match the dialogue subject"
            )
        for unit_id in dependency.dependent_unit_ids:
            if unit_id in seen_dependent_units:
                raise AnswerContractError(
                    "a fact unit cannot link to multiple identification dependencies"
                )
            seen_dependent_units.add(unit_id)
            if unit_id not in fact_unit_ids:
                raise AnswerContractError(
                    "identification dependency must link to a selected fact unit"
                )

        for person_id in (
            dependency.ownership.oriented_from_person_id,
            dependency.ownership.oriented_to_person_id,
        ):
            if person_id == dialogue_subject_id:
                usage = "subject"
                category = DependencyCategory.continuity_revocation
            else:
                usage = "related"
                category = DependencyCategory.identification
            add(
                ContractDependency(
                    entity_type="person",
                    entity_id=person_id,
                    usage_type=usage,
                    category=category,
                )
            )
        add(
            ContractDependency(
                entity_type="relationship",
                entity_id=dependency.entity_id,
                usage_type=dependency.epistemic.value,
                category=DependencyCategory.identification,
            )
        )
        add(
            ContractDependency(
                entity_type="source",
                entity_id=dependency.provenance.source_id,  # type: ignore[arg-type]
                usage_type="provenance",
                category=DependencyCategory.provenance,
            )
        )
    return _validate_dependency_sequence(tuple(ordered), "dependencies")


def _dependency_matches(
    actual: tuple[ContractDependency, ...],
    required: tuple[ContractDependency, ...],
) -> bool:
    return frozenset(actual) == frozenset(required)


@dataclass(frozen=True, slots=True)
class SensitivityOutcome:
    """Immutable sensitivity outcome consumed by expression and output guards."""

    requested_topic: str | None = None
    generic_reference: bool = False
    redirect_topic: str | None = None
    blocked_topics: tuple[str, ...] = ()
    withheld_count: int = 0

    def __post_init__(self) -> None:
        _require_optional_non_empty_str(self.requested_topic, "requested_topic")
        _require_bool(self.generic_reference, "generic_reference")
        _require_optional_non_empty_str(self.redirect_topic, "redirect_topic")
        blocked = _coerce_tuple(self.blocked_topics, "blocked_topics")
        seen: set[str] = set()
        for topic in blocked:
            _require_non_empty_str(topic, "blocked_topics entry")
            if topic in seen:
                raise AnswerContractError("blocked_topics must not repeat a topic")
            seen.add(topic)
        object.__setattr__(self, "blocked_topics", blocked)
        if (
            isinstance(self.withheld_count, bool)
            or not isinstance(self.withheld_count, int)
            or self.withheld_count < 0
        ):
            raise AnswerContractError("withheld_count must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class ContinuityPolicy:
    """Explicit, revocable carry policy derived from the frozen contract."""

    may_establish_subject: bool = False
    may_carry_candidates: bool = False
    may_continue_topic: bool = False
    required_dependencies: tuple[ContractDependency, ...] = ()

    def __post_init__(self) -> None:
        _require_bool(self.may_establish_subject, "may_establish_subject")
        _require_bool(self.may_carry_candidates, "may_carry_candidates")
        _require_bool(self.may_continue_topic, "may_continue_topic")
        required = _coerce_tuple(self.required_dependencies, "required_dependencies")
        required = _validate_dependency_sequence(required, "required_dependencies")
        object.__setattr__(self, "required_dependencies", required)


@dataclass(frozen=True, slots=True)
class ContractCopyInputs:
    """Minimal immutable presentation/copy inputs for contract-only rendering.

    These values are not evidence and never contribute dependencies, sources,
    relevance, ownership, confidence or audit entries. Closed codes and bounded
    stored/server strings are used instead of arbitrary free-form copy; an
    untrusted conversational referent is accepted only through the explicitly
    typed ``untrusted_clarification`` field.
    """

    query_class: QueryCopyClass | None = None
    route_term: str | None = None
    follow_up_topic: FollowUpTopic | None = None
    relationship_role: RelationshipRoleCode | None = None
    relationship_label: RelationshipLabelCode | None = None
    clarification_variant: ClarificationCopyVariant | None = None
    untrusted_clarification: UntrustedClarificationCopy | None = None
    social_variant: SocialCopyVariant | None = None
    topic_suggestion_variant: int | None = None
    positive_topic_label: str | None = None
    sensitive_variant: SensitiveCopyVariant | None = None
    abstain_variant: AbstainCopyVariant | None = None
    relational_presentation: RelationalLinguisticPresentation | None = None

    def __post_init__(self) -> None:
        enum_fields = (
            ("query_class", QueryCopyClass),
            ("follow_up_topic", FollowUpTopic),
            ("clarification_variant", ClarificationCopyVariant),
            ("social_variant", SocialCopyVariant),
            ("sensitive_variant", SensitiveCopyVariant),
            ("abstain_variant", AbstainCopyVariant),
        )
        for field_name, enum_type in enum_fields:
            value = getattr(self, field_name)
            if value is not None:
                normalized = _coerce_enum(enum_type, value, field_name)
                object.__setattr__(self, field_name, normalized)
        if self.relationship_role is not None:
            if isinstance(self.relationship_role, RelationshipType):
                role_value = self.relationship_role.value
            elif isinstance(self.relationship_role, RelationshipRoleCode):
                role_value = self.relationship_role
            else:
                role_value = self.relationship_role
            if isinstance(role_value, str):
                normalized_role = role_value.strip().lower()
                if normalized_role == "conyuge":
                    normalized_role = "cónyuge"
                try:
                    role_value = RelationshipRoleCode(normalized_role)
                except ValueError as exc:
                    allowed = ", ".join(member.value for member in RelationshipRoleCode)
                    raise AnswerContractError(
                        f"relationship_role must be one of: {allowed}"
                    ) from exc
            if not isinstance(role_value, RelationshipRoleCode):
                allowed = ", ".join(member.value for member in RelationshipRoleCode)
                raise AnswerContractError(
                    f"relationship_role must be one of: {allowed}"
                )
            object.__setattr__(self, "relationship_role", role_value)
        if self.relationship_label is not None:
            if isinstance(self.relationship_label, RelationshipType):
                label_value = RelationshipLabelCode(self.relationship_label.value)
            else:
                label_value = _coerce_enum(
                    RelationshipLabelCode,
                    self.relationship_label,
                    "relationship_label",
                )
            object.__setattr__(self, "relationship_label", label_value)
        if self.relational_presentation is not None:
            if not isinstance(
                self.relational_presentation, RelationalLinguisticPresentation
            ):
                raise AnswerContractError(
                    "relational_presentation must be a "
                    "RelationalLinguisticPresentation value"
                )
            if (
                self.relationship_label is not None
                and self.relational_presentation.label_code
                is not self.relationship_label
            ):
                raise AnswerContractError(
                    "relationship_label must match the relational presentation "
                    "semantic label code"
                )
            if self.relationship_label is None:
                object.__setattr__(
                    self,
                    "relationship_label",
                    self.relational_presentation.label_code,
                )
        route_term = _require_optional_bounded_copy_text(self.route_term, "route_term")
        object.__setattr__(self, "route_term", route_term)
        positive_topic = _require_optional_bounded_copy_text(
            self.positive_topic_label, "positive_topic_label"
        )
        object.__setattr__(self, "positive_topic_label", positive_topic)
        if self.untrusted_clarification is not None and not isinstance(
            self.untrusted_clarification, UntrustedClarificationCopy
        ):
            raise AnswerContractError(
                "untrusted_clarification must be an UntrustedClarificationCopy value"
            )
        if self.topic_suggestion_variant is not None and (
            isinstance(self.topic_suggestion_variant, bool)
            or not isinstance(self.topic_suggestion_variant, int)
            or not 0 <= self.topic_suggestion_variant <= 2
        ):
            raise AnswerContractError(
                "topic_suggestion_variant must be an index from 0 to 2"
            )

    @property
    def clarification_query_term(self) -> str | None:
        return self.route_term


@dataclass(frozen=True, slots=True)
class AnswerContract:
    """Frozen description of what one assistant answer may and may not say.

    ``source_refs`` is derived exclusively from validated units, required
    dependencies and the closed decision. Callers cannot supply it.
    """

    decision: AnswerDecision
    reason: AnswerReason
    dialogue_subject: PersonDisplay | None = None
    units: tuple[EvidenceUnit, ...] = ()
    candidates: tuple[ClarificationCandidate, ...] = ()
    dependencies: tuple[ContractDependency, ...] = ()
    sensitivity: SensitivityOutcome = field(default_factory=SensitivityOutcome)
    continuity: ContinuityPolicy = field(default_factory=ContinuityPolicy)
    copy_inputs: ContractCopyInputs = field(default_factory=ContractCopyInputs)
    expression_allowed: tuple[ExpressionMode, ...] = _DEFAULT_EXPRESSION_MODES
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    audit: tuple[RelevanceAudit, ...] = ()
    identification_dependencies: tuple[RelationalIdentificationDependency, ...] = ()
    source_refs: tuple[ContractSourceRef, ...] = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.decision, AnswerDecision):
            raise AnswerContractError("decision must be a closed AnswerDecision value")
        if not isinstance(self.reason, AnswerReason):
            raise AnswerContractError("reason must be a typed AnswerReason value")
        if self.reason not in ALLOWED_REASONS_BY_DECISION[self.decision]:
            raise AnswerContractError(
                f"reason '{self.reason.value}' does not support decision "
                f"'{self.decision.value}'"
            )

        units = _coerce_tuple(self.units, "units")
        candidates = _coerce_tuple(self.candidates, "candidates")
        dependencies = _coerce_tuple(self.dependencies, "dependencies")
        expression_allowed = _coerce_tuple(
            self.expression_allowed, "expression_allowed"
        )
        audit = _coerce_tuple(self.audit, "audit")
        identification_dependencies = _coerce_tuple(
            self.identification_dependencies, "identification_dependencies"
        )
        for dependency in identification_dependencies:
            if not isinstance(dependency, RelationalIdentificationDependency):
                raise AnswerContractError(
                    "identification_dependencies must contain "
                    "RelationalIdentificationDependency values"
                )

        for unit in units:
            if not isinstance(unit, EvidenceUnit):
                raise AnswerContractError("units must contain EvidenceUnit values")
        seen_units: set[tuple[EvidenceKind, uuid.UUID]] = set()
        for unit in units:
            key = (unit.kind, unit.entity_id)
            if key in seen_units:
                raise AnswerContractError(
                    "units must not repeat the same evidence entity"
                )
            seen_units.add(key)

        if self.dialogue_subject is not None and not isinstance(
            self.dialogue_subject, PersonDisplay
        ):
            raise AnswerContractError("dialogue_subject must be a PersonDisplay value")

        for candidate in candidates:
            if not isinstance(candidate, ClarificationCandidate):
                raise AnswerContractError(
                    "candidates must contain ClarificationCandidate values"
                )
        candidate_ids = [candidate.person_id for candidate in candidates]
        if len(set(candidate_ids)) != len(candidate_ids):
            raise AnswerContractError("candidates must not repeat a person")

        for dependency in dependencies:
            if not isinstance(dependency, ContractDependency):
                raise AnswerContractError(
                    "dependencies must contain ContractDependency values"
                )
        dependencies = _validate_dependency_sequence(dependencies, "dependencies")

        if not isinstance(self.sensitivity, SensitivityOutcome):
            raise AnswerContractError("sensitivity must be a SensitivityOutcome value")
        self._validate_sensitivity_state()
        if not isinstance(self.continuity, ContinuityPolicy):
            raise AnswerContractError("continuity must be a ContinuityPolicy value")
        if not isinstance(self.copy_inputs, ContractCopyInputs):
            raise AnswerContractError("copy_inputs must be a ContractCopyInputs value")

        if not expression_allowed:
            raise AnswerContractError(
                "expression_allowed must permit deterministic expression"
            )
        normalized_modes: list[ExpressionMode] = []
        for mode in expression_allowed:
            if not isinstance(mode, ExpressionMode):
                raise AnswerContractError(
                    "expression_allowed values must be closed ExpressionMode values"
                )
            if mode in normalized_modes:
                raise AnswerContractError("expression_allowed must not repeat a mode")
            normalized_modes.append(mode)
        if ExpressionMode.deterministic not in normalized_modes:
            raise AnswerContractError(
                "deterministic expression must remain available for fallback"
            )

        if not isinstance(self.now, datetime):
            raise AnswerContractError("now must be a datetime value")
        if self.now.tzinfo is None or self.now.utcoffset() != timedelta(0):
            raise AnswerContractError("now must be a timezone-aware UTC clock value")

        for entry in audit:
            if not isinstance(entry, RelevanceAudit):
                raise AnswerContractError("audit must contain RelevanceAudit values")

        self._validate_copy_inputs(
            decision=self.decision,
            reason=self.reason,
            copy_inputs=self.copy_inputs,
        )
        self._validate_decision_shape(
            decision=self.decision,
            reason=self.reason,
            dialogue_subject=self.dialogue_subject,
            units=units,
            candidates=candidates,
            dependencies=dependencies,
            identification_dependencies=identification_dependencies,
        )
        self._validate_memory_verbalizable_projection(
            dialogue_subject=self.dialogue_subject,
            units=units,
        )
        self._validate_record_level_memory_scope(
            decision=self.decision,
            reason=self.reason,
            copy_inputs=self.copy_inputs,
            dialogue_subject=self.dialogue_subject,
            units=units,
        )
        self._validate_identification_dependencies(
            dialogue_subject=self.dialogue_subject,
            units=units,
            identification_dependencies=identification_dependencies,
        )
        self._validate_relational_presentation(
            decision=self.decision,
            copy_inputs=self.copy_inputs,
            units=units,
            identification_dependencies=identification_dependencies,
        )
        self._validate_dialogue_subject_dependency_roles(
            dependencies, self.dialogue_subject
        )
        self._validate_audit(units, candidates, dependencies, audit)
        self._validate_continuity(
            decision=self.decision,
            dialogue_subject=self.dialogue_subject,
            units=units,
            candidates=candidates,
            dependencies=dependencies,
            continuity=self.continuity,
        )

        object.__setattr__(self, "units", units)
        object.__setattr__(self, "candidates", candidates)
        object.__setattr__(self, "dependencies", dependencies)
        object.__setattr__(self, "expression_allowed", tuple(normalized_modes))
        object.__setattr__(self, "audit", audit)
        object.__setattr__(
            self, "identification_dependencies", identification_dependencies
        )
        object.__setattr__(
            self,
            "source_refs",
            self._derive_source_refs(
                decision=self.decision,
                reason=self.reason,
                dialogue_subject=self.dialogue_subject,
                units=units,
                candidates=candidates,
                dependencies=dependencies,
                identification_dependencies=identification_dependencies,
            ),
        )

    @property
    def subject(self) -> PersonDisplay | None:
        """Read-only compatibility alias for ``dialogue_subject``."""

        return self.dialogue_subject

    @property
    def copy(self) -> ContractCopyInputs:
        """Read-only alias for ``copy_inputs``."""

        return self.copy_inputs

    @staticmethod
    def _validate_record_level_memory_scope(
        *,
        decision: AnswerDecision,
        reason: AnswerReason,
        copy_inputs: ContractCopyInputs,
        dialogue_subject: PersonDisplay | None,
        units: tuple[EvidenceUnit, ...],
    ) -> None:
        single_participant_record_level = any(
            unit.kind is EvidenceKind.memory
            and unit.claim_subject_id is None
            and isinstance(unit.ownership, MemoryOwnership)
            and len(unit.ownership.participants) == 1
            for unit in units
        )
        if not single_participant_record_level:
            return
        if (
            decision is not AnswerDecision.grounded
            or reason is not AnswerReason.grounded_memory
            or copy_inputs.query_class is not QueryCopyClass.memory_recall
            or dialogue_subject is not None
        ):
            raise AnswerContractError(
                "single-participant record-level memory is limited to "
                "validated memory_recall contracts"
            )

    @staticmethod
    def _validate_memory_verbalizable_projection(
        *,
        dialogue_subject: PersonDisplay | None,
        units: tuple[EvidenceUnit, ...],
    ) -> None:
        projection_present = any(
            unit.kind is EvidenceKind.memory
            and isinstance(unit.display, MemoryDisplay)
            and bool(unit.display.verbalizable_participants)
            for unit in units
        )
        if not projection_present:
            return
        if dialogue_subject is None:
            raise AnswerContractError(
                "memory verbalizable participants require a verified dialogue subject"
            )
        for unit in units:
            if unit.kind is not EvidenceKind.memory:
                continue
            display = unit.display
            if not isinstance(display, MemoryDisplay):
                continue
            for projected in display.verbalizable_participants:
                if projected.person_id == dialogue_subject.person_id:
                    raise AnswerContractError(
                        "memory verbalizable participants cannot include the "
                        "dialogue subject"
                    )

    @staticmethod
    def _validate_dialogue_subject_dependency_roles(
        dependencies: tuple[ContractDependency, ...],
        dialogue_subject: PersonDisplay | None,
    ) -> None:
        dialogue_subject_id = (
            dialogue_subject.person_id if dialogue_subject is not None else None
        )
        for dependency in dependencies:
            if dependency.entity_type != "person":
                continue
            if dependency.usage_type == "subject":
                if (
                    dialogue_subject_id is None
                    or dependency.entity_id != dialogue_subject_id
                ):
                    raise AnswerContractError(
                        "person:subject usage is reserved exclusively for the "
                        "dialogue subject"
                    )
            elif (
                dialogue_subject_id is not None
                and dependency.entity_id == dialogue_subject_id
                and dependency.usage_type != "candidate"
            ):
                raise AnswerContractError(
                    "the dialogue subject person dependency must use subject usage"
                )

    @staticmethod
    def _validate_copy_inputs(
        *,
        decision: AnswerDecision,
        reason: AnswerReason,
        copy_inputs: ContractCopyInputs,
    ) -> None:
        if copy_inputs.untrusted_clarification is not None and not (
            decision is AnswerDecision.clarify
            and reason is AnswerReason.identity_conflict
        ):
            raise AnswerContractError(
                "untrusted clarification copy is allowed only for "
                "identity_conflict clarify contracts"
            )
        if copy_inputs.sensitive_variant is not None and (
            decision is not AnswerDecision.sensitive
        ):
            raise AnswerContractError(
                "sensitive copy variants require the sensitive decision"
            )
        if copy_inputs.social_variant is not None and (
            decision is not AnswerDecision.social
        ):
            raise AnswerContractError(
                "social copy variants require the social decision"
            )
        if copy_inputs.abstain_variant is not None and (
            decision is not AnswerDecision.abstain
        ):
            raise AnswerContractError(
                "abstain copy variants require the abstain decision"
            )
        if copy_inputs.clarification_variant is not None and (
            decision is not AnswerDecision.clarify
        ):
            raise AnswerContractError(
                "clarification copy variants require the clarify decision"
            )

    @staticmethod
    def _validate_relational_presentation(
        *,
        decision: AnswerDecision,
        copy_inputs: ContractCopyInputs,
        units: tuple[EvidenceUnit, ...],
        identification_dependencies: tuple[RelationalIdentificationDependency, ...],
    ) -> None:
        presentation = copy_inputs.relational_presentation
        if presentation is None:
            return
        if decision is not AnswerDecision.grounded:
            raise AnswerContractError(
                "relational linguistic presentation requires a grounded "
                "relationship answer"
            )
        oriented_types: list[RelationshipType] = []
        for unit in units:
            if unit.kind is not EvidenceKind.relationship:
                continue
            if not isinstance(unit.ownership, RelationshipOwnership):
                raise AnswerContractError(
                    "relational linguistic presentation requires relationship "
                    "ownership for relationship units"
                )
            oriented_types.append(unit.ownership.oriented_relationship_type)
        for dependency in identification_dependencies:
            oriented_types.append(dependency.ownership.oriented_relationship_type)
        if not oriented_types:
            raise AnswerContractError(
                "relational linguistic presentation requires oriented "
                "relationship evidence"
            )
        for oriented_type in oriented_types:
            if not presentation.supports_relationship_type(oriented_type):
                raise AnswerContractError(
                    "relational linguistic presentation is incompatible with "
                    "the oriented relationship type"
                )

    @staticmethod
    def _validate_identification_dependencies(
        *,
        dialogue_subject: PersonDisplay | None,
        units: tuple[EvidenceUnit, ...],
        identification_dependencies: tuple[RelationalIdentificationDependency, ...],
    ) -> None:
        if not identification_dependencies:
            return
        if dialogue_subject is None:
            raise AnswerContractError(
                "identification dependencies require a verified dialogue subject"
            )
        subject_id = dialogue_subject.person_id
        unit_ids = [unit.entity_id for unit in units]
        seen_entities: set[uuid.UUID] = set()
        seen_linked_units: set[uuid.UUID] = set()
        for dependency in identification_dependencies:
            if dependency.entity_id in seen_entities:
                raise AnswerContractError(
                    "identification dependencies must not repeat a relationship"
                )
            seen_entities.add(dependency.entity_id)
            if dependency.entity_id in unit_ids:
                raise AnswerContractError(
                    "identification dependency must not be a claimable evidence unit"
                )
            if dependency.plan.target_person_id != subject_id:
                raise AnswerContractError(
                    "identification plan target must match the dialogue subject"
                )
            if dependency.plan.target_person_id != (
                dependency.ownership.oriented_from_person_id
            ):
                raise AnswerContractError(
                    "identification plan target must match the oriented-from endpoint"
                )
            for unit_id in dependency.dependent_unit_ids:
                if unit_id in seen_linked_units:
                    raise AnswerContractError(
                        "a fact unit cannot link to multiple identification "
                        "dependencies"
                    )
                seen_linked_units.add(unit_id)
                matching = [unit for unit in units if unit.entity_id == unit_id]
                if len(matching) != 1:
                    raise AnswerContractError(
                        "identification dependency must link exactly one selected unit"
                    )
                unit = matching[0]
                if unit.kind is not EvidenceKind.fact:
                    raise AnswerContractError(
                        "identification dependency is limited to related-fact "
                        "verbal units"
                    )
                if unit.claim_subject_id != subject_id:
                    raise AnswerContractError(
                        "dependent fact claim subject must preserve the dialogue subject"
                    )
                if (
                    not isinstance(unit.ownership, FactOwnership)
                    or unit.ownership.subject_person_id != subject_id
                ):
                    raise AnswerContractError(
                        "dependent fact must preserve original-record subject ownership"
                    )
                effective = (
                    EpistemicKind.probable_fact
                    if dependency.epistemic is EpistemicKind.probable_fact
                    else unit.epistemic
                )
                if effective is not unit.epistemic:
                    raise AnswerContractError(
                        "probable relationship must reduce dependent fact epistemic "
                        "confidence to probable_fact; it cannot be upgraded or "
                        "left verified"
                    )

    def effective_epistemic_for_unit(self, entity_id: uuid.UUID) -> EpistemicKind:
        """Return the effective epistemic confidence for a selected unit.

        A probable identification dependency deterministically reduces a
        dependent related-fact unit to ``probable_fact``; a verified dependency
        never upgrades a probable fact.
        """
        matching = [unit for unit in self.units if unit.entity_id == entity_id]
        if len(matching) != 1:
            raise AnswerContractError("unit is not part of this contract")
        unit = matching[0]
        for dependency in self.identification_dependencies:
            if entity_id in dependency.dependent_unit_ids:
                if dependency.epistemic is EpistemicKind.probable_fact:
                    return EpistemicKind.probable_fact
                return unit.epistemic
        return unit.epistemic

    def _validate_sensitivity_state(self) -> None:
        sensitivity = self.sensitivity
        has_sensitive_state = (
            sensitivity.requested_topic is not None or sensitivity.generic_reference
        )
        if self.decision is not AnswerDecision.sensitive:
            if has_sensitive_state:
                raise AnswerContractError(
                    "a sensitive request must use the sensitive decision"
                )
            return
        if not has_sensitive_state:
            raise AnswerContractError(
                "sensitive decision requires an explicit requested topic or "
                "generic reference state"
            )
        expected_reason = (
            AnswerReason.sensitive_topic_generic
            if sensitivity.generic_reference
            else AnswerReason.sensitive_topic_requested
        )
        if self.reason is not expected_reason:
            raise AnswerContractError(
                "sensitive decision reason must match the generic_reference state"
            )

    def _validate_decision_shape(
        self,
        *,
        decision: AnswerDecision,
        reason: AnswerReason,
        dialogue_subject: PersonDisplay | None,
        units: tuple[EvidenceUnit, ...],
        candidates: tuple[ClarificationCandidate, ...],
        dependencies: tuple[ContractDependency, ...],
        identification_dependencies: tuple[RelationalIdentificationDependency, ...],
    ) -> None:
        if decision is AnswerDecision.grounded:
            if candidates:
                raise AnswerContractError(
                    "grounded contracts cannot carry clarification candidates"
                )
            if reason is AnswerReason.grounded_clock:
                if (
                    units
                    or dialogue_subject is not None
                    or dependencies
                    or identification_dependencies
                ):
                    raise AnswerContractError(
                        "clock-grounded answers carry no personal evidence, "
                        "subject or dependencies"
                    )
                return
            if dialogue_subject is None:
                if identification_dependencies:
                    raise AnswerContractError(
                        "identification dependencies require a verified dialogue "
                        "subject"
                    )
                if reason is AnswerReason.grounded_person:
                    raise AnswerContractError(
                        "grounded personal answers require a verified dialogue subject"
                    )
                if not units:
                    raise AnswerContractError(
                        "grounded answers require claimable evidence units"
                    )
                for unit in units:
                    if unit.claim_subject_id is not None:
                        raise AnswerContractError(
                            "person-directed grounded contracts require a "
                            "verified dialogue subject"
                        )
            else:
                if not units and reason is not AnswerReason.grounded_person:
                    raise AnswerContractError(
                        "grounded answers require claimable evidence units"
                    )
                for unit in units:
                    self._validate_unit_subject_scope(unit, dialogue_subject)
            if identification_dependencies and reason is not (
                AnswerReason.grounded_fact
            ):
                raise AnswerContractError(
                    "identification dependencies require a grounded_fact contract"
                )
            required = derive_dependencies(
                dialogue_subject=dialogue_subject,
                units=units,
                identification_dependencies=identification_dependencies,
            )
            if not _dependency_matches(dependencies, required):
                raise AnswerContractError(
                    "grounded dependencies must match the complete required "
                    "subject, unit, ownership and provenance closure"
                )
            return

        if identification_dependencies:
            raise AnswerContractError(
                "only grounded related-fact contracts may carry identification "
                "dependencies"
            )

        if decision is AnswerDecision.abstain:
            if units or candidates:
                raise AnswerContractError(
                    "abstain contracts cannot carry claims or candidates"
                )
            allowed: tuple[ContractDependency, ...] = ()
            if dialogue_subject is not None:
                allowed = derive_dependencies(dialogue_subject=dialogue_subject)
            if dependencies and not _dependency_matches(dependencies, allowed):
                raise AnswerContractError(
                    "abstain sources may include only an authorized verified "
                    "subject required by continuity"
                )
            return

        if decision is AnswerDecision.clarify:
            if units or dialogue_subject is not None:
                raise AnswerContractError(
                    "clarify contracts cannot carry claims or a chosen subject"
                )
            if reason is AnswerReason.ambiguous_person and len(candidates) < 2:
                raise AnswerContractError(
                    "ambiguous_person clarification requires several validated "
                    "candidates"
                )
            if (
                reason
                in (
                    AnswerReason.missing_subject,
                    AnswerReason.unintelligible_input,
                )
                and candidates
            ):
                raise AnswerContractError(
                    f"{reason.value} clarification cannot introduce candidate "
                    "facts or references"
                )
            required = derive_dependencies(candidates=candidates)
            if not _dependency_matches(dependencies, required):
                raise AnswerContractError(
                    "clarify dependencies must contain only validated candidate "
                    "references"
                )
            return

        if decision is AnswerDecision.social:
            if units or candidates or dialogue_subject is not None or dependencies:
                raise AnswerContractError(
                    "social contracts cannot carry stored evidence, candidates, "
                    "subjects or stored-data sources"
                )
            return

        if decision is AnswerDecision.sensitive:
            if units or candidates or dialogue_subject is not None or dependencies:
                raise AnswerContractError(
                    "sensitive contracts cannot carry stored claims, subject, "
                    "candidates or stored-data sources"
                )
            return

        raise AnswerContractError("unknown closed decision cannot be emitted")

    @staticmethod
    def _validate_unit_subject_scope(
        unit: EvidenceUnit, dialogue_subject: PersonDisplay
    ) -> None:
        subject_id = dialogue_subject.person_id
        if unit.kind is EvidenceKind.fact:
            if unit.claim_subject_id != subject_id:
                raise AnswerContractError(
                    "cross-person evidence cannot support a claim about the "
                    "contract subject"
                )
            return
        if unit.kind is EvidenceKind.relationship:
            if not isinstance(unit.ownership, RelationshipOwnership):
                raise AnswerContractError(
                    "relationship unit requires relationship ownership"
                )
            endpoints = {
                unit.ownership.person_a_id,
                unit.ownership.person_b_id,
            }
            if subject_id not in endpoints:
                raise AnswerContractError(
                    "cross-subject relationship evidence must include the "
                    "dialogue subject endpoint"
                )
            return
        if not isinstance(
            unit.ownership,
            MemoryOwnership | EventOwnership | MediaOwnership,
        ):
            raise AnswerContractError(
                "multi-participant evidence requires structured ownership"
            )
        participant_ids = {
            participant.person_id for participant in unit.ownership.participants
        }
        if subject_id not in participant_ids:
            raise AnswerContractError(
                "cross-subject evidence must include the dialogue subject as "
                "an original participant"
            )

    def _validate_audit(
        self,
        units: tuple[EvidenceUnit, ...],
        candidates: tuple[ClarificationCandidate, ...],
        dependencies: tuple[ContractDependency, ...],
        audit: tuple[RelevanceAudit, ...],
    ) -> None:
        excluded_keys: set[tuple[str, uuid.UUID]] = set()
        for unit in units:
            excluded_keys.add((unit.kind.value, unit.entity_id))
        for candidate in candidates:
            excluded_keys.add(("person", candidate.person_id))
        if self.dialogue_subject is not None:
            excluded_keys.add(("person", self.dialogue_subject.person_id))
        for dependency in dependencies:
            excluded_keys.add((dependency.entity_type, dependency.entity_id))
        seen: set[tuple[EvidenceKind, uuid.UUID]] = set()
        for entry in audit:
            key = (entry.entity_type, entry.entity_id)
            if key in seen:
                raise AnswerContractError(
                    "audit must not repeat the same excluded evidence entity"
                )
            seen.add(key)
            if (entry.entity_type.value, entry.entity_id) in excluded_keys:
                raise AnswerContractError(
                    "audit metadata must not overlap claimable units, "
                    "candidates, subject or dependencies"
                )

    def _validate_continuity(
        self,
        *,
        decision: AnswerDecision,
        dialogue_subject: PersonDisplay | None,
        units: tuple[EvidenceUnit, ...],
        candidates: tuple[ClarificationCandidate, ...],
        dependencies: tuple[ContractDependency, ...],
        continuity: ContinuityPolicy,
    ) -> None:
        dependency_set = frozenset(dependencies)
        required_set = frozenset(continuity.required_dependencies)
        if not required_set.issubset(dependency_set):
            raise AnswerContractError(
                "continuity required_dependencies must be a subset of the "
                "contract dependencies"
            )

        if (
            decision is AnswerDecision.social or decision is AnswerDecision.sensitive
        ) and (
            continuity.may_establish_subject
            or continuity.may_carry_candidates
            or continuity.may_continue_topic
        ):
            raise AnswerContractError(
                "social and sensitive contracts cannot carry continuity"
            )

        if decision is AnswerDecision.clarify and continuity.may_establish_subject:
            raise AnswerContractError("clarify contracts cannot establish a subject")

        if continuity.may_establish_subject:
            if decision not in (
                AnswerDecision.grounded,
                AnswerDecision.abstain,
            ):
                raise AnswerContractError(
                    "only grounded or abstain contracts may establish a subject"
                )
            if dialogue_subject is None:
                raise AnswerContractError(
                    "subject carry requires a verified dialogue subject"
                )
            subject_dependency = ContractDependency(
                entity_type="person",
                entity_id=dialogue_subject.person_id,
                usage_type="subject",
                category=DependencyCategory.continuity_revocation,
            )
            if subject_dependency not in dependency_set:
                raise AnswerContractError(
                    "establishing a subject requires its subject dependency"
                )
            if subject_dependency not in required_set:
                raise AnswerContractError(
                    "subject continuity must list the subject dependency as required"
                )

        if continuity.may_carry_candidates:
            if decision is not AnswerDecision.clarify or not candidates:
                raise AnswerContractError(
                    "only clarify contracts with validated candidates may carry "
                    "pending candidates"
                )
            candidate_dependencies = derive_dependencies(candidates=candidates)
            if not frozenset(candidate_dependencies).issubset(required_set):
                raise AnswerContractError(
                    "candidate continuity must list every candidate dependency "
                    "as required"
                )

        if continuity.may_continue_topic:
            if decision is not AnswerDecision.grounded:
                raise AnswerContractError(
                    "only grounded contracts may continue a topic"
                )
            if dialogue_subject is None and not units:
                raise AnswerContractError(
                    "topic continuation requires a verified dialogue subject or "
                    "record-level grounded units"
                )
            if not required_set:
                raise AnswerContractError(
                    "topic continuation requires a non-empty dependency closure"
                )
            if continuity.may_establish_subject and not units:
                raise AnswerContractError(
                    "topic continuation requires grounded claimable units"
                )

    def _derive_source_refs(
        self,
        *,
        decision: AnswerDecision,
        reason: AnswerReason,
        dialogue_subject: PersonDisplay | None,
        units: tuple[EvidenceUnit, ...],
        candidates: tuple[ClarificationCandidate, ...],
        dependencies: tuple[ContractDependency, ...],
        identification_dependencies: tuple[
            RelationalIdentificationDependency, ...
        ] = (),
    ) -> tuple[ContractSourceRef, ...]:
        if decision in (AnswerDecision.social, AnswerDecision.sensitive):
            return ()
        if decision is AnswerDecision.grounded:
            if reason is AnswerReason.grounded_clock:
                return ()
            required = derive_dependencies(
                dialogue_subject=dialogue_subject,
                units=units,
                candidates=(),
                identification_dependencies=identification_dependencies,
            )
            return tuple(
                ContractSourceRef(
                    entity_type=dependency.entity_type,
                    entity_id=dependency.entity_id,
                    usage_type=dependency.usage_type,
                )
                for dependency in required
            )
        if decision is AnswerDecision.clarify:
            return tuple(
                ContractSourceRef(
                    entity_type="person",
                    entity_id=candidate.person_id,
                    usage_type="candidate",
                )
                for candidate in candidates
            )
        # Abstain: only explicitly retained subject dependencies become sources.
        return tuple(
            ContractSourceRef(
                entity_type=dependency.entity_type,
                entity_id=dependency.entity_id,
                usage_type=dependency.usage_type,
            )
            for dependency in dependencies
        )

    def validate_source_refs(
        self, refs: Sequence[Any]
    ) -> tuple[ContractSourceRef, ...]:
        """Validate responder/expression sources against contract-derived ones.

        The provided references must exactly match the frozen contract sources:
        additions, omissions, inventions, duplicates, unauthorized ids and
        excluded evidence are rejected. On success the canonical contract refs
        are returned; no caller-supplied reference is trusted.
        """
        if isinstance(refs, (str, bytes, bytearray, Mapping)):
            raise AnswerContractError(
                "source references must be a sequence of references"
            )
        try:
            items = tuple(refs)
        except TypeError as exc:
            raise AnswerContractError("source references must be a sequence") from exc

        normalized: list[ContractSourceRef] = []
        for ref in items:
            if isinstance(ref, ContractSourceRef):
                normalized.append(ref)
                continue
            entity_type = getattr(ref, "entity_type", None)
            entity_id = getattr(ref, "entity_id", None)
            usage_type = getattr(ref, "usage_type", None)
            normalized.append(
                ContractSourceRef(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    usage_type=usage_type,
                )
            )

        if len(set(normalized)) != len(normalized):
            raise AnswerContractError(
                "duplicate source references are not contract-derived"
            )
        if frozenset(normalized) != frozenset(self.source_refs):
            raise AnswerContractError(
                "source references must exactly match contract-derived sources"
            )
        return self.source_refs


def select_decision(
    *,
    sensitive: bool = False,
    clarify: bool = False,
    social: bool = False,
    grounded: bool = False,
) -> AnswerDecision:
    """Apply the normative decision precedence without any product side effects.

    Precedence: sensitive -> clarify -> social -> grounded -> abstain.
    Unknown/unclassifiable turns fall through to ``abstain``.
    """
    _require_bool(sensitive, "sensitive")
    _require_bool(clarify, "clarify")
    _require_bool(social, "social")
    _require_bool(grounded, "grounded")
    if sensitive:
        return AnswerDecision.sensitive
    if clarify:
        return AnswerDecision.clarify
    if social:
        return AnswerDecision.social
    if grounded:
        return AnswerDecision.grounded
    return AnswerDecision.abstain


__all__ = [
    "ALLOWED_REASONS_BY_DECISION",
    "DECISION_PRECEDENCE",
    "AbstainCopyVariant",
    "AnswerContract",
    "AnswerContractError",
    "AnswerDecision",
    "AnswerReason",
    "ClarificationCandidate",
    "ClarificationCopyVariant",
    "ContinuityPolicy",
    "ContractCopyInputs",
    "ContractDependency",
    "ContractSourceRef",
    "DependencyCategory",
    "EventDisplay",
    "EventOwnership",
    "EvidenceKind",
    "EvidenceOrigin",
    "EvidenceUnit",
    "ExpressionMode",
    "FactDisplay",
    "FactOwnership",
    "FollowUpTopic",
    "MediaDisplay",
    "MediaOwnership",
    "MediaParticipant",
    "MemoryDisplay",
    "MemoryOwnership",
    "ParticipantRole",
    "PersonDisplay",
    "Provenance",
    "QueryCopyClass",
    "RelatedFactIdentificationPlan",
    "RelationalIdentificationDependency",
    "RelationalLinguisticArticle",
    "RelationalLinguisticGender",
    "RelationalLinguisticLexeme",
    "RelationalLinguisticNumber",
    "RelationalLinguisticPresentation",
    "RelationshipDisplay",
    "RelationshipLabelCode",
    "RelationshipOwnership",
    "RelationshipRoleCode",
    "RelevanceAudit",
    "RelevanceState",
    "SensitiveCopyVariant",
    "SensitivityOutcome",
    "SocialCopyVariant",
    "UnitSensitivity",
    "UntrustedClarificationCopy",
    "UntrustedCopy",
    "UntrustedCopyText",
    "UntrustedReferentCopy",
    "VerifiedSubject",
    "derive_dependencies",
    "select_decision",
]
