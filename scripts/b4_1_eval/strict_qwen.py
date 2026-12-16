"""Strict experimental Qwen embedding adapter for B4.1 evaluation only.

This module is evaluation scaffolding. It does not modify the production
``OpenAICompatibleEmbedder``, the embedder registry, or application wiring.

The adapter talks directly to the temporary loopback Ollama ``/api/embed``
endpoint and sends a top-level ``dimensions`` value on every request. It
validates the exact response shape and vector contract and raises on any
failure. There is deliberately no deterministic, truncation, padding, or
fallback path: any invalid response invalidates the measurement.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

EXPECTED_DIMENSIONS = 1536
_FLOAT32_MAX = 3.4028234663852886e38
_FLOAT32_MIN_SUBNORMAL = 1.401298464324817e-45


class EvaluationInvalid(RuntimeError):
    """Raised when the Qwen provider response or runtime contract fails."""


@dataclass
class QwenMetrics:
    calls: int = 0
    failures: int = 0
    fallback_count: int = 0
    # Request-level records contain only timing and vector sanity metadata,
    # never raw text or vectors.
    records: list[dict[str, Any]] = field(default_factory=list)


def _validate_vector(
    vector: Any,
    *,
    expected_dimensions: int,
    require_nonzero: bool = True,
) -> dict[str, Any]:
    if not isinstance(vector, list):
        raise EvaluationInvalid("embedding is not a JSON list")
    if len(vector) != expected_dimensions:
        raise EvaluationInvalid(
            f"embedding dimension {len(vector)} != expected {expected_dimensions}"
        )
    values: list[float] = []
    for index, value in enumerate(vector):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise EvaluationInvalid(
                f"embedding element {index} is not numeric: {type(value).__name__}"
            )
        number = float(value)
        if not math.isfinite(number):
            raise EvaluationInvalid(f"embedding element {index} is not finite")
        magnitude = abs(number)
        if magnitude > _FLOAT32_MAX or (
            magnitude != 0.0 and magnitude < _FLOAT32_MIN_SUBNORMAL
        ):
            raise EvaluationInvalid(
                f"embedding element {index} is outside float32 range"
            )
        values.append(number)
    nonzero_count = sum(1 for value in values if value != 0.0)
    if require_nonzero and nonzero_count == 0:
        raise EvaluationInvalid("embedding is an all-zero vector")
    norm = math.sqrt(sum(value * value for value in values))
    if not math.isfinite(norm) or (require_nonzero and norm == 0.0):
        raise EvaluationInvalid("embedding norm is invalid")
    tail = values[-32:]
    return {
        "dimensions": len(values),
        "norm": norm,
        "nonzero_count": nonzero_count,
        "min": min(values),
        "max": max(values),
        "tail_last32_nonzero": sum(1 for value in tail if value != 0.0),
    }


def _parse_embed_response(
    payload: Any,
    *,
    expected_model: str,
    expected_dimensions: int,
) -> tuple[list[float], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise EvaluationInvalid("response body is not a JSON object")
    embeddings = payload.get("embeddings")
    if not isinstance(embeddings, list) or len(embeddings) != 1:
        raise EvaluationInvalid(
            "response must contain exactly one vector in 'embeddings'"
        )
    response_model = payload.get("model")
    if response_model is not None and str(response_model) != expected_model:
        raise EvaluationInvalid(
            f"response model {response_model!r} != expected {expected_model!r}"
        )
    vector = embeddings[0]
    sanity = _validate_vector(vector, expected_dimensions=expected_dimensions)
    vector_float = [float(value) for value in vector]
    timing = {
        "response_model": response_model,
        "total_duration_ns": payload.get("total_duration"),
        "load_duration_ns": payload.get("load_duration"),
        "prompt_eval_count": payload.get("prompt_eval_count"),
        "prompt_eval_duration_ns": payload.get("prompt_eval_duration"),
        **sanity,
    }
    return vector_float, timing


class StrictQwenClient:
    """Synchronous strict client used for offline and parity batches."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dimensions: int = EXPECTED_DIMENSIONS,
        timeout_seconds: float = 180.0,
    ) -> None:
        if dimensions != EXPECTED_DIMENSIONS:
            raise ValueError(
                f"experimental adapter requires {EXPECTED_DIMENSIONS} dimensions"
            )
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dimensions = dimensions
        self.metrics = QwenMetrics()
        self._client = httpx.Client(timeout=timeout_seconds, trust_env=False)

    def close(self) -> None:
        self._client.close()

    def embed(self, text: str, *, phase: str = "unspecified") -> list[float]:
        self.metrics.calls += 1
        url = f"{self.base_url}/api/embed"
        payload = {
            "model": self.model,
            "input": text,
            "dimensions": self.dimensions,
        }
        started = time.perf_counter()
        try:
            response = self._client.post(url, json=payload)
            response.raise_for_status()
            parsed = response.json()
            vector, timing = _parse_embed_response(
                parsed,
                expected_model=self.model,
                expected_dimensions=self.dimensions,
            )
        except (httpx.HTTPError, ValueError, EvaluationInvalid) as exc:
            self.metrics.failures += 1
            raise EvaluationInvalid(f"Qwen {phase} call failed: {exc}") from exc
        wall_ms = (time.perf_counter() - started) * 1000.0
        self.metrics.records.append(
            {
                "phase": phase,
                "wall_ms": wall_ms,
                **timing,
            }
        )
        return vector


class StrictQwenEmbedder:
    """Async embedder-protocol adapter with no fallback path."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dimensions: int = EXPECTED_DIMENSIONS,
        timeout_seconds: float = 180.0,
    ) -> None:
        if dimensions != EXPECTED_DIMENSIONS:
            raise ValueError(
                f"experimental adapter requires {EXPECTED_DIMENSIONS} dimensions"
            )
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dimensions = dimensions
        self.metrics = QwenMetrics()
        self._timeout = timeout_seconds
        self.phase = "protected-conversation"

    async def embed(self, text: str) -> list[float]:
        return await self.embed_with_phase(text, phase=self.phase)

    async def embed_with_phase(self, text: str, *, phase: str) -> list[float]:
        self.metrics.calls += 1
        url = f"{self.base_url}/api/embed"
        payload = {
            "model": self.model,
            "input": text,
            "dimensions": self.dimensions,
        }
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, trust_env=False
            ) as client:
                response = await client.post(url, json=payload)
            response.raise_for_status()
            parsed = response.json()
            vector, timing = _parse_embed_response(
                parsed,
                expected_model=self.model,
                expected_dimensions=self.dimensions,
            )
        except (httpx.HTTPError, ValueError, EvaluationInvalid) as exc:
            self.metrics.failures += 1
            raise EvaluationInvalid(f"Qwen {phase} call failed: {exc}") from exc
        wall_ms = (time.perf_counter() - started) * 1000.0
        self.metrics.records.append(
            {
                "phase": phase,
                "wall_ms": wall_ms,
                **timing,
            }
        )
        return vector


def summarize_metrics(metrics: QwenMetrics) -> dict[str, Any]:
    wall = [float(item["wall_ms"]) for item in metrics.records]
    ordered = sorted(wall)
    if not ordered:
        stats: dict[str, Any] = {"count": 0}
    else:

        def pct(frac: float) -> float:
            index = max(0, min(len(ordered) - 1, math.ceil(frac * len(ordered)) - 1))
            return ordered[index]

        stats = {
            "count": len(ordered),
            "min_ms": ordered[0],
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
            "max_ms": ordered[-1],
            "mean_ms": sum(ordered) / len(ordered),
        }
    return {
        "calls": metrics.calls,
        "failures": metrics.failures,
        "fallback_count": metrics.fallback_count,
        "wall_ms": stats,
        "failures_invalidates_measurement": metrics.failures > 0,
    }
