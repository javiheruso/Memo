"""Contract-only deterministic renderer and fallback (R3.3b isolated).

This module renders one frozen ``AnswerContract`` into shape-compatible public
response text and sources. It is deliberately pure and isolated:

* it imports only the immutable contract value types and closed enums;
* it never imports or accepts context containers, repositories, raw records,
  history, original user text, generators, models or providers;
* it never reads excluded audit metadata or excluded evidence for content;
* it never reconstructs context or invokes any legacy responder;
* it never mutates the contract and always returns exactly the contract-derived
  ``source_refs`` as the response sources.

The legacy Spanish copy is reused as closed templates owned by this module.
Orientation is always derived from the validated ``RelationshipOwnership``
endpoints (including inverse, symmetric, multiple, plural and probable cases).
The optional R3.1c ``RelationalLinguisticPresentation`` is query surface only,
never evidence: its article, lexeme and grammatical gender are never echoed as
verified personal assertions. The renderer always uses the closed neutral
semantically faithful phrase table (for example ``hijo o hija``,
``madre o padre``, ``pareja``); no gender is inferred from a person name or
user text. Event copy follows the strict R2.1 upcoming scope (planned/confirmed
future events only); past/cancelled/completed event units fail closed rather
than getting invented copy. Memory participant activity names only the trusted
per-memory ``MemoryDisplay.verbalizable_participants`` projection, in contract
order; it never derives names from ownership, the full display participant
list, dependencies, sources or the narrative. An empty projection keeps the
record-level quote without naming any related participant. Aggregated claims
with heterogeneous provenance attach each claim's own source-type suffix
instead of inheriting the first claim's provenance.

R3.3b is intentionally not wired into ``ConversationService``. Safety-guard
source suppression is exposed as a contract-only helper for the deferred
product wiring slice.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.domain.answer_contract import (
    AbstainCopyVariant,
    AnswerContract,
    AnswerDecision,
    AnswerReason,
    ClarificationCopyVariant,
    ContractSourceRef,
    EventDisplay,
    EventOwnership,
    EvidenceKind,
    EvidenceUnit,
    FollowUpTopic,
    MediaDisplay,
    MediaOwnership,
    MemoryDisplay,
    MemoryOwnership,
    PersonDisplay,
    QueryCopyClass,
    RelationalLinguisticPresentation,
    RelationshipDisplay,
    RelationshipLabelCode,
    RelationshipOwnership,
    SensitiveCopyVariant,
    SocialCopyVariant,
    UntrustedClarificationCopy,
)
from app.domain.enums import (
    EpistemicKind,
    EventStatus,
    MediaType,
    RelationshipType,
    SourceType,
    invert_relationship_type,
)

# Existing compatible Spanish copy (kept local so the renderer imports no
# legacy responder/policy/context module).
SAFE_ABSTENTION_TEXT = "No tengo información sobre eso."
SAFETY_SUPPRESSION_TEXT = (
    "Estoy aquí para conversar. Cuéntame de qué te apetece hablar."
)
MEMORY_ACTIVITY_CLAUSE_PREFIX = "En un recuerdo guardado aparecen "
MEMORY_RECORD_QUOTE_PREFIX = (
    "No sé si te refieres a esto, pero tengo guardado este recuerdo: "
)

_SOURCE_LABELS: dict[str, str] = {
    SourceType.user.value: "lo que me contó la propia persona",
    SourceType.family_member.value: "un familiar",
    SourceType.conversation.value: "una conversación registrada",
    SourceType.document.value: "un documento",
    SourceType.photo.value: "una fotografía",
    SourceType.calendar.value: "un calendario",
    SourceType.system.value: "datos de ejemplo",
    SourceType.other.value: "otra fuente",
}

_WEEKDAYS: tuple[str, ...] = (
    "lunes",
    "martes",
    "miércoles",
    "jueves",
    "viernes",
    "sábado",
    "domingo",
)
_MONTHS: tuple[str, ...] = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)

# Neutral semantically faithful relation roots. Each closed semantic code has
# one fixed copy-only form. Gendered relations use both Spanish forms so no
# query/parser presentation, name or default masculine form can become an
# unverified personal gender assertion.
_RELATION_ROOTS: dict[str, str] = {
    RelationshipLabelCode.parent_of.value: "madre o padre",
    RelationshipLabelCode.child_of.value: "hijo o hija",
    RelationshipLabelCode.grandparent_of.value: "abuelo o abuela",
    RelationshipLabelCode.grandchild_of.value: "nieto o nieta",
    RelationshipLabelCode.sibling_of.value: "hermano o hermana",
    RelationshipLabelCode.spouse_of.value: "pareja",
    RelationshipLabelCode.partner_of.value: "pareja",
    RelationshipLabelCode.friend_of.value: "amigo o amiga",
    RelationshipLabelCode.other.value: "conocido o conocida",
}

# Neutral closed plural roots. These stay in the renderer template table and
# never infer a person's gender or read a display name.
_RELATION_PLURAL_ROOTS: dict[str, str] = {
    RelationshipLabelCode.parent_of.value: "madres o padres",
    RelationshipLabelCode.child_of.value: "hijos o hijas",
    RelationshipLabelCode.grandparent_of.value: "abuelos o abuelas",
    RelationshipLabelCode.grandchild_of.value: "nietos o nietas",
    RelationshipLabelCode.sibling_of.value: "hermanos o hermanas",
    RelationshipLabelCode.spouse_of.value: "parejas",
    RelationshipLabelCode.partner_of.value: "parejas",
    RelationshipLabelCode.friend_of.value: "amigos o amigas",
    RelationshipLabelCode.other.value: "conocidos o conocidas",
}

# Closed role/type compatibility table. A role query describes the other
# endpoint relative to the active subject; the oriented ownership must match
# the semantic relationship types admitted by that closed role code.
_ROLE_ALLOWED_RELATIONSHIP_TYPES: dict[str, frozenset[RelationshipType]] = {
    "marido": frozenset({RelationshipType.spouse_of}),
    "esposo": frozenset({RelationshipType.spouse_of}),
    "esposa": frozenset({RelationshipType.spouse_of}),
    "mujer": frozenset({RelationshipType.spouse_of}),
    "cónyuge": frozenset({RelationshipType.spouse_of}),
    "pareja": frozenset({RelationshipType.spouse_of, RelationshipType.partner_of}),
}

_FOLLOW_UP_TOPIC_LABELS: dict[FollowUpTopic, str] = {
    FollowUpTopic.preference: "los gustos",
    FollowUpTopic.dislike: "los disgustos",
    FollowUpTopic.hobby: "las aficiones",
    FollowUpTopic.food: "la comida",
    FollowUpTopic.drink: "la bebida",
    FollowUpTopic.music: "la música",
    FollowUpTopic.childhood: "la infancia",
    FollowUpTopic.place: "la residencia",
    FollowUpTopic.occupation: "el trabajo",
    FollowUpTopic.habit: "las costumbres",
    FollowUpTopic.belief: "las opiniones",
    FollowUpTopic.value: "los valores",
    FollowUpTopic.conversation: "la forma de hablar",
    FollowUpTopic.family: "la familia",
    FollowUpTopic.general: "eso",
}

_MEDIA_PHRASES: dict[MediaType, tuple[str, str, str]] = {
    MediaType.photo: ("guardada", "una", "fotografía"),
    MediaType.video: ("guardado", "un", "vídeo"),
    MediaType.audio: ("guardado", "un", "audio"),
    MediaType.document: ("guardado", "un", "documento"),
    MediaType.other: ("guardado", "un", "archivo"),
}

_TOPIC_SUGGESTIONS: tuple[str, str, str] = (
    "Podemos hablar del tiempo, de la comida o de lo que tú prefieras.",
    "¿Y si hablamos de música o de alguna película que te guste?",
    "Podemos hablar de recetas, de viajes o de lo que te apetezca.",
)

_SOCIAL_VARIANTS_BY_REASON: dict[AnswerReason, frozenset[SocialCopyVariant]] = {
    AnswerReason.greeting: frozenset({SocialCopyVariant.general_greeting}),
    AnswerReason.thanks: frozenset({SocialCopyVariant.thanks}),
    AnswerReason.farewell: frozenset({SocialCopyVariant.farewell}),
    AnswerReason.acknowledgement: frozenset({SocialCopyVariant.acknowledgement}),
    AnswerReason.general_chat: frozenset(
        {
            SocialCopyVariant.general_greeting,
            SocialCopyVariant.affirmation,
            SocialCopyVariant.negation,
            SocialCopyVariant.personal_comment,
            SocialCopyVariant.continuation,
            SocialCopyVariant.topic_suggestion,
            SocialCopyVariant.topic_rejection,
            SocialCopyVariant.do_you_know,
            SocialCopyVariant.invented_memory_refusal,
        }
    ),
    AnswerReason.no_stored_data_social: frozenset(
        {SocialCopyVariant.no_stored_data_continuation}
    ),
}

_CLARIFICATION_VARIANTS_BY_REASON: dict[AnswerReason, ClarificationCopyVariant] = {
    AnswerReason.ambiguous_person: ClarificationCopyVariant.ambiguous_person,
    AnswerReason.identity_conflict: ClarificationCopyVariant.identity_conflict,
    AnswerReason.missing_subject: ClarificationCopyVariant.missing_subject,
    AnswerReason.unintelligible_input: ClarificationCopyVariant.unintelligible_input,
}

_ABSTAIN_VARIANTS_BY_REASON: dict[AnswerReason, frozenset[AbstainCopyVariant]] = {
    AnswerReason.no_data: frozenset(
        {
            AbstainCopyVariant.no_data,
            AbstainCopyVariant.subject_only_no_data,
            AbstainCopyVariant.follow_up_topic_no_data,
        }
    ),
    AnswerReason.not_found: frozenset({AbstainCopyVariant.not_found}),
    AnswerReason.irrelevant_evidence: frozenset(
        {AbstainCopyVariant.irrelevant_evidence}
    ),
    AnswerReason.indeterminate_relevance: frozenset(
        {AbstainCopyVariant.indeterminate_relevance}
    ),
    AnswerReason.unverified_ownership: frozenset(
        {AbstainCopyVariant.unverified_ownership}
    ),
    AnswerReason.unavailable_access: frozenset({AbstainCopyVariant.unavailable_access}),
    AnswerReason.unauthorized_access: frozenset(
        {AbstainCopyVariant.unauthorized_access}
    ),
    AnswerReason.revoked_dependency: frozenset({AbstainCopyVariant.revoked_dependency}),
    AnswerReason.unsupported_answer_class: frozenset(
        {AbstainCopyVariant.unsupported_answer_class}
    ),
}

_ABSTAIN_FIXED_COPY: dict[AbstainCopyVariant, str] = {
    AbstainCopyVariant.unverified_ownership: "No puedo verificar ese dato.",
    AbstainCopyVariant.unavailable_access: "No tengo información sobre eso.",
    AbstainCopyVariant.unauthorized_access: "No puedo acceder a esa información.",
    AbstainCopyVariant.revoked_dependency: "Ese dato ya no está disponible.",
    AbstainCopyVariant.unsupported_answer_class: (
        "No tengo guardado ningún dato sobre eso."
    ),
}


class ContractRendererError(ValueError):
    """Raised when a contract cannot be rendered safely from contract fields."""


@dataclass(frozen=True, slots=True)
class ContractResponse:
    """Shape-compatible public response value (``text`` + ``sources``).

    ``sources`` is the exact immutable contract-derived ``source_refs`` tuple.
    Each item exposes the public ``entity_type``/``entity_id``/``usage_type``
    attributes and may be adapted to a ``ResponseSourceRef`` by the deferred
    product wiring slice.
    """

    text: str
    sources: tuple[ContractSourceRef, ...] = ()


# Compatibility alias for callers that prefer an explicit rendered name.
RenderedResponse = ContractResponse


def _require_contract(contract: object) -> AnswerContract:
    if not isinstance(contract, AnswerContract):
        raise ContractRendererError(
            "renderer accepts exclusively a frozen AnswerContract value"
        )
    return contract


def _source_suffix(unit: EvidenceUnit) -> str:
    source_type = unit.provenance.source_type
    if source_type is None:
        return ""
    value = source_type.value if hasattr(source_type, "value") else str(source_type)
    label = _SOURCE_LABELS.get(value)
    return f" (según {label})" if label else ""


def _provenance_key(unit: EvidenceUnit) -> tuple[object, object, object]:
    provenance = unit.provenance
    return (provenance.source_id, provenance.source_type, provenance.label)


def _units_have_heterogeneous_provenance(units: tuple[EvidenceUnit, ...]) -> bool:
    return len({_provenance_key(unit) for unit in units}) > 1


def _entries_share_provenance(
    entries: list[tuple[str, EvidenceUnit]],
) -> bool:
    return len({_provenance_key(unit) for _, unit in entries}) <= 1


def _dedupe_provenance_entries(
    entries: list[tuple[str, EvidenceUnit]],
) -> list[tuple[str, EvidenceUnit]]:
    """Drop exact duplicates while preserving distinct provenance per claim."""
    unique: list[tuple[str, EvidenceUnit]] = []
    seen: set[tuple[str, tuple[object, object, object]]] = set()
    for name, unit in entries:
        key = (name, _provenance_key(unit))
        if key in seen:
            continue
        seen.add(key)
        unique.append((name, unit))
    return unique


def _unique_entry_names(entries: list[tuple[str, EvidenceUnit]]) -> list[str]:
    names: list[str] = []
    for name, _ in entries:
        if name not in names:
            names.append(name)
    return names


def _tagged_entries_text(entries: list[tuple[str, EvidenceUnit]]) -> str:
    return ", ".join(f"{name}{_source_suffix(unit)}" for name, unit in entries)


def _relation_key(value: RelationshipLabelCode | RelationshipType | str) -> str:
    if isinstance(value, RelationshipLabelCode | RelationshipType):
        return value.value
    return str(value)


def _relation_phrase(value: RelationshipLabelCode | RelationshipType | str) -> str:
    root = _RELATION_ROOTS.get(_relation_key(value), "relacionado con")
    return f"{root} de"


def _neutral_relation_phrase(
    value: RelationshipLabelCode | RelationshipType | str, *, plural: bool
) -> str:
    key = _relation_key(value)
    if plural:
        root = _RELATION_PLURAL_ROOTS.get(key, "relacionados con")
    else:
        root = _RELATION_ROOTS.get(key, "relacionado con")
    return root


def _presentation_for_relation_type(
    contract: AnswerContract, relationship_type: RelationshipType
) -> RelationalLinguisticPresentation | None:
    presentation = contract.copy_inputs.relational_presentation
    if presentation is None:
        return None
    if not presentation.supports_relationship_type(relationship_type):
        return None
    return presentation


def _relation_noun_phrase(
    contract: AnswerContract,
    relationship_type: RelationshipType,
    *,
    plural: bool,
) -> str:
    """Return neutral copy for a derived oriented relation.

    Orientation always comes from validated ``RelationshipOwnership``. The
    optional R3.1c presentation is query surface only, never evidence: its
    article/lexeme/grammatical gender is never echoed as a verified personal
    assertion. Its number may only choose singular/plural query framing when
    the already-observed target count independently supports plurality. No
    person name or user text is inspected.
    """
    del contract
    return _neutral_relation_phrase(relationship_type, plural=plural)


def _relationship_other_and_type(
    ownership: RelationshipOwnership, subject_id: object
) -> tuple[object, RelationshipType]:
    """Derive the other endpoint and subject->other type from validated ownership."""
    if ownership.oriented_from_person_id == subject_id:
        return ownership.oriented_to_person_id, ownership.oriented_relationship_type
    if ownership.oriented_to_person_id == subject_id:
        return ownership.oriented_from_person_id, invert_relationship_type(
            ownership.oriented_relationship_type
        )
    raise ContractRendererError(
        "relationship ownership does not include the required subject endpoint"
    )


def _effective_epistemic(contract: AnswerContract, unit: EvidenceUnit) -> EpistemicKind:
    return contract.effective_epistemic_for_unit(unit.entity_id)


def _require_display(unit: EvidenceUnit, expected: type) -> object:
    display = unit.display
    if not isinstance(display, expected):
        raise ContractRendererError(
            f"{unit.kind.value} unit requires {expected.__name__} display data"
        )
    return display


def _person_for_id(
    display: RelationshipDisplay, person_id: object
) -> PersonDisplay | None:
    for person in (display.person_a, display.person_b, display.other_person):
        if person is not None and person.person_id == person_id:
            return person
    return None


def _unit_person_name(display: RelationshipDisplay, person_id: object) -> str:
    person = _person_for_id(display, person_id)
    if person is None:
        raise ContractRendererError("relationship display lacks an endpoint person")
    return person.display_name


def _relationship_ownership(unit: EvidenceUnit) -> RelationshipOwnership:
    ownership = unit.ownership
    if not isinstance(ownership, RelationshipOwnership):
        raise ContractRendererError("relationship unit requires RelationshipOwnership")
    return ownership


def _render_clock(contract: AnswerContract) -> str:
    now = contract.now
    weekday = _WEEKDAYS[now.weekday()]
    month = _MONTHS[now.month - 1]
    return (
        f"Hoy es {weekday}, {now.day} de {month} de {now.year} y son las {now:%H:%M}."
    )


def _render_subject_only(contract: AnswerContract) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("subject-only grounded answer requires a subject")
    return f"Tengo guardado a {subject.display_name}, pero todavía no tengo detalles."


def _render_person_relations(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("person relation answer requires a subject")
    verified: list[str] = []
    probable: list[str] = []
    heterogeneous = _units_have_heterogeneous_provenance(units)
    for unit in units:
        ownership = _relationship_ownership(unit)
        display = _require_display(unit, RelationshipDisplay)
        assert isinstance(display, RelationshipDisplay)
        other_id, oriented_type = _relationship_other_and_type(
            ownership, subject.person_id
        )
        other = _unit_person_name(display, other_id)
        label = _relation_phrase(oriented_type)
        suffix = _source_suffix(unit) if heterogeneous else ""
        epistemic = _effective_epistemic(contract, unit)
        if epistemic is EpistemicKind.probable_fact:
            probable.append(
                f"Posiblemente era {label} {other}, pero no está confirmado{suffix}."
            )
        else:
            verified.append(f"era {label} {other}{suffix}")
    segments: list[str] = []
    if verified:
        segments.append(f"{subject.display_name} {', '.join(verified)}.")
    if probable:
        prefix = (
            f"No tengo claro exactamente quién era {subject.display_name}. "
            if not verified
            else ""
        )
        segments.append(prefix + " ".join(probable))
    if not segments:
        raise ContractRendererError("relationship answer has no renderable units")
    return " ".join(segments)


def _render_relation_person(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    anchor = contract.dialogue_subject
    if anchor is None:
        raise ContractRendererError("relation_person answer requires an anchor subject")
    grouped: dict[
        RelationshipType,
        tuple[list[tuple[str, EvidenceUnit]], list[tuple[str, EvidenceUnit]]],
    ]
    grouped = {}
    order: list[RelationshipType] = []
    for unit in units:
        ownership = _relationship_ownership(unit)
        display = _require_display(unit, RelationshipDisplay)
        assert isinstance(display, RelationshipDisplay)
        # Orientation is derived only from the validated ownership endpoints.
        target_id, anchor_to_target_type = _relationship_other_and_type(
            ownership, anchor.person_id
        )
        target_relation_type = invert_relationship_type(anchor_to_target_type)
        if target_id == anchor.person_id:
            raise ContractRendererError("relationship target must differ from anchor")
        target = _unit_person_name(display, target_id)
        if target_relation_type not in grouped:
            grouped[target_relation_type] = ([], [])
            order.append(target_relation_type)
        verified_entries, probable_entries = grouped[target_relation_type]
        entry = (target, unit)
        if _effective_epistemic(contract, unit) is EpistemicKind.probable_fact:
            probable_entries.append(entry)
        else:
            verified_entries.append(entry)

    def render_group(
        relation_type: RelationshipType,
        verified_entries: list[tuple[str, EvidenceUnit]],
        probable_entries: list[tuple[str, EvidenceUnit]],
    ) -> str:
        verified_entries = _dedupe_provenance_entries(verified_entries)
        probable_entries = _dedupe_provenance_entries(probable_entries)
        presentation = _presentation_for_relation_type(contract, relation_type)
        query_plural = (
            presentation is not None
            and presentation.grammatical_number.value == "plural"
        )
        verified_names = _unique_entry_names(verified_entries)
        probable_names = _unique_entry_names(probable_entries)

        def noun(count: int) -> str:
            return _relation_noun_phrase(contract, relation_type, plural=count > 1)

        def verb(count: int) -> str:
            return "es" if count == 1 else "son"

        def verified_sentence(name: str, unit: EvidenceUnit) -> str:
            return (
                f"{name} es {noun(1)} de {anchor.display_name}{_source_suffix(unit)}."
            )

        def probable_sentence(name: str, unit: EvidenceUnit) -> str:
            return (
                f"Creo que {name} es {noun(1)} de {anchor.display_name}, "
                f"pero no está confirmado{_source_suffix(unit)}."
            )

        def render_verified(*, mixed: bool) -> str:
            if not verified_entries:
                return ""
            if _entries_share_provenance(verified_entries):
                suffix = _source_suffix(verified_entries[0][1])
                if len(verified_names) == 1:
                    if mixed:
                        return (
                            f"Tengo como confirmado que {verified_names[0]} es "
                            f"{noun(1)} de {anchor.display_name}{suffix}."
                        )
                    return (
                        f"{verified_names[0]} es {noun(1)} de "
                        f"{anchor.display_name}{suffix}."
                    )
                if mixed:
                    return (
                        f"Tengo como confirmado que "
                        f"{', '.join(verified_names)} "
                        f"{verb(len(verified_names))} "
                        f"{noun(len(verified_names))} de "
                        f"{anchor.display_name}{suffix}."
                    )
                if query_plural:
                    return (
                        f"{', '.join(verified_names)} son "
                        f"{noun(len(verified_names))} de "
                        f"{anchor.display_name}{suffix}."
                    )
                return (
                    f"He encontrado varias personas relacionadas con "
                    f"{anchor.display_name} ({noun(len(verified_names))}): "
                    f"{_tagged_entries_text(verified_entries)}. No sé cuál es."
                )
            if len(verified_names) > 1 and not query_plural:
                return (
                    f"He encontrado varias personas relacionadas con "
                    f"{anchor.display_name} ({noun(len(verified_names))}): "
                    f"{_tagged_entries_text(verified_entries)}. No sé cuál es."
                )
            if mixed:
                return " ".join(
                    f"Tengo como confirmado que {name} es {noun(1)} de "
                    f"{anchor.display_name}{_source_suffix(unit)}."
                    for name, unit in verified_entries
                )
            return " ".join(
                verified_sentence(name, unit) for name, unit in verified_entries
            )

        def render_probable(*, mixed: bool) -> str:
            if not probable_entries:
                return ""
            if _entries_share_provenance(probable_entries):
                suffix = _source_suffix(probable_entries[0][1])
                if len(probable_names) == 1:
                    if mixed:
                        return (
                            f"También tengo como probable, sin confirmar, que "
                            f"{probable_names[0]} es {noun(1)} de "
                            f"{anchor.display_name}{suffix}."
                        )
                    return (
                        f"Creo que {probable_names[0]} es {noun(1)} de "
                        f"{anchor.display_name}, pero no está confirmado{suffix}."
                    )
                if mixed:
                    return (
                        f"También tengo como probable, sin confirmar, que "
                        f"{', '.join(probable_names)} "
                        f"{verb(len(probable_names))} "
                        f"{noun(len(probable_names))} de "
                        f"{anchor.display_name}{suffix}."
                    )
                if query_plural:
                    return (
                        f"Creo que {', '.join(probable_names)} son "
                        f"{noun(len(probable_names))} de {anchor.display_name}, "
                        f"pero no están confirmados{suffix}."
                    )
                return (
                    f"Creo que {', '.join(probable_names)} son "
                    f"{noun(len(probable_names))} de {anchor.display_name}, "
                    f"pero no están confirmados{suffix}. No sé cuál es."
                )
            if len(probable_names) > 1 and not query_plural:
                return (
                    " ".join(
                        probable_sentence(name, unit) for name, unit in probable_entries
                    )
                    + " No sé cuál es."
                )
            if mixed:
                return " ".join(
                    f"Tengo como probable, sin confirmar, que {name} es "
                    f"{noun(1)} de {anchor.display_name}"
                    f"{_source_suffix(unit)}."
                    for name, unit in probable_entries
                )
            return " ".join(
                probable_sentence(name, unit) for name, unit in probable_entries
            )

        if verified_entries and probable_entries:
            return f"{render_verified(mixed=True)} {render_probable(mixed=True)}"
        if verified_entries:
            return render_verified(mixed=False)
        return render_probable(mixed=False)

    rendered = [
        render_group(relation_type, *grouped[relation_type]) for relation_type in order
    ]
    if not rendered:
        raise ContractRendererError("relation_person answer has no renderable units")
    return " ".join(rendered)


def _render_relationship_role(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("relationship-role answer requires a subject")
    role = contract.copy_inputs.relationship_role
    if role is None:
        raise ContractRendererError("relationship-role answer requires a role code")
    allowed_types = _ROLE_ALLOWED_RELATIONSHIP_TYPES.get(role.value)
    if allowed_types is None:
        raise ContractRendererError("relationship-role answer requires a closed role")
    neutral_roots = {
        _neutral_relation_phrase(value, plural=False) for value in allowed_types
    }
    neutral_role = neutral_roots.pop() if len(neutral_roots) == 1 else "pareja"
    verified: list[tuple[str, EvidenceUnit]] = []
    probable: list[tuple[str, EvidenceUnit]] = []
    for unit in units:
        ownership = _relationship_ownership(unit)
        display = _require_display(unit, RelationshipDisplay)
        assert isinstance(display, RelationshipDisplay)
        other_id, oriented_type = _relationship_other_and_type(
            ownership, subject.person_id
        )
        if oriented_type not in allowed_types:
            raise ContractRendererError(
                "relationship role is incompatible with oriented ownership"
            )
        other = _unit_person_name(display, other_id)
        epistemic = _effective_epistemic(contract, unit)
        entry = (other, unit)
        if epistemic is EpistemicKind.probable_fact:
            probable.append(entry)
        else:
            verified.append(entry)

    def render_group(items: list[tuple[str, EvidenceUnit]], *, confirmed: bool) -> str:
        items = _dedupe_provenance_entries(items)
        names = _unique_entry_names(items)
        if len(names) > 1:
            tagged = _tagged_entries_text(items)
            if confirmed:
                return (
                    f"Tengo guardadas varias personas como tu {neutral_role}: "
                    f"{tagged}. No sé cuál es."
                )
            return (
                f"Tengo anotadas varias personas posibles como tu {neutral_role}: "
                f"{tagged}, pero ninguna está confirmada."
            )
        if len(items) > 1:
            sentences: list[str] = []
            for name, unit in items:
                suffix = _source_suffix(unit)
                if confirmed:
                    sentences.append(f"Tu {neutral_role} es {name}{suffix}.")
                else:
                    sentences.append(
                        f"Creo que tu {neutral_role} es {name}, "
                        f"pero no está confirmado{suffix}."
                    )
            return " ".join(sentences)
        name, unit = items[0]
        suffix = _source_suffix(unit)
        if confirmed:
            return f"Tu {neutral_role} es {name}{suffix}."
        return f"Creo que tu {neutral_role} es {name}, pero no está confirmado{suffix}."

    parts: list[str] = []
    if verified:
        parts.append(render_group(verified, confirmed=True))
    if probable:
        parts.append(render_group(probable, confirmed=False))
    if not parts:
        raise ContractRendererError("relationship-role answer has no units")
    return " ".join(parts)


def _render_person_facts(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("person fact answer requires a subject")
    heterogeneous = _units_have_heterogeneous_provenance(units)
    verified = [
        f"Dato: '{unit.claim_text}'{_source_suffix(unit) if heterogeneous else ''}"
        for unit in units
        if _effective_epistemic(contract, unit) is not EpistemicKind.probable_fact
    ]
    probable = [
        f"Dato probable, sin confirmar: '{unit.claim_text}'"
        f"{_source_suffix(unit) if heterogeneous else ''}"
        for unit in units
        if _effective_epistemic(contract, unit) is EpistemicKind.probable_fact
    ]
    chunks = [*verified, *probable]
    if not chunks:
        raise ContractRendererError("person fact answer has no units")
    return (
        f"No tengo claro exactamente quién era {subject.display_name}, "
        f"pero tengo algún dato guardado. {' '.join(chunks)}"
    )


def _render_fact_query(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("fact answer requires a subject")
    verified: list[str] = []
    probable: list[str] = []
    for unit in units:
        rendered = f"'{unit.claim_text}'{_source_suffix(unit)}"
        if _effective_epistemic(contract, unit) is EpistemicKind.probable_fact:
            probable.append(rendered)
        else:
            verified.append(rendered)
    segments: list[str] = []
    if verified:
        segments.append("tengo como confirmado " + "; ".join(verified))
    if probable:
        segments.append("tengo como probable, sin confirmar, " + "; ".join(probable))
    if not segments:
        raise ContractRendererError("fact answer has no units")
    return f"Sobre {subject.display_name}: {' '.join(segments)}"


def _memory_activity_named_clause(
    unit: EvidenceUnit,
    *,
    subject: PersonDisplay,
    ownership: MemoryOwnership,
    display: MemoryDisplay,
) -> str:
    """Render one memory clause naming only the trusted contract projection."""
    projected = display.verbalizable_participants
    if not projected:
        raise ContractRendererError(
            "memory activity named clause requires a verbalizable projection"
        )
    owner_ids = {participant.person_id for participant in ownership.participants}
    role_by_id = {
        participant.person_id: participant.role
        for participant in ownership.participants
    }
    original_by_id = {
        participant.person_id: participant for participant in display.participants
    }
    names: list[str] = []
    seen_ids: set[object] = set()
    for person in projected:
        if not isinstance(person, PersonDisplay):
            raise ContractRendererError(
                "memory activity projection requires trusted PersonDisplay values"
            )
        if person.person_id == subject.person_id:
            raise ContractRendererError(
                "memory activity projection cannot include the dialogue subject"
            )
        if person.person_id not in owner_ids:
            raise ContractRendererError(
                "memory activity projection must be an original participant"
            )
        if not role_by_id.get(person.person_id):
            raise ContractRendererError(
                "memory activity projection requires an original non-null role"
            )
        if original_by_id.get(person.person_id) != person:
            raise ContractRendererError(
                "memory activity projection must match the trusted memory display"
            )
        if person.person_id in seen_ids:
            raise ContractRendererError(
                "memory activity projection must not repeat a person"
            )
        seen_ids.add(person.person_id)
        names.append(person.display_name)
    return (
        f"{MEMORY_ACTIVITY_CLAUSE_PREFIX}{', '.join(names)} con "
        f"{subject.display_name}: '{unit.claim_text}'"
    )


def _render_memory_units(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    if not units:
        raise ContractRendererError("memory answer has no units")
    subject = contract.dialogue_subject
    query_class = contract.copy_inputs.query_class
    heterogeneous = _units_have_heterogeneous_provenance(units)
    if query_class is QueryCopyClass.memory_activity and subject is not None:
        clauses: list[str] = []
        has_projection = False
        for unit in units:
            ownership = unit.ownership
            if not isinstance(ownership, MemoryOwnership):
                raise ContractRendererError(
                    "memory unit requires MemoryOwnership participant scope"
                )
            display = _require_display(unit, MemoryDisplay)
            assert isinstance(display, MemoryDisplay)
            owner_ids = {
                participant.person_id for participant in ownership.participants
            }
            if subject.person_id not in owner_ids:
                raise ContractRendererError(
                    "memory activity subject is not an original participant"
                )
            suffix = _source_suffix(unit) if heterogeneous else ""
            if display.verbalizable_participants:
                has_projection = True
                clauses.append(
                    _memory_activity_named_clause(
                        unit,
                        subject=subject,
                        ownership=ownership,
                        display=display,
                    )
                    + suffix
                )
            else:
                clauses.append(
                    f"{MEMORY_RECORD_QUOTE_PREFIX}'{unit.claim_text}'{suffix}"
                )
        if has_projection:
            return " ".join(clauses)
        narratives = " ".join(
            f"'{unit.claim_text}'{_source_suffix(unit) if heterogeneous else ''}"
            for unit in units
        )
        return f"{MEMORY_RECORD_QUOTE_PREFIX}{narratives}"
    narratives = " ".join(
        f"'{unit.claim_text}'{_source_suffix(unit) if heterogeneous else ''}"
        for unit in units
    )
    return f"{MEMORY_RECORD_QUOTE_PREFIX}{narratives}"


def _render_event_units(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("event answer requires a subject")
    heterogeneous = _units_have_heterogeneous_provenance(units)
    phrases: list[str] = []
    for unit in units:
        ownership = unit.ownership
        if not isinstance(ownership, EventOwnership):
            raise ContractRendererError("event unit requires EventOwnership")
        owner_ids = {participant.person_id for participant in ownership.participants}
        if subject.person_id not in owner_ids:
            raise ContractRendererError(
                "event answer subject is not an original participant"
            )
        display = _require_display(unit, EventDisplay)
        assert isinstance(display, EventDisplay)
        status = unit.status
        if status not in (EventStatus.planned, EventStatus.confirmed):
            # R2.1 upcoming-event scope excludes past/cancelled/completed
            # lifecycle states; fail closed instead of inventing copy for them.
            raise ContractRendererError(
                "event answer cannot render non-upcoming event status"
            )
        if display.start_at < contract.now:
            # R2.1 requires start_at >= contract.now for upcoming events. The
            # stored UTC start_at is the only date source; no date is invented
            # when the contract clock says the event is in the past.
            raise ContractRendererError(
                "event answer cannot render a past event as upcoming"
            )
        when = display.start_at.strftime("%d/%m/%Y")
        if status is EventStatus.planned:
            phrase = f"está planificado '{display.title}' para el {when}"
        else:
            phrase = f"está confirmado '{display.title}' para el {when}"
        if _effective_epistemic(contract, unit) is EpistemicKind.probable_fact:
            phrase = f"es probable, sin confirmar, que {phrase}"
        if heterogeneous:
            phrase = f"{phrase}{_source_suffix(unit)}"
        phrases.append(phrase)
    if not phrases:
        raise ContractRendererError("event answer has no units")
    return f"Para {subject.display_name}: {' '.join(phrases)}."


def _media_clause(display: MediaDisplay) -> str:
    parts: list[str] = []
    if display.approx_date is not None:
        parts.append(f"de {display.approx_date.year}")
    if display.place_text:
        parts.append(f"en {display.place_text}")
    return f" {', '.join(parts)}" if parts else ""


def _render_media_units(
    contract: AnswerContract, units: tuple[EvidenceUnit, ...]
) -> str:
    subject = contract.dialogue_subject
    if subject is None:
        raise ContractRendererError("media answer requires a subject")
    query_class = contract.copy_inputs.query_class
    displays: list[tuple[EvidenceUnit, MediaDisplay]] = []
    for unit in units:
        ownership = unit.ownership
        if not isinstance(ownership, MediaOwnership):
            raise ContractRendererError("media unit requires MediaOwnership")
        owner_ids = {participant.person_id for participant in ownership.participants}
        if subject.person_id not in owner_ids:
            raise ContractRendererError(
                "media answer subject is not an original participant"
            )
        display = _require_display(unit, MediaDisplay)
        assert isinstance(display, MediaDisplay)
        displays.append((unit, display))
    if not displays:
        raise ContractRendererError("media answer has no units")
    if (
        query_class is QueryCopyClass.person_overview
        and len(displays) == 1
        and displays[0][1].media_type is MediaType.photo
    ):
        unit, display = displays[0]
        clause = _media_clause(display)
        confidence = (
            " (probable, sin confirmar)"
            if _effective_epistemic(contract, unit) is EpistemicKind.probable_fact
            else ""
        )
        return (
            f"No tengo claro exactamente quién era {subject.display_name}, "
            f"pero tengo guardada una fotografía{clause}{confidence}."
        )
    phrases: list[str] = []
    for unit, display in displays:
        participle, article, noun = _MEDIA_PHRASES[display.media_type]
        clause = _media_clause(display)
        confidence = (
            " (probable, sin confirmar)"
            if _effective_epistemic(contract, unit) is EpistemicKind.probable_fact
            else ""
        )
        phrases.append(
            f"tengo {participle} {article} {noun}{clause}{confidence}"
            f"{_source_suffix(unit)}"
        )
    return f"Sobre {subject.display_name}: {'; '.join(phrases)}."


def _render_grounded(contract: AnswerContract) -> str:
    if contract.reason is AnswerReason.grounded_clock:
        return _render_clock(contract)
    units = contract.units
    if not units:
        if contract.reason is AnswerReason.grounded_person:
            return _render_subject_only(contract)
        raise ContractRendererError("grounded contract requires claimable units")
    kinds = {unit.kind for unit in units}
    query_class = contract.copy_inputs.query_class
    if kinds == {EvidenceKind.relationship}:
        if query_class is QueryCopyClass.relationship_role:
            return _render_relationship_role(contract, units)
        if query_class is QueryCopyClass.relation_person:
            return _render_relation_person(contract, units)
        return _render_person_relations(contract, units)
    if kinds == {EvidenceKind.fact}:
        if query_class in (
            QueryCopyClass.person_overview,
            QueryCopyClass.person_identity,
        ):
            return _render_person_facts(contract, units)
        return _render_fact_query(contract, units)
    if kinds == {EvidenceKind.memory}:
        return _render_memory_units(contract, units)
    if kinds == {EvidenceKind.event}:
        return _render_event_units(contract, units)
    if kinds == {EvidenceKind.media}:
        return _render_media_units(contract, units)
    # Never invent content for an unexpected mixed contract; fail closed.
    raise ContractRendererError("grounded contract has mixed evidence kinds")


def _default_no_data_variant(contract: AnswerContract) -> AbstainCopyVariant:
    copy = contract.copy_inputs
    if contract.reason is AnswerReason.no_data:
        if copy.follow_up_topic is not None:
            return AbstainCopyVariant.follow_up_topic_no_data
        if contract.dialogue_subject is not None:
            return AbstainCopyVariant.subject_only_no_data
    return AbstainCopyVariant(contract.reason.value)


def _abstain_variant_allowed(
    contract: AnswerContract, variant: AbstainCopyVariant
) -> bool:
    allowed = _ABSTAIN_VARIANTS_BY_REASON.get(contract.reason)
    if allowed is None or variant not in allowed:
        return False
    if (
        variant is AbstainCopyVariant.follow_up_topic_no_data
        and contract.copy_inputs.follow_up_topic is None
    ):
        return False
    return not (
        variant is AbstainCopyVariant.subject_only_no_data
        and contract.copy_inputs.follow_up_topic is not None
    )


def _no_data_text_for_query(contract: AnswerContract) -> str:
    copy = contract.copy_inputs
    query_class = copy.query_class
    subject = contract.dialogue_subject
    if (
        query_class is QueryCopyClass.relationship_role
        and copy.relationship_role is not None
    ):
        return f"No tengo guardado quién es tu {copy.relationship_role.value}."
    if query_class in (
        QueryCopyClass.memory_activity,
        QueryCopyClass.memory_recall,
    ):
        return "No tengo guardado ese recuerdo todavía."
    if query_class is QueryCopyClass.continuation and subject is None:
        return "No tengo guardado ese recuerdo todavía."
    if query_class is QueryCopyClass.event:
        return "No tengo eventos próximos guardados."
    if query_class is QueryCopyClass.relation_person:
        return "No tengo guardado ese dato."
    if query_class is QueryCopyClass.related_fact:
        return "No tengo guardado ningún dato sobre eso."
    if query_class is QueryCopyClass.media:
        return "No tengo guardado ese dato."
    if query_class in (
        QueryCopyClass.fact_topic,
        QueryCopyClass.fact_general,
    ) or (query_class is QueryCopyClass.continuation and subject is not None):
        if subject is not None:
            return f"No tengo guardado ningún dato sobre eso de {subject.display_name}."
        return "No tengo guardado ningún dato sobre eso."
    if subject is not None:
        return f"No tengo guardado ningún dato sobre eso de {subject.display_name}."
    return "No tengo guardado ningún dato sobre eso."


def _render_abstain(contract: AnswerContract) -> str:
    copy = contract.copy_inputs
    variant = copy.abstain_variant or _default_no_data_variant(contract)
    if not _abstain_variant_allowed(contract, variant):
        raise ContractRendererError(
            "abstain copy variant does not match the contract reason"
        )
    if variant is AbstainCopyVariant.not_found:
        term = copy.route_term
        if term:
            return f"No tengo guardado quién era {term}."
        return "No tengo guardado ese dato."
    if variant is AbstainCopyVariant.follow_up_topic_no_data:
        topic = copy.follow_up_topic
        if topic is None:
            raise ContractRendererError(
                "follow-up no-data copy requires a follow-up topic code"
            )
        label = _FOLLOW_UP_TOPIC_LABELS[topic]
        subject = contract.dialogue_subject
        if subject is not None:
            return f"No sé nada de {label} de {subject.display_name} todavía."
        return f"No sé nada de {label} todavía."
    if variant is AbstainCopyVariant.subject_only_no_data:
        if (
            copy.query_class is QueryCopyClass.relationship_role
            and copy.relationship_role is not None
        ):
            return f"No tengo guardado quién es tu {copy.relationship_role.value}."
        subject = contract.dialogue_subject
        if copy.query_class is QueryCopyClass.event:
            if subject is not None:
                return (
                    f"No tengo eventos próximos guardados para {subject.display_name}."
                )
            return "No tengo eventos próximos guardados."
        if subject is not None:
            return f"No tengo guardado ningún dato sobre eso de {subject.display_name}."
        return _no_data_text_for_query(contract)
    fixed = _ABSTAIN_FIXED_COPY.get(variant)
    if fixed is not None:
        return fixed
    return _no_data_text_for_query(contract)


def _render_identity_conflict_copy(untrusted: UntrustedClarificationCopy) -> str:
    surface = untrusted.surface
    description = untrusted.description
    if surface:
        description_suffix = f", tu {description}" if description else ""
        starts_with_article = surface.casefold().startswith(
            ("mi ", "una ", "la ", "un ")
        )
        if starts_with_article:
            return (
                f"Para no confundirme: antes me hablaste de "
                f"{surface}{description_suffix}. ¿Te refieres a esa persona o a "
                "otra?"
            )
        return (
            f"Para no confundirme: antes me hablaste de "
            f"{surface}{description_suffix}. ¿Te refieres a esa {surface} o a "
            "otra persona?"
        )
    if description:
        return (
            "Para no confundirme: antes me hablaste de tu "
            f"{description}. ¿Te refieres a esa persona o a otra?"
        )
    raise ContractRendererError(
        "identity conflict clarification requires untrusted copy"
    )


def _render_clarify(contract: AnswerContract) -> str:
    copy = contract.copy_inputs
    expected = _CLARIFICATION_VARIANTS_BY_REASON.get(contract.reason)
    variant = copy.clarification_variant or expected
    if expected is None or variant is not expected:
        raise ContractRendererError(
            "clarification copy variant does not match the contract reason"
        )
    if contract.reason is AnswerReason.ambiguous_person:
        names = ", ".join(candidate.display_name for candidate in contract.candidates)
        if not names:
            raise ContractRendererError(
                "ambiguous clarification requires validated candidates"
            )
        if copy.route_term:
            return (
                f"Hay varias personas llamadas {copy.route_term}: {names}. "
                "¿A cuál te refieres?"
            )
        return f"Hay varias personas con ese nombre: {names}. ¿A cuál te refieres?"
    if contract.reason is AnswerReason.identity_conflict:
        untrusted = copy.untrusted_clarification
        if untrusted is None:
            raise ContractRendererError(
                "identity conflict clarification requires untrusted copy"
            )
        return _render_identity_conflict_copy(untrusted)
    if contract.reason is AnswerReason.missing_subject:
        if copy.relationship_role is not None:
            return "Antes de responder, dime de quién estamos hablando."
        if copy.query_class is QueryCopyClass.event:
            return "¿De quién quieres saber sus eventos?"
        return "¿De quién quieres saber ese dato?"
    if contract.reason is AnswerReason.unintelligible_input:
        return "No he entendido bien lo que has dicho. ¿Puedes repetirlo?"
    raise ContractRendererError("unsupported clarification reason")


def _default_social_variant(reason: AnswerReason) -> SocialCopyVariant:
    return {
        AnswerReason.greeting: SocialCopyVariant.general_greeting,
        AnswerReason.thanks: SocialCopyVariant.thanks,
        AnswerReason.farewell: SocialCopyVariant.farewell,
        AnswerReason.acknowledgement: SocialCopyVariant.acknowledgement,
        AnswerReason.general_chat: SocialCopyVariant.general_greeting,
        AnswerReason.no_stored_data_social: SocialCopyVariant.no_stored_data_continuation,
    }[reason]


def _render_social(contract: AnswerContract) -> str:
    copy = contract.copy_inputs
    variant = copy.social_variant or _default_social_variant(contract.reason)
    allowed = _SOCIAL_VARIANTS_BY_REASON.get(contract.reason)
    if allowed is None or variant not in allowed:
        raise ContractRendererError(
            "social copy variant does not match the contract reason"
        )
    if variant is SocialCopyVariant.no_stored_data_continuation:
        return "No tengo nada guardado sobre eso todavía. No quiero inventar detalles."
    if variant is SocialCopyVariant.thanks:
        return "De nada."
    if variant is SocialCopyVariant.farewell:
        return "Hasta luego."
    if variant is SocialCopyVariant.invented_memory_refusal:
        return "No puedo inventar recuerdos tuyos. Prefiero no inventar detalles."
    if variant is SocialCopyVariant.do_you_know:
        return "No, no tengo información sobre eso."
    if variant is SocialCopyVariant.topic_rejection:
        return "Entiendo. Hablamos de otra cosa."
    if variant is SocialCopyVariant.affirmation:
        return "Vale."
    if variant is SocialCopyVariant.negation:
        return "Entiendo."
    if variant is SocialCopyVariant.personal_comment:
        return "Gracias por contármelo."
    if variant is SocialCopyVariant.continuation:
        return "Te escucho."
    if variant is SocialCopyVariant.topic_suggestion:
        index = copy.topic_suggestion_variant or 0
        return _TOPIC_SUGGESTIONS[index]
    if copy.positive_topic_label is not None and variant in (
        SocialCopyVariant.general_greeting,
        SocialCopyVariant.acknowledgement,
    ):
        return f"¿Qué es lo que más te gusta de {copy.positive_topic_label}?"
    if variant is SocialCopyVariant.general_greeting:
        return "Estoy aquí para conversar. Cuéntame de qué te apetece hablar."
    if variant is SocialCopyVariant.acknowledgement:
        return "Vale."
    raise ContractRendererError("unsupported social copy variant")


def _render_sensitive(contract: AnswerContract) -> str:
    copy = contract.copy_inputs
    sensitivity = contract.sensitivity
    generic = sensitivity.generic_reference
    default_variant = (
        SensitiveCopyVariant.generic_question
        if generic
        else SensitiveCopyVariant.requested_question
    )
    variant = copy.sensitive_variant or default_variant
    generic_variants = {
        SensitiveCopyVariant.generic_question,
        SensitiveCopyVariant.generic_statement,
    }
    requested_variants = {
        SensitiveCopyVariant.requested_question,
        SensitiveCopyVariant.requested_statement,
    }
    if generic:
        if variant not in generic_variants:
            raise ContractRendererError(
                "sensitive copy variant does not match generic sensitivity state"
            )
        if variant is SensitiveCopyVariant.generic_question:
            return (
                "No quiero inventar detalles sobre eso. Si te apetece, "
                "cuéntame cómo te sientes."
            )
        return (
            "Lo siento. No quiero inventar detalles sobre eso; si te apetece, "
            "cuéntame cómo te sientes."
        )
    if variant not in requested_variants:
        raise ContractRendererError(
            "sensitive copy variant does not match requested sensitivity state"
        )
    topic = sensitivity.requested_topic
    if topic is None:
        raise ContractRendererError(
            "requested sensitive copy requires an explicit requested topic"
        )
    redirect = sensitivity.redirect_topic
    if redirect:
        return (
            f"Entiendo que quieres hablar de {topic}. No quiero inventar "
            "detalles, así que prefiero no extenderme. Si te parece, "
            f"podemos hablar de {redirect}."
        )
    return (
        f"Entiendo que quieres hablar de {topic}. No quiero inventar "
        "detalles, así que prefiero no extenderme. ¿Te apetece hablar "
        "de otra cosa?"
    )


def _render_text(contract: AnswerContract) -> str:
    decision = contract.decision
    if decision is AnswerDecision.sensitive:
        return _render_sensitive(contract)
    if decision is AnswerDecision.clarify:
        return _render_clarify(contract)
    if decision is AnswerDecision.social:
        return _render_social(contract)
    if decision is AnswerDecision.abstain:
        return _render_abstain(contract)
    if decision is AnswerDecision.grounded:
        return _render_grounded(contract)
    raise ContractRendererError("unsupported closed decision")


def validate_render_result(
    contract: AnswerContract, response: ContractResponse
) -> ContractResponse:
    """Validate that a rendered response matches the frozen contract.

    Both source truth and text integrity are checked: sources must be the
    exact immutable ``contract.source_refs`` tuple, and the text must equal the
    canonical contract-derived template output. A response carrying formally
    valid sources but alien/manipulated factual content is rejected, so the
    fallback path never masks response manipulation.
    """
    contract = _require_contract(contract)
    if not isinstance(response, ContractResponse):
        raise ContractRendererError("renderer output must be a ContractResponse value")
    if not isinstance(response.text, str) or not response.text.strip():
        raise ContractRendererError("renderer output text must be a non-empty string")
    if not isinstance(response.sources, tuple):
        raise ContractRendererError(
            "renderer output sources must be an immutable contract tuple"
        )
    if not all(isinstance(source, ContractSourceRef) for source in response.sources):
        raise ContractRendererError(
            "renderer output sources must be ContractSourceRef values"
        )
    if response.sources != contract.source_refs:
        raise ContractRendererError(
            "renderer output sources must exactly match contract.source_refs"
        )
    canonical_text = _render_text(contract)
    if response.text != canonical_text:
        raise ContractRendererError(
            "renderer output text must be derived from the frozen contract"
        )
    return ContractResponse(text=canonical_text, sources=contract.source_refs)


def render_contract(contract: AnswerContract) -> ContractResponse:
    """Render one frozen contract using only contract fields and closed templates."""
    contract = _require_contract(contract)
    text = _render_text(contract)
    return validate_render_result(
        contract, ContractResponse(text=text, sources=contract.source_refs)
    )


def fallback_render_contract(contract: AnswerContract) -> ContractResponse:
    """Deterministic fallback over the same frozen contract.

    It never reads context containers, repositories, records, history, user
    text or excluded evidence. It is deterministic and identical in contract
    inputs to the primary renderer, so a failure in either path fails closed to
    the last-resort safe abstention in :func:`render_with_fallback`.
    """
    contract = _require_contract(contract)
    text = _render_text(contract)
    return validate_render_result(
        contract, ContractResponse(text=text, sources=contract.source_refs)
    )


def _try_render(
    contract: AnswerContract,
    renderer: Callable[[AnswerContract], ContractResponse],
) -> ContractResponse | None:
    try:
        return validate_render_result(contract, renderer(contract))
    except Exception:  # noqa: BLE001 - invalid/failed output fails closed
        return None


def render_with_fallback(contract: AnswerContract) -> ContractResponse:
    """Render with contract-only deterministic fallback and safe last resort.

    Invalid or failing primary output is discarded and the deterministic
    fallback renders from the *same* frozen contract. If the fallback also
    fails or produces invalid output, the result is a safe abstention with zero
    assertions and zero sources.
    """
    contract = _require_contract(contract)
    rendered = _try_render(contract, render_contract)
    if rendered is not None:
        return rendered
    fallback = _try_render(contract, fallback_render_contract)
    if fallback is not None:
        return fallback
    return ContractResponse(text=SAFE_ABSTENTION_TEXT, sources=())


def render_safety_suppression(contract: AnswerContract) -> ContractResponse:
    """Return the R2.1 safety-suppression copy with zero sources.

    This models the service-boundary output guard (blocked-topic/positive-topic
    suppression) without mutating the frozen contract: expression claims and
    sources are discarded and no source is persisted. Product wiring to
    ``ConversationService`` remains deferred.
    """
    _require_contract(contract)
    return ContractResponse(text=SAFETY_SUPPRESSION_TEXT, sources=())


# Short compatibility alias for the safety-suppression helper.
suppress_with_safety_guard = render_safety_suppression


__all__ = [
    "SAFETY_SUPPRESSION_TEXT",
    "SAFE_ABSTENTION_TEXT",
    "ContractRendererError",
    "ContractResponse",
    "RenderedResponse",
    "fallback_render_contract",
    "render_contract",
    "render_safety_suppression",
    "render_with_fallback",
    "suppress_with_safety_guard",
    "validate_render_result",
]
