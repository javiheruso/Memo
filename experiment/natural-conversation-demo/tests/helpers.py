"""Test-only embedders that never touch the network or a real model."""

from __future__ import annotations

import asyncio

from app.embeddings.deterministic import DeterministicEmbedder

from harness.embedding_spaces import EmbeddingSpace, SpaceVector

FAKE_384 = EmbeddingSpace("fake_384", 384)


class Fake384TextEmbedder:
    """Deterministic 384-d stand-in for MiniLM, used by fast unit tests."""

    name = FAKE_384.name
    space = FAKE_384

    def __init__(self) -> None:
        self._embedder = DeterministicEmbedder(dimensions=384)

    def load(self) -> float:
        return 0.0

    def _embed(self, text: str) -> SpaceVector:
        values = asyncio.run(self._embedder.embed(text))
        return SpaceVector(self.space, tuple(float(value) for value in values))

    def embed_documents(self, texts: list[str]) -> list[SpaceVector]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> SpaceVector:
        return self._embed(text)
