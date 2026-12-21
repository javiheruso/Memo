"""Shared pure lexical normalization helpers.

These helpers centralize the conservative Spanish/English folding, tokenizing,
stemming and stopword behavior already used by relational activity matching.
Memory-recall parsing reuses the same implementation so there is no duplicate
tokenizer or stemmer.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

_TOKEN = re.compile(r"[a-z0-9]+")

ACTIVITY_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "al",
        "algo",
        "con",
        "cuando",
        "de",
        "del",
        "donde",
        "el",
        "ella",
        "ellos",
        "en",
        "era",
        "es",
        "esa",
        "ese",
        "eso",
        "fue",
        "iba",
        "ibamos",
        "iban",
        "ir",
        "la",
        "las",
        "lo",
        "los",
        "mas",
        "mi",
        "mis",
        "no",
        "que",
        "se",
        "sin",
        "sobre",
        "son",
        "su",
        "sus",
        "te",
        "tu",
        "tus",
        "un",
        "una",
        "unas",
        "unos",
        "y",
        "ya",
        "compartia",
        "compartir",
        "estaba",
        "estuvo",
        "hacia",
        "hizo",
        "hacian",
        "pasaba",
        "salio",
        "salia",
        "salir",
        "soliamos",
        "solia",
    }
)

# Short Spanish morphology normalization used only for conservative lexical
# relevance between the question activity and the backing memory text.
SUFFIXES: tuple[str, ...] = (
    "aciones",
    "iciones",
    "ando",
    "iendo",
    "aban",
    "arian",
    "ieron",
    "aron",
    "aban",
    "aban",
    "ado",
    "ada",
    "ados",
    "adas",
    "ido",
    "ida",
    "idos",
    "idas",
    "ar",
    "er",
    "ir",
    "es",
    "as",
    "os",
    "ia",
    "ian",
    "aba",
    "a",
    "o",
    "e",
)

NEGATION = re.compile(
    r"\b(?:no|nunca|jamas|tampoco|ni|sin|not|never|neither|nor|without|"
    r"dont|doesnt|didnt|isnt|arent|wasnt|werent|cant|cannot|wont)\b"
)


def fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def stem(token: str) -> str:
    if len(token) <= 3:
        return token
    for suffix in SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            break
    if len(token) >= 4 and token.endswith("s"):
        token = token[:-1]
    return token


def normalized_tokens(
    text: str | None,
    *,
    stopwords: Iterable[str] = ACTIVITY_STOPWORDS,
) -> tuple[str, ...]:
    """Return ordered, unique folded/stemmed content tokens for ``text``."""
    if not text:
        return ()
    stopword_set = frozenset(stopwords)
    tokens: list[str] = []
    seen: set[str] = set()
    for token in _TOKEN.findall(fold(text)):
        if len(token) < 2 or token in stopword_set:
            continue
        normalized = stem(token)
        if len(normalized) < 2 or normalized in stopword_set:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        tokens.append(normalized)
    return tuple(tokens)


def lexical_tokens(text: str | None) -> frozenset[str]:
    """Return the conservative content-token set for ``text``."""
    return frozenset(normalized_tokens(text))


def activity_tokens(text: str | None) -> frozenset[str]:
    """Fold, tokenize and stem the content words of an activity phrase."""
    return lexical_tokens(text)


def has_negation(*values: str | None) -> bool:
    for value in values:
        if value and NEGATION.search(fold(value)):
            return True
    return False


__all__ = [
    "ACTIVITY_STOPWORDS",
    "NEGATION",
    "SUFFIXES",
    "activity_tokens",
    "fold",
    "has_negation",
    "lexical_tokens",
    "normalized_tokens",
    "stem",
]
