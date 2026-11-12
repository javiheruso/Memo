from __future__ import annotations

import json

from harness.fixtures import FIXTURES_DIR, load_fixtures


def _raw_queries() -> dict:
    return json.loads((FIXTURES_DIR / "queries.json").read_text(encoding="utf-8"))


def _has_score_key(value) -> bool:
    if isinstance(value, dict):
        return any(
            "score" in key.lower() or "vector" in key.lower() or _has_score_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_has_score_key(item) for item in value)
    return False


def test_corpus_size_and_taxonomy_are_explicit() -> None:
    bundle = load_fixtures()
    assert 30 <= len(bundle.memories) <= 40
    statuses = {memory.memory_status.value for memory in bundle.memories}
    sensitivities = {memory.sensitivity_level.value for memory in bundle.memories}
    assert statuses == {"candidate", "recurring", "consolidated", "archived"}
    assert sensitivities == {"low", "medium", "high"}
    assert all(memory.topic_markers for memory in bundle.memories)
    assert all(memory.provenance for memory in bundle.memories)
    assert all(memory.provenance.get("source_type") for memory in bundle.memories)


def test_labels_are_frozen_and_reference_existing_memories() -> None:
    bundle = load_fixtures()
    assert bundle.labels_locked_before_scoring is True
    assert bundle.fictional is True
    known = {memory.id for memory in bundle.memories}
    for query in bundle.queries:
        assert set(query.expected_relevant_ids) <= known
        assert query.no_target is bool(not query.expected_relevant_ids)


def test_calibration_and_scored_splits_are_disjoint() -> None:
    bundle = load_fixtures()
    calibration = {q.text for q in bundle.queries if q.split == "calibration"}
    scored = {q.text for q in bundle.queries if q.split == "scored"}
    assert calibration
    assert scored
    assert calibration.isdisjoint(scored)


def test_fixtures_never_contain_scores_or_vectors() -> None:
    bundle = load_fixtures()
    assert not _has_score_key(
        json.loads((FIXTURES_DIR / "memories.json").read_text(encoding="utf-8"))
    )
    assert not _has_score_key(_raw_queries())
    assert all(not hasattr(query, "score") for query in bundle.queries)


def test_queries_cover_required_behaviour_groups() -> None:
    bundle = load_fixtures()
    scored_categories = {
        query.category for query in bundle.queries if query.split == "scored"
    }
    shadow_categories = {
        query.category for query in bundle.queries if query.split == "shadow"
    }
    assert {
        "direct",
        "indirect",
        "topic_change",
        "ambiguous",
        "negative",
        "sensitive",
        "status",
    } <= scored_categories
    assert {"latent", "neutral", "routed_elsewhere"} <= shadow_categories

    scored_texts = {
        query.text for query in bundle.queries if query.split == "scored"
    }
    assert "¿Recuerdas aquel crucero?" in scored_texts
    assert "¿Te acuerdas del hospital?" in scored_texts
    assert "¿Recuerdas los bailes en el salón del pueblo?" not in scored_texts
