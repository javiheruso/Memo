"""Pure deterministic memory-recall descriptor parsing and relevance gate.

Semantic retrieval is only candidate generation. This module builds the closed
``MemoryRecallQueryDescriptor`` transport value from the deterministic lexical
request surface and evaluates already-selected candidates against their
original memory metadata without any retrieval, persistence, model or provider
call.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.answer_contract import RelevanceState
from app.retrieval.lexical import (
    ACTIVITY_STOPWORDS,
    fold,
    has_negation,
    lexical_tokens,
    normalized_tokens,
)
from app.retrieval.query_descriptor import (
    MemoryRecallAmbiguityReason,
    MemoryRecallQueryDescriptor,
)

# Closed function, discourse and recall-frame stopwords. These contain no
# thematic terms; they only extend the existing activity stopword set for the
# recall request surface.
_RECALL_EXTRA_STOPWORDS: frozenset[str] = frozenset(
    {
        "acordais",
        "acordamos",
        "acordar",
        "acuerdome",
        "acuerdas",
        "acuerdo",
        "ahi",
        "algun",
        "ano",
        "alguna",
        "algunas",
        "alguno",
        "algunos",
        "alli",
        "ante",
        "aquel",
        "aquella",
        "aquello",
        "aqui",
        "asi",
        "bajo",
        "cada",
        "como",
        "comparte",
        "comparten",
        "compartian",
        "conoce",
        "conocemos",
        "conocen",
        "conoces",
        "contra",
        "cual",
        "cuales",
        "desde",
        "durante",
        "e",
        "ella",
        "ellas",
        "ello",
        "ellos",
        "entre",
        "eran",
        "eras",
        "eres",
        "es",
        "esa",
        "esas",
        "ese",
        "eso",
        "esos",
        "esta",
        "estaba",
        "estaban",
        "estas",
        "este",
        "esto",
        "estos",
        "estuvo",
        "estuvieron",
        "fue",
        "fueron",
        "fui",
        "fuimos",
        "habia",
        "habian",
        "hace",
        "hacia",
        "hacian",
        "hasta",
        "hay",
        "hubo",
        "iba",
        "ibamos",
        "iban",
        "ir",
        "le",
        "les",
        "mas",
        "me",
        "mi",
        "mientras",
        "mis",
        "mucho",
        "muchos",
        "muy",
        "ni",
        "no",
        "nos",
        "nosotras",
        "nosotros",
        "o",
        "os",
        "otra",
        "otras",
        "otro",
        "otros",
        "para",
        "pero",
        "poco",
        "por",
        "porque",
        "que",
        "quien",
        "quienes",
        "recordais",
        "recordamos",
        "recordar",
        "recuerda",
        "recuerdo",
        "recuerdas",
        "se",
        "segun",
        "si",
        "sin",
        "sobre",
        "somos",
        "son",
        "su",
        "sus",
        "tambien",
        "tampoco",
        "te",
        "tenia",
        "teniamos",
        "tenian",
        "tenias",
        "tengo",
        "tenemos",
        "tiene",
        "tienen",
        "tienes",
        "todo",
        "toda",
        "todos",
        "todas",
        "tras",
        "tu",
        "tus",
        "un",
        "una",
        "unos",
        "unas",
        "usted",
        "ustedes",
        "vamos",
        "vos",
        "vosotros",
        "vosotras",
        "y",
        "ya",
        "yo",
        "a",
        "about",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "him",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "my",
        "of",
        "on",
        "or",
        "our",
        "recall",
        "recalled",
        "recalls",
        "recollect",
        "remember",
        "remembered",
        "she",
        "that",
        "the",
        "their",
        "them",
        "there",
        "these",
        "they",
        "this",
        "those",
        "us",
        "use",
        "used",
        "using",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "whose",
        "why",
        "with",
        "would",
        "you",
        "your",
        "yours",
    }
)

_RECALL_STOPWORDS: frozenset[str] = ACTIVITY_STOPWORDS | _RECALL_EXTRA_STOPWORDS

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_WORD_RE = re.compile(r"[a-z][a-z'-]*")
_ORIGINAL_WORD_RE = re.compile(r"[^\W\d_]+(?:[-'][^\W\d_]+)*")
_WHITESPACE_RE = re.compile(r"\s+")
_PUNCTUATION = frozenset(",.;?!\u00bf\u00a1")
_ARTICLE_TOKENS = frozenset({"el", "la", "los", "las"})

_RECALL_CUE = re.compile(r"\b(?:junto\s+a|con)\b")

_YEAR_PATTERN = r"(?:1[0-9]{3}|20[0-9]{2})"
_DECADE_WORD_PATTERN = r"(?:cincuenta|sesenta|setenta|ochenta|noventa)"
_ENGLISH_DECADE_WORD_PATTERN = r"(?:fifties|sixties|seventies|eighties|nineties)"

_TEMPORAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"\b(?:finales|mediados|principios|inicios)\s+de\s+"
        rf"(?:los\s+|las\s+)?(?:anos\s+|decada\s+de\s+(?:los\s+)?)?"
        rf"(?:{_DECADE_WORD_PATTERN}|{_ENGLISH_DECADE_WORD_PATTERN})\b"
    ),
    re.compile(
        rf"\b(?:decada|decadas)\s+(?:de\s+)?(?:los\s+)?(?:anos\s+)?"
        rf"(?:{_DECADE_WORD_PATTERN}|{_ENGLISH_DECADE_WORD_PATTERN}|{_YEAR_PATTERN})\b"
    ),
    re.compile(
        rf"\banos\s+(?:{_DECADE_WORD_PATTERN}|{_ENGLISH_DECADE_WORD_PATTERN}|"
        rf"{_YEAR_PATTERN})\b"
    ),
    re.compile(rf"\blos\s+(?:anos\s+)?{_DECADE_WORD_PATTERN}\b"),
    re.compile(rf"\b(?:el\s+|la\s+)?(?:ano|periodo)\s+{_YEAR_PATTERN}\b"),
    re.compile(r"\b(?:(?:late|early|mid)\s+)?(?:18|19|20)[0-9]0s\b"),
    re.compile(rf"\b{_YEAR_PATTERN}\b"),
    re.compile(rf"\b{_ENGLISH_DECADE_WORD_PATTERN}\b"),
)

_RELATIVE_TIME = re.compile(
    r"\b(?:recientemente|ultimamente|"
    r"hace\s+(?:poco|unos?\s+dias?|dias?|semanas?|meses?|anos?)|"
    r"el\s+otro\s+dia|"
    r"esta\s+(?:semana|manana|tarde|noche)|"
    r"la\s+(?:semana|mes|manana|tarde|noche)\s+pasada?o?|"
    r"el\s+(?:ano|mes|dia|verano|invierno|otono|primavera)\s+pasado|"
    r"ayer|anoche|hoy|manana|antes|despues|"
    r"recently|lately|yesterday|today|tomorrow|"
    r"last\s+(?:week|month|year)|a\s+while\s+ago|some\s+time\s+ago)\b"
)

_AMBIGUOUS_PLACE = re.compile(
    r"\b(?:aqui|alli|ahi|por\s+alli|por\s+ahi|"
    r"en\s+algun\s+lugar|en\s+algun\s+sitio|en\s+alguna\s+parte|"
    r"en\s+el\s+extranjero|cerca|lejos|al\s+lado|por\s+la\s+zona|"
    r"here|there|somewhere|anywhere|around\s+there|nearby|far\s+away)\b"
)

_EN_CUE = re.compile(r"\ben\b")
_SPATIAL_BOUNDARIES = frozenset(
    {
        "con",
        "cuando",
        "donde",
        "e",
        "junto",
        "mientras",
        "ni",
        "o",
        "pero",
        "porque",
        "que",
        "si",
        "sino",
        "u",
        "y",
    }
)


@dataclass(frozen=True, slots=True)
class ParticipantMention:
    """One explicit participant surface span from the request text."""

    term: str
    start: int
    end: int
    proper_name: bool
    from_cue: bool = False


@dataclass(frozen=True, slots=True)
class MemoryRecallRequestAnalysis:
    """Pure lexical analysis of one recall request before resolution."""

    normalized: str
    participant_mentions: tuple[ParticipantMention, ...] = ()
    temporal_terms: tuple[str, ...] = ()
    spatial_terms: tuple[str, ...] = ()
    negated: bool = False
    unsupported_reason: MemoryRecallAmbiguityReason | None = None


def _overlaps(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(start < span_end and end > span_start for span_start, span_end in spans)


def _merge_spans(spans: Sequence[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _temporal_spans(normalized: str) -> tuple[tuple[int, int], ...]:
    matches: list[tuple[int, int]] = []
    for pattern in _TEMPORAL_PATTERNS:
        for match in pattern.finditer(normalized):
            matches.append((match.start(), match.end()))
    return _merge_spans(matches)


def _extract_cue_mentions(
    text: str,
    normalized: str,
    reserved_spans: Sequence[tuple[int, int]],
) -> list[ParticipantMention]:
    mentions: list[ParticipantMention] = []
    for cue in _RECALL_CUE.finditer(normalized):
        pos = cue.end()
        while pos < len(normalized) and normalized[pos].isspace():
            pos += 1
        article_match = re.match(r"(?:el|la|los|las)\s+", normalized[pos:])
        if article_match is not None:
            pos += article_match.end()
        tokens: list[re.Match[str]] = []
        search_from = pos
        while len(tokens) < 3:
            while search_from < len(normalized) and normalized[search_from].isspace():
                search_from += 1
            word = _WORD_RE.match(normalized, search_from)
            if word is None:
                break
            folded_word = word.group(0)
            if len(folded_word) < 2 or folded_word in _RECALL_STOPWORDS:
                break
            if _overlaps(word.start(), word.end(), reserved_spans):
                break
            if tokens:
                gap = normalized[tokens[-1].end() : word.start()]
                if gap and not gap.isspace():
                    break
            tokens.append(word)
            search_from = word.end()
            gap = normalized[word.end() : word.end() + 1]
            if gap and any(char in _PUNCTUATION for char in gap):
                break
        if not tokens:
            continue
        start, end = tokens[0].start(), tokens[-1].end()
        term = text[start:end].strip(" \t\r\n.,;:?!\u00bf\u00a1\"'")
        if not term:
            continue
        mentions.append(
            ParticipantMention(
                term=term,
                start=start,
                end=end,
                proper_name=any(char.isupper() for char in term),
                from_cue=True,
            )
        )
    return mentions


def _looks_like_proper_name_token(raw: str) -> bool:
    return (
        bool(raw)
        and raw[0].isupper()
        and not raw.isupper()
        and any(char.islower() for char in raw)
    )


def _extract_capitalized_mentions(
    text: str,
    normalized: str,
    reserved_spans: Sequence[tuple[int, int]],
    existing_spans: Sequence[tuple[int, int]],
) -> list[ParticipantMention]:
    mentions: list[ParticipantMention] = []
    words = list(_ORIGINAL_WORD_RE.finditer(text))
    consumed: set[int] = set()
    for index, word in enumerate(words):
        if index in consumed:
            continue
        start, end = word.start(), word.end()
        if _overlaps(start, end, reserved_spans) or _overlaps(
            start, end, existing_spans
        ):
            continue
        folded_word = fold(word.group(0))
        if len(folded_word) < 2 or folded_word in _RECALL_STOPWORDS:
            continue
        if not _looks_like_proper_name_token(word.group(0)):
            continue
        tokens = [word]
        consumed.add(index)
        next_index = index + 1
        while len(tokens) < 3 and next_index < len(words):
            candidate = words[next_index]
            gap = text[tokens[-1].end() : candidate.start()]
            if gap != " ":
                break
            folded_candidate = fold(candidate.group(0))
            if (
                len(folded_candidate) < 2
                or folded_candidate in _RECALL_STOPWORDS
                or not _looks_like_proper_name_token(candidate.group(0))
                or _overlaps(candidate.start(), candidate.end(), reserved_spans)
                or _overlaps(candidate.start(), candidate.end(), existing_spans)
            ):
                break
            tokens.append(candidate)
            consumed.add(next_index)
            next_index += 1
        run_start, run_end = tokens[0].start(), tokens[-1].end()
        term = text[run_start:run_end].strip(" \t\r\n.,;:?!\u00bf\u00a1\"'")
        if term:
            mentions.append(
                ParticipantMention(
                    term=term,
                    start=run_start,
                    end=run_end,
                    proper_name=True,
                    from_cue=False,
                )
            )
    return mentions


def _extract_spatial_terms(
    normalized: str,
    temporal_spans: Sequence[tuple[int, int]],
) -> tuple[tuple[str, ...], tuple[tuple[int, int], ...], bool]:
    terms: list[str] = []
    spans: list[tuple[int, int]] = []
    for cue in _EN_CUE.finditer(normalized):
        pos = cue.end()
        while pos < len(normalized) and normalized[pos].isspace():
            pos += 1
        if pos >= len(normalized):
            continue
        first_word = _WORD_RE.match(normalized, pos)
        if first_word is not None and _overlaps(
            first_word.start(), first_word.end(), temporal_spans
        ):
            continue
        if first_word is not None and first_word.group(0) in _ARTICLE_TOKENS:
            after = first_word.end()
            while after < len(normalized) and normalized[after].isspace():
                after += 1
            next_word = _WORD_RE.match(normalized, after)
            if next_word is not None and _overlaps(
                next_word.start(), next_word.end(), temporal_spans
            ):
                continue
        tokens: list[re.Match[str]] = []
        search_from = pos
        while len(tokens) < 8:
            word = _TOKEN_RE.match(normalized, search_from)
            if word is None:
                break
            if tokens:
                gap = normalized[tokens[-1].end() : word.start()]
                if any(char in _PUNCTUATION for char in gap):
                    break
            folded_word = word.group(0)
            if folded_word in _SPATIAL_BOUNDARIES:
                break
            if _overlaps(word.start(), word.end(), temporal_spans):
                break
            tokens.append(word)
            search_from = word.end()
            while search_from < len(normalized) and normalized[search_from].isspace():
                search_from += 1
        if not tokens:
            continue
        start, end = tokens[0].start(), tokens[-1].end()
        phrase = normalized[start:end]
        phrase_terms = normalized_tokens(phrase, stopwords=_RECALL_STOPWORDS)
        if not phrase_terms:
            continue
        spans.append((start, end))
        for term in phrase_terms:
            if term not in terms:
                terms.append(term)
    if _AMBIGUOUS_PLACE.search(normalized):
        return tuple(terms), tuple(spans), True
    return tuple(terms), tuple(spans), False


def analyze_memory_recall_request(text: str) -> MemoryRecallRequestAnalysis:
    """Pure deterministic analysis of the recall request surface."""
    if not isinstance(text, str) or not text.strip():
        return MemoryRecallRequestAnalysis(
            normalized="",
            unsupported_reason=MemoryRecallAmbiguityReason.malformed_request,
        )
    normalized = fold(text)
    unsupported_reason: MemoryRecallAmbiguityReason | None = None

    if _RELATIVE_TIME.search(normalized):
        unsupported_reason = MemoryRecallAmbiguityReason.unsupported_temporal

    temporal_spans = _temporal_spans(normalized)
    temporal_terms: list[str] = []
    if len(temporal_spans) > 1:
        unsupported_reason = unsupported_reason or (
            MemoryRecallAmbiguityReason.conflicting_constraints
        )
    for start, end in temporal_spans:
        for term in normalized_tokens(
            normalized[start:end], stopwords=_RECALL_STOPWORDS
        ):
            if term not in temporal_terms:
                temporal_terms.append(term)

    spatial_terms, spatial_spans, ambiguous_place = _extract_spatial_terms(
        normalized, temporal_spans
    )
    if ambiguous_place:
        unsupported_reason = unsupported_reason or (
            MemoryRecallAmbiguityReason.unsupported_spatial
        )

    reserved_spans = (*temporal_spans, *spatial_spans)
    cue_mentions = _extract_cue_mentions(text, normalized, reserved_spans)
    capitalized_mentions = _extract_capitalized_mentions(
        text,
        normalized,
        reserved_spans,
        [(item.start, item.end) for item in cue_mentions],
    )
    mentions = [*cue_mentions, *capitalized_mentions]
    mentions.sort(key=lambda item: (item.start, item.end))
    if len(mentions) > 6:
        unsupported_reason = unsupported_reason or (
            MemoryRecallAmbiguityReason.conflicting_constraints
        )
        mentions = mentions[:6]

    return MemoryRecallRequestAnalysis(
        normalized=normalized,
        participant_mentions=tuple(mentions),
        temporal_terms=tuple(temporal_terms),
        spatial_terms=tuple(spatial_terms),
        negated=has_negation(text),
        unsupported_reason=unsupported_reason,
    )


def build_memory_recall_query_descriptor(
    analysis: MemoryRecallRequestAnalysis,
    *,
    resolved_participant_ids: Sequence[uuid.UUID] = (),
    resolved_mention_indices: Sequence[int] = (),
    participant_failure: MemoryRecallAmbiguityReason | None = None,
) -> MemoryRecallQueryDescriptor:
    """Build the immutable descriptor after optional participant resolution."""
    masked = list(analysis.normalized)
    resolved_set = {
        index
        for index in resolved_mention_indices
        if 0 <= index < len(analysis.participant_mentions)
    }
    for index in sorted(resolved_set):
        mention = analysis.participant_mentions[index]
        for position in range(max(0, mention.start), min(len(masked), mention.end)):
            masked[position] = " "
    content_terms = normalized_tokens("".join(masked), stopwords=_RECALL_STOPWORDS)
    unresolved_proper_name = any(
        mention.proper_name and index not in resolved_set
        for index, mention in enumerate(analysis.participant_mentions)
    )
    reason = participant_failure or analysis.unsupported_reason
    if reason is None and unresolved_proper_name:
        reason = MemoryRecallAmbiguityReason.unresolved_participant
    if reason is None and not content_terms:
        reason = MemoryRecallAmbiguityReason.frame_only
    return MemoryRecallQueryDescriptor(
        content_terms=content_terms,
        explicit_participant_ids=tuple(resolved_participant_ids),
        negated=analysis.negated,
        temporal_terms=analysis.temporal_terms,
        spatial_terms=analysis.spatial_terms,
        unsupported_or_ambiguous=reason is not None,
        ambiguity_reason=reason,
    )


def parse_memory_recall_metadata(text: str) -> MemoryRecallQueryDescriptor:
    """Pure router metadata descriptor without participant resolution.

    Explicit mentions remain unresolved until the service resolves them with
    the existing resolver and admission; the placeholder descriptor therefore
    fails closed instead of treating an unresolved mention as proof.
    """
    analysis = analyze_memory_recall_request(text)
    if analysis.participant_mentions:
        return build_memory_recall_query_descriptor(
            analysis,
            resolved_mention_indices=tuple(range(len(analysis.participant_mentions))),
            participant_failure=(MemoryRecallAmbiguityReason.unresolved_participant),
        )
    return build_memory_recall_query_descriptor(analysis)


def _record_has_temporal_support(*texts: str | None) -> bool:
    combined = " ".join(text for text in texts if text)
    return bool(_temporal_spans(fold(combined)))


def evaluate_memory_recall_relevance(
    item: Any, descriptor: MemoryRecallQueryDescriptor
) -> RelevanceState:
    """Deterministically evaluate one original-record-backed memory candidate."""
    if not isinstance(descriptor, MemoryRecallQueryDescriptor):
        return RelevanceState.indeterminate
    if descriptor.negated or descriptor.unsupported_or_ambiguous:
        return RelevanceState.indeterminate
    content_terms = set(descriptor.content_terms)
    if not content_terms:
        return RelevanceState.indeterminate
    temporal_terms = set(descriptor.temporal_terms)
    spatial_terms = set(descriptor.spatial_terms)

    title = getattr(item, "title", None)
    narrative = getattr(item, "narrative", None)
    approx_period = getattr(item, "approx_period_text", None)
    place_text = getattr(item, "place_text", None)
    if has_negation(title, narrative, approx_period, place_text):
        return RelevanceState.indeterminate

    participants = tuple(getattr(item, "participants", ()) or ())
    participant_ids = {
        getattr(participant, "person_id", None) for participant in participants
    }
    if any(
        person_id not in participant_ids
        for person_id in descriptor.explicit_participant_ids
    ):
        return RelevanceState.irrelevant
    if not participant_ids:
        return RelevanceState.indeterminate

    full_text = " ".join(
        part
        for part in (
            title or "",
            narrative or "",
            approx_period or "",
            place_text or "",
        )
        if part
    )
    full_tokens = lexical_tokens(full_text)

    if temporal_terms and not temporal_terms <= full_tokens:
        has_support = bool(
            isinstance(approx_period, str) and approx_period.strip()
        ) or _record_has_temporal_support(full_text)
        return (
            RelevanceState.irrelevant if has_support else RelevanceState.indeterminate
        )

    if spatial_terms:
        spatial_haystack = (
            lexical_tokens(place_text)
            | lexical_tokens(title)
            | lexical_tokens(narrative)
        )
        if not spatial_terms <= spatial_haystack:
            if isinstance(place_text, str) and place_text.strip():
                return RelevanceState.irrelevant
            return RelevanceState.indeterminate

    if not content_terms <= full_tokens:
        return RelevanceState.indeterminate
    return RelevanceState.relevant


__all__ = [
    "MemoryRecallAmbiguityReason",
    "MemoryRecallQueryDescriptor",
    "MemoryRecallRequestAnalysis",
    "ParticipantMention",
    "analyze_memory_recall_request",
    "build_memory_recall_query_descriptor",
    "evaluate_memory_recall_relevance",
    "parse_memory_recall_metadata",
]
