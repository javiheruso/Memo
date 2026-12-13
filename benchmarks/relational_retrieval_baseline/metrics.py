"""Pure metric and summarization helpers for the relational baseline.

Nothing in this module touches the database, the network or the application
state. It only transforms observed values into stable, JSON-serializable
records and computes simple descriptive statistics.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable
from typing import Any

from app.retrieval.context_builder import AnswerContext

CONTEXT_KINDS: tuple[str, ...] = (
    "candidates",
    "verified_relations",
    "probable_relations",
    "facts",
    "memories",
    "events",
    "media",
)


def percentile(values: Iterable[float], p: float) -> float | None:
    """Linear-interpolation percentile, without external dependencies."""
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[int(rank)]
    return ordered[lower] * (upper - rank) + ordered[upper] * (rank - lower)


def stats(values: Iterable[float]) -> dict[str, Any]:
    """Descriptive statistics for a measured series."""
    ordered = [float(value) for value in values]
    if not ordered:
        return {
            "measured": True,
            "n": 0,
            "mean": None,
            "p50": None,
            "p95": None,
            "min": None,
            "max": None,
        }
    return {
        "measured": True,
        "n": len(ordered),
        "mean": sum(ordered) / len(ordered),
        "p50": percentile(ordered, 50),
        "p95": percentile(ordered, 95),
        "min": min(ordered),
        "max": max(ordered),
    }


def rate(values: Iterable[bool]) -> float | None:
    items = list(values)
    if not items:
        return None
    return sum(1 for item in items if item) / len(items)


def context_counts(context: AnswerContext) -> dict[str, int]:
    return {
        "candidates": len(context.candidates),
        "verified_relations": len(context.verified_relations),
        "probable_relations": len(context.probable_relations),
        "facts": len(context.facts),
        "memories": len(context.memories),
        "events": len(context.events),
        "media": len(context.media),
    }


def _context_payload(context: AnswerContext) -> dict[str, Any]:
    """Stable, JSON-serializable context description.

    ``now`` and UUID object identity are deliberately excluded so the digest
    is reproducible. Text fields are included because they are what a responder
    actually sees and what a context-size metric should approximate.
    """
    return {
        "intent": context.intent.value,
        "term": context.term,
        "resolution": context.resolution.value if context.resolution else None,
        "relationship_role": context.relationship_role,
        "person": context.person.display_name if context.person else None,
        "candidates": [candidate.display_name for candidate in context.candidates],
        "verified_relations": [
            {
                "other": item.other_display_name,
                "type": item.relationship_type.value,
                "status": item.status.value,
                "epistemic": item.epistemic.value,
                "source_type": item.source_type,
            }
            for item in context.verified_relations
        ],
        "probable_relations": [
            {
                "other": item.other_display_name,
                "type": item.relationship_type.value,
                "status": item.status.value,
                "epistemic": item.epistemic.value,
                "source_type": item.source_type,
            }
            for item in context.probable_relations
        ],
        "facts": [
            {
                "text": item.text,
                "status": item.status,
                "epistemic": item.epistemic.value,
                "fact_type": item.fact_type,
                "source_type": item.source_type,
            }
            for item in context.facts
        ],
        "memories": [
            {
                "title": item.title,
                "narrative": item.narrative,
                "memory_status": item.memory_status.value,
                "epistemic": item.epistemic.value,
            }
            for item in context.memories
        ],
        "events": [
            {
                "title": item.title,
                "status": item.status.value,
            }
            for item in context.events
        ],
        "media": [
            {
                "media_type": item.media_type,
                "title": item.title,
                "approx_date": item.approx_date.isoformat()
                if item.approx_date
                else None,
                "place_text": item.place_text,
            }
            for item in context.media
        ],
        "policies": list(context.policies),
        "sensitive_topic_requested": context.sensitive_topic_requested,
        "sensitive_topic_generic": context.sensitive_topic_generic,
        "sensitive_redirect_topic": context.sensitive_redirect_topic,
        "blocked_sensitive_topics": list(context.blocked_sensitive_topics),
    }


def context_size(context: AnswerContext) -> dict[str, Any]:
    """Measured context size proxy and a stable digest."""
    payload = _context_payload(context)
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    counts = context_counts(context)
    return {
        "chars": len(serialized),
        "items": sum(counts.values()),
        "policies": len(context.policies),
        "digest_sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
        "counts": counts,
    }


def context_text(context: AnswerContext) -> str:
    """Concatenated text a responder can see, for leak/invention checks."""
    return json.dumps(_context_payload(context), ensure_ascii=False, sort_keys=True)


_WITHHELD_STATES = frozenset({"pending", "rejected"})


def _redacted_relationships(data) -> list[dict[str, Any]]:
    return [
        {
            "id": str(item.id),
            "other": (
                item.person_b.display_name
                if item.person_a_id == data.person.id
                else item.person_a.display_name
            ),
            "type": item.relationship_type.value,
            "status": item.status.value,
            "source_id": str(item.source_id) if item.source_id else None,
            "source_type": (
                item.source.source_type.value if item.source is not None else None
            ),
        }
        for item in data.relationships
        if item.status.value not in _WITHHELD_STATES
    ]


def _redacted_facts(data) -> list[dict[str, Any]]:
    """Fact rows are pre-filter retrieval data; never serialize their text."""
    return [
        {
            "id": str(item.id),
            "fact_type": item.fact_type,
            "text": None,
            "status": item.status.value,
            "source_id": str(item.source_id) if item.source_id else None,
            "source_type": (
                item.source.source_type.value if item.source is not None else None
            ),
        }
        for item in data.facts
        if item.status.value not in _WITHHELD_STATES
    ]


def summarize_person_data(data) -> dict[str, Any]:
    """Redacted summary of one ``PersonData`` retrieval result.

    This is pre-filter data. Narrative and fact text are never serialized, and
    pending/rejected rows are omitted entirely so a persistent report cannot
    leak withheld content.
    """
    return {
        "person": data.person.display_name,
        "person_id": str(data.person.id),
        "relationships": _redacted_relationships(data),
        "facts": _redacted_facts(data),
        "memories": [
            {
                "id": str(item.id),
                "title": None,
                "narrative": None,
                "memory_status": item.memory_status.value,
                "sensitivity": item.sensitivity_level.value,
            }
            for item in data.memories
        ],
        "events": [
            {
                "id": str(item.id),
                "title": None,
                "status": item.status.value,
                "start_at": item.start_at.isoformat(),
            }
            for item in data.events
        ],
        "media": [
            {
                "id": str(item.id),
                "media_type": item.media_type,
                "title": None,
                "approx_date": item.approx_date.isoformat()
                if item.approx_date
                else None,
                "place_text": None,
            }
            for item in data.media
        ],
    }


def summarize_semantic_result(result) -> dict[str, Any]:
    """Redacted summary of one ``SemanticSearchResult`` (no narrative text)."""
    return {
        "filtered_count": result.filtered_count,
        "hits": [
            {
                "id": str(hit.memory.id),
                "title": None,
                "narrative": None,
                "score": hit.score,
                "memory_status": hit.memory.memory_status.value,
                "sensitivity": hit.memory.sensitivity_level.value,
            }
            for hit in result.hits
        ],
    }


def summarize_relationship_rows(rows) -> list[dict[str, Any]]:
    return [
        {
            "id": str(item.id),
            "person_a_id": str(item.person_a_id),
            "person_b_id": str(item.person_b_id),
            "type": item.relationship_type.value,
            "status": item.status.value,
            "source_id": str(item.source_id) if item.source_id else None,
        }
        for item in rows
        if item.status.value not in _WITHHELD_STATES
    ]


def summarize_events(events: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    """Redacted observation summary, safe to serialize.

    Only stage names and structural counts/statuses survive. Raw query text,
    relationship ids, fact text, memory narratives and withheld rows are
    dropped before the report is built.
    """
    summary: list[dict[str, Any]] = []
    for name, payload in events:
        if name == "router.route":
            _text, route = payload
            summary.append(
                {
                    "stage": name,
                    "intent": route.intent.value,
                    "fact_topic": (
                        route.fact_topic.value if route.fact_topic else None
                    ),
                    "relationship_role": (
                        route.relationship_role.role
                        if route.relationship_role is not None
                        else None
                    ),
                }
            )
        elif name in ("structured.retrieve", "structured.retrieve_facts"):
            summary.append(
                {
                    "stage": name,
                    "relationships": len(payload.relationships),
                    "facts": len(payload.facts),
                    "memories": len(payload.memories),
                    "events": len(payload.events),
                    "media": len(payload.media),
                }
            )
        elif name == "semantic.search":
            summary.append(
                {
                    "stage": name,
                    "filtered_count": payload.filtered_count,
                    "hits": len(payload.hits),
                }
            )
        elif name == "relationships.for_person":
            summary.append(
                {
                    "stage": name,
                    "rows": len(payload),
                }
            )
        else:
            summary.append({"stage": name})
    return summary


def raw_memory_index(events: list[tuple[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map observed memory ids to sensitivity/status only (no narrative)."""
    index: dict[str, dict[str, Any]] = {}
    for name, payload in events:
        if name in ("structured.retrieve", "structured.retrieve_facts"):
            for memory in payload.memories:
                index[str(memory.id)] = {
                    "sensitivity": memory.sensitivity_level.value,
                    "memory_status": memory.memory_status.value,
                }
        elif name == "semantic.search":
            for hit in payload.hits:
                index[str(hit.memory.id)] = {
                    "sensitivity": hit.memory.sensitivity_level.value,
                    "memory_status": hit.memory.memory_status.value,
                }
    return index


# Free-text/content fields that must never be persisted by default. The default
# baseline report keeps categories, synthetic ids, states and metrics only.
# Deferred-test documentation lives in the source constant; the persisted report
# replaces free text with ``None``.
_FREE_TEXT_KEYS: frozenset[str] = frozenset(
    {
        "narrative",
        "text",
        "title",
        "place_text",
        "query",
        "setup_messages",
        "answer",
        "context_text",
        "description",
        "notes",
        "term",
        "person",
        "other",
        "candidates",
        "ambiguity_candidates",
        "answer_contains",
        "answer_excludes",
        "forbidden_context_narratives",
        "forbidden_answer_narratives",
    }
)

# Check/difference records carry free text under generic keys that are not named
# like a content field: the check name can embed a candidate display name or an
# expected/actual answer phrase. They are sanitized with stable hashes instead of
# being serialized verbatim.
_CHECK_LIST_KEYS: frozenset[str] = frozenset(
    {"checks", "differences", "known_differences", "unexpected_differences"}
)


def _opaque(value: str) -> str:
    """Stable, non-identifying label for a free-text value."""
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return f"redacted_{digest}"


def _collect_strings(value: Any, into: set[str]) -> None:
    if isinstance(value, str):
        if value:
            into.add(value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_strings(item, into)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_strings(item, into)


def _collect_free_text(value: Any, into: set[str]) -> None:
    """Collect every string persisted under a content key before redaction.

    Check records are sanitized relative to this set, so a candidate display
    name or an expected/actual answer phrase that also appears inside a check
    name is still recognized as free text.
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _FREE_TEXT_KEYS:
                _collect_strings(item, into)
            else:
                _collect_free_text(item, into)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_free_text(item, into)


def _contains_free_text(text: str, free_text: set[str]) -> bool:
    """True when a free-text token appears in ``text`` on a token boundary.

    A plain substring test would over-redact structural labels: the answer term
    ``probable`` would match ``probable_fact``. The lookarounds require the
    neighbouring characters to be non-identifier, so a state label survives while
    a real name or phrase inside a check name is still detected.
    """
    for token in free_text:
        if not token:
            continue
        pattern = r"(?<![0-9A-Za-z_])" + re.escape(token) + r"(?![0-9A-Za-z_])"
        if re.search(pattern, text, flags=re.IGNORECASE):
            return True
    return False


def _sanitize_free_text(value: Any, free_text: set[str]) -> Any:
    """Replace free-text strings with stable hashes, keeping structure."""
    if isinstance(value, str):
        if not _contains_free_text(value, free_text):
            return value
        return _opaque(value)
    if isinstance(value, list):
        return [_sanitize_free_text(item, free_text) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_free_text(item, free_text) for item in value)
    if isinstance(value, dict):
        return {
            key: _sanitize_free_text(item, free_text) for key, item in value.items()
        }
    return value


def _hash_free_text(value: Any) -> Any:
    """Hash every string in a value that is known to be free text."""
    if isinstance(value, str):
        return _opaque(value)
    if isinstance(value, list):
        return [_hash_free_text(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_hash_free_text(item) for item in value)
    if isinstance(value, dict):
        return {key: _hash_free_text(item) for key, item in value.items()}
    return value


# Check-name prefixes whose suffix is a caller-facing answer term, never a
# structural label. Their suffix must always be hashed.
_FREE_TEXT_CHECK_PREFIXES: frozenset[str] = frozenset(
    {"answer.contains", "answer.excludes"}
)


def _sanitize_check_name(value: Any, free_text: set[str]) -> Any:
    if not isinstance(value, str):
        return _redact_value(value, free_text)
    prefix, separator, suffix = value.partition(":")
    if separator and (
        prefix in _FREE_TEXT_CHECK_PREFIXES or _contains_free_text(suffix, free_text)
    ):
        return f"{prefix}:{_opaque(suffix)}"
    return value


def _redact_check_record(record: Any, free_text: set[str]) -> Any:
    if not isinstance(record, dict):
        return _redact_value(record, free_text)
    name = record.get("name")
    redacted: dict[str, Any] = {}
    for key, value in record.items():
        if key == "name":
            redacted[key] = _sanitize_check_name(value, free_text)
        elif key in ("expected", "actual"):
            # The ``candidates`` check carries candidate display names directly
            # in expected/actual, so they are hashed unconditionally.
            redacted[key] = (
                _hash_free_text(value)
                if name == "candidates"
                else _sanitize_free_text(value, free_text)
            )
        elif key == "note":
            redacted[key] = _sanitize_free_text(value, free_text)
        else:
            redacted[key] = _redact_value(value, free_text)
    return redacted


def _redact_value(value: Any, free_text: set[str]) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if key in _FREE_TEXT_KEYS:
                redacted[key] = None
            elif key in _CHECK_LIST_KEYS and isinstance(item, list):
                redacted[key] = [
                    _redact_check_record(entry, free_text) for entry in item
                ]
            else:
                redacted[key] = _redact_value(item, free_text)
        return redacted
    if isinstance(value, list):
        return [_redact_value(item, free_text) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item, free_text) for item in value)
    return value


def redact_report(
    report: dict[str, Any], *, include_free_text: bool = False
) -> dict[str, Any]:
    """Return a minimally persisted copy of a baseline report.

    By default the persisted JSON/Markdown keeps only categories, synthetic
    ids, states and metrics: narratives, fact/memory text, titles, place text,
    the measured query, setup turns, context text and generated answers are all
    removed. Grounding/naturality evidence (the free text itself) requires the
    explicit protected ``include_free_text`` mode; it is never a detailed
    default.

    Check and difference records are sanitized too: their ``name`` /
    ``expected`` / ``actual`` values can embed a candidate display name or an
    expected/actual answer phrase. Free text found under a content key is
    replaced there with a stable hash, so the persisted report never carries a
    candidate name or an answer phrase while keeping the structural check kind.

    The traversal is total: it accepts nested dicts/lists/tuples and scalar
    values, so a future field cannot raise or smuggle raw content through.
    """
    if include_free_text:
        return report
    free_text: set[str] = set()
    _collect_free_text(report, free_text)
    return _redact_value(report, free_text)


def source_kind(source) -> str:
    return f"{source.entity_type}.{source.usage_type or 'unknown'}"


def source_kinds(sources) -> list[str]:
    return sorted({source_kind(source) for source in sources})


def contains_all(haystack: str, needles: Iterable[str]) -> bool:
    folded = haystack.casefold()
    return all(needle.casefold() in folded for needle in needles)


def excludes_all(haystack: str, needles: Iterable[str]) -> bool:
    folded = haystack.casefold()
    return all(needle.casefold() not in folded for needle in needles)


__all__ = [
    "CONTEXT_KINDS",
    "contains_all",
    "context_counts",
    "context_size",
    "context_text",
    "excludes_all",
    "percentile",
    "rate",
    "raw_memory_index",
    "redact_report",
    "source_kind",
    "source_kinds",
    "stats",
    "summarize_events",
    "summarize_person_data",
    "summarize_relationship_rows",
    "summarize_semantic_result",
]
