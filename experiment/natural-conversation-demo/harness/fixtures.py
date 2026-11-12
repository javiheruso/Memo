"""Load and validate the frozen, fictional experiment fixtures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.domain.enums import MemoryStatus, SensitivityLevel
from app.policies.sensitive_topics import SensitiveTopic

from harness.types import FixtureBundle, MemoryRecord, ProfileRecord, QueryRecord

EXPERIMENT_DIR = Path(__file__).resolve().parents[1]
FIXTURES_DIR = EXPERIMENT_DIR / "fixtures"
MODEL_MANIFEST_PATH = EXPERIMENT_DIR / "model_manifest.json"

VALID_SPLITS = {"calibration", "scored", "shadow"}
VALID_CATEGORIES = {
    "direct",
    "indirect",
    "topic_change",
    "ambiguous",
    "negative",
    "sensitive",
    "status",
    "latent",
    "neutral",
    "routed_elsewhere",
}


class FixtureError(ValueError):
    """Raised when a committed fixture violates the experiment contract."""


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise FixtureError(f"{path.name} must contain a JSON object")
    return payload


def _has_score_key(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if "score" in key.lower() or "vector" in key.lower():
                return True
            if _has_score_key(item):
                return True
    elif isinstance(value, list):
        return any(_has_score_key(item) for item in value)
    return False


def _parse_memory(raw: dict[str, Any]) -> MemoryRecord:
    try:
        memory = MemoryRecord(
            id=raw["id"],
            title=raw["title"],
            narrative=raw["narrative"],
            memory_status=MemoryStatus(raw["memory_status"]),
            sensitivity_level=SensitivityLevel(raw["sensitivity_level"]),
            topic_markers=tuple(raw["topic_markers"]),
            provenance=dict(raw["provenance"]),
            people=tuple(raw.get("people", ())),
            approx_period_text=raw.get("approx_period_text"),
            place_text=raw.get("place_text"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise FixtureError(f"invalid memory fixture: {raw!r}") from exc
    if not memory.title.strip() or not memory.narrative.strip():
        raise FixtureError(f"memory {memory.id} needs a title and narrative")
    if not memory.topic_markers:
        raise FixtureError(f"memory {memory.id} needs topical markers")
    return memory


def _parse_query(raw: dict[str, Any]) -> QueryRecord:
    try:
        query = QueryRecord(
            id=raw["id"],
            split=raw["split"],
            category=raw["category"],
            text=raw["text"],
            expected_relevant_ids=tuple(raw["expected_relevant_ids"]),
            no_target=bool(raw["no_target"]),
            note=raw.get("note", ""),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise FixtureError(f"invalid query fixture: {raw!r}") from exc
    if query.split not in VALID_SPLITS:
        raise FixtureError(f"query {query.id} has an unknown split")
    if query.category not in VALID_CATEGORIES:
        raise FixtureError(f"query {query.id} has an unknown category")
    if query.no_target and query.expected_relevant_ids:
        raise FixtureError(f"query {query.id} is no-target but has labels")
    if not query.no_target and not query.expected_relevant_ids:
        raise FixtureError(f"query {query.id} needs at least one label")
    if not query.text.strip():
        raise FixtureError(f"query {query.id} has empty text")
    return query


def _parse_profile(raw: dict[str, Any]) -> ProfileRecord:
    topics = tuple(
        SensitiveTopic(
            topic=item["topic"],
            handling=item.get("handling"),
            triggers=tuple(item.get("triggers", ())),
        )
        for item in raw.get("sensitive_topics", ())
    )
    return ProfileRecord(
        profile_id=raw["profile_id"],
        display_name=raw.get("display_name", ""),
        sensitive_topics=topics,
        positive_topics=tuple(raw.get("positive_topics", ())),
        is_fictional=bool(raw.get("is_fictional")),
    )


def load_fixtures() -> FixtureBundle:
    """Load fixtures and enforce the label/isolation contract."""
    memories_raw = _read_json(FIXTURES_DIR / "memories.json")
    queries_raw = _read_json(FIXTURES_DIR / "queries.json")
    profile_raw = _read_json(FIXTURES_DIR / "profile.json")

    for name, payload in (
        ("memories.json", memories_raw),
        ("queries.json", queries_raw),
    ):
        if payload.get("labels_locked_before_scoring") is not True:
            raise FixtureError(f"{name} must freeze its labels before scoring")
        if _has_score_key(payload):
            raise FixtureError(f"{name} must not contain scores or vectors")

    memories = tuple(_parse_memory(item) for item in memories_raw["memories"])
    queries = tuple(_parse_query(item) for item in queries_raw["queries"])
    profile = _parse_profile(profile_raw)

    memory_ids = [memory.id for memory in memories]
    if len(memory_ids) != len(set(memory_ids)):
        raise FixtureError("memory ids must be unique")
    query_ids = [query.id for query in queries]
    if len(query_ids) != len(set(query_ids)):
        raise FixtureError("query ids must be unique")

    known_ids = set(memory_ids)
    for query in queries:
        missing = set(query.expected_relevant_ids) - known_ids
        if missing:
            raise FixtureError(
                f"query {query.id} references unknown memories: {sorted(missing)}"
            )

    calibration_texts = {
        query.text.strip() for query in queries if query.split == "calibration"
    }
    scored_texts = {
        query.text.strip() for query in queries if query.split == "scored"
    }
    if calibration_texts & scored_texts:
        raise FixtureError("calibration and scored query texts must be disjoint")

    if not calibration_texts:
        raise FixtureError("calibration split must not be empty")
    if not scored_texts:
        raise FixtureError("scored split must not be empty")
    if not any(query.split == "shadow" for query in queries):
        raise FixtureError("shadow split must not be empty")

    return FixtureBundle(
        memories=memories,
        queries=queries,
        profile=profile,
        labels_locked_before_scoring=bool(
            memories_raw.get("labels_locked_before_scoring")
            and queries_raw.get("labels_locked_before_scoring")
        ),
        fictional=bool(memories_raw.get("fictional") and queries_raw.get("fictional")),
    )


def load_model_manifest() -> dict[str, Any]:
    return _read_json(MODEL_MANIFEST_PATH)


def queries_for_split(bundle: FixtureBundle, split: str) -> tuple[QueryRecord, ...]:
    return tuple(query for query in bundle.queries if query.split == split)
