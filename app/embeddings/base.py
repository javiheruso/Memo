"""Embedding provider seam.

The retrieval pipeline receives its ``Embedder`` from
``app/embeddings/provider`` (mirroring the responder wiring) so neither the
endpoint nor ``ConversationService`` hardcodes a concrete implementation. A
real provider (for example an OpenAI-compatible embeddings endpoint) can be
swapped in later without touching routing or retrieval.
"""

import math
from typing import Protocol

from app.models.memory import EMBEDDING_DIMENSIONS

# Finite IEEE-754 binary32 (PostgreSQL/pgvector ``float4``) range. Vectors
# containing values outside it cannot be bound/stored by pgvector and must be
# rejected before any dialect-specific scoring or fallback path.
_FLOAT32_MAX = 3.4028234663852886e38
_FLOAT32_MIN_SUBNORMAL = 1.401298464324817e-45


class Embedder(Protocol):
    """Replaceable text-to-vector embedder sized to the schema dimension."""

    async def embed(self, text: str) -> list[float]: ...


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two equal-length vectors.

    Returns a value in ``[0.0, 1.0]`` for the non-negative vectors produced by
    the deterministic embedder; a zero vector scores ``0.0`` against anything.
    """
    if len(a) != len(b):
        raise ValueError(f"vector dimension mismatch: {len(a)} != {len(b)}")
    try:
        left = [float(value) for value in a]
        right = [float(value) for value in b]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("vector contains a non-numeric or overflowing value") from exc
    dot = sum(x * y for x, y in zip(left, right))
    norm_a = math.sqrt(sum(x * x for x in left))
    norm_b = math.sqrt(sum(y * y for y in right))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _fits_float32(value: float) -> bool:
    """True for a finite value representable in pgvector's ``float4`` range."""
    if not math.isfinite(value):
        return False
    magnitude = abs(value)
    return magnitude <= _FLOAT32_MAX and (
        magnitude == 0.0 or magnitude >= _FLOAT32_MIN_SUBNORMAL
    )


def is_usable_embedding_vector(vector: list[float] | None) -> bool:
    """True for a finite, non-zero, float32-range vector of schema size.

    Retrieval treats unusable vectors as non-relevant instead of failing:
    ``NULL`` is handled by the embedding fallback, while wrong-dimension,
    zero, NaN, infinite, out-of-``float4``-range (for example ``1e39``),
    overflowing or otherwise malformed vectors must never produce a positive
    semantic score.
    """
    if not vector or isinstance(vector, (str, bytes, bytearray)):
        return False
    try:
        if len(vector) != EMBEDDING_DIMENSIONS:
            return False
        values = [float(value) for value in vector]
    except (TypeError, ValueError, OverflowError):
        return False
    return all(_fits_float32(value) for value in values) and any(
        value != 0.0 for value in values
    )
