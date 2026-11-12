from __future__ import annotations

import math
from pathlib import Path

import pytest

from app.embeddings.memory_text import memory_search_text

from harness.embedding_spaces import (
    DETERMINISTIC,
    MINILM,
    CrossSpaceComparisonError,
    EmbeddingSpace,
    MiniLMTextEmbedder,
    SpaceVector,
    cosine_in_space,
    rank_in_space,
)
from harness.fixtures import load_fixtures


def test_deterministic_space_is_1536_and_normalized() -> None:
    from harness.embedding_spaces import DeterministicTextEmbedder

    embedder = DeterministicTextEmbedder()
    embedder.load()
    vector = embedder.embed_query("¿Te acuerdas de las tardes de pesca?")
    assert vector.space == DETERMINISTIC
    assert DETERMINISTIC.dimension == 1536
    assert len(vector) == 1536
    assert math.isclose(sum(value * value for value in vector.values), 1.0, rel_tol=1e-6)


def test_minilm_space_declares_384_and_rejects_a_wrong_revision(tmp_path: Path) -> None:
    from harness.fixtures import load_model_manifest

    assert MINILM.dimension == 384
    manifest = load_model_manifest()
    wrong = tmp_path / "not-the-pinned-revision"
    wrong.mkdir()
    with pytest.raises(ValueError):
        MiniLMTextEmbedder(wrong, manifest)


def test_cross_space_cosine_is_forbidden_even_with_equal_dimensions() -> None:
    left_space = EmbeddingSpace("model_a", 384)
    right_space = EmbeddingSpace("model_b", 384)
    left = SpaceVector(left_space, tuple([1.0] + [0.0] * 383))
    right = SpaceVector(right_space, tuple([1.0] + [0.0] * 383))
    with pytest.raises(CrossSpaceComparisonError):
        cosine_in_space(left, right)


def test_rank_rejects_a_corpus_vector_from_another_space() -> None:
    left = SpaceVector(DETERMINISTIC, tuple([1.0] + [0.0] * 1535))
    right = SpaceVector(MINILM, tuple([1.0] + [0.0] * 383))
    with pytest.raises(CrossSpaceComparisonError):
        rank_in_space(left, {"wrong": right})


def test_space_vector_rejects_wrong_dimension() -> None:
    with pytest.raises(ValueError):
        SpaceVector(MINILM, tuple([0.0] * 1536))


def test_corpus_text_uses_production_memory_search_text() -> None:
    bundle = load_fixtures()
    for memory in bundle.memories:
        assert memory.search_text == memory_search_text(
            title=memory.title, narrative=memory.narrative
        )
