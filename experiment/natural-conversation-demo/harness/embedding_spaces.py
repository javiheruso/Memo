"""Model-isolated vector spaces and embedder adapters.

The experiment never compares raw scores from different models. Each vector is
tagged with the space that produced it, and every cosine/ranking operation
rejects vectors from another space, even if their dimensions happened to match.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.embeddings.base import cosine_similarity
from app.embeddings.deterministic import DeterministicEmbedder

from harness.types import MemoryRecord

DETERMINISTIC_SPACE = "deterministic_blake2b_1536"
MINILM_SPACE = "minilm_multilingual_384"


class CrossSpaceComparisonError(ValueError):
    """Raised when code tries to compare vectors from different models."""


@dataclass(frozen=True)
class EmbeddingSpace:
    name: str
    dimension: int

    def __post_init__(self) -> None:
        if self.dimension <= 0:
            raise ValueError("embedding dimension must be positive")


DETERMINISTIC = EmbeddingSpace(DETERMINISTIC_SPACE, 1536)
MINILM = EmbeddingSpace(MINILM_SPACE, 384)


@dataclass(frozen=True)
class SpaceVector:
    space: EmbeddingSpace
    values: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.values) != self.space.dimension:
            raise ValueError(
                f"vector for {self.space.name} has {len(self.values)} values, "
                f"expected {self.space.dimension}"
            )
        if not all(math.isfinite(value) for value in self.values):
            raise ValueError("vectors must contain only finite values")

    def __len__(self) -> int:
        return len(self.values)


def _assert_same_space(left: SpaceVector, right: SpaceVector) -> None:
    if left.space != right.space:
        raise CrossSpaceComparisonError(
            "cross-model comparison is forbidden: "
            f"{left.space.name} ({left.space.dimension}d) vs "
            f"{right.space.name} ({right.space.dimension}d)"
        )


def cosine_in_space(left: SpaceVector, right: SpaceVector) -> float:
    """Cosine similarity only inside one model space."""
    _assert_same_space(left, right)
    if len(left) != len(right):
        raise ValueError(
            f"vector dimension mismatch: {len(left)} != {len(right)}"
        )
    return cosine_similarity(list(left.values), list(right.values))


def rank_in_space(
    query: SpaceVector, corpus: dict[str, SpaceVector]
) -> list[tuple[str, float]]:
    """Rank corpus ids by descending similarity inside ``query.space``.

    Ties are broken by memory id so the ordering is deterministic.
    """
    scored: list[tuple[str, float]] = []
    for memory_id, vector in corpus.items():
        if vector.space != query.space:
            raise CrossSpaceComparisonError(
                f"memory {memory_id} belongs to {vector.space.name}, "
                f"query belongs to {query.space.name}"
            )
        scored.append((memory_id, cosine_in_space(query, vector)))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored


class TextSpaceEmbedder(Protocol):
    """A text embedder that declares the single space it produces."""

    space: EmbeddingSpace
    name: str

    def load(self) -> float:
        """Load the model and return elapsed seconds."""

    def embed_documents(self, texts: list[str]) -> list[SpaceVector]:
        """Embed corpus texts in order."""

    def embed_query(self, text: str) -> SpaceVector:
        """Embed one query text."""


class DeterministicTextEmbedder:
    """Direct use of the project's deterministic 1536-d embedder, no provider seam."""

    name = DETERMINISTIC_SPACE
    space = DETERMINISTIC

    def __init__(self) -> None:
        self._embedder: DeterministicEmbedder | None = None

    def load(self) -> float:
        started = time.perf_counter()
        self._embedder = DeterministicEmbedder(dimensions=self.space.dimension)
        return time.perf_counter() - started

    def _embed(self, text: str) -> SpaceVector:
        if self._embedder is None:
            raise RuntimeError("load() must be called before embedding")
        values = asyncio.run(self._embedder.embed(text))
        return SpaceVector(self.space, tuple(float(value) for value in values))

    def embed_documents(self, texts: list[str]) -> list[SpaceVector]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> SpaceVector:
        return self._embed(text)


class MiniLMTextEmbedder:
    """Local CPU-only SentenceTransformers model loaded from a pinned snapshot."""

    name = MINILM_SPACE
    space = MINILM

    def __init__(
        self,
        model_path: str | Path,
        manifest: dict,
        *,
        batch_size: int = 32,
    ) -> None:
        expected_revision = manifest["model"]["revision"]
        resolved = Path(model_path).expanduser()
        if resolved.name != expected_revision:
            raise ValueError(
                "model path must point at the pinned snapshot revision "
                f"{expected_revision}; got {resolved.name!r}"
            )
        if not resolved.is_dir():
            raise FileNotFoundError(f"model snapshot not found: {resolved}")
        self._model_path = resolved
        self._manifest = manifest
        self._batch_size = batch_size
        self._model = None
        self.max_seq_length: int | None = None

    def load(self) -> float:
        started = time.perf_counter()
        # No network at runtime: the snapshot is local and pinned.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer(
            str(self._model_path),
            device="cpu",
            local_files_only=True,
        )
        getter = getattr(
            model,
            "get_embedding_dimension",
            getattr(model, "get_sentence_embedding_dimension", None),
        )
        dimension = int(getter()) if getter is not None else -1
        if dimension != self.space.dimension:
            raise ValueError(
                f"{self.space.name} produced {dimension}d, "
                f"expected {self.space.dimension}d"
            )
        self.max_seq_length = int(getattr(model, "max_seq_length", 0)) or None
        self._model = model
        return time.perf_counter() - started

    def _encode(self, texts: list[str]) -> list[SpaceVector]:
        if self._model is None:
            raise RuntimeError("load() must be called before embedding")
        matrix = self._model.encode(
            texts,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        vectors: list[SpaceVector] = []
        for row in matrix:
            values = tuple(float(value) for value in row.tolist())
            vectors.append(SpaceVector(self.space, values))
        return vectors

    def embed_documents(self, texts: list[str]) -> list[SpaceVector]:
        return self._encode(texts)

    def embed_query(self, text: str) -> SpaceVector:
        return self._encode([text])[0]


def corpus_texts(memories: tuple[MemoryRecord, ...]) -> list[str]:
    """Corpus text uses exactly the production memory_search_text format."""
    return [memory.search_text for memory in memories]
