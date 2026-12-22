"""Typed server-side relational plans parsed from explicit Spanish requests.

This module is the only natural-language surface for B3.1. It turns a small,
explicit family of Spanish questions into a typed :class:`RelationalPlan` that
the protected conversation service can execute through the existing B2
:class:`~app.relational.retriever.RelationalRetriever`. It never accesses the
database, never resolves names or ids and never invents an authorization
decision; the caller resolves the anchor server-side and executes the plan
under a fresh productive scope.

Supported families:

``relation_person``
    "¿Quién es la hija de Carmen?", "¿Quién era el hijo de María?",
    "¿Cómo se llama la madre de Antonio?" -> one typed person relation.

``memory_participant_activity``
    "¿Con quién iba Antonio a pescar?", "¿Con quién compartía Antonio las
    tardes de pesca?" -> memory-only participants, then a lexical activity
    filter over the authorized backing memories.

``related_fact``
    "¿Dónde vive la hija de Carmen?", "¿A qué se dedica el hijo de María?",
    "¿Qué aficiones tiene la mujer de Antonio?" -> one typed relation to a
    target person, then that target's facts of the requested family.

The parser is deliberately narrow and fail-closed. Unsupported phrasings do
not become a generic person/fact query with a guessed anchor; the service
handles only typed plans here and never falls back to the anchor as if it were
the fact subject.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

from app.domain.enums import (
    RelationshipType,
    invert_relationship_type,
)
from app.retrieval.fact_topics import (
    FactTopic,
    accepted_fact_types,
    classify_fact_question,
)


class RelationalPattern(str, Enum):
    relation_person = "relation_person"
    memory_participant_activity = "memory_participant_activity"
    related_fact = "related_fact"


@dataclass(frozen=True, slots=True)
class RelationalPlan:
    """A typed, server-side relational query with no resolved ids.

    ``query_relationship_types`` is the oriented relationship type requested
    from the anchor for B2 (for example ``parent_of`` when the Spanish phrase
    asks for the *daughter* of the anchor). ``target_relationship_types`` is
    the inverse orientation, which is what the target person's relationship to
    the anchor means (``child_of`` for a daughter).
    """

    pattern: RelationalPattern
    anchor_term: str
    query_relationship_types: tuple[str, ...] = ()
    target_relationship_types: tuple[str, ...] = ()
    role_label: str | None = None
    activity: str | None = None
    fact_topic: FactTopic | None = None
    fact_types: tuple[str, ...] = ()

    @property
    def intent_name(self) -> str:
        if self.pattern is RelationalPattern.relation_person:
            return "person_query"
        if self.pattern is RelationalPattern.memory_participant_activity:
            return "memory_query"
        return "fact_query"


@dataclass(frozen=True, slots=True)
class _RoleSpec:
    target_types: tuple[RelationshipType, ...]
    label: str


# Spanish nouns describing the target person's relation to the anchor.
_ROLE_SPECS: dict[str, _RoleSpec] = {
    "hijo": _RoleSpec((RelationshipType.child_of,), "hijo"),
    "hija": _RoleSpec((RelationshipType.child_of,), "hija"),
    "hijos": _RoleSpec((RelationshipType.child_of,), "hijos"),
    "hijas": _RoleSpec((RelationshipType.child_of,), "hijas"),
    "progenitor": _RoleSpec((RelationshipType.parent_of,), "progenitor"),
    "progenitora": _RoleSpec((RelationshipType.parent_of,), "progenitora"),
    "madre": _RoleSpec((RelationshipType.parent_of,), "madre"),
    "padre": _RoleSpec((RelationshipType.parent_of,), "padre"),
    "madres": _RoleSpec((RelationshipType.parent_of,), "madres"),
    "padres": _RoleSpec((RelationshipType.parent_of,), "padres"),
    "abuelo": _RoleSpec((RelationshipType.grandparent_of,), "abuelo"),
    "abuela": _RoleSpec((RelationshipType.grandparent_of,), "abuela"),
    "abuelos": _RoleSpec((RelationshipType.grandparent_of,), "abuelos"),
    "abuelas": _RoleSpec((RelationshipType.grandparent_of,), "abuelas"),
    "nieto": _RoleSpec((RelationshipType.grandchild_of,), "nieto"),
    "nieta": _RoleSpec((RelationshipType.grandchild_of,), "nieta"),
    "nietos": _RoleSpec((RelationshipType.grandchild_of,), "nietos"),
    "nietas": _RoleSpec((RelationshipType.grandchild_of,), "nietas"),
    "hermano": _RoleSpec((RelationshipType.sibling_of,), "hermano"),
    "hermana": _RoleSpec((RelationshipType.sibling_of,), "hermana"),
    "hermanos": _RoleSpec((RelationshipType.sibling_of,), "hermanos"),
    "hermanas": _RoleSpec((RelationshipType.sibling_of,), "hermanas"),
    "esposo": _RoleSpec((RelationshipType.spouse_of,), "esposo"),
    "esposa": _RoleSpec((RelationshipType.spouse_of,), "esposa"),
    "marido": _RoleSpec((RelationshipType.spouse_of,), "marido"),
    "mujer": _RoleSpec((RelationshipType.spouse_of,), "mujer"),
    "conyuge": _RoleSpec((RelationshipType.spouse_of,), "cónyuge"),
    "conyuges": _RoleSpec((RelationshipType.spouse_of,), "cónyuges"),
    "pareja": _RoleSpec(
        (RelationshipType.spouse_of, RelationshipType.partner_of), "pareja"
    ),
    "parejas": _RoleSpec(
        (RelationshipType.spouse_of, RelationshipType.partner_of), "parejas"
    ),
    "amigo": _RoleSpec((RelationshipType.friend_of,), "amigo"),
    "amiga": _RoleSpec((RelationshipType.friend_of,), "amiga"),
    "amigos": _RoleSpec((RelationshipType.friend_of,), "amigos"),
    "amigas": _RoleSpec((RelationshipType.friend_of,), "amigas"),
}

_ROLE_ALTERNATION = "|".join(sorted(_ROLE_SPECS, key=len, reverse=True))
_WORD = r"[a-z][a-z'-]*"
_BOUNDARY_WORDS = (
    "a",
    "al",
    "con",
    "de",
    "del",
    "el",
    "en",
    "la",
    "las",
    "los",
    "para",
    "por",
    "que",
    "sobre",
    "un",
    "una",
    "y",
)
_BOUNDARY = "|".join(sorted(_BOUNDARY_WORDS, key=len, reverse=True))
# A short name candidate (up to three tokens) that stops at a function word.
_NAME = rf"{_WORD}(?:\s+(?!(?:{_BOUNDARY})\b){_WORD}){{0,2}}"

_RELATION_PERSON_LEAD = re.compile(
    rf"^(?:"
    rf"(?:quien|quienes|cual|cuales)\s+(?:es|era|fue|son|eran|fueron)"
    rf"|como\s+se\s+llama(?:ba)?|como\s+se\s+llaman"
    rf"|(?:hablame|ablame|cuentame|dime)\s+(?:algo\s+)?(?:de|sobre)"
    rf"|dime\s+(?:quien|quienes|cual|cuales)\s+(?:es|era|fue|son|eran|fueron)"
    rf"|(?:me\s+)?(?:puedes|podrias|puede|podria)\s+"
    rf"(?:decir(?:me)?|contar(?:me)?)\s+"
    rf"(?:quien|quienes|cual|cuales)\s+(?:es|era|fue|son|eran|fueron)"
    rf")\s+(?:(?P<article>el|la|los|las)\s+)?"
    rf"(?P<role>{_ROLE_ALTERNATION})\s+de\s+(?P<anchor>.+)$"
)

_RELATION_PHRASE = re.compile(
    rf"(?<![a-z])(?:(?P<article>el|la|los|las)\s+)?"
    rf"(?P<role>{_ROLE_ALTERNATION})\s+de\s+"
    rf"(?P<anchor>{_NAME})(?![a-z])"
)

_CON_QUIEN_HEAD = re.compile(
    r"^con\s+quien\s+(?:(?P<verb>"
    r"iba|fue|solia\s+ir|solia|solian|soliamos|salia|salio|"
    r"acostumbraba\s+a\s+ir|acostumbraba|acostumbraban|"
    r"compartia|comparte|pasaba|pasa|estaba|estuvo"
    r")\s+)?(?P<rest>.+)$"
)
_CON_ANCHOR_BEFORE_VERB = re.compile(
    rf"^(?P<anchor>{_NAME})\s+(?P<verb>iba|fue|salia|salio|solia|"
    rf"acostumbraba)\s+(?:(?:a|al)\s+)?(?P<activity>.+)$"
)
_CON_VERB_REST = re.compile(rf"^(?P<anchor>{_NAME})(?:\s+(?P<activity>.+))?$")
_CON_REVERSE_REST = re.compile(rf"^(?:a|al)\s+(?P<activity>.+?)\s+(?P<anchor>{_NAME})$")
_CON_FALLBACK_REST = re.compile(rf"^(?P<activity>.+?)\s+(?P<anchor>{_NAME})$")
_IR_AHEAD = re.compile(r"^(?:a|al)\s+")

_QUESTION_START = re.compile(
    r"^(?:que|donde|cuando|como|cual|cuales|quien|quienes|a\s+que|"
    r"cuanto|cuanta|dime|hablame|ablame|cuentame|sabes|con\s+quien|me\s+gustaria|"
    r"quiero\s+saber|puedes\s+decir)\b"
)


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _compact(value: str) -> str:
    return " ".join(value.strip().split())


def _strip_question_frame(value: str) -> str:
    cleaned = _fold(value)
    cleaned = cleaned.strip(" \t\r\n¿¡?!.,;:")
    return _compact(cleaned)


def _clean_anchor(raw: str) -> str | None:
    tokens: list[str] = []
    for token in re.split(r"\s+", raw.strip()):
        token = token.strip("¿¡?!.,;:\"'")
        if not token:
            continue
        if token in {
            "por",
            "favor",
            "gracias",
            "ahora",
            "hoy",
            "actualmente",
            "todavia",
            "aun",
        }:
            break
        if token in _BOUNDARY_WORDS:
            break
        tokens.append(token)
        if len(tokens) == 3:
            break
    if not tokens:
        return None
    return " ".join(tokens)


def _clean_activity(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip(" \t\r\n¿¡?!.,;:")
    cleaned = _compact(cleaned)
    return cleaned or None


def _plan_for_role(
    *,
    pattern: RelationalPattern,
    role: str,
    article: str | None,
    anchor: str,
    activity: str | None = None,
    fact_topic: FactTopic | None = None,
    fact_types: tuple[str, ...] = (),
) -> RelationalPlan | None:
    spec = _ROLE_SPECS.get(_fold(role))
    anchor_term = _clean_anchor(_fold(anchor))
    if spec is None or anchor_term is None:
        return None
    query_types = tuple(
        dict.fromkeys(
            invert_relationship_type(relationship_type).value
            for relationship_type in spec.target_types
        )
    )
    target_types = tuple(
        dict.fromkeys(
            relationship_type.value for relationship_type in spec.target_types
        )
    )
    label = f"{article} {spec.label}".strip() if article else spec.label
    return RelationalPlan(
        pattern=pattern,
        anchor_term=anchor_term,
        query_relationship_types=query_types,
        target_relationship_types=target_types,
        role_label=label,
        activity=_clean_activity(activity),
        fact_topic=fact_topic,
        fact_types=fact_types,
    )


def _fact_types_for(topic: FactTopic) -> tuple[str, ...]:
    values = set(accepted_fact_types(topic))
    if topic is FactTopic.place:
        values.update({"mudanza", "nacimiento", "birth"})
    return tuple(sorted(values))


def _classify_related_fact_topic(normalized: str) -> FactTopic | None:
    topic = classify_fact_question(normalized)
    if (
        topic is FactTopic.place
        and re.search(r"\b(?:trabaj\w*|dedic\w*|oficio\w*|profesion\w*)\b", normalized)
        and not re.search(
            r"\b(?:viv\w*|nac\w*|resid\w*|mud\w*|domicili\w*|direccion\w*)\b",
            normalized,
        )
    ):
        return FactTopic.occupation
    return topic


def _parse_relation_person(normalized: str) -> RelationalPlan | None:
    match = _RELATION_PERSON_LEAD.match(normalized)
    if match is None:
        return None
    return _plan_for_role(
        pattern=RelationalPattern.relation_person,
        role=match.group("role"),
        article=match.group("article"),
        anchor=match.group("anchor"),
    )


def _parse_related_fact(raw: str, normalized: str) -> RelationalPlan | None:
    if not ("?" in raw or "¿" in raw or _QUESTION_START.match(normalized)):
        return None
    match = _RELATION_PHRASE.search(normalized)
    if match is None:
        return None
    topic = _classify_related_fact_topic(normalized)
    if topic is None:
        return None
    anchor = _clean_anchor(match.group("anchor"))
    if anchor is None:
        return None
    return _plan_for_role(
        pattern=RelationalPattern.related_fact,
        role=match.group("role"),
        article=match.group("article"),
        anchor=anchor,
        fact_topic=topic,
        fact_types=_fact_types_for(topic),
    )


def _parse_memory_activity(normalized: str) -> RelationalPlan | None:
    if not normalized.startswith("con quien"):
        return None
    head = _CON_QUIEN_HEAD.match(normalized)
    if head is None:
        return None
    remainder = normalized[len("con quien") :].strip()
    anchor_before_verb = _CON_ANCHOR_BEFORE_VERB.match(remainder)
    if anchor_before_verb is not None:
        anchor = anchor_before_verb.group("anchor")
        activity = anchor_before_verb.group("activity")
    else:
        rest = _compact(head.group("rest"))
        verb = head.group("verb")
        anchor = None
        activity = None

        reverse = _CON_REVERSE_REST.match(rest)
        if reverse is not None and verb:
            anchor = reverse.group("anchor")
            activity = reverse.group("activity")
        else:
            forward = _CON_VERB_REST.match(rest)
            if forward is not None:
                anchor = forward.group("anchor")
                activity = forward.group("activity")
            if verb:
                if verb in {
                    "solia",
                    "solian",
                    "soliamos",
                    "acostumbraba",
                    "acostumbraban",
                }:
                    # "solía pescar Antonio": the activity precedes the anchor.
                    fallback = _CON_FALLBACK_REST.match(rest)
                    if fallback is not None:
                        anchor = fallback.group("anchor")
                        activity = fallback.group("activity")
                # "iba Antonio a pescar": the captured activity still starts
                # with the preposition "a"; strip it for a stable lexical phrase.
                anchor = _clean_anchor(anchor or "")
                activity = _clean_activity(activity)
                if activity:
                    activity = re.sub(r"^(?:a|al)\s+", "", _fold(activity))
            else:
                fallback = _CON_FALLBACK_REST.match(rest)
                if fallback is not None:
                    anchor = fallback.group("anchor")
                    activity = fallback.group("activity")
    if anchor is None or activity is None:
        return None
    anchor_term = _clean_anchor(_fold(anchor))
    activity_term = _clean_activity(activity)
    if anchor_term is None or activity_term is None:
        return None
    return RelationalPlan(
        pattern=RelationalPattern.memory_participant_activity,
        anchor_term=anchor_term,
        activity=activity_term,
    )


def parse_relational_plan(text: str) -> RelationalPlan | None:
    """Parse an explicit relational question into a typed plan, or ``None``.

    The parser is intentionally deterministic and narrow. It never resolves a
    name, never reads storage and never infers a relation from a bare mention.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = _strip_question_frame(text)
    if not normalized:
        return None

    relation_person = _parse_relation_person(normalized)
    if relation_person is not None:
        return relation_person

    memory_activity = _parse_memory_activity(normalized)
    if memory_activity is not None:
        return memory_activity

    return _parse_related_fact(text, normalized)


__all__ = [
    "RelationalPattern",
    "RelationalPlan",
    "parse_relational_plan",
]
