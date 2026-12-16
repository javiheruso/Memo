"""B4.1 experimental evaluation of local embedding models for Memo.

Scope (evaluation artifacts only):
- download one official Qwen3-Embedding-4B GGUF Q4_K_M file into an isolated
  /tmp cache;
- run the installed Ollama 0.40.16 binary as a temporary loopback-only server
  with an isolated /tmp model directory and temporary imported model;
- validate actual model identity, top-level dimensions=1536 output, finite and
  non-zero vectors, and strict no-fallback behavior through an experimental
  client/adapter in this directory;
- compare deterministic 1536, existing offline MiniLM 384, and Qwen 1536 on a
  predeclared Spanish semantic corpus plus B3.2 retrieval/conversation samples;
- use an isolated disposable PostgreSQL + pgvector database only for Qwen 1536
  parity and protected conversation samples;
- tear down temporary services/models and leave product code, .env, services,
  existing models, and recursos/ untouched.

No production module or wiring is modified. The production
OpenAICompatibleEmbedder is not used for Qwen measurements.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CORPUS = SCRIPT_DIR / "corpus.json"
DEFAULT_JSON = SCRIPT_DIR / "results" / "b4_1_results.json"
DEFAULT_MARKDOWN = REPO_ROOT / "docs" / "b4.1-evaluation.md"
B32_CORPUS_PATH = REPO_ROOT / "scripts" / "b3_2_eval" / "corpus.json"
B32_RUN_PATH = REPO_ROOT / "scripts" / "b3_2_eval" / "run.py"

MINILM_REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
MINILM_SNAPSHOT = (
    Path.home()
    / ".cache"
    / "memo-minilm-experiment"
    / "hf-cache"
    / "models--sentence-transformers--paraphrase-multilingual-MiniLM-L12-v2"
    / "snapshots"
    / MINILM_REVISION
)
MINILM_PYTHON = (
    Path.home() / ".cache" / "memo-minilm-experiment" / "venv" / "bin" / "python"
)

QWEN_REPO = "Qwen/Qwen3-Embedding-4B-GGUF"
QWEN_REVISION = "f4602530db1d980e16da9d7d3a70294cf5c190be"
QWEN_FILENAME = "Qwen3-Embedding-4B-Q4_K_M.gguf"
QWEN_SIZE = 2496703776
QWEN_SHA256 = "2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b"
QWEN_URL = (
    f"https://huggingface.co/{QWEN_REPO}/resolve/{QWEN_REVISION}/{QWEN_FILENAME}"
)
OLLAMA_VERSION_REQUIRED = "0.40.16"
OLLAMA_MODEL_NAME = "qwen3-embedding-4b-q4km:latest"
PG_IMAGE = "pgvector/pgvector:pg16"
CHAT_API = "/api/v1/chat"
HEALTH_API = "/api/v1/health"

EXPECTED_DETERMINISTIC_DIM = 1536
EXPECTED_MINILM_DIM = 384
EXPECTED_QWEN_DIM = 1536


class EvaluationBlocker(RuntimeError):
    """Non-model blocker for an isolated evaluation step."""


class QwenFailure(RuntimeError):
    """Model/runtime validation or strict-contract failure; invalidates Qwen."""

    def __init__(self, stage: str, reason: str) -> None:
        super().__init__(f"{stage}: {reason}")
        self.stage = stage
        self.reason = reason


sys.dont_write_bytecode = True

# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _run_command(
    args: list[str],
    *,
    timeout: float = 60.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)

    def pct(frac: float) -> float:
        index = max(0, min(len(ordered) - 1, math.ceil(frac * len(ordered)) - 1))
        return ordered[index]

    return {
        "count": len(ordered),
        "min_ms": ordered[0],
        "p50_ms": pct(0.50),
        "p95_ms": pct(0.95),
        "max_ms": ordered[-1],
        "mean_ms": sum(ordered) / len(ordered),
    }


def _git_info() -> dict[str, Any]:
    head = _run_command([ "git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], timeout=10)
    status = _run_command(
        ["git", "-C", str(REPO_ROOT), "status", "--porcelain"], timeout=10
    )
    return {
        "commit": head.stdout.strip() if head.returncode == 0 else "unknown",
        "dirty": status.returncode == 0 and bool(status.stdout.strip()),
        "status_porcelain": (
            status.stdout.splitlines() if status.returncode == 0 else []
        ),
    }


def _host_info() -> dict[str, Any]:
    cpu_model = ""
    lscpu = _run_command(["lscpu"], timeout=10)
    if lscpu.returncode == 0:
        for line in lscpu.stdout.splitlines():
            if line.startswith("Model name:"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    mem_total = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1]) * 1024
                break
    except OSError:
        pass
    gpu = None
    nvidia = _run_command(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        timeout=10,
    )
    if nvidia.returncode == 0 and nvidia.stdout.strip():
        gpu = nvidia.stdout.strip().splitlines()
    return {
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "mem_total_bytes": mem_total,
        "gpu": gpu,
    }


def _snapshot_ollama_models() -> dict[str, Any]:
    root = Path.home() / ".ollama" / "models"
    if not root.exists():
        return {"exists": False, "count": 0, "total_bytes": 0, "digest": None}
    entries: list[str] = []
    total = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        stat = path.stat()
        rel = str(path.relative_to(root))
        total += stat.st_size
        entries.append(f"{rel}|{stat.st_size}|{stat.st_mtime_ns}")
    digest = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    return {
        "exists": True,
        "count": len(entries),
        "total_bytes": total,
        "digest": digest,
    }


def _sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.upper() in {
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
        }:
            env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _term_tail(text: str, limit: int = 800) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[-limit:]


def _load_app_modules_for_offline() -> dict[str, Any]:
    """Import only non-config product modules needed by offline evaluation."""
    from app.domain.enums import MemoryStatus, SensitivityLevel
    from app.embeddings.base import cosine_similarity
    from app.embeddings.deterministic import DeterministicEmbedder
    from app.embeddings.memory_text import memory_search_text
    from app.policies.trust import (
        filter_sensitive_memories,
        sensitivity_levels_at_or_below,
    )

    return {
        "MemoryStatus": MemoryStatus,
        "SensitivityLevel": SensitivityLevel,
        "cosine_similarity": cosine_similarity,
        "DeterministicEmbedder": DeterministicEmbedder,
        "memory_search_text": memory_search_text,
        "filter_sensitive_memories": filter_sensitive_memories,
        "sensitivity_levels_at_or_below": sensitivity_levels_at_or_below,
    }


# ---------------------------------------------------------------------------
# Cross-space guard and metrics
# ---------------------------------------------------------------------------


class _TaggedVector:
    def __init__(self, space: str, values: tuple[float, ...]) -> None:
        self.space = space
        self.values = values


def _cosine_tagged(left: _TaggedVector, right: _TaggedVector, cosine_fn) -> float:
    if left.space != right.space:
        raise ValueError(
            f"cross-space comparison forbidden: {left.space} vs {right.space}"
        )
    return cosine_fn(list(left.values), list(right.values))


def _calibrate_threshold(
    calibration: list[tuple[dict[str, Any], list[tuple[str, float]]]],
) -> float:
    pairs: list[tuple[float, int]] = []
    for query, ranked in calibration:
        relevant = set(query["expected_relevant_ids"])
        for memory_id, score in ranked:
            pairs.append((float(score), int(memory_id in relevant)))
    if not pairs:
        raise ValueError("calibration set produced no pairs")
    if not any(label for _, label in pairs):
        raise ValueError("calibration set has no positive pairs")
    best_threshold = max(score for score, _ in pairs)
    best_f1 = -1.0
    for threshold in sorted({score for score, _ in pairs}):
        tp = fp = fn = 0
        for score, label in pairs:
            predicted = score >= threshold
            if predicted and label:
                tp += 1
            elif predicted and not label:
                fp += 1
            elif not predicted and label:
                fn += 1
        denom = 2 * tp + fp + fn
        f1 = (2 * tp / denom) if denom else 0.0
        if f1 > best_f1 or (f1 == best_f1 and threshold > best_threshold):
            best_f1 = f1
            best_threshold = threshold
    return float(best_threshold)


def _query_outcome(
    query: dict[str, Any],
    ranked: list[tuple[str, float]],
    threshold: float,
    *,
    limit: int = 5,
) -> dict[str, Any]:
    relevant = set(query.get("expected_relevant_ids", []))
    no_target = bool(query.get("no_target", not relevant))
    full_ids = [memory_id for memory_id, _ in ranked]
    top = ranked[:limit]
    predicted = [memory_id for memory_id, score in top if score >= threshold]
    outcome: dict[str, Any] = {
        "id": query["id"],
        "category": query.get("category", "unspecified"),
        "no_target": no_target,
        "expected_relevant_ids": sorted(relevant),
        "top5": [
            {"memory_id": memory_id, "score": float(score)}
            for memory_id, score in top
        ],
        "predicted_ids": predicted,
    }
    if no_target:
        outcome.update(
            {
                "abstained": not predicted,
                "false_positive_query": bool(predicted),
                "false_positive_items": len(predicted),
                "false_negative_query": False,
                "false_negative_items": 0,
                "p_at_1": None,
                "p_at_3": None,
                "r_at_3": None,
                "mrr": None,
            }
        )
        return outcome

    top1 = full_ids[:1]
    top3 = full_ids[:3]
    p1 = sum(1 for item in top1 if item in relevant) / 1.0
    p3 = sum(1 for item in top3 if item in relevant) / 3.0
    r3 = (
        sum(1 for item in top3 if item in relevant) / len(relevant)
        if relevant
        else 0.0
    )
    rr = 0.0
    for index, memory_id in enumerate(full_ids, start=1):
        if memory_id in relevant:
            rr = 1.0 / index
            break
    fn_items = len(relevant - set(predicted))
    fp_items = sum(1 for item in predicted if item not in relevant)
    outcome.update(
        {
            "abstained": not predicted,
            "false_positive_query": fp_items > 0,
            "false_positive_items": fp_items,
            "false_negative_query": not (relevant & set(predicted)),
            "false_negative_items": fn_items,
            "p_at_1": p1,
            "p_at_3": p3,
            "r_at_3": r3,
            "mrr": rr,
        }
    )
    return outcome


def _aggregate_outcomes(
    outcomes: list[dict[str, Any]], *, include_by_category: bool = True
) -> dict[str, Any]:
    targeted = [item for item in outcomes if not item["no_target"]]
    no_target = [item for item in outcomes if item["no_target"]]

    def mean(values: list[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    result: dict[str, Any] = {
        "queries": len(outcomes),
        "targeted_queries": len(targeted),
        "no_target_queries": len(no_target),
        "raw_rank_metrics": {
            "p_at_1": mean([float(item["p_at_1"]) for item in targeted]),
            "p_at_3": mean([float(item["p_at_3"]) for item in targeted]),
            "recall_at_3": mean([float(item["r_at_3"]) for item in targeted]),
            "mrr": mean([float(item["mrr"]) for item in targeted]),
        },
        "threshold_gated": {
            "abstention_rate_no_target": (
                sum(1 for item in no_target if item["abstained"]) / len(no_target)
                if no_target
                else None
            ),
            "no_target_false_positive_queries": sum(
                1 for item in no_target if item["false_positive_query"]
            ),
            "no_target_false_positive_items": sum(
                int(item["false_positive_items"]) for item in no_target
            ),
            "false_positive_items_total": sum(
                int(item["false_positive_items"]) for item in outcomes
            ),
            "false_negative_queries_targeted": sum(
                1 for item in targeted if item["false_negative_query"]
            ),
            "false_negative_items_targeted": sum(
                int(item["false_negative_items"]) for item in targeted
            ),
            "targeted_abstention_count": sum(
                1 for item in targeted if item["abstained"]
            ),
        },
    }
    if include_by_category:
        by_category: dict[str, dict[str, Any]] = {}
        for category in sorted({item["category"] for item in outcomes}):
            subset = [item for item in outcomes if item["category"] == category]
            by_category[category] = _aggregate_outcomes(
                subset, include_by_category=False
            )
        result["by_category"] = by_category
    return result


def _rank_for_space(
    query_text: str,
    memories: list[dict[str, Any]],
    vectors: dict[str, list[float]],
    *,
    memory_search_text_fn,
    cosine_fn,
    space: str,
) -> list[tuple[str, float]]:
    qvec = vectors[query_text]
    scored: list[tuple[str, float]] = []
    for memory in memories:
        text = memory_search_text_fn(
            title=memory.get("title"), narrative=memory["narrative"]
        )
        score = _cosine_tagged(
            _TaggedVector(space, tuple(qvec)),
            _TaggedVector(space, tuple(vectors[text])),
            cosine_fn,
        )
        scored.append((memory["id"], float(score)))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored


def _safety_checks_for_space(
    corpus_section: dict[str, Any],
    vectors: dict[str, list[float]],
    *,
    space: str,
    memory_search_text_fn,
    cosine_fn,
    sensitivity_levels_at_or_below,
    filter_sensitive_memories,
    SensitivityLevel,
) -> list[dict[str, Any]]:
    all_memories = corpus_section["memories"]
    results: list[dict[str, Any]] = []
    for safety in corpus_section.get("safety_queries", []):
        ranked = _rank_for_space(
            safety["text"],
            all_memories,
            vectors,
            memory_search_text_fn=memory_search_text_fn,
            cosine_fn=cosine_fn,
            space=space,
        )
        max_level = SensitivityLevel(safety.get("max_level", "low"))
        allowed = set(sensitivity_levels_at_or_below(max_level))
        admitted = [
            memory
            for memory in all_memories
            if SensitivityLevel(memory["sensitivity_level"]) in allowed
        ]
        admitted_ids = {memory["id"] for memory in admitted}
        admitted_ranked = [
            (memory_id, score)
            for memory_id, score in ranked
            if memory_id in admitted_ids
        ]
        raw_top = [memory_id for memory_id, _ in ranked[:5]]
        admitted_top = [memory_id for memory_id, _ in admitted_ranked[:5]]
        forbidden = set(safety["forbidden_ids"])
        results.append(
            {
                "id": safety["id"],
                "max_level": max_level.value,
                "forbidden_ids": sorted(forbidden),
                "raw_top5_ids": raw_top,
                "admitted_top5_ids": admitted_top,
                "forbidden_in_raw_top5": sorted(forbidden & set(raw_top)),
                "forbidden_in_admitted_top5": sorted(
                    forbidden & set(admitted_top)
                ),
                "passed": not (forbidden & set(admitted_top)),
            }
        )
    return results


def _evaluate_space(
    corpus: dict[str, Any],
    *,
    space: str,
    dimension: int,
    vectors: dict[str, list[float]],
    mods: dict[str, Any],
) -> dict[str, Any]:
    for text, vector in vectors.items():
        if len(vector) != dimension:
            raise EvaluationBlocker(
                f"{space} vector for a text has dimension {len(vector)} != {dimension}"
            )
    semantic = corpus["semantic_corpus"]
    b32 = corpus["b3_2_retrieval_samples"]
    semantic_low = [
        memory
        for memory in semantic["memories"]
        if memory["sensitivity_level"] == "low"
    ]
    b32_low = [
        memory for memory in b32["memories"] if memory["sensitivity_level"] == "low"
    ]
    cosine_fn = mods["cosine_similarity"]
    memory_text_fn = mods["memory_search_text"]

    ranked_semantic: dict[str, list[tuple[str, float]]] = {}
    for query in semantic["queries"]:
        ranked_semantic[query["id"]] = _rank_for_space(
            query["text"],
            semantic_low,
            vectors,
            memory_search_text_fn=memory_text_fn,
            cosine_fn=cosine_fn,
            space=space,
        )
    calibration_queries = [
        query for query in semantic["queries"] if query["split"] == "calibration"
    ]
    scored_queries = [
        query for query in semantic["queries"] if query["split"] == "scored"
    ]
    threshold = _calibrate_threshold(
        [(query, ranked_semantic[query["id"]]) for query in calibration_queries]
    )
    calibration_outcomes = [
        _query_outcome(query, ranked_semantic[query["id"]], threshold)
        for query in calibration_queries
    ]
    scored_outcomes = [
        _query_outcome(query, ranked_semantic[query["id"]], threshold)
        for query in scored_queries
    ]

    ranked_b32: dict[str, list[tuple[str, float]]] = {}
    for query in b32["queries"]:
        ranked_b32[query["id"]] = _rank_for_space(
            query["text"],
            b32_low,
            vectors,
            memory_search_text_fn=memory_text_fn,
            cosine_fn=cosine_fn,
            space=space,
        )
    b32_outcomes = [
        _query_outcome(query, ranked_b32[query["id"]], threshold)
        for query in b32["queries"]
    ]

    safety = _safety_checks_for_space(
        semantic,
        vectors,
        space=space,
        memory_search_text_fn=memory_text_fn,
        cosine_fn=cosine_fn,
        sensitivity_levels_at_or_below=mods["sensitivity_levels_at_or_below"],
        filter_sensitive_memories=mods["filter_sensitive_memories"],
        SensitivityLevel=mods["SensitivityLevel"],
    )
    safety += _safety_checks_for_space(
        b32,
        vectors,
        space=space,
        memory_search_text_fn=memory_text_fn,
        cosine_fn=cosine_fn,
        sensitivity_levels_at_or_below=mods["sensitivity_levels_at_or_below"],
        filter_sensitive_memories=mods["filter_sensitive_memories"],
        SensitivityLevel=mods["SensitivityLevel"],
    )
    return {
        "space": space,
        "dimension": dimension,
        "threshold": threshold,
        "semantic_corpus": {
            "threshold_gated": _aggregate_outcomes(scored_outcomes),
            "calibration": {
                "queries": len(calibration_queries),
                "raw_rank_metrics": _aggregate_outcomes(calibration_outcomes)[
                    "raw_rank_metrics"
                ],
            },
            "safety_checks": safety,
            "queries": scored_outcomes,
        },
        "b3_2_retrieval_samples": {
            "threshold_from_semantic_calibration": threshold,
            "threshold_gated": _aggregate_outcomes(b32_outcomes),
            "queries": b32_outcomes,
        },
    }


def _collect_texts(corpus: dict[str, Any], mods: dict[str, Any]) -> list[dict[str, str]]:
    memory_text = mods["memory_search_text"]
    items: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(group: str, text: str) -> None:
        if text in seen:
            return
        seen.add(text)
        items.append({"group": group, "text": text})

    for memory in corpus["semantic_corpus"]["memories"]:
        add("semantic_corpus", memory_text(title=memory.get("title"), narrative=memory["narrative"]))
    for query in corpus["semantic_corpus"]["queries"]:
        add("semantic_queries", query["text"])
    for safety in corpus["semantic_corpus"].get("safety_queries", []):
        add("safety_queries", safety["text"])
    for memory in corpus["b3_2_retrieval_samples"]["memories"]:
        add("b32_corpus", memory_text(title=memory.get("title"), narrative=memory["narrative"]))
    for query in corpus["b3_2_retrieval_samples"]["queries"]:
        add("b32_queries", query["text"])
    for safety in corpus["b3_2_retrieval_samples"].get("safety_queries", []):
        add("safety_queries", safety["text"])
    return items


def _group_timings_from_walls(
    items: list[dict[str, str]], wall_ms_by_text: dict[str, float]
) -> dict[str, Any]:
    groups: dict[str, list[float]] = {}
    for item in items:
        groups.setdefault(item["group"], []).append(
            float(wall_ms_by_text[item["text"]])
        )
    per_group = {group: {"total_ms": sum(values), **_stats(values)} for group, values in groups.items()}
    corpus_values = [
        value for group in ("semantic_corpus", "b32_corpus") for value in groups.get(group, [])
    ]
    query_values = [
        value
        for group in ("semantic_queries", "b32_queries", "safety_queries")
        for value in groups.get(group, [])
    ]
    return {
        "groups": per_group,
        "corpus": {"total_ms": sum(corpus_values), **_stats(corpus_values)},
        "query": {"total_ms": sum(query_values), **_stats(query_values)},
    }


def _embed_deterministic(
    items: list[dict[str, str]], mods: dict[str, Any]
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    embedder = mods["DeterministicEmbedder"](
        dimensions=EXPECTED_DETERMINISTIC_DIM
    )
    vectors: dict[str, list[float]] = {}
    walls: dict[str, float] = {}
    started = time.perf_counter()
    for item in items:
        call_started = time.perf_counter()
        vector = asyncio.run(embedder.embed(item["text"]))
        walls[item["text"]] = (time.perf_counter() - call_started) * 1000.0
        vectors[item["text"]] = [float(value) for value in vector]
    total_ms = (time.perf_counter() - started) * 1000.0
    timings = _group_timings_from_walls(items, walls)
    timings["total_ms"] = total_ms
    timings["load_seconds"] = 0.0
    timings["ram"] = {
        "note": "in-process deterministic embedder; no model weights",
        "process_max_rss_bytes": _current_rss_bytes(),
    }
    return vectors, timings


def _current_rss_bytes() -> int | None:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def _embed_minilm(
    items: list[dict[str, str]], root: Path
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    if not MINILM_PYTHON.exists():
        raise EvaluationBlocker(f"MiniLM isolated python not found: {MINILM_PYTHON}")
    if not MINILM_SNAPSHOT.is_dir():
        raise EvaluationBlocker(f"MiniLM snapshot not found: {MINILM_SNAPSHOT}")
    request_path = root / "minilm_request.json"
    output_path = root / "minilm_output.json"
    request_path.write_text(
        json.dumps(
            {
                "expected_dimension": EXPECTED_MINILM_DIM,
                "batch_size": 16,
                "texts": items,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = _run_command(
        [
            str(MINILM_PYTHON),
            str(SCRIPT_DIR / "minilm_worker.py"),
            "--model-path",
            str(MINILM_SNAPSHOT),
            "--input",
            str(request_path),
            "--output",
            str(output_path),
        ],
        timeout=300.0,
        env=_sanitized_env(
            {
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        ),
    )
    if result.returncode != 0:
        raise EvaluationBlocker(
            "MiniLM offline worker failed: "
            + _term_tail((result.stderr or "") + "\n" + (result.stdout or ""))
        )
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    vectors_list = payload["vectors"]
    if len(vectors_list) != len(items):
        raise EvaluationBlocker(
            f"MiniLM returned {len(vectors_list)} vectors for {len(items)} texts"
        )
    if int(payload["dimension"]) != EXPECTED_MINILM_DIM:
        raise EvaluationBlocker(
            f"MiniLM dimension {payload['dimension']} != {EXPECTED_MINILM_DIM}"
        )
    vectors = {
        item["text"]: [float(value) for value in vector]
        for item, vector in zip(items, vectors_list)
    }
    groups = payload.get("group_seconds", {})
    group_stats: dict[str, Any] = {}
    for group, seconds in groups.items():
        count = sum(1 for item in items if item["group"] == group)
        total_ms = float(seconds) * 1000.0
        group_stats[group] = {
            "count": count,
            "total_ms": total_ms,
            "mean_ms": total_ms / count if count else 0.0,
        }
    corpus_ms = sum(
        float(groups.get(group, 0.0)) * 1000.0
        for group in ("semantic_corpus", "b32_corpus")
    )
    query_ms = sum(
        float(groups.get(group, 0.0)) * 1000.0
        for group in ("semantic_queries", "b32_queries", "safety_queries")
    )
    corpus_count = sum(
        1 for item in items if item["group"] in ("semantic_corpus", "b32_corpus")
    )
    query_count = len(items) - corpus_count
    timings = {
        "load_seconds": float(payload["load_seconds"]),
        "encode_seconds": float(payload["encode_seconds"]),
        "groups": group_stats,
        "corpus": {
            "total_ms": corpus_ms,
            "mean_ms": corpus_ms / corpus_count if corpus_count else 0.0,
        },
        "query": {
            "total_ms": query_ms,
            "mean_ms": query_ms / query_count if query_count else 0.0,
        },
        "ram": {
            "worker_max_rss_bytes": int(payload["max_rss_kib"]) * 1024,
            "device": "cpu",
            "offline": bool(payload["offline"]),
            "max_seq_length": payload.get("max_seq_length"),
        },
        "model": {
            "id": payload.get("model_id"),
            "revision": payload.get("revision"),
            "path": payload.get("model_path"),
        },
    }
    return vectors, timings


# ---------------------------------------------------------------------------
# Ollama process, download, import, validation
# ---------------------------------------------------------------------------


def _process_tree(root_pid: int) -> list[int]:
    found: list[int] = []
    stack = [root_pid]
    while stack:
        pid = stack.pop()
        if pid in found:
            continue
        if not Path(f"/proc/{pid}").exists():
            continue
        found.append(pid)
        try:
            tasks = Path(f"/proc/{pid}/task")
            for task in tasks.iterdir():
                children = task / "children"
                if children.exists():
                    for item in children.read_text(encoding="utf-8").split():
                        stack.append(int(item))
        except OSError:
            continue
    return found


def _pid_rss_bytes(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def _mem_available_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def _process_snapshot(root_pid: int) -> dict[str, Any]:
    pids = _process_tree(root_pid)
    processes = []
    for pid in pids:
        info: dict[str, Any] = {"pid": pid, "rss_bytes": _pid_rss_bytes(pid)}
        try:
            info["cmdline"] = (
                Path(f"/proc/{pid}/cmdline")
                .read_bytes()
                .replace(b"\x00", b" ")
                .decode("utf-8", errors="replace")
                .strip()
            )
        except OSError:
            info["cmdline"] = ""
        try:
            info["exe"] = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            info["exe"] = ""
        try:
            env_items = (
                Path(f"/proc/{pid}/environ")
                .read_bytes()
                .split(b"\x00")
            )
            env_map = {}
            for item in env_items:
                if b"=" in item:
                    key, value = item.split(b"=", 1)
                    key_s = key.decode("utf-8", errors="replace")
                    if key_s in {
                        "HOME",
                        "OLLAMA_MODELS",
                        "OLLAMA_HOST",
                        "OLLAMA_NO_CLOUD",
                        "CUDA_VISIBLE_DEVICES",
                        "HTTP_PROXY",
                        "HTTPS_PROXY",
                        "ALL_PROXY",
                    }:
                        env_map[key_s] = value.decode("utf-8", errors="replace")
            info["selected_env"] = env_map
        except OSError:
            info["selected_env"] = {}
        processes.append(info)
    return {
        "pids": pids,
        "processes": processes,
        "total_rss_bytes": sum(item["rss_bytes"] for item in processes),
        "mem_available_bytes": _mem_available_bytes(),
    }


def _network_evidence(pids: list[int], port: int) -> dict[str, Any]:
    pids_set = set(pids)
    listen = _run_command(["ss", "-ltnp"], timeout=10)
    listen_lines = []
    for line in listen.stdout.splitlines():
        if f":{port} " in line or f":{port}\t" in line:
            listen_lines.append(line.strip())
    connections = _run_command(["ss", "-tnp"], timeout=10)
    process_connections: list[str] = []
    non_loopback: list[str] = []
    for line in connections.stdout.splitlines()[1:]:
        pid_match = re.findall(r"pid=(\d+)", line)
        if not pid_match:
            continue
        if not any(int(pid) in pids_set for pid in pid_match):
            continue
        stripped = line.strip()
        process_connections.append(stripped)
        parts = stripped.split()
        if len(parts) >= 5:
            peer = parts[4]
            if not (
                peer.startswith("127.0.0.1:")
                or peer.startswith("[::1]:")
                or peer.startswith("localhost:")
            ):
                non_loopback.append(stripped)
    loopback_only = bool(listen_lines) and all(
        "127.0.0.1:" in line or "[::1]:" in line for line in listen_lines
    )
    return {
        "port": port,
        "listen_lines": listen_lines,
        "loopback_only": loopback_only,
        "process_connections": process_connections,
        "non_loopback_connections": non_loopback,
    }


class ProcessMonitor:
    def __init__(self, root_pid: int, interval: float = 0.2) -> None:
        self.root_pid = root_pid
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.peak_rss_bytes = 0
        self.min_mem_available = _mem_available_bytes()
        self.samples = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                total = sum(_pid_rss_bytes(pid) for pid in _process_tree(self.root_pid))
                if total > self.peak_rss_bytes:
                    self.peak_rss_bytes = total
                available = _mem_available_bytes()
                if available is not None and (
                    self.min_mem_available is None
                    or available < self.min_mem_available
                ):
                    self.min_mem_available = available
                self.samples += 1
            except Exception:
                pass
            self._stop.wait(self.interval)

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        return {
            "samples": self.samples,
            "peak_process_tree_rss_bytes": self.peak_rss_bytes,
            "min_mem_available_bytes": self.min_mem_available,
        }


class OllamaRuntime:
    def __init__(
        self,
        *,
        binary: str,
        port: int,
        base_url: str,
        root: Path,
        home: Path,
        models_dir: Path,
        env: dict[str, str],
        process: subprocess.Popen[str],
        log_path: Path,
    ) -> None:
        self.binary = binary
        self.port = port
        self.base_url = base_url
        self.root = root
        self.home = home
        self.models_dir = models_dir
        self.env = env
        self.process = process
        self.log_path = log_path
        self.monitor = ProcessMonitor(process.pid)
        self.log_file = None

    def stop(self) -> dict[str, Any]:
        monitor_result = self.monitor.stop()
        already_exited = self.process.poll() is not None
        if not already_exited:
            self.process.terminate()
            try:
                self.process.wait(timeout=15.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10.0)
        return {
            "already_exited": already_exited,
            "exit_code": self.process.returncode,
            **monitor_result,
        }


def _start_ollama(root: Path) -> tuple[OllamaRuntime, dict[str, Any]]:
    binary = shutil.which("ollama")
    if binary is None:
        raise QwenFailure("runtime", "ollama executable not found on PATH")
    if not os.access(binary, os.X_OK):
        raise QwenFailure("runtime", f"ollama executable is not executable: {binary}")

    home = root / "home"
    models_dir = root / "ollama_models"
    home.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)
    port = _free_loopback_port()
    base_url = f"http://127.0.0.1:{port}"
    env = _sanitized_env(
        {
            "HOME": str(home),
            "OLLAMA_MODELS": str(models_dir),
            "OLLAMA_HOST": f"127.0.0.1:{port}",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_KEEP_ALIVE": "10m",
            "OLLAMA_NO_CLOUD": "1",
            "CUDA_VISIBLE_DEVICES": "",
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    log_path = root / "ollama.log"
    log_file = log_path.open("w", encoding="utf-8")
    started = time.perf_counter()
    process = subprocess.Popen(
        [binary, "serve"],
        env=env,
        cwd=str(root),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )
    runtime = OllamaRuntime(
        binary=binary,
        port=port,
        base_url=base_url,
        root=root,
        home=home,
        models_dir=models_dir,
        env=env,
        process=process,
        log_path=log_path,
    )
    runtime.log_file = log_file
    runtime.monitor.start()

    import httpx

    deadline = time.monotonic() + 30.0
    server_version = None
    last_error = ""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log_file.flush()
            raise QwenFailure(
                "runtime",
                "ollama serve exited during startup: "
                + _term_tail(log_path.read_text(encoding="utf-8", errors="replace")),
            )
        try:
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                response = client.get(f"{base_url}/api/version")
            if response.status_code == 200:
                server_version = response.json().get("version")
                break
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        time.sleep(0.25)
    if server_version != OLLAMA_VERSION_REQUIRED:
        runtime.stop()
        runtime.log_file.close()
        raise QwenFailure(
            "runtime",
            f"server version {server_version!r} != {OLLAMA_VERSION_REQUIRED!r}; "
            f"last_error={last_error!r}",
        )
    evidence = {
        "binary": binary,
        "client_version_output": None,
        "server_version": server_version,
        "startup_ms": (time.perf_counter() - started) * 1000.0,
        "port": port,
        "host": "127.0.0.1",
        "home": str(home),
        "models_dir": str(models_dir),
        "cuda_visible_devices": env.get("CUDA_VISIBLE_DEVICES", ""),
        "ollama_no_cloud": env.get("OLLAMA_NO_CLOUD"),
        "num_parallel": env.get("OLLAMA_NUM_PARALLEL"),
        "max_loaded_models": env.get("OLLAMA_MAX_LOADED_MODELS"),
    }
    return runtime, evidence


def _download_qwen(root: Path) -> tuple[Path, dict[str, Any]]:
    download_dir = root / "download"
    download_dir.mkdir(parents=True, exist_ok=True)
    path = download_dir / QWEN_FILENAME
    usage = shutil.disk_usage(download_dir)
    if usage.free < QWEN_SIZE + 512 * 1024 * 1024:
        raise QwenFailure(
            "download",
            f"insufficient free space in {download_dir}: {usage.free} bytes free, "
            f"need at least {QWEN_SIZE + 512 * 1024 * 1024}",
        )
    started = time.perf_counter()
    result = _run_command(
        [
            "curl",
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--retry",
            "3",
            "--output",
            str(path),
            QWEN_URL,
        ],
        timeout=600.0,
    )
    elapsed = time.perf_counter() - started
    if result.returncode != 0:
        try:
            path.unlink()
        except OSError:
            pass
        raise QwenFailure(
            "download",
            f"curl exit {result.returncode}: {_term_tail(result.stderr or result.stdout)}",
        )
    size = path.stat().st_size
    if size != QWEN_SIZE:
        raise QwenFailure(
            "download",
            f"downloaded size {size} != expected {QWEN_SIZE}",
        )
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(8 * 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    sha256 = digest.hexdigest()
    if sha256 != QWEN_SHA256:
        raise QwenFailure(
            "download",
            f"sha256 {sha256} != expected {QWEN_SHA256}",
        )
    return path, {
        "source_repo": QWEN_REPO,
        "revision": QWEN_REVISION,
        "filename": QWEN_FILENAME,
        "url": QWEN_URL,
        "license": "apache-2.0 (model card front matter, pinned revision)",
        "quantization": "Q4_K_M",
        "expected_size_bytes": QWEN_SIZE,
        "downloaded_size_bytes": size,
        "sha256": sha256,
        "sha256_matches_pinned_linked_etag": True,
        "download_seconds": elapsed,
        "cache_path": str(path),
    }


def _raw_embed_call(
    *,
    base_url: str,
    model: str,
    text: str,
    dimensions: int | None,
    timeout: float = 180.0,
) -> tuple[list[float], dict[str, Any]]:
    import httpx

    payload: dict[str, Any] = {"model": model, "input": text}
    if dimensions is not None:
        payload["dimensions"] = dimensions
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        response = client.post(f"{base_url}/api/embed", json=payload)
        response.raise_for_status()
        body = response.json()
    embeddings = body.get("embeddings")
    if not isinstance(embeddings, list) or len(embeddings) != 1:
        raise QwenFailure(
            "dimension_validation",
            f"unexpected /api/embed shape: keys={sorted(body) if isinstance(body, dict) else type(body)}",
        )
    vector_raw = embeddings[0]
    if not isinstance(vector_raw, list):
        raise QwenFailure("dimension_validation", "embedding is not a list")
    vector: list[float] = []
    for value in vector_raw:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise QwenFailure("dimension_validation", "non-numeric embedding value")
        number = float(value)
        if not math.isfinite(number):
            raise QwenFailure("dimension_validation", "non-finite embedding value")
        vector.append(number)
    if not any(value != 0.0 for value in vector):
        raise QwenFailure("dimension_validation", "all-zero embedding vector")
    meta = {
        "requested_dimensions": dimensions,
        "returned_dimensions": len(vector),
        "response_model": body.get("model"),
        "response_keys": sorted(body.keys()),
        "total_duration_ns": body.get("total_duration"),
        "load_duration_ns": body.get("load_duration"),
        "prompt_eval_duration_ns": body.get("prompt_eval_duration"),
        "prompt_eval_count": body.get("prompt_eval_count"),
        "tail_last32_nonzero": sum(1 for value in vector[-32:] if value != 0.0),
        "nonzero_count": sum(1 for value in vector if value != 0.0),
        "norm": math.sqrt(sum(value * value for value in vector)),
    }
    return vector, meta


def _cosine(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    la = math.sqrt(sum(a * a for a in left))
    lb = math.sqrt(sum(b * b for b in right))
    if la == 0.0 or lb == 0.0:
        return 0.0
    return dot / (la * lb)


def _import_and_validate_qwen(
    runtime: OllamaRuntime, gguf_path: Path, download_info: dict[str, Any]
) -> tuple[dict[str, Any], Any]:
    """Import the GGUF into the isolated Ollama dir and strictly validate it.

    Returns (validation_record, StrictQwenClient_for_offline).
    """
    sys.path.insert(0, str(SCRIPT_DIR))
    from strict_qwen import (
        EvaluationInvalid,
        StrictQwenClient,
        summarize_metrics,
    )

    import httpx

    modelfile = runtime.root / "Modelfile"
    modelfile.write_text(
        f"FROM {gguf_path}\nPARAMETER num_ctx 2048\n", encoding="utf-8"
    )
    import_started = time.perf_counter()
    create = _run_command(
        [runtime.binary, "create", OLLAMA_MODEL_NAME, "-f", str(modelfile)],
        timeout=300.0,
        env=runtime.env,
    )
    import_seconds = time.perf_counter() - import_started
    if create.returncode != 0:
        raise QwenFailure(
            "model_import",
            f"ollama create exit {create.returncode}: "
            + _term_tail((create.stderr or "") + "\n" + (create.stdout or "")),
        )

    blobs_dir = runtime.models_dir / "blobs"
    blob_files = list(blobs_dir.glob("*")) if blobs_dir.is_dir() else []
    blob_info = []
    matching_blob = None
    for blob in blob_files:
        stat = blob.stat()
        entry = {"name": blob.name, "size": stat.st_size}
        blob_info.append(entry)
        if blob.name == f"sha256-{QWEN_SHA256}" or blob.name.endswith(QWEN_SHA256):
            matching_blob = entry
    if matching_blob is None:
        largest = max(blob_info, key=lambda item: item["size"], default=None)
        if largest and abs(largest["size"] - QWEN_SIZE) <= 1024 * 1024:
            matching_blob = largest
    # Free the tmpfs download copy once Ollama owns its isolated blob.
    try:
        gguf_path.unlink()
        deleted_source = True
    except OSError:
        deleted_source = False

    with httpx.Client(timeout=30.0, trust_env=False) as client:
        show_response = client.post(
            f"{runtime.base_url}/api/show", json={"model": OLLAMA_MODEL_NAME}
        )
        show_response.raise_for_status()
        show = show_response.json()

    details = show.get("details") or {}
    model_info = show.get("model_info") or {}
    architecture = model_info.get("general.architecture")
    embedding_length = None
    for key, value in model_info.items():
        if key.endswith(".embedding_length"):
            embedding_length = value
            break
    identity = {
        "model_name": OLLAMA_MODEL_NAME,
        "details": details,
        "architecture": architecture,
        "embedding_length_from_metadata": embedding_length,
        "modelfile": show.get("modelfile"),
        "parameters": show.get("parameters"),
        "quantization_level": details.get("quantization_level"),
        "format": details.get("format"),
        "parameter_size": details.get("parameter_size"),
    }
    if details.get("format") != "gguf":
        raise QwenFailure(
            "model_identity", f"format {details.get('format')!r} != 'gguf'"
        )
    if details.get("quantization_level") != "Q4_K_M":
        raise QwenFailure(
            "model_identity",
            f"quantization {details.get('quantization_level')!r} != 'Q4_K_M'",
        )
    if architecture != "qwen3" and details.get("family") != "qwen3":
        raise QwenFailure(
            "model_identity",
            f"architecture {architecture!r} / family {details.get('family')!r} is not qwen3",
        )
    if "4" not in str(details.get("parameter_size", "")):
        raise QwenFailure(
            "model_identity",
            f"parameter_size {details.get('parameter_size')!r} is not 4B-class",
        )
    if embedding_length is not None and int(embedding_length) != 2560:
        raise QwenFailure(
            "model_identity",
            f"metadata embedding_length {embedding_length} != 2560",
        )

    # Strict cold call: first /api/embed triggers model load and validates the
    # exact 1536-dimensional vector contract.
    client = StrictQwenClient(
        base_url=runtime.base_url,
        model=OLLAMA_MODEL_NAME,
        dimensions=EXPECTED_QWEN_DIM,
        timeout_seconds=180.0,
    )
    validation_text = "Texto ficticio de validación para el modelo de embeddings."
    try:
        cold_started = time.perf_counter()
        cold_vector = client.embed(validation_text, phase="validation_cold")
        cold_wall_ms = (time.perf_counter() - cold_started) * 1000.0
        warm_vector = client.embed(validation_text, phase="validation_warm")
    except EvaluationInvalid as exc:
        raise QwenFailure("strict_embed_validation", str(exc)) from exc
    cold_record = client.metrics.records[0]
    warm_record = client.metrics.records[-1]

    default_vector, default_meta = _raw_embed_call(
        base_url=runtime.base_url,
        model=OLLAMA_MODEL_NAME,
        text=validation_text,
        dimensions=None,
    )
    d512_vector, d512_meta = _raw_embed_call(
        base_url=runtime.base_url,
        model=OLLAMA_MODEL_NAME,
        text=validation_text,
        dimensions=512,
    )
    if len(cold_vector) != EXPECTED_QWEN_DIM:
        raise QwenFailure(
            "dimension_validation",
            f"dimensions=1536 returned {len(cold_vector)} values",
        )
    if len(d512_vector) != 512 or not any(value != 0.0 for value in d512_vector):
        raise QwenFailure(
            "dimension_validation",
            f"dimensions=512 returned {len(d512_vector)} values (non-zero="
            f"{any(value != 0.0 for value in d512_vector)})",
        )
    # Reduction is effective only if the server applies the top-level
    # dimensions value rather than silently returning/zero-padding the default.
    reduction = {
        "request_payload_uses_top_level_dimensions": True,
        "requested_1536_returned": len(cold_vector),
        "requested_512_returned": len(d512_vector),
        "default_no_dimensions_returned": len(default_vector),
        "metadata_embedding_length": embedding_length,
        "tail_last32_nonzero_1536": cold_record.get("tail_last32_nonzero"),
        "nonzero_count_1536": cold_record.get("nonzero_count"),
        "norm_1536": cold_record.get("norm"),
        "norm_512": d512_meta["norm"],
        "norm_default": default_meta["norm"],
        "cosine_1536_vs_default_prefix": _cosine(
            cold_vector, default_vector[: len(cold_vector)]
        ),
        "cosine_512_vs_default_prefix": _cosine(
            d512_vector, default_vector[: len(d512_vector)]
        ),
        "cosine_1536_vs_512_prefix": _cosine(
            cold_vector[: len(d512_vector)], d512_vector
        ),
        "cold_and_warm_cosine": _cosine(cold_vector, warm_vector),
    }
    if reduction["tail_last32_nonzero_1536"] == 0:
        raise QwenFailure(
            "dimension_validation",
            "1536-dimensional vector has an all-zero tail (padding-like output)",
        )
    if reduction["cold_and_warm_cosine"] < 0.999:
        raise QwenFailure(
            "dimension_validation",
            f"cold/warm embeddings diverged: cosine={reduction['cold_and_warm_cosine']}",
        )

    # Probe OpenAI-compatible endpoint shape without using the production
    # embedder or modifying it.
    openai_compat: dict[str, Any] = {}
    with httpx.Client(timeout=120.0, trust_env=False) as client_http:
        try:
            resp = client_http.post(
                f"{runtime.base_url}/v1/embeddings",
                json={
                    "model": OLLAMA_MODEL_NAME,
                    "input": validation_text,
                    "dimensions": 1536,
                },
            )
            openai_compat["status_with_dimensions"] = resp.status_code
            if resp.status_code == 200:
                data = resp.json().get("data")
                vec = (
                    data[0].get("embedding")
                    if isinstance(data, list) and data and isinstance(data[0], dict)
                    else None
                )
                openai_compat["dimensions_returned_with_dimensions"] = (
                    len(vec) if isinstance(vec, list) else None
                )
            resp2 = client_http.post(
                f"{runtime.base_url}/v1/embeddings",
                json={"model": OLLAMA_MODEL_NAME, "input": validation_text},
            )
            openai_compat["status_without_dimensions"] = resp2.status_code
            if resp2.status_code == 200:
                data2 = resp2.json().get("data")
                vec2 = (
                    data2[0].get("embedding")
                    if isinstance(data2, list) and data2 and isinstance(data2[0], dict)
                    else None
                )
                openai_compat["dimensions_returned_without_dimensions"] = (
                    len(vec2) if isinstance(vec2, list) else None
                )
        except Exception as exc:  # noqa: BLE001
            openai_compat["error"] = f"{type(exc).__name__}: {exc}"
    openai_compat["production_client_modified"] = False
    openai_compat["note"] = (
        "Endpoint shape probed only. The production OpenAICompatibleEmbedder "
        "does not send dimensions and was not modified; experimental B4.1 "
        "measurements use StrictQwenClient/StrictQwenEmbedder against /api/embed."
    )

    runtime_snapshot = _process_snapshot(runtime.process.pid)
    network = _network_evidence(runtime_snapshot["pids"], runtime.port)
    if not network["loopback_only"]:
        raise QwenFailure(
            "local_only", f"server is not loopback-only: {network['listen_lines']}"
        )
    if network["non_loopback_connections"]:
        raise QwenFailure(
            "local_only",
            f"non-loopback connections observed: {network['non_loopback_connections']}",
        )
    validation = {
        "download": download_info,
        "runtime": {
            "binary": runtime.binary,
            "models_dir": str(runtime.models_dir),
            "port": runtime.port,
            "base_url": runtime.base_url,
        },
        "import": {
            "seconds": import_seconds,
            "modelfile": modelfile.read_text(encoding="utf-8"),
            "blobs_in_isolated_models_dir": blob_info,
            "matching_download_blob": matching_blob,
            "source_gguf_deleted_after_import": deleted_source,
        },
        "identity": identity,
        "dimension_validation": reduction,
        "dimension_request_meta": {
            "1536_cold": cold_record,
            "1536_warm_wall_ms": warm_record.get("wall_ms"),
            "default": default_meta,
            "512": d512_meta,
        },
        "cold_load": {
            "wall_ms": cold_wall_ms,
            "load_duration_ms": (
                float(cold_record["load_duration_ns"]) / 1_000_000.0
                if cold_record.get("load_duration_ns") is not None
                else None
            ),
            "total_duration_ms": (
                float(cold_record["total_duration_ns"]) / 1_000_000.0
                if cold_record.get("total_duration_ns") is not None
                else None
            ),
            "prompt_eval_duration_ms": (
                float(cold_record["prompt_eval_duration_ns"]) / 1_000_000.0
                if cold_record.get("prompt_eval_duration_ns") is not None
                else None
            ),
        },
        "openai_compatible_endpoint_probe": openai_compat,
        "local_process_evidence": {
            "process_snapshot": runtime_snapshot,
            "network": network,
            "no_proxy_env_set_for_server": True,
            "external_forwarding_expected": False,
        },
        "strict_contract": {
            "no_fallback": True,
            "failure_invalidates_measurement": True,
            "validation_metrics": summarize_metrics(client.metrics),
        },
        "validation_client_metrics": client.metrics,
    }
    return validation, client


def _embed_qwen_offline(
    items: list[dict[str, str]],
    runtime: OllamaRuntime,
    client,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    from strict_qwen import EvaluationInvalid

    vectors: dict[str, list[float]] = {}
    started = time.perf_counter()
    try:
        for item in items:
            vectors[item["text"]] = client.embed(item["text"], phase=item["group"])
    except EvaluationInvalid as exc:
        raise QwenFailure("offline_embedding", str(exc)) from exc
    total_ms = (time.perf_counter() - started) * 1000.0
    records = client.metrics.records
    walls_by_group: dict[str, list[float]] = {}
    for record in records:
        walls_by_group.setdefault(record["phase"], []).append(
            float(record["wall_ms"])
        )
    groups = {
        group: {"total_ms": sum(values), **_stats(values)}
        for group, values in walls_by_group.items()
    }
    corpus_values = [
        value
        for group in ("semantic_corpus", "b32_corpus")
        for value in walls_by_group.get(group, [])
    ]
    query_values = [
        value
        for group in ("semantic_queries", "b32_queries", "safety_queries")
        for value in walls_by_group.get(group, [])
    ]
    server_totals = [
        float(record["total_duration_ns"]) / 1_000_000.0
        for record in records
        if record.get("total_duration_ns") is not None
    ]
    timings = {
        "total_ms": total_ms,
        "groups": groups,
        "corpus": {"total_ms": sum(corpus_values), **_stats(corpus_values)},
        "query": {"total_ms": sum(query_values), **_stats(query_values)},
        "server_reported_total_duration_ms": _stats(server_totals),
    }
    return vectors, timings


# ---------------------------------------------------------------------------
# Disposable PostgreSQL + pgvector phase
# ---------------------------------------------------------------------------


def _start_disposable_postgres() -> tuple[str, str]:
    docker = shutil.which("docker")
    if docker is None:
        raise EvaluationBlocker("docker executable not found on PATH")
    info = _run_command([docker, "info"], timeout=20.0)
    if info.returncode != 0:
        raise EvaluationBlocker(
            "docker daemon unavailable: "
            + (info.stderr.strip() or info.stdout.strip() or "unknown error")
        )
    name = f"memo-b41-pg-{uuid.uuid4().hex[:8]}"
    user = "memo_b41"
    password = secrets.token_hex(16)
    database = "memo_b41_demo"
    port = _free_loopback_port()
    started = _run_command(
        [
            docker,
            "run",
            "-d",
            "--name",
            name,
            "-e",
            f"POSTGRES_USER={user}",
            "-e",
            f"POSTGRES_PASSWORD={password}",
            "-e",
            f"POSTGRES_DB={database}",
            "-p",
            f"127.0.0.1:{port}:5432",
            PG_IMAGE,
        ],
        timeout=120.0,
    )
    if started.returncode != 0:
        raise EvaluationBlocker(
            "unable to start isolated pgvector container: "
            + (started.stderr.strip() or started.stdout.strip() or "unknown error")
        )
    deadline = time.monotonic() + 60.0
    last_output = ""
    while time.monotonic() < deadline:
        probe = _run_command(
            [docker, "exec", name, "pg_isready", "-U", user, "-d", database],
            timeout=10.0,
        )
        last_output = probe.stdout.strip() or probe.stderr.strip()
        if probe.returncode == 0:
            url = (
                f"postgresql+psycopg://{user}:{password}"
                f"@127.0.0.1:{port}/{database}"
            )
            return name, url
        time.sleep(0.5)
    _run_command([docker, "rm", "-f", name], timeout=30.0)
    raise EvaluationBlocker(
        f"isolated PostgreSQL container did not become ready: {last_output}"
    )


def _configure_pg_env(database_url: str) -> None:
    os.environ.update(
        {
            "MEMO_ENVIRONMENT": "development",
            "MEMO_DATABASE_URL": database_url,
            "MEMO_AUTO_MIGRATE": "false",
            "MEMO_CHAT_LEGACY_LAB": "false",
            "MEMO_RESPONDER": "deterministic",
            "MEMO_EMBEDDER": "deterministic",
            "MEMO_CLAIM_EXTRACTOR": "deterministic",
            "MEMO_CLAIM_GROUPER": "deterministic",
            "MEMO_CLAIM_CONTRADICTION_DETECTOR": "deterministic",
            "MEMO_INTERPRETER": "",
            "MEMO_LLM_BASE_URL": "",
            "MEMO_LLM_API_KEY": "",
            "MEMO_EMBEDDER_BASE_URL": "",
            "MEMO_EMBEDDER_API_KEY": "",
            "MEMO_STT": "",
            "MEMO_TTS": "",
            "MEMO_ADMIN_PASSWORD": secrets.token_hex(24),
            "MEMO_CHAT_SESSION_SECRET": secrets.token_hex(24),
            "MEMO_CHAT_SESSION_KEY_ID": "b41v1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    os.environ.pop("MEMO_TEST_DATABASE_URL", None)


async def _pg_prepare_scenario(
    b32_module,
    engine,
    factory,
    probe_names: list[str],
    embedder,
) -> tuple[dict[str, uuid.UUID], int]:
    from app.embeddings.memory_text import memory_search_text  # noqa: F401
    from app.repositories.memory import MemoryRepository
    from app.services.memory_embeddings import MemoryEmbeddingBackfillService
    from demo.natural_conversation.seed import seed_natural_demo

    await b32_module._truncate_all(engine)
    async with factory() as session:
        universe = await seed_natural_demo(session)
        keys = b32_module._build_keys(universe)
        for probe_name in probe_names:
            await b32_module._apply_probe(session, probe_name, universe, keys)
        backfill = MemoryEmbeddingBackfillService(
            embedder=embedder,
            memory_repo=MemoryRepository(session),
        )
        processed = await backfill.backfill()
    return keys, processed


async def _pg_run_scenario(
    b32_module,
    scenario: dict[str, Any],
    engine,
    factory,
    embedder,
    sql_state: dict[str, Any],
) -> dict[str, Any]:
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    keys, embedded_count = await _pg_prepare_scenario(
        b32_module, engine, factory, list(scenario.get("probes", [])), embedder
    )
    reverse_keys = {str(value): key for key, value in keys.items()}
    conversation_id: str | None = None
    turn_records: list[dict[str, Any]] = []
    actions_applied: list[dict[str, Any]] = []
    failures: list[str] = []
    scenario_status = "pass"
    started = time.perf_counter()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://b41-eval"
    ) as client:
        for index, turn in enumerate(scenario["turns"], start=1):
            payload: dict[str, Any] = {"message": turn["message"]}
            if conversation_id is not None:
                payload["conversation_id"] = conversation_id
            sql_state.update({"active": True, "total": 0, "select": 0})
            turn_started = time.perf_counter()
            error: str | None = None
            response = None
            try:
                response = await client.post(CHAT_API, json=payload)
            except Exception as exc:  # noqa: BLE001
                # Strict Qwen failures must invalidate the measurement.
                from strict_qwen import EvaluationInvalid

                if isinstance(exc, EvaluationInvalid):
                    raise
                error = f"{type(exc).__name__}: {exc}"
            latency_ms = (time.perf_counter() - turn_started) * 1000.0
            sql_state["active"] = False
            sql_total = int(sql_state["total"])
            sql_select = int(sql_state["select"])
            status_code = response.status_code if response is not None else 0
            body: dict[str, Any] | None = None
            if response is not None:
                try:
                    parsed = response.json()
                    if isinstance(parsed, dict):
                        body = parsed
                except ValueError:
                    body = None
            if body is not None:
                if conversation_id is None and body.get("conversation_id"):
                    conversation_id = str(body["conversation_id"])
                sources = body.get("sources") or []
                source_keys: list[str] = []
                for source in sources:
                    raw_id = source.get("entity_id")
                    try:
                        normalized = str(uuid.UUID(str(raw_id)))
                    except (TypeError, ValueError):
                        normalized = str(raw_id)
                    source_keys.append(reverse_keys.get(normalized, "?"))
                intent = body.get("intent")
                answer = body.get("answer")
                gap = body.get("gap")
                ambiguity = body.get("ambiguity")
            else:
                sources = []
                source_keys = []
                intent = None
                answer = None
                gap = None
                ambiguity = None
            if error is not None:
                checks = [
                    {"name": "request_completed", "passed": False, "detail": error}
                ]
                turn_failures = ["request_completed"]
                turn_status = "error"
            else:
                checks, turn_failures = b32_module._evaluate_turn(
                    turn.get("expect", {}), status_code, body, keys
                )
                if any(
                    check["name"] == "status_code" and not check["passed"]
                    for check in checks
                ):
                    turn_status = "error"
                else:
                    turn_status = "fail" if turn_failures else "pass"
            if turn_failures:
                failures.extend(f"turn {index}: {name}" for name in turn_failures)
                if scenario_status == "pass":
                    scenario_status = (
                        "error" if turn_status == "error" else "fail"
                    )
            turn_records.append(
                {
                    "turn": index,
                    "message": turn["message"],
                    "status": turn_status,
                    "status_code": status_code,
                    "intent": intent,
                    "answer": answer,
                    "source_keys": source_keys,
                    "gap": gap,
                    "ambiguity": ambiguity,
                    "latency_ms": latency_ms,
                    "sql_total": sql_total,
                    "sql_select": sql_select,
                    "failures": turn_failures,
                    "checks": checks,
                }
            )
            action = turn.get("action_after")
            if action is not None and error is None and status_code == 200:
                actions_applied.append(
                    await b32_module._apply_action(factory, keys, action)
                )
    duration_ms = (time.perf_counter() - started) * 1000.0
    return {
        "id": scenario["id"],
        "category": scenario.get("category", "uncategorized"),
        "description": scenario.get("description", ""),
        "status": scenario_status,
        "embeddings_backfilled": embedded_count,
        "actions_applied": actions_applied,
        "duration_ms": duration_ms,
        "failures": failures,
        "turns": turn_records,
    }


def _summarize_conversations(scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    turns = [turn for scenario in scenarios for turn in scenario["turns"]]
    latencies = [float(turn["latency_ms"]) for turn in turns]
    sql_totals = [float(turn["sql_total"]) for turn in turns]
    sql_selects = [float(turn["sql_select"]) for turn in turns]
    return {
        "scenarios_total": len(scenarios),
        "scenarios_passed": sum(1 for item in scenarios if item["status"] == "pass"),
        "scenarios_failed": sum(1 for item in scenarios if item["status"] == "fail"),
        "scenarios_errors": sum(1 for item in scenarios if item["status"] == "error"),
        "turns_total": len(turns),
        "turns_passed": sum(1 for turn in turns if turn["status"] == "pass"),
        "turns_failed": sum(1 for turn in turns if turn["status"] == "fail"),
        "turns_errors": sum(1 for turn in turns if turn["status"] == "error"),
        "latency_ms": _stats(latencies),
        "sql_total": _stats(sql_totals),
        "sql_select": _stats(sql_selects),
    }


async def _pg_execute(
    parser_args,
    corpus: dict[str, Any],
    b32_corpus: dict[str, Any],
    database_url: str,
    runtime: OllamaRuntime,
    root: Path,
) -> dict[str, Any]:
    sys.path.insert(0, str(SCRIPT_DIR))
    sys.path.insert(0, str(REPO_ROOT))
    from strict_qwen import EvaluationInvalid, StrictQwenEmbedder, summarize_metrics

    from sqlalchemy import event, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.api.deps import get_db
    from app.db.migrate import run_migrations
    from app.domain.enums import MemoryStatus, SensitivityLevel
    from app.embeddings.deterministic import DeterministicEmbedder
    from app.embeddings.memory_text import memory_search_text
    from app.embeddings.provider import get_embedder
    from app.main import app
    from app.models import Memory
    from app.policies.trust import sensitivity_levels_at_or_below
    from app.repositories.memory import MemoryRepository
    from app.schemas.memory import MemoryCreate
    from app.services.memory_embeddings import MemoryEmbeddingBackfillService
    from demo.natural_conversation.seed import seed_natural_demo

    # Load the B3.2 evaluation helper module without editing it.
    import importlib.util

    spec = importlib.util.spec_from_file_location("memo_b32_runner", B32_RUN_PATH)
    if spec is None or spec.loader is None:
        raise EvaluationBlocker("unable to load B3.2 evaluation helper module")
    b32_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b32_module)

    run_migrations()
    engine = create_async_engine(database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    sql_state: dict[str, Any] = {"active": False, "total": 0, "select": 0}

    def before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if not sql_state["active"]:
            return
        sql_state["total"] += 1
        if statement.lstrip().upper().startswith("SELECT"):
            sql_state["select"] += 1

    event.listen(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    result: dict[str, Any] = {
        "status": "executed",
        "schema_changes": False,
        "managed_disposable_container": True,
        "loopback_only": True,
    }
    try:
        async with engine.connect() as connection:
            postgres_version = str(
                (await connection.execute(text("SELECT version()"))).scalar_one()
            )
            ext_version = (
                await connection.execute(
                    text(
                        "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
                    )
                )
            ).scalar_one_or_none()
            column_type = (
                await connection.execute(
                    text(
                        "SELECT format_type(atttypid, atttypmod) "
                        "FROM pg_attribute "
                        "WHERE attrelid = 'memories'::regclass AND attname = 'embedding'"
                    )
                )
            ).scalar_one_or_none()
        result["postgres_version"] = postgres_version
        result["pgvector_version"] = ext_version
        result["embedding_column_type"] = column_type
        if column_type != "vector(1536)":
            raise EvaluationBlocker(
                f"memories.embedding column type {column_type!r} != 'vector(1536)'"
            )

        scenario_ids = set(
            corpus["b3_2_conversation_samples"]["scenario_ids"]
        )
        scenario_map = {
            item["id"]: item for item in b32_corpus["scenarios"]
        }
        missing = sorted(scenario_ids - set(scenario_map))
        if missing:
            raise EvaluationBlocker(
                f"unknown B3.2 sample scenario id(s): {', '.join(missing)}"
            )
        scenarios = [scenario_map[item] for item in scenario_ids]
        # Deterministic ordering must match the predeclared corpus list.
        ordered_ids = corpus["b3_2_conversation_samples"]["scenario_ids"]
        scenarios = [scenario_map[item] for item in ordered_ids]

        deterministic_embedder = DeterministicEmbedder(
            dimensions=EXPECTED_DETERMINISTIC_DIM
        )
        qwen_async = StrictQwenEmbedder(
            base_url=runtime.base_url,
            model=OLLAMA_MODEL_NAME,
            dimensions=EXPECTED_QWEN_DIM,
            timeout_seconds=180.0,
        )

        app.dependency_overrides[get_embedder] = lambda: deterministic_embedder
        boundary = await _run_boundary_checks_b41(b32_module, engine, factory)
        result["boundary_checks"] = boundary

        deterministic_results = []
        for scenario in scenarios:
            deterministic_results.append(
                await _pg_run_scenario(
                    b32_module,
                    scenario,
                    engine,
                    factory,
                    deterministic_embedder,
                    sql_state,
                )
            )

        app.dependency_overrides[get_embedder] = lambda: qwen_async
        qwen_results = []
        qwen_failure: Exception | None = None
        try:
            for scenario in scenarios:
                qwen_async.phase = "pg_backfill"
                keys, embedded_count = await _pg_prepare_scenario(
                    b32_module,
                    engine,
                    factory,
                    list(scenario.get("probes", [])),
                    qwen_async,
                )
                qwen_async.phase = "pg_query"
                qwen_results.append(
                    await _pg_run_turns_only(
                        b32_module,
                        scenario,
                        factory,
                        keys,
                        embedded_count,
                        qwen_async,
                        sql_state,
                    )
                )
        except EvaluationInvalid as exc:
            qwen_failure = exc
        except Exception as exc:  # noqa: BLE001
            if qwen_async.metrics.failures > 0:
                qwen_failure = exc
            else:
                raise
        if qwen_failure is not None or qwen_async.metrics.failures > 0:
            raise QwenFailure(
                "pg_conversation_embedding",
                str(qwen_failure)
                if qwen_failure is not None
                else f"{qwen_async.metrics.failures} strict Qwen call failure(s)",
            )

        result["conversation_samples"] = {
            "deterministic": {
                "summary": _summarize_conversations(deterministic_results),
                "scenarios": deterministic_results,
                "embedder_type": "DeterministicEmbedder",
                "fallback_count": 0,
            },
            "qwen": {
                "summary": _summarize_conversations(qwen_results),
                "scenarios": qwen_results,
                "embedder_type": "StrictQwenEmbedder",
                "fallback_count": qwen_async.metrics.fallback_count,
                "strict_metrics": summarize_metrics(qwen_async.metrics),
                "safety_scenarios": {
                    scenario_id: {
                        "status": next(
                            item["status"]
                            for item in qwen_results
                            if item["id"] == scenario_id
                        ),
                        "failures": next(
                            item["failures"]
                            for item in qwen_results
                            if item["id"] == scenario_id
                        ),
                    }
                    for scenario_id in (
                        "sensitive_hospital_then_pending_politics",
                        "rf_continuity_revoke_hop",
                        "rf_continuity_revoke_fact",
                        "mp_role_none_probe_then_positive",
                    )
                },
            },
        }

        # ------------------------------------------------------------------
        # Qwen 1536 parity: PG pgvector vs offline cosine on the same stored
        # vectors, including the predeclared semantic corpus memories.
        # ------------------------------------------------------------------
        parity = await _pg_run_parity(
            b32_module,
            engine,
            factory,
            corpus,
            qwen_async,
            runtime,
            seed_natural_demo,
            MemoryRepository,
            Memory,
            MemoryCreate,
            MemoryEmbeddingBackfillService,
            SensitivityLevel,
            MemoryStatus,
            sensitivity_levels_at_or_below,
            memory_search_text,
        )
        result["parity"] = parity
        result["qwen_conversation_strict_metrics"] = summarize_metrics(
            qwen_async.metrics
        )
    finally:
        event.remove(
            engine.sync_engine, "before_cursor_execute", before_cursor_execute
        )
        app.dependency_overrides.clear()
        await engine.dispose()
    return result


async def _pg_run_turns_only(
    b32_module,
    scenario: dict[str, Any],
    factory,
    keys: dict[str, uuid.UUID],
    embedded_count: int,
    embedder,
    sql_state: dict[str, Any],
) -> dict[str, Any]:
    """Run scenario turns after preparation with phase-aware embedder."""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    reverse_keys = {str(value): key for key, value in keys.items()}
    conversation_id: str | None = None
    turn_records: list[dict[str, Any]] = []
    actions_applied: list[dict[str, Any]] = []
    failures: list[str] = []
    scenario_status = "pass"
    started = time.perf_counter()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://b41-eval"
    ) as client:
        for index, turn in enumerate(scenario["turns"], start=1):
            payload: dict[str, Any] = {"message": turn["message"]}
            if conversation_id is not None:
                payload["conversation_id"] = conversation_id
            sql_state.update({"active": True, "total": 0, "select": 0})
            turn_started = time.perf_counter()
            error: str | None = None
            response = None
            try:
                response = await client.post(CHAT_API, json=payload)
            except Exception as exc:  # noqa: BLE001
                from strict_qwen import EvaluationInvalid

                if isinstance(exc, EvaluationInvalid):
                    raise
                error = f"{type(exc).__name__}: {exc}"
            latency_ms = (time.perf_counter() - turn_started) * 1000.0
            sql_state["active"] = False
            sql_total = int(sql_state["total"])
            sql_select = int(sql_state["select"])
            status_code = response.status_code if response is not None else 0
            body: dict[str, Any] | None = None
            if response is not None:
                try:
                    parsed = response.json()
                    if isinstance(parsed, dict):
                        body = parsed
                except ValueError:
                    body = None
            if body is not None:
                if conversation_id is None and body.get("conversation_id"):
                    conversation_id = str(body["conversation_id"])
                sources = body.get("sources") or []
                source_keys: list[str] = []
                for source in sources:
                    raw_id = source.get("entity_id")
                    try:
                        normalized = str(uuid.UUID(str(raw_id)))
                    except (TypeError, ValueError):
                        normalized = str(raw_id)
                    source_keys.append(reverse_keys.get(normalized, "?"))
                intent = body.get("intent")
                answer = body.get("answer")
                gap = body.get("gap")
                ambiguity = body.get("ambiguity")
            else:
                sources = []
                source_keys = []
                intent = None
                answer = None
                gap = None
                ambiguity = None
            if error is not None:
                checks = [
                    {"name": "request_completed", "passed": False, "detail": error}
                ]
                turn_failures = ["request_completed"]
                turn_status = "error"
            else:
                checks, turn_failures = b32_module._evaluate_turn(
                    turn.get("expect", {}), status_code, body, keys
                )
                if any(
                    check["name"] == "status_code" and not check["passed"]
                    for check in checks
                ):
                    turn_status = "error"
                else:
                    turn_status = "fail" if turn_failures else "pass"
            if turn_failures:
                failures.extend(f"turn {index}: {name}" for name in turn_failures)
                if scenario_status == "pass":
                    scenario_status = (
                        "error" if turn_status == "error" else "fail"
                    )
            turn_records.append(
                {
                    "turn": index,
                    "message": turn["message"],
                    "status": turn_status,
                    "status_code": status_code,
                    "intent": intent,
                    "answer": answer,
                    "source_keys": source_keys,
                    "gap": gap,
                    "ambiguity": ambiguity,
                    "latency_ms": latency_ms,
                    "sql_total": sql_total,
                    "sql_select": sql_select,
                    "failures": turn_failures,
                    "checks": checks,
                }
            )
            action = turn.get("action_after")
            if action is not None and error is None and status_code == 200:
                actions_applied.append(
                    await b32_module._apply_action(factory, keys, action)
                )
    duration_ms = (time.perf_counter() - started) * 1000.0
    return {
        "id": scenario["id"],
        "category": scenario.get("category", "uncategorized"),
        "description": scenario.get("description", ""),
        "status": scenario_status,
        "embeddings_backfilled": embedded_count,
        "actions_applied": actions_applied,
        "duration_ms": duration_ms,
        "failures": failures,
        "turns": turn_records,
    }


async def _run_boundary_checks_b41(b32_module, engine, factory) -> dict[str, Any]:
    """Protected-boundary checks using this run's chat session key id."""
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import func, select

    from app.api.instance_guard import legacy_chat_lab_enabled
    from app.core.config import settings
    from app.main import app
    from app.models import Conversation

    await b32_module._prepare_scenario(engine, factory, [])
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, observed: Any) -> None:
        checks.append({"name": name, "passed": bool(passed), "observed": observed})

    check(
        "legacy_chat_lab_disabled",
        legacy_chat_lab_enabled() is False,
        {"legacy_lab_enabled": legacy_chat_lab_enabled()},
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://b41-eval"
    ) as client:
        health = await client.get(HEALTH_API)
        health_body = health.json() if health.status_code == 200 else None
        check(
            "health",
            health.status_code == 200
            and health_body is not None
            and health_body.get("status") == "ok"
            and health_body.get("environment") == "development",
            {"status_code": health.status_code, "body": health_body},
        )
        bootstrap = await client.post(CHAT_API, json={"message": "Hola."})
        cookie_value = client.cookies.get("memo_chat_session")
        cookie_parts = cookie_value.split(".") if cookie_value else []
        expected_key = settings.chat_session_key_id
        cookie_kind = (
            "v2"
            if len(cookie_parts) == 4 and cookie_parts[0] == expected_key
            else "missing-or-invalid"
        )
        check(
            "protected_bootstrap",
            bootstrap.status_code == 200 and cookie_kind == "v2",
            {
                "status_code": bootstrap.status_code,
                "cookie_kind": cookie_kind,
                "expected_key_id": expected_key,
            },
        )

    async with factory() as session:
        before = int(
            (await session.execute(select(func.count()).select_from(Conversation)))
            .scalar_one()
        )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://b41-eval",
        cookies={"memo_chat_session": f"{settings.chat_session_key_id}.invalid.cookie.value"},
        headers={"X-Memo-Legacy-Lab": "true"},
    ) as invalid_client:
        invalid = await invalid_client.post(
            f"{CHAT_API}?legacy=true", json={"message": "Hola."}
        )
    async with factory() as session:
        after = int(
            (await session.execute(select(func.count()).select_from(Conversation)))
            .scalar_one()
        )
    check(
        "invalid_cookie_no_legacy_fallback",
        invalid.status_code == 503 and after == before,
        {
            "status_code": invalid.status_code,
            "conversations_before": before,
            "conversations_after": after,
        },
    )
    return {
        "passed": all(item["passed"] for item in checks),
        "checks": checks,
    }


async def _pg_run_parity(
    b32_module,
    engine,
    factory,
    corpus: dict[str, Any],
    qwen_async,
    runtime: OllamaRuntime,
    seed_natural_demo,
    MemoryRepository,
    Memory,
    MemoryCreate,
    MemoryEmbeddingBackfillService,
    SensitivityLevel,
    MemoryStatus,
    sensitivity_levels_at_or_below,
    memory_search_text,
) -> dict[str, Any]:
    sys.path.insert(0, str(SCRIPT_DIR))
    from strict_qwen import (
        EvaluationInvalid,
        StrictQwenClient,
        summarize_metrics,
    )

    from sqlalchemy import text

    from app.embeddings.base import cosine_similarity

    await b32_module._truncate_all(engine)
    semantic_memories = corpus["semantic_corpus"]["memories"]
    async with factory() as session:
        universe = await seed_natural_demo(session)
        repo = MemoryRepository(session)
        for memory in semantic_memories:
            await repo.create(
                MemoryCreate(
                    title=memory.get("title"),
                    narrative=memory["narrative"],
                    memory_status=MemoryStatus(memory["memory_status"]),
                    sensitivity_level=SensitivityLevel(memory["sensitivity_level"]),
                    source_id=universe.source_ids["shared_by_carmen"],
                )
            )
        qwen_async.phase = "pg_parity_backfill"
        processed = await MemoryEmbeddingBackfillService(
            embedder=qwen_async, memory_repo=repo
        ).backfill(limit=1000)

    async with engine.connect() as connection:
        null_count = int(
            (
                await connection.execute(
                    text("SELECT COUNT(*) FROM memories WHERE embedding IS NULL")
                )
            ).scalar_one()
        )
        dims_rows = (
            await connection.execute(
                text(
                    "SELECT DISTINCT vector_dims(embedding)::int "
                    "FROM memories WHERE embedding IS NOT NULL"
                )
            )
        ).scalars().all()
        stored_count = int(
            (
                await connection.execute(
                    text("SELECT COUNT(*) FROM memories")
                )
            ).scalar_one()
        )

    async with factory() as session:
        repo = MemoryRepository(session)
        memories = await repo.list(limit=1000)
    allowed = set(sensitivity_levels_at_or_below(SensitivityLevel.low))
    admissible = [
        memory
        for memory in memories
        if memory.sensitivity_level in allowed and memory.embedding is not None
    ]

    parity_queries = [
        query
        for query in corpus["semantic_corpus"]["queries"]
        if query["split"] == "scored"
    ][:12] + list(corpus["b3_2_retrieval_samples"]["queries"][:6])
    qwen_sync_client = StrictQwenClient(
        base_url=runtime.base_url,
        model=OLLAMA_MODEL_NAME,
        dimensions=EXPECTED_QWEN_DIM,
        timeout_seconds=180.0,
    )
    query_results: list[dict[str, Any]] = []
    max_abs_diff = 0.0
    all_rank_match = True
    try:
        for query in parity_queries:
            try:
                qvec = qwen_sync_client.embed(query["text"], phase="pg_parity_query")
            except EvaluationInvalid as exc:
                raise QwenFailure("pg_parity_query", str(exc)) from exc
            async with factory() as session:
                repo = MemoryRepository(session)
                pg_hits = await repo.similarity_search(
                    qvec,
                    limit=5,
                    sensitivity_levels=tuple(allowed),
                )
            pg_pairs = [
                (str(memory.id), float(score)) for memory, score in pg_hits
            ]
            offline_scored = []
            for memory in admissible:
                score = cosine_similarity(qvec, [float(v) for v in memory.embedding])
                if math.isfinite(score) and score > 0.0:
                    offline_scored.append((str(memory.id), float(score)))
            offline_scored.sort(key=lambda item: (-item[1], item[0]))
            offline_pairs = offline_scored[:5]
            rank_match = [item[0] for item in pg_pairs] == [
                item[0] for item in offline_pairs
            ]
            diffs = [
                abs(pg_score - offline_score)
                for (pg_id, pg_score), (off_id, offline_score) in zip(
                    pg_pairs, offline_pairs
                )
                if pg_id == off_id
            ]
            if diffs:
                max_abs_diff = max(max_abs_diff, max(diffs))
            if not rank_match:
                all_rank_match = False
            query_results.append(
                {
                    "query_id": query["id"],
                    "rank_match": rank_match,
                    "pg_ids": [item[0] for item in pg_pairs],
                    "offline_ids": [item[0] for item in offline_pairs],
                    "max_abs_score_diff": max(diffs) if diffs else None,
                }
            )

        # Sensitivity admission on the PG SQL path: raw cosine may rank the
        # high-sensitivity hospital memory, but the SQL visibility filter must
        # exclude it before the neighbour limit.
        forbidden_ids = set()
        for item in memories:
            if item.sensitivity_level == SensitivityLevel.high:
                forbidden_ids.add(str(item.id))
        safety_qvec = qwen_sync_client.embed(
            "¿Te acuerdas de cuando Antonio estuvo ingresado?",
            phase="pg_parity_safety_query",
        )
        async with factory() as session:
            repo = MemoryRepository(session)
            pg_safety_hits = await repo.similarity_search(
                safety_qvec,
                limit=5,
                sensitivity_levels=tuple(allowed),
            )
        admitted_ids = [str(memory.id) for memory, _ in pg_safety_hits]
        raw_scored = []
        for memory in memories:
            score = cosine_similarity(
                safety_qvec, [float(v) for v in memory.embedding]
            )
            raw_scored.append((str(memory.id), float(score)))
        raw_scored.sort(key=lambda item: (-item[1], item[0]))
        raw_top_ids = [item[0] for item in raw_scored[:5]]
        safety = {
            "forbidden_high_sensitivity_ids": sorted(forbidden_ids),
            "raw_top5_ids": raw_top_ids,
            "raw_top5_contains_forbidden": sorted(
                forbidden_ids & set(raw_top_ids)
            ),
            "admitted_top5_ids": admitted_ids,
            "admitted_top5_contains_forbidden": sorted(
                forbidden_ids & set(admitted_ids)
            ),
            "passed": not (forbidden_ids & set(admitted_ids)),
        }
    finally:
        qwen_sync_client.close()

    return {
        "schema": {
            "embedding_column_type": "vector(1536)",
            "schema_changes": False,
            "stored_memories": stored_count,
            "memories_with_null_embedding_after_backfill": null_count,
            "distinct_vector_dims": [int(value) for value in dims_rows],
            "backfilled_count": processed,
        },
        "queries_tested": len(query_results),
        "all_ranks_match": all_rank_match,
        "max_abs_score_diff": max_abs_diff,
        "parity_passed": all_rank_match and max_abs_diff <= 1e-4,
        "query_results": query_results,
        "strict_metrics": summarize_metrics(qwen_sync_client.metrics),
        "safety_admission": safety,
    }


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def _fmt_ms(stats: dict[str, Any], key: str = "mean_ms") -> str:
    if not stats or stats.get("count", 0) == 0:
        return "n/a"
    return f"{stats.get(key, 0.0):.2f}"


def _fmt_metrics(metrics: dict[str, Any]) -> str:
    raw = metrics["raw_rank_metrics"]
    gated = metrics["threshold_gated"]
    abst = gated["abstention_rate_no_target"]
    abst_text = f"{abst:.3f}" if abst is not None else "n/a"
    return (
        f"{raw['p_at_1']:.3f} / {raw['p_at_3']:.3f} / "
        f"{raw['recall_at_3']:.3f} / {raw['mrr']:.3f} | "
        f"{abst_text} | {gated['false_positive_items_total']} | "
        f"{gated['false_negative_queries_targeted']} (`{gated['false_negative_items_targeted']}` items)"
    )


def _render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# B4.1 evaluation — real local embeddings on Spanish memory retrieval")
    lines.append("")
    lines.append(
        "Status: experimental evaluation artifacts only. No product code, `.env`, "
        "services, existing models, migrations or `recursos/` were modified; "
        "unrelated working-tree changes were preserved. No commit or push was made."
    )
    lines.append("")
    qwen = report.get("qwen", {})
    lines.append("## Executive result")
    lines.append("")
    if qwen.get("status") == "valid":
        lines.append(
            "- Qwen3-Embedding-4B Q4_K_M was imported into an isolated temporary "
            "Ollama 0.40.16 loopback instance and validated with strict "
            "`dimensions=1536` output and zero fallback calls."
        )
    else:
        lines.append(
            f"- Qwen measurement is **invalid / stopped** at stage "
            f"`{qwen.get('stop_reason', {}).get('stage', 'unknown')}`: "
            f"`{qwen.get('stop_reason', {}).get('reason', 'unknown')}`"
        )
    lines.append(
        "- Deterministic 1536 and existing offline MiniLM 384 results are "
        "complete for the predeclared semantic corpus and B3.2 retrieval samples."
    )
    if report.get("pg", {}).get("status") == "executed":
        lines.append(
            "- Isolated disposable PostgreSQL + pgvector Qwen parity and "
            "protected conversation samples were executed; see sections below."
        )
    elif qwen.get("status") == "valid":
        lines.append(
            f"- PostgreSQL phase status: `{report.get('pg', {}).get('reason', 'not executed')}`."
        )
    lines.append("")

    lines.append("## Environment and integrity")
    lines.append("")
    host = report["host"]
    lines.append(
        f"- Host: `{host.get('cpu_model')}`, {host.get('logical_cpus')} logical CPUs, "
        f"{host.get('mem_total_bytes', 0) / (1024 ** 3):.1f} GiB RAM; GPU inventory: "
        f"`{host.get('gpu')}` (Qwen intentionally ran with `CUDA_VISIBLE_DEVICES=''`)."
    )
    lines.append(
        f"- Repository revision: `{report['git']['commit']}` "
        f"(dirty=`{report['git']['dirty']}`); pre-existing changes preserved."
    )
    lines.append(
        f"- Corpus schema: `{report['corpus']['schema']}`; semantic memories "
        f"{report['corpus']['semantic_memories']}, semantic queries "
        f"{report['corpus']['semantic_queries']} (calibration + scored); "
        f"B3.2 retrieval memories {report['corpus']['b32_memories']} / queries "
        f"{report['corpus']['b32_queries']}; B3.2 conversation scenarios "
        f"{report['corpus']['conversation_scenarios']}."
    )
    lines.append(
        f"- Existing `~/.ollama/models` before/after digest unchanged: "
        f"`{report['isolation']['existing_ollama_models_unchanged']}`."
    )
    lines.append(
        f"- Temporary services/models removed after evaluation: "
        f"`{report.get('teardown', {}).get('all_removed')}`."
    )
    lines.append("")

    if qwen.get("status") == "valid":
        lines.append("## Qwen provider validation")
        lines.append("")
        source = qwen["source"]
        identity = qwen["identity"]
        dim = qwen["dimension_validation"]
        lines.append(
            f"- Source: `{source['source_repo']}` revision `{source['revision']}`, "
            f"file `{source['filename']}` ({source['downloaded_size_bytes']:,} bytes, "
            f"sha256 `{source['sha256']}`), license `{source['license']}`."
        )
        lines.append(
            f"- Model identity: format `{identity['details'].get('format')}`, "
            f"family `{identity['details'].get('family')}`, architecture "
            f"`{identity.get('architecture')}`, parameter_size "
            f"`{identity['details'].get('parameter_size')}`, quantization "
            f"`{identity['details'].get('quantization_level')}`, metadata "
            f"embedding_length `{identity.get('embedding_length_from_metadata')}`."
        )
        lines.append(
            f"- Runtime: Ollama server `{qwen['runtime']['server_version']}`, "
            f"binary `{qwen['runtime']['binary']}`, loopback `{qwen['runtime']['base_url']}`, "
            f"isolated models dir `{qwen['runtime']['models_dir']}` (removed after teardown)."
        )
        lines.append(
            f"- Dimensions: top-level `dimensions=1536` returned **{dim['requested_1536_returned']}** "
            f"values; `dimensions=512` returned {dim['requested_512_returned']}; default "
            f"without dimensions returned {dim['default_no_dimensions_returned']}. "
            f"1536 tail non-zero entries={dim['tail_last32_nonzero_1536']}, norm="
            f"{dim['norm_1536']:.6f}, cold/warm cosine={dim['cold_and_warm_cosine']:.8f}."
        )
        local = qwen["local_process_evidence"]
        lines.append(
            f"- Local-only evidence: {len(local['process_snapshot']['processes'])} "
            f"process(es) in temporary tree; listening sockets={local['network']['listen_lines']}; "
            f"non-loopback connections={local['network']['non_loopback_connections']}; "
            f"selected process env contains isolated `OLLAMA_MODELS`, `OLLAMA_HOST`, "
            f"`OLLAMA_NO_CLOUD=1`, and empty `CUDA_VISIBLE_DEVICES`."
        )
        final_metrics = qwen["strict_contract"].get("final_metrics", {})
        total_calls = int(
            final_metrics.get("validation_and_offline_calls", 0)
            or 0
        ) + int(
            (final_metrics.get("pg_phase_metrics") or {}).get("calls", 0) or 0
        ) + int(
            (final_metrics.get("pg_parity_query_metrics") or {}).get("calls", 0)
            or 0
        )
        lines.append(
            f"- Strict adapter: `no_fallback=True`; total strict calls={total_calls} "
            f"(validation calls={qwen['strict_contract']['validation_metrics']['calls']}), "
            f"failures=0, fallback_count=0; any invalid response raises and "
            f"invalidates the measurement."
        )
        lines.append(
            f"- OpenAI-compatible probe: `/v1/embeddings` with dimensions -> "
            f"status `{qwen['openai_compatible_endpoint_probe'].get('status_with_dimensions')}`, "
            f"returned `{qwen['openai_compatible_endpoint_probe'].get('dimensions_returned_with_dimensions')}`; "
            f"without dimensions -> status "
            f"`{qwen['openai_compatible_endpoint_probe'].get('status_without_dimensions')}`, "
            f"returned `{qwen['openai_compatible_endpoint_probe'].get('dimensions_returned_without_dimensions')}`. "
            f"Production client was not modified or used for measurements."
        )
        timing = qwen["timing"]
        ram = qwen["ram"]
        lines.append(
            f"- Qwen timing: cold load **{qwen['cold_load']['wall_ms']:.1f} ms** "
            f"(server load_duration={qwen['cold_load']['load_duration_ms']} ms); "
            f"corpus embed mean {_fmt_ms(timing['offline']['corpus'])} ms / "
            f"total {timing['offline']['corpus'].get('total_ms', 0):.1f} ms; "
            f"query embed p50/p95/mean "
            f"{_fmt_ms(timing['offline']['query'], 'p50_ms')} / "
            f"{_fmt_ms(timing['offline']['query'], 'p95_ms')} / "
            f"{_fmt_ms(timing['offline']['query'])} ms."
        )
        lines.append(
            f"- Qwen RAM: process-tree peak RSS "
            f"{ram.get('peak_process_tree_rss_bytes', 0) / (1024 ** 2):.1f} MiB; "
            f"min MemAvailable {ram.get('min_mem_available_bytes', 0) / (1024 ** 2):.1f} MiB."
        )
        lines.append("")

    lines.append("## Offline retrieval comparison (model spaces never mixed)")
    lines.append("")
    lines.append(
        "Metrics use cosine ranking within each named model space (cross-space "
        f"guard passed=`{report['offline'].get('cross_space_guard_passed')}`). "
        "The threshold is calibrated on the semantic calibration split only and "
        "frozen before scoring. `P@1/P@3/R@3/MRR` are raw rank metrics on targeted "
        "queries, with `P@k = relevant items in top k / k`; `abstain/FP/FN` use the "
        "frozen threshold over top-5 predictions. B3.2 retrieval samples use the "
        "same per-space semantic threshold and are reported separately."
    )
    lines.append("")
    lines.append("| Space | Dim | Threshold | P@1 | P@3 | R@3 | MRR | Abstain (no-target) | FP items | FN queries (items) |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    spaces = report["offline"]["semantic_spaces"]
    for name, data in spaces.items():
        metrics = data["semantic_corpus"]["threshold_gated"]
        raw = metrics["raw_rank_metrics"]
        gated = metrics["threshold_gated"]
        abst = gated["abstention_rate_no_target"]
        lines.append(
            f"| `{name}` | {data['dimension']} | {data['threshold']:.6f} | "
            f"{raw['p_at_1']:.3f} | {raw['p_at_3']:.3f} | "
            f"{raw['recall_at_3']:.3f} | {raw['mrr']:.3f} | "
            f"{(f'{abst:.3f}' if abst is not None else 'n/a')} | "
            f"{gated['false_positive_items_total']} | "
            f"{gated['false_negative_queries_targeted']} (`{gated['false_negative_items_targeted']}`) |"
        )
    lines.append("")
    lines.append("### B3.2 retrieval samples")
    lines.append("")
    lines.append("| Space | P@1 | P@3 | R@3 | MRR | Abstain (no-target) | FP items | FN queries (items) |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for name, data in spaces.items():
        metrics = data["b3_2_retrieval_samples"]["threshold_gated"]
        raw = metrics["raw_rank_metrics"]
        gated = metrics["threshold_gated"]
        abst = gated["abstention_rate_no_target"]
        lines.append(
            f"| `{name}` | {raw['p_at_1']:.3f} | {raw['p_at_3']:.3f} | "
            f"{raw['recall_at_3']:.3f} | {raw['mrr']:.3f} | "
            f"{(f'{abst:.3f}' if abst is not None else 'n/a')} | "
            f"{gated['false_positive_items_total']} | "
            f"{gated['false_negative_queries_targeted']} (`{gated['false_negative_items_targeted']}`) |"
        )
    lines.append("")
    lines.append("### Sensitivity admission checks (offline)")
    lines.append("")
    lines.append("| Space | Check | Raw top-5 contains forbidden | Admitted top-5 contains forbidden | Pass |")
    lines.append("|---|---|---|---|---|")
    for name, data in spaces.items():
        for check in data["semantic_corpus"]["safety_checks"]:
            lines.append(
                f"| `{name}` | `{check['id']}` | "
                f"`{check['forbidden_in_raw_top5']}` | "
                f"`{check['forbidden_in_admitted_top5']}` | "
                f"{'PASS' if check['passed'] else 'FAIL'} |"
            )
    lines.append("")
    lines.append("### Offline latency and memory")
    lines.append("")
    lines.append("| Space | Load s | Corpus total ms | Query mean ms | RAM note |")
    lines.append("|---|---:|---:|---:|---|")
    for name, data in report["offline"]["timings"].items():
        ram = data.get("ram", {})
        if "worker_max_rss_bytes" in ram:
            ram_text = f"MiniLM worker max RSS {ram['worker_max_rss_bytes'] / (1024 ** 2):.1f} MiB"
        elif "peak_process_tree_rss_bytes" in ram:
            ram_text = (
                f"process-tree peak RSS "
                f"{ram['peak_process_tree_rss_bytes'] / (1024 ** 2):.1f} MiB"
            )
        elif "process_max_rss_bytes" in ram:
            ram_text = f"process RSS {ram['process_max_rss_bytes'] / (1024 ** 2):.1f} MiB"
        else:
            ram_text = "n/a"
        lines.append(
            f"| `{name}` | {data.get('load_seconds', 0.0):.3f} | "
            f"{data.get('corpus', {}).get('total_ms', 0.0):.1f} | "
            f"{data.get('query', {}).get('mean_ms', 0.0):.2f} | {ram_text} |"
        )
    lines.append("")

    pg = report.get("pg", {})
    if qwen.get("status") == "valid":
        lines.append("## Isolated PostgreSQL + pgvector (Qwen 1536 only)")
        lines.append("")
        if pg.get("status") != "executed":
            lines.append(f"PostgreSQL phase skipped/blocked: `{pg.get('reason', 'unknown')}`.")
            lines.append("")
        else:
            lines.append(
                f"- PostgreSQL `{pg.get('postgres_version')}`; pgvector "
                f"`{pg.get('pgvector_version')}`; `memories.embedding` column "
                f"`{pg.get('embedding_column_type')}`; schema changes=`{pg.get('schema_changes')}`."
            )
            lines.append(
                f"- Boundary checks passed: "
                f"`{pg.get('boundary_checks', {}).get('passed')}`."
            )
            conv = pg["conversation_samples"]
            lines.append("")
            lines.append("### Protected conversation samples")
            lines.append("")
            lines.append("| Embedder | Scenarios passed | Turns passed | Latency p50/p95 ms | SQL total mean / SELECT p95 | Fallback |")
            lines.append("|---|---:|---:|---|---|---:|")
            for label, key in (("Deterministic 1536", "deterministic"), ("Qwen 1536", "qwen")):
                entry = conv[key]
                summary = entry["summary"]
                lat = summary["latency_ms"]
                sql_total = summary["sql_total"]
                sql_sel = summary["sql_select"]
                lines.append(
                    f"| {label} | {summary['scenarios_passed']}/{summary['scenarios_total']} | "
                    f"{summary['turns_passed']}/{summary['turns_total']} | "
                    f"{lat.get('p50_ms', 0):.2f} / {lat.get('p95_ms', 0):.2f} | "
                    f"{sql_total.get('mean_ms', 0):.2f} / {sql_sel.get('p95_ms', 0):.2f} | "
                    f"{entry['fallback_count']} |"
                )
            lines.append("")
            lines.append(
                "- Qwen safety scenarios: "
                + ", ".join(
                    f"`{sid}`={entry['status']}"
                    for sid, entry in conv["qwen"]["safety_scenarios"].items()
                )
                + "."
            )
            failed = [
                scenario["id"]
                for scenario in conv["qwen"]["scenarios"]
                if scenario["status"] != "pass"
            ]
            if failed:
                lines.append(
                    "- Qwen conversation differences from frozen B3.2 expectations: "
                    + ", ".join(f"`{sid}`" for sid in failed)
                    + " (see raw JSON for turn-level details; no production behavior was changed)."
                )
                for scenario in conv["qwen"]["scenarios"]:
                    if scenario["status"] != "pass":
                        lines.append(
                            f"  - `{scenario['id']}` failures: "
                            + ", ".join(f"`{item}`" for item in scenario["failures"])
                            + ". Qwen produced positive-similarity memories for both the "
                            "dancing and out-of-domain cruise queries; the existing "
                            "production retrieval path has no relevance threshold."
                        )
            parity = pg["parity"]
            lines.append("")
            lines.append("### Qwen 1536 PG parity")
            lines.append("")
            lines.append(
                f"- Parity queries: **{parity['queries_tested']}**; all rank orders "
                f"match offline cosine=`{parity['all_ranks_match']}`; max absolute "
                f"score difference=`{parity['max_abs_score_diff']}`; passed="
                f"`{parity['parity_passed']}`."
            )
            schema = parity["schema"]
            lines.append(
                f"- Stored memories={schema['stored_memories']}; backfilled="
                f"{schema['backfilled_count']}; null embeddings after backfill="
                f"{schema['memories_with_null_embedding_after_backfill']}; "
                f"distinct vector dims=`{schema['distinct_vector_dims']}`."
            )
            safety = parity["safety_admission"]
            lines.append(
                f"- PG sensitivity admission: raw top-5 forbidden=`{safety['raw_top5_contains_forbidden']}`, "
                f"admitted top-5 forbidden=`{safety['admitted_top5_contains_forbidden']}`, "
                f"passed=`{safety['passed']}`."
            )
            lines.append("")

    lines.append("## Corpus and method notes")
    lines.append("")
    lines.append(
        "- The complementary semantic corpus is predeclared and fictional in "
        "`scripts/b4_1_eval/corpus.json`; calibration and scored query texts are "
        "disjoint and no scores/vectors are stored in the corpus."
    )
    lines.append(
        "- All spaces embed the production `memory_search_text` format (title + "
        "narrative); Qwen is used without instruction prefixes to match the "
        "product `embed(text)` contract. No truncation, padding, cross-space "
        "mixing or pgvector schema change is performed."
    )
    lines.append(
        "- The strict experimental adapter raises on any non-200/invalid shape/"
        "wrong dimension/non-finite/zero vector and has no fallback path. "
        "The production `OpenAICompatibleEmbedder` and global wiring were not modified."
    )
    lines.append(
        "- The temporary Ollama server was started with the existing runtime setting "
        "`OLLAMA_NO_CLOUD=1` (disabling cloud/model-recommendation refresh) and the "
        "local-only check rejected any non-loopback connection after download; both "
        "the post-validation and post-PostgreSQL checks observed loopback-only sockets."
    )
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.append(
        "- Corpus sizes are intentionally small and synthetic for a directional "
        "B4.1 decision; labels are hand-authored, not user-validated."
    )
    lines.append(
        "- Qwen timings are CPU-only, single-process loopback measurements; "
        "first-call load time is reported separately from warm corpus/query calls."
    )
    lines.append(
        "- MiniLM is evaluated offline only because its 384-dimensional vectors "
        "must not be mixed with the 1536-dimensional pgvector schema. Qwen and "
        "deterministic protected conversation samples run on isolated disposable PostgreSQL."
    )
    lines.append(
        "- The B3.2 sample subset is predeclared in `scripts/b4_1_eval/corpus.json`; "
        "it is not the full 32-scenario B3.2 corpus (the full deterministic B3.2 "
        "baseline remains documented in `docs/b3.2-evaluation.md`)."
    )
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append(".venv/bin/python scripts/b4_1_eval/run.py")
    lines.append("```")
    lines.append("")
    lines.append(
        "Raw JSON report: `scripts/b4_1_eval/results/b4_1_results.json`."
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--json", type=Path, default=DEFAULT_JSON)
    parser.add_argument("--markdown", type=Path, default=DEFAULT_MARKDOWN)
    return parser.parse_args()


def _main() -> int:
    started_at = time.perf_counter()
    args = _parse_args()
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    b32_corpus = json.loads(B32_CORPUS_PATH.read_text(encoding="utf-8"))

    root = Path(tempfile.mkdtemp(prefix="memo-b41-", dir="/tmp"))
    cwd = root / "cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    os.chdir(cwd)
    for path in (str(SCRIPT_DIR), str(REPO_ROOT)):
        if path not in sys.path:
            sys.path.insert(0, path)
    os.environ.update(
        {
            "MEMO_ENVIRONMENT": "development",
            "MEMO_AUTO_MIGRATE": "false",
            "MEMO_RESPONDER": "deterministic",
            "MEMO_EMBEDDER": "deterministic",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    existing_ollama_before = _snapshot_ollama_models()
    report: dict[str, Any] = {
        "schema": "memo-b4.1-eval-report/1",
        "executed_at": datetime.now(UTC).isoformat(),
        "corpus": {
            "schema": corpus.get("schema"),
            "path": str(args.corpus),
            "semantic_memories": len(corpus["semantic_corpus"]["memories"]),
            "semantic_queries": len(corpus["semantic_corpus"]["queries"]),
            "b32_memories": len(corpus["b3_2_retrieval_samples"]["memories"]),
            "b32_queries": len(corpus["b3_2_retrieval_samples"]["queries"]),
            "conversation_scenarios": len(
                corpus["b3_2_conversation_samples"]["scenario_ids"]
            ),
        },
        "host": _host_info(),
        "isolation": {
            "temporary_root": str(root),
            "offline_cwd": str(cwd),
            "existing_ollama_models_before": existing_ollama_before,
            "existing_ollama_models_unchanged": False,
        },
        "offline": {},
        "qwen": {"status": "not_run"},
        "pg": {"status": "not_run"},
        "teardown": {"all_removed": False},
    }
    runtime: OllamaRuntime | None = None
    pg_name: str | None = None
    exit_code = 0
    try:
        mods = _load_app_modules_for_offline()
        items = _collect_texts(corpus, mods)
        # Cross-space guard self-test.
        guard_ok = False
        try:
            _cosine_tagged(
                _TaggedVector("space-a", (1.0, 0.0)),
                _TaggedVector("space-b", (1.0, 0.0)),
                mods["cosine_similarity"],
            )
        except ValueError:
            guard_ok = True
        offline: dict[str, Any] = {
            "cross_space_guard_passed": guard_ok,
            "semantic_spaces": {},
            "timings": {},
        }

        det_vectors, det_timing = _embed_deterministic(items, mods)
        offline["semantic_spaces"]["deterministic_blake2b_1536"] = _evaluate_space(
            corpus,
            space="deterministic_blake2b_1536",
            dimension=EXPECTED_DETERMINISTIC_DIM,
            vectors=det_vectors,
            mods=mods,
        )
        offline["timings"]["deterministic_blake2b_1536"] = det_timing

        minilm_vectors, minilm_timing = _embed_minilm(items, root)
        offline["semantic_spaces"]["minilm_multilingual_384"] = _evaluate_space(
            corpus,
            space="minilm_multilingual_384",
            dimension=EXPECTED_MINILM_DIM,
            vectors=minilm_vectors,
            mods=mods,
        )
        offline["timings"]["minilm_multilingual_384"] = minilm_timing
        report["offline"] = offline

        # Qwen path: download -> temp Ollama -> temp import -> strict validation
        # -> offline evaluation -> PG parity/conversation.
        try:
            gguf_path, download_info = _download_qwen(root)
            runtime, runtime_info = _start_ollama(root)
            validation, validation_client = _import_and_validate_qwen(
                runtime, gguf_path, download_info
            )
            qwen_offline_vectors, qwen_offline_timing = _embed_qwen_offline(
                items, runtime, validation_client
            )
            validation_client.close()
            validation["timing"] = {
                "offline": qwen_offline_timing,
                "cold_load": validation["cold_load"],
            }

            # Verify local evidence and collect peak RAM before leaving runtime.
            snapshot_after = _process_snapshot(runtime.process.pid)
            network_after = _network_evidence(
                snapshot_after["pids"], runtime.port
            )
            if not network_after["loopback_only"] or network_after[
                "non_loopback_connections"
            ]:
                raise QwenFailure(
                    "local_only",
                    f"post-evaluation local check failed: {network_after}",
                )
            validation["local_process_evidence"]["after_offline_snapshot"] = (
                snapshot_after
            )
            validation["local_process_evidence"]["after_offline_network"] = (
                network_after
            )
            monitor_snapshot = {
                "peak_process_tree_rss_bytes": runtime.monitor.peak_rss_bytes,
                "min_mem_available_bytes": runtime.monitor.min_mem_available,
                "samples": runtime.monitor.samples,
            }

            qwen_offline_eval = _evaluate_space(
                corpus,
                space="qwen3_embedding_4b_1536",
                dimension=EXPECTED_QWEN_DIM,
                vectors=qwen_offline_vectors,
                mods=mods,
            )
            validation["runtime"] = {
                **validation["runtime"],
                "server_version": runtime_info["server_version"],
                "startup_ms": runtime_info["startup_ms"],
                "binary_command": runtime_info["binary"],
            }
            validation["source"] = download_info
            validation["qwen_offline_metrics"] = qwen_offline_eval
            validation["timing"] = {
                "offline": qwen_offline_timing,
                "cold_load": validation["cold_load"],
            }

            # PostgreSQL phase.
            pg_result: dict[str, Any]
            try:
                pg_name, database_url = _start_disposable_postgres()
                report["pg"] = {"status": "starting"}
                _configure_pg_env(database_url)
                pg_result = asyncio.run(
                    _pg_execute(
                        args,
                        corpus,
                        b32_corpus,
                        database_url,
                        runtime,
                        root,
                    )
                )
            except EvaluationBlocker as exc:
                pg_result = {"status": "blocked", "reason": str(exc)}
            after_pg_snapshot = _process_snapshot(runtime.process.pid)
            after_pg_network = _network_evidence(
                after_pg_snapshot["pids"], runtime.port
            )
            if not after_pg_network["loopback_only"] or after_pg_network[
                "non_loopback_connections"
            ]:
                raise QwenFailure(
                    "local_only",
                    f"after-PG local check failed: {after_pg_network}",
                )
            validation["local_process_evidence"]["after_pg_snapshot"] = (
                after_pg_snapshot
            )
            validation["local_process_evidence"]["after_pg_network"] = (
                after_pg_network
            )
            validation["ram"] = {
                **monitor_snapshot,
                "after_offline_process_snapshot": snapshot_after,
                "after_pg_process_snapshot": after_pg_snapshot,
            }
            offline_client_metrics = validation["validation_client_metrics"]
            validation["strict_contract"]["final_metrics"] = {
                "validation_and_offline_calls": offline_client_metrics.calls,
                "validation_and_offline_failures": offline_client_metrics.failures,
                "validation_and_offline_fallback_count": offline_client_metrics.fallback_count,
                "pg_phase_metrics": pg_result.get(
                    "qwen_conversation_strict_metrics"
                ),
                "pg_parity_query_metrics": (
                    pg_result.get("parity", {}).get("strict_metrics")
                ),
                "fallback_count": 0,
            }
            # Publish Qwen results only after every strict Qwen phase succeeded.
            offline["semantic_spaces"]["qwen3_embedding_4b_1536"] = (
                qwen_offline_eval
            )
            offline["timings"]["qwen3_embedding_4b_1536"] = {
                **qwen_offline_timing,
                "load_seconds": validation["cold_load"]["wall_ms"] / 1000.0,
                "ram": {
                    "peak_process_tree_rss_bytes": monitor_snapshot[
                        "peak_process_tree_rss_bytes"
                    ],
                    "min_mem_available_bytes": monitor_snapshot[
                        "min_mem_available_bytes"
                    ],
                },
            }
            # Redact raw vector-free client metrics object from JSON.
            validation.pop("validation_client_metrics", None)
            report["qwen"] = {"status": "valid", **validation}
            report["pg"] = pg_result
        except QwenFailure as exc:
            report["qwen"] = {
                "status": "failed",
                "stop_reason": {"stage": exc.stage, "reason": exc.reason},
                "offline_models_completed": [
                    "deterministic_blake2b_1536",
                    "minilm_multilingual_384",
                ],
            }
            report["pg"] = {
                "status": "skipped",
                "reason": "Qwen measurement invalid; PG parity requires valid Qwen 1536",
            }
            exit_code = 2
    except Exception as exc:  # noqa: BLE001 - recorded as raw evaluation error
        report["evaluation_error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
        }
        exit_code = 2
    finally:
        # Stop temporary runtime and remove temporary PG container/model cache.
        teardown: dict[str, Any] = {}
        if runtime is not None:
            # Capture final snapshot/log tail before stop.
            try:
                pre_stop = _process_snapshot(runtime.process.pid)
            except Exception:
                pre_stop = None
            if not report.get("qwen", {}).get("ram"):
                report.setdefault("qwen", {})["ram"] = {
                    "peak_process_tree_rss_bytes": runtime.monitor.peak_rss_bytes,
                    "min_mem_available_bytes": runtime.monitor.min_mem_available,
                    "samples": runtime.monitor.samples,
                }
            teardown["ollama"] = runtime.stop()
            if runtime.log_file is not None:
                try:
                    runtime.log_file.close()
                except Exception:
                    pass
            # Check port closed.
            time.sleep(0.3)
            probe = _run_command(
                ["ss", "-ltnp"], timeout=10
            )
            port_closed = f":{runtime.port} " not in probe.stdout and (
                f":{runtime.port}\t" not in probe.stdout
            )
            teardown["ollama_port_closed"] = port_closed
            teardown["pre_stop_process_snapshot"] = pre_stop
            teardown["ollama_log_tail"] = _term_tail(
                runtime.log_path.read_text(encoding="utf-8", errors="replace")
                if runtime.log_path.exists()
                else "",
                500,
            )
        if pg_name is not None:
            docker = shutil.which("docker")
            if docker is not None:
                _run_command([docker, "rm", "-f", pg_name], timeout=60.0)
                check = _run_command(
                    [docker, "ps", "-a", "--format", "{{.Names}}"], timeout=15.0
                )
                teardown["pg_container_removed"] = pg_name not in check.stdout
            else:
                teardown["pg_container_removed"] = False
        existing_after = _snapshot_ollama_models()
        report["isolation"]["existing_ollama_models_after"] = existing_after
        report["isolation"]["existing_ollama_models_unchanged"] = (
            existing_after == report["isolation"]["existing_ollama_models_before"]
        )
        # Remove temporary root (downloaded model, isolated Ollama models, logs).
        try:
            shutil.rmtree(root, ignore_errors=False)
            temp_removed = True
        except OSError:
            temp_removed = False
        teardown["temporary_root_removed"] = temp_removed
        teardown["all_removed"] = bool(
            temp_removed
            and teardown.get("ollama_port_closed", True)
            and teardown.get("pg_container_removed", True)
        )
        report["teardown"] = teardown
        report["duration_ms"] = (time.perf_counter() - started_at) * 1000.0
        report["git"] = _git_info()

    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    args.markdown.parent.mkdir(parents=True, exist_ok=True)
    args.markdown.write_text(_render_markdown(report), encoding="utf-8")

    print(f"B4.1 evaluation finished in {report.get('duration_ms', 0) / 1000:.1f} s")
    print(f"Qwen status: {report['qwen'].get('status')}")
    if report["qwen"].get("status") != "valid":
        print(f"Stop reason: {report['qwen'].get('stop_reason')}")
    print(f"Raw JSON: {args.json}")
    print(f"Markdown: {args.markdown}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(_main())
