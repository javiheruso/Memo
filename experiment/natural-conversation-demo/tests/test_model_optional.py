from __future__ import annotations

import os

import pytest

from harness.embedding_spaces import (
    DETERMINISTIC,
    MINILM,
    CrossSpaceComparisonError,
    DeterministicTextEmbedder,
    MiniLMTextEmbedder,
    cosine_in_space,
)
from harness.fixtures import load_model_manifest


@pytest.mark.skipif(
    not os.environ.get("MEMO_MINILM_MODEL_PATH"),
    reason="MEMO_MINILM_MODEL_PATH is not set",
)
def test_real_minilm_is_384_and_cannot_be_compared_with_1536() -> None:
    manifest = load_model_manifest()
    embedder = MiniLMTextEmbedder(os.environ["MEMO_MINILM_MODEL_PATH"], manifest)
    embedder.load()
    mini_vector = embedder.embed_query(
        "¿Te acuerdas de las tardes de pesca con Antonio?"
    )
    assert mini_vector.space == MINILM
    assert len(mini_vector) == 384

    deterministic = DeterministicTextEmbedder()
    deterministic.load()
    det_vector = deterministic.embed_query(
        "¿Te acuerdas de las tardes de pesca con Antonio?"
    )
    assert det_vector.space == DETERMINISTIC
    assert len(det_vector) == 1536
    with pytest.raises(CrossSpaceComparisonError):
        cosine_in_space(mini_vector, det_vector)
