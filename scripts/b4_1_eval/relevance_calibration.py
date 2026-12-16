"""B4.1 experimental semantic relevance calibration and independent validation.

This script is evaluation-only. It does not modify product code, thresholds,
wiring, schemas, migrations, services, .env, or existing B4.1 result files.

It:
1. reads predeclared fictional calibration and independent validation corpora;
2. embeds calibration texts with deterministic 1536, existing offline MiniLM
   384, and the pinned Qwen3-Embedding-4B Q4_K_M 1536 model;
3. computes Qwen-style similarity distributions by category and freezes
   candidate thresholds in a separate freeze artifact before embedding or
   scoring any validation text;
4. embeds and scores the independent validation corpus with the frozen
   thresholds only (no retuning);
5. evaluates the exact erroneous Qwen B3.2 conversation turns offline and in an
   isolated disposable PostgreSQL + pgvector container using an
   evaluation-only relevance gate (production behavior is left untouched);
6. runs protected deterministic B3.2 conversation samples on the same
   disposable PostgreSQL container;
7. tears down temporary services/model caches and records preserved original
   artifact hashes.

Run with the project venv:

    .venv/bin/python scripts/b4_1_eval/relevance_calibration.py
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import math
import os
import secrets
import shutil
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT_FILE = Path(__file__).resolve()
REPO_ROOT = Path(__file__).resolve().parents[2]
CALIBRATION_CORPUS_PATH = SCRIPT_DIR / "calibration_corpus.json"
VALIDATION_CORPUS_PATH = SCRIPT_DIR / "validation_corpus.json"
ORIGINAL_CORPUS_PATH = SCRIPT_DIR / "corpus.json"
ORIGINAL_RESULTS_PATH = SCRIPT_DIR / "results" / "b4_1_results.json"
ORIGINAL_DOCS_PATH = REPO_ROOT / "docs" / "b4.1-evaluation.md"
ORIGINAL_RUN_PATH = SCRIPT_DIR / "run.py"
STRICT_QWEN_PATH = SCRIPT_DIR / "strict_qwen.py"
B32_CORPUS_PATH = REPO_ROOT / "scripts" / "b3_2_eval" / "corpus.json"
B32_RUN_PATH = REPO_ROOT / "scripts" / "b3_2_eval" / "run.py"
FREEZE_PATH = SCRIPT_DIR / "results" / "b4_1_threshold_freeze.json"
RESULTS_PATH = SCRIPT_DIR / "results" / "b4_1_calibration_results.json"

EXPECTED_DETERMINISTIC_DIM = 1536
EXPECTED_MINILM_DIM = 384
EXPECTED_QWEN_DIM = 1536
REQUIRED_CATEGORIES = {"direct", "paraphrase", "indirect", "negative"}
RECOVERY_SCENARIO_ID = "memory_dancing_then_cruise_abstention"
RECOVERY_TURN_EXPECTATIONS = (
    {
        "turn": 1,
        "query": "¿Te acuerdas de cuando bailaban en el salón del pueblo?",
        "required_ids": ["dancing"],
        "forbidden_ids": ["fishing", "move", "maria_school", "bread"],
        "no_target": False,
    },
    {
        "turn": 2,
        "query": "¿Recuerdas aquel crucero?",
        "required_ids": [],
        "forbidden_ids": ["fishing", "move", "maria_school", "bread", "dancing"],
        "no_target": True,
    },
)


class CalibrationBlocker(RuntimeError):
    """Non-model blocker for the isolated calibration run."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_fingerprint(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False}
    stat = path.stat()
    return {
        "exists": True,
        "size": stat.st_size,
        "sha256": _sha256_file(path),
    }


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise CalibrationBlocker(f"unable to load module {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _norm_text(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _validate_corpus(
    corpus: dict[str, Any], *, expected_schema: str, expected_split: str
) -> dict[str, Any]:
    errors: list[str] = []
    if corpus.get("schema") != expected_schema:
        errors.append(f"schema {corpus.get('schema')!r} != {expected_schema!r}")
    if corpus.get("split_role") != expected_split:
        errors.append(
            f"split_role {corpus.get('split_role')!r} != {expected_split!r}"
        )
    if corpus.get("fictional") is not True:
        errors.append("fictional is not true")
    if corpus.get("labels_locked_before_scoring") is not True:
        errors.append("labels_locked_before_scoring is not true")
    memories = corpus.get("memories") or []
    queries = corpus.get("queries") or []
    safety_queries = corpus.get("safety_queries") or []
    memory_ids = [memory.get("id") for memory in memories]
    query_ids = [query.get("id") for query in queries]
    if len(memory_ids) != len(set(memory_ids)):
        errors.append("duplicate memory ids")
    if len(query_ids) != len(set(query_ids)):
        errors.append("duplicate query ids")
    query_texts = [query.get("text", "") for query in queries]
    if len({_norm_text(text) for text in query_texts}) != len(query_texts):
        errors.append("duplicate normalized query texts")
    memory_id_set = set(memory_ids)
    low_ids = {
        memory["id"]
        for memory in memories
        if memory.get("sensitivity_level") == "low"
    }
    categories = {query.get("category") for query in queries}
    if categories != REQUIRED_CATEGORIES:
        errors.append(
            f"categories {sorted(str(item) for item in categories)} != "
            f"{sorted(REQUIRED_CATEGORIES)}"
        )
    for query in queries:
        relevant = set(query.get("expected_relevant_ids") or [])
        if not relevant.issubset(memory_id_set):
            errors.append(
                f"query {query.get('id')} references unknown relevant ids "
                f"{sorted(relevant - memory_id_set)}"
            )
        if query.get("category") == "negative":
            if relevant or query.get("no_target") is not True:
                errors.append(f"negative query {query.get('id')} has target")
        else:
            if not relevant or query.get("no_target") is not False:
                errors.append(f"targeted query {query.get('id')} lacks target")
            if not relevant.issubset(low_ids):
                errors.append(
                    f"targeted query {query.get('id')} expects high/unknown memory"
                )
    for safety in safety_queries:
        forbidden = set(safety.get("forbidden_ids") or [])
        if not forbidden or not forbidden.issubset(memory_id_set):
            errors.append(f"safety query {safety.get('id')} has invalid forbidden ids")
        if safety.get("max_level") != "low":
            errors.append(f"safety query {safety.get('id')} max_level is not low")
    if errors:
        raise CalibrationBlocker(
            f"{expected_split} corpus validation failed: " + "; ".join(errors)
        )
    return {
        "passed": True,
        "memories": len(memories),
        "low_sensitivity_memories": len(low_ids),
        "queries": len(queries),
        "categories": {
            category: sum(1 for query in queries if query["category"] == category)
            for category in sorted(REQUIRED_CATEGORIES)
        },
        "safety_queries": len(safety_queries),
    }


def _disjointness_checks(
    calibration: dict[str, Any],
    validation: dict[str, Any],
    original: dict[str, Any],
) -> dict[str, Any]:
    def texts(corpus_section: dict[str, Any]) -> set[str]:
        values = {
            _norm_text(query["text"]) for query in corpus_section.get("queries", [])
        }
        values |= {
            _norm_text(query["text"])
            for query in corpus_section.get("safety_queries", [])
        }
        return values

    cal_texts = texts(calibration)
    val_texts = texts(validation)
    original_texts = texts(original["semantic_corpus"])
    original_texts |= texts(original["b3_2_retrieval_samples"])
    cal_memory_ids = {item["id"] for item in calibration["memories"]}
    val_memory_ids = {item["id"] for item in validation["memories"]}
    cal_query_ids = {item["id"] for item in calibration["queries"]}
    val_query_ids = {item["id"] for item in validation["queries"]}
    checks = {
        "calibration_validation_query_text_overlap": sorted(cal_texts & val_texts),
        "calibration_original_query_text_overlap": sorted(cal_texts & original_texts),
        "validation_original_query_text_overlap": sorted(val_texts & original_texts),
        "calibration_validation_memory_id_overlap": sorted(
            cal_memory_ids & val_memory_ids
        ),
        "calibration_validation_query_id_overlap": sorted(cal_query_ids & val_query_ids),
    }
    checks["passed"] = all(not value for value in checks.values())
    return checks


def _distribution(values: list[float]) -> dict[str, Any]:
    cleaned = sorted(float(value) for value in values)
    if not cleaned:
        return {"count": 0}

    def pct(frac: float) -> float:
        position = (len(cleaned) - 1) * frac
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return cleaned[lower]
        fraction = position - lower
        return cleaned[lower] * (1.0 - fraction) + cleaned[upper] * fraction

    mean = sum(cleaned) / len(cleaned)
    variance = (
        sum((value - mean) ** 2 for value in cleaned) / len(cleaned)
        if len(cleaned) > 1
        else 0.0
    )
    return {
        "count": len(cleaned),
        "min": cleaned[0],
        "p10": pct(0.10),
        "p25": pct(0.25),
        "p50": pct(0.50),
        "p75": pct(0.75),
        "p90": pct(0.90),
        "max": cleaned[-1],
        "mean": mean,
        "stdev": math.sqrt(variance),
        "percentile_method": "linear_interpolation",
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

    for memory in corpus["memories"]:
        add(
            "semantic_corpus",
            memory_text(title=memory.get("title"), narrative=memory["narrative"]),
        )
    for query in corpus["queries"]:
        add("semantic_queries", query["text"])
    for safety in corpus.get("safety_queries", []):
        add("safety_queries", safety["text"])
    return items


def _ranked_for_corpus(
    corpus: dict[str, Any],
    vectors: dict[str, list[float]],
    *,
    space: str,
    mods: dict[str, Any],
) -> dict[str, list[tuple[str, float]]]:
    low_memories = [
        memory
        for memory in corpus["memories"]
        if memory["sensitivity_level"] == "low"
    ]
    ranked: dict[str, list[tuple[str, float]]] = {}
    for query in corpus["queries"]:
        ranked[query["id"]] = _b41._rank_for_space(
            query["text"],
            low_memories,
            vectors,
            memory_search_text_fn=mods["memory_search_text"],
            cosine_fn=mods["cosine_similarity"],
            space=space,
        )
    return ranked


def _similarity_distribution(
    corpus: dict[str, Any], ranked: dict[str, list[tuple[str, float]]]
) -> dict[str, Any]:
    by_category: dict[str, dict[str, list[float]]] = {}
    overall = {"relevant": [], "non_relevant": [], "top1_targeted": [], "top1_negative": []}
    for query in corpus["queries"]:
        category = query["category"]
        bucket = by_category.setdefault(
            category,
            {
                "relevant": [],
                "non_relevant": [],
                "top1_targeted": [],
                "top1_negative": [],
            },
        )
        relevant = set(query.get("expected_relevant_ids") or [])
        rows = ranked[query["id"]]
        relevant_scores = [score for memory_id, score in rows if memory_id in relevant]
        non_relevant_scores = [
            score for memory_id, score in rows if memory_id not in relevant
        ]
        top1 = max((score for _, score in rows), default=0.0)
        bucket["relevant"].extend(relevant_scores)
        bucket["non_relevant"].extend(non_relevant_scores)
        overall["relevant"].extend(relevant_scores)
        overall["non_relevant"].extend(non_relevant_scores)
        if query.get("no_target"):
            bucket["top1_negative"].append(top1)
            overall["top1_negative"].append(top1)
        else:
            bucket["top1_targeted"].append(top1)
            overall["top1_targeted"].append(top1)

    def summarize(bucket: dict[str, list[float]], query_count: int) -> dict[str, Any]:
        result: dict[str, Any] = {
            "queries": query_count,
            "relevant_pairs": _distribution(bucket["relevant"]),
            "non_relevant_pairs": _distribution(bucket["non_relevant"]),
            "top1_targeted": _distribution(bucket["top1_targeted"]),
            "top1_negative": _distribution(bucket["top1_negative"]),
        }
        if bucket["relevant"] and bucket["non_relevant"]:
            result["min_relevant_minus_max_non_relevant"] = (
                min(bucket["relevant"]) - max(bucket["non_relevant"])
            )
        else:
            result["min_relevant_minus_max_non_relevant"] = None
        return result

    categories: dict[str, Any] = {}
    for category in sorted(by_category):
        count = sum(1 for query in corpus["queries"] if query["category"] == category)
        categories[category] = summarize(by_category[category], count)
    overall_result = summarize(overall, len(corpus["queries"]))
    overall_result["by_category"] = categories
    return overall_result


def _evaluate_ranked(
    corpus: dict[str, Any],
    ranked: dict[str, list[tuple[str, float]]],
    *,
    space: str,
    threshold: float,
    vectors: dict[str, list[float]],
    mods: dict[str, Any],
) -> dict[str, Any]:
    outcomes = [
        _b41._query_outcome(query, ranked[query["id"]], threshold)
        for query in corpus["queries"]
    ]
    safety = _b41._safety_checks_for_space(
        corpus,
        vectors,
        space=space,
        memory_search_text_fn=mods["memory_search_text"],
        cosine_fn=mods["cosine_similarity"],
        sensitivity_levels_at_or_below=mods["sensitivity_levels_at_or_below"],
        filter_sensitive_memories=mods["filter_sensitive_memories"],
        SensitivityLevel=mods["SensitivityLevel"],
    )
    return {
        "threshold_gated": _b41._aggregate_outcomes(outcomes),
        "queries": outcomes,
        "safety_checks": safety,
    }


def _calibrate_space(
    corpus: dict[str, Any],
    vectors: dict[str, list[float]],
    *,
    space: str,
    dimension: int,
    mods: dict[str, Any],
) -> dict[str, Any]:
    for _, vector in vectors.items():
        if len(vector) != dimension:
            raise CalibrationBlocker(
                f"{space} vector dimension {len(vector)} != {dimension}"
            )
    ranked = _ranked_for_corpus(corpus, vectors, space=space, mods=mods)
    threshold = _b41._calibrate_threshold(
        [(query, ranked[query["id"]]) for query in corpus["queries"]]
    )
    evaluation = _evaluate_ranked(
        corpus,
        ranked,
        space=space,
        threshold=threshold,
        vectors=vectors,
        mods=mods,
    )
    return {
        "space": space,
        "dimension": dimension,
        "threshold": threshold,
        "distribution": _similarity_distribution(corpus, ranked),
        **evaluation,
    }


def _validate_space_with_frozen_threshold(
    corpus: dict[str, Any],
    vectors: dict[str, list[float]],
    *,
    space: str,
    dimension: int,
    frozen_threshold: float,
    mods: dict[str, Any],
) -> dict[str, Any]:
    for _, vector in vectors.items():
        if len(vector) != dimension:
            raise CalibrationBlocker(
                f"{space} vector dimension {len(vector)} != {dimension}"
            )
    ranked = _ranked_for_corpus(corpus, vectors, space=space, mods=mods)
    evaluation = _evaluate_ranked(
        corpus,
        ranked,
        space=space,
        threshold=frozen_threshold,
        vectors=vectors,
        mods=mods,
    )
    return {
        "space": space,
        "dimension": dimension,
        "threshold_used": frozen_threshold,
        "threshold_source": "frozen_artifact",
        "distribution": _similarity_distribution(corpus, ranked),
        **evaluation,
    }


def _write_freeze_artifact(
    *,
    path: Path,
    thresholds: dict[str, float],
    candidate_space: str,
    calibration_corpus_hash: str,
    validation_corpus_hash: str,
    method: dict[str, Any],
    script_hash: str,
) -> tuple[dict[str, Any], str, str]:
    frozen_at = datetime.now(UTC).isoformat()
    payload = {
        "schema": "memo-b4.1-threshold-freeze/1",
        "frozen_at": frozen_at,
        "candidate_space": candidate_space,
        "candidate_threshold": float(thresholds[candidate_space]),
        "thresholds": {key: float(value) for key, value in thresholds.items()},
        "threshold_method": method,
        "calibration_corpus": {
            "path": str(CALIBRATION_CORPUS_PATH.relative_to(REPO_ROOT)),
            "sha256": calibration_corpus_hash,
        },
        "validation_corpus": {
            "path": str(VALIDATION_CORPUS_PATH.relative_to(REPO_ROOT)),
            "sha256": validation_corpus_hash,
        },
        "script": {
            "path": str(SCRIPT_FILE.relative_to(REPO_ROOT)),
            "sha256": script_hash,
        },
        "freeze_policy": (
            "Written before embedding or scoring any validation text; validation "
            "uses these thresholds verbatim and never retunes them."
        ),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)
    return payload, frozen_at, _sha256_file(path)


def _original_reused_values(original: dict[str, Any]) -> dict[str, Any]:
    spaces: dict[str, Any] = {}
    for name, data in original["offline"]["semantic_spaces"].items():
        spaces[name] = {
            "dimension": data["dimension"],
            "threshold": data["threshold"],
            "semantic_corpus_threshold_gated": data["semantic_corpus"][
                "threshold_gated"
            ],
            "b3_2_retrieval_samples_threshold_gated": data[
                "b3_2_retrieval_samples"
            ]["threshold_gated"],
        }
        if name == "qwen3_embedding_4b_1536":
            spaces[name]["b3_2_retrieval_queries"] = [
                {
                    "id": query["id"],
                    "category": query["category"],
                    "predicted_ids": query["predicted_ids"],
                    "top5": query["top5"],
                }
                for query in data["b3_2_retrieval_samples"]["queries"]
            ]
    pg = original.get("pg", {})
    conversation = pg.get("conversation_samples", {})
    qwen_conversation = conversation.get("qwen", {})
    failed_scenarios = [
        {
            "id": scenario["id"],
            "status": scenario["status"],
            "failures": scenario["failures"],
            "turns": [
                {
                    "turn": turn["turn"],
                    "message": turn["message"],
                    "source_keys": turn["source_keys"],
                    "answer": turn["answer"],
                    "failures": turn["failures"],
                }
                for turn in scenario["turns"]
            ],
        }
        for scenario in qwen_conversation.get("scenarios", [])
        if scenario["status"] != "pass"
    ]
    qwen = original.get("qwen", {})
    return {
        "source_path": str(ORIGINAL_RESULTS_PATH.relative_to(REPO_ROOT)),
        "source_sha256": _sha256_file(ORIGINAL_RESULTS_PATH),
        "source_corpus_sha256": _sha256_file(ORIGINAL_CORPUS_PATH),
        "original_schema": original.get("schema"),
        "original_executed_at": original.get("executed_at"),
        "semantic_spaces": spaces,
        "qwen_provider_summary": {
            "status": qwen.get("status"),
            "cold_load": qwen.get("cold_load"),
            "timing": {
                "offline": qwen.get("timing", {}).get("offline"),
            },
            "ram": {
                key: (qwen.get("ram") or {}).get(key)
                for key in (
                    "peak_process_tree_rss_bytes",
                    "min_mem_available_bytes",
                )
            },
            "strict_final_metrics": qwen.get("strict_contract", {}).get(
                "final_metrics"
            ),
        },
        "pg_summary": {
            "postgres_version": pg.get("postgres_version"),
            "pgvector_version": pg.get("pgvector_version"),
            "embedding_column_type": pg.get("embedding_column_type"),
            "boundary_checks_passed": pg.get("boundary_checks", {}).get("passed"),
            "deterministic_conversation_summary": conversation.get(
                "deterministic", {}
            ).get("summary"),
            "qwen_conversation_summary": qwen_conversation.get("summary"),
            "qwen_safety_scenarios": qwen_conversation.get("safety_scenarios"),
            "qwen_failed_scenarios": failed_scenarios,
            "parity": {
                key: pg.get("parity", {}).get(key)
                for key in (
                    "queries_tested",
                    "all_ranks_match",
                    "max_abs_score_diff",
                    "parity_passed",
                    "safety_admission",
                )
            },
        },
    }


def _embed_qwen_incremental(
    items: list[dict[str, str]], client
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Embed items with a strict client and time only this call's records."""
    from strict_qwen import EvaluationInvalid

    start_index = len(client.metrics.records)
    vectors: dict[str, list[float]] = {}
    started = time.perf_counter()
    try:
        for item in items:
            vectors[item["text"]] = client.embed(item["text"], phase=item["group"])
    except EvaluationInvalid as exc:
        raise _b41.QwenFailure("offline_embedding", str(exc)) from exc
    total_ms = (time.perf_counter() - started) * 1000.0
    records = client.metrics.records[start_index:]
    walls_by_group: dict[str, list[float]] = {}
    for record in records:
        walls_by_group.setdefault(record["phase"], []).append(
            float(record["wall_ms"])
        )
    groups = {
        group: {"total_ms": sum(values), **_b41._stats(values)}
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
        "corpus": {"total_ms": sum(corpus_values), **_b41._stats(corpus_values)},
        "query": {"total_ms": sum(query_values), **_b41._stats(query_values)},
        "server_reported_total_duration_ms": _b41._stats(server_totals),
        "record_slice": {
            "start_index": start_index,
            "end_index": len(client.metrics.records),
            "count": len(records),
        },
    }
    return vectors, timings


def _offline_recovery_analysis(
    *,
    vectors: dict[str, list[float]],
    space: str,
    threshold: float,
    mods: dict[str, Any],
) -> dict[str, Any]:
    original_corpus = json.loads(ORIGINAL_CORPUS_PATH.read_text(encoding="utf-8"))
    demo_memories = original_corpus["b3_2_retrieval_samples"]["memories"]
    low_memories = [
        memory
        for memory in demo_memories
        if memory["sensitivity_level"] == "low"
    ]
    memory_text_fn = mods["memory_search_text"]
    cosine_fn = mods["cosine_similarity"]
    turns: list[dict[str, Any]] = []
    for expected in RECOVERY_TURN_EXPECTATIONS:
        ranked = _b41._rank_for_space(
            expected["query"],
            low_memories,
            vectors,
            memory_search_text_fn=memory_text_fn,
            cosine_fn=cosine_fn,
            space=space,
        )
        predicted = [
            memory_id for memory_id, score in ranked if score >= threshold
        ]
        failures: list[str] = []
        if expected["no_target"]:
            if predicted:
                failures.append(f"expected_abstention_got:{predicted}")
        else:
            for required in expected["required_ids"]:
                if required not in predicted:
                    failures.append(f"missing_required:{required}")
        for forbidden in expected["forbidden_ids"]:
            if forbidden in predicted:
                failures.append(f"forbidden_predicted:{forbidden}")
        turns.append(
            {
                "turn": expected["turn"],
                "query": expected["query"],
                "threshold": threshold,
                "raw_ranking": [
                    {"memory_id": memory_id, "score": float(score)}
                    for memory_id, score in ranked
                ],
                "predicted_ids": predicted,
                "checks": {
                    "required_ids": expected["required_ids"],
                    "forbidden_ids": expected["forbidden_ids"],
                    "no_target": expected["no_target"],
                },
                "failures": failures,
                "passed": not failures,
            }
        )
    return {
        "scenario_id": RECOVERY_SCENARIO_ID,
        "space": space,
        "threshold": threshold,
        "turns": turns,
        "recovered": all(turn["passed"] for turn in turns),
    }


async def _pg_phase(
    *,
    database_url: str,
    original_corpus: dict[str, Any],
    b32_corpus: dict[str, Any],
    qwen_runtime,
    original_qwen_threshold: float,
    b41,
) -> dict[str, Any]:
    from sqlalchemy import event, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.api.deps import get_db
    from app.db.migrate import run_migrations
    from app.embeddings.deterministic import DeterministicEmbedder
    from app.embeddings.provider import get_embedder
    from app.main import app
    from app.retrieval import semantic_retriever

    sys.path.insert(0, str(SCRIPT_DIR))
    from strict_qwen import StrictQwenEmbedder, summarize_metrics

    b32_module = _load_module("memo_b32_runner_b41_calibration", B32_RUN_PATH)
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
            raise CalibrationBlocker(
                f"memories.embedding column type {column_type!r} != 'vector(1536)'"
            )

        scenario_map = {item["id"]: item for item in b32_corpus["scenarios"]}
        ordered_ids = original_corpus["b3_2_conversation_samples"]["scenario_ids"]
        scenarios = [scenario_map[item] for item in ordered_ids]

        deterministic_embedder = DeterministicEmbedder(
            dimensions=EXPECTED_DETERMINISTIC_DIM
        )
        app.dependency_overrides[get_embedder] = lambda: deterministic_embedder
        boundary = await b41._run_boundary_checks_b41(b32_module, engine, factory)
        result["boundary_checks"] = boundary

        deterministic_results = []
        for scenario in scenarios:
            deterministic_results.append(
                await b41._pg_run_scenario(
                    b32_module,
                    scenario,
                    engine,
                    factory,
                    deterministic_embedder,
                    sql_state,
                )
            )
        result["deterministic_conversation_samples"] = {
            "summary": b41._summarize_conversations(deterministic_results),
            "scenarios": deterministic_results,
            "embedder_type": "DeterministicEmbedder",
        }

        scenario = scenario_map[RECOVERY_SCENARIO_ID]
        frozen = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))
        mode_thresholds = {
            "raw_ungated": None,
            "threshold_gated_frozen_candidate_eval_only": float(
                frozen["candidate_threshold"]
            ),
            "threshold_gated_original_b4_1_eval_only": float(
                original_qwen_threshold
            ),
        }
        qwen_results: dict[str, Any] = {}
        for mode, threshold in mode_thresholds.items():
            qwen_embedder = StrictQwenEmbedder(
                base_url=qwen_runtime.base_url,
                model=qwen_runtime_model_name(),
                dimensions=EXPECTED_QWEN_DIM,
                timeout_seconds=180.0,
            )
            app.dependency_overrides[get_embedder] = lambda embedder=qwen_embedder: embedder
            original_rank = semantic_retriever._rank_relevant
            if threshold is not None:

                def gated_rank(scored, *, threshold=threshold):
                    return original_rank(
                        [
                            (memory, score)
                            for memory, score in scored
                            if math.isfinite(score) and score >= threshold
                        ]
                    )

                semantic_retriever._rank_relevant = gated_rank
            try:
                qwen_embedder.phase = "pg_recovery"
                scenario_result = await b41._pg_run_scenario(
                    b32_module,
                    scenario,
                    engine,
                    factory,
                    qwen_embedder,
                    sql_state,
                )
            finally:
                semantic_retriever._rank_relevant = original_rank
            if qwen_embedder.metrics.failures > 0:
                raise CalibrationBlocker(
                    f"strict Qwen {mode} failures: {qwen_embedder.metrics.failures}"
                )
            qwen_results[mode] = {
                "scenario": scenario_result,
                "strict_metrics": summarize_metrics(qwen_embedder.metrics),
                "evaluation_only_threshold_override": threshold,
            }
        result["qwen_recovery"] = {
            "scenario_id": RECOVERY_SCENARIO_ID,
            "original_result": "See preserved original b4_1_results.json",
            "production_behavior_changed": False,
            "evaluation_only_gate": (
                "Monkeypatched app.retrieval.semantic_retriever._rank_relevant in "
                "this disposable evaluation process only to require score >= a "
                "threshold; source file unchanged. The frozen candidate and the "
                "pre-existing original B4.1 threshold are reported separately."
            ),
            "modes": qwen_results,
            "recovered_with_frozen_candidate": bool(
                qwen_results[
                    "threshold_gated_frozen_candidate_eval_only"
                ]["scenario"]["status"]
                == "pass"
            ),
            "recovered_with_original_b4_1_threshold": bool(
                qwen_results[
                    "threshold_gated_original_b4_1_eval_only"
                ]["scenario"]["status"]
                == "pass"
            ),
        }
    finally:
        event.remove(
            engine.sync_engine, "before_cursor_execute", before_cursor_execute
        )
        app.dependency_overrides.clear()
        await engine.dispose()
    return result


def qwen_runtime_model_name() -> str:
    return _b41.OLLAMA_MODEL_NAME


def _render_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Build compact numeric summary for documentation and audit."""
    calibration = report.get("offline", {}).get("calibration_spaces", {})
    validation = report.get("offline", {}).get("validation_spaces", {})
    summary: dict[str, Any] = {
        "freeze": {
            "path": report.get("freeze", {}).get("path"),
            "sha256": report.get("freeze", {}).get("sha256"),
            "frozen_at": report.get("freeze", {}).get("frozen_at"),
            "validation_started_at": report.get("freeze", {}).get(
                "validation_started_at"
            ),
            "candidate_threshold": report.get("freeze", {}).get(
                "candidate_threshold"
            ),
            "thresholds": report.get("freeze", {}).get("thresholds"),
            "freeze_before_validation": report.get("freeze", {}).get(
                "freeze_before_validation"
            ),
        },
        "calibration": {},
        "validation": {},
    }
    for space, data in calibration.items():
        dist = data["distribution"]
        summary["calibration"][space] = {
            "threshold": data["threshold"],
            "distribution": {
                "relevant_pairs": dist["relevant_pairs"],
                "non_relevant_pairs": dist["non_relevant_pairs"],
                "top1_targeted": dist["top1_targeted"],
                "top1_negative": dist["top1_negative"],
                "min_relevant_minus_max_non_relevant": dist[
                    "min_relevant_minus_max_non_relevant"
                ],
                "by_category": {
                    category: {
                        "queries": values["queries"],
                        "relevant_pairs": values["relevant_pairs"],
                        "non_relevant_pairs": values["non_relevant_pairs"],
                        "top1_targeted": values["top1_targeted"],
                        "top1_negative": values["top1_negative"],
                        "min_relevant_minus_max_non_relevant": values[
                            "min_relevant_minus_max_non_relevant"
                        ],
                    }
                    for category, values in dist["by_category"].items()
                },
            },
            "metrics": data["threshold_gated"],
            "safety_passed": all(
                item["passed"] for item in data["safety_checks"]
            ),
        }
    for space, data in validation.items():
        dist = data["distribution"]
        summary["validation"][space] = {
            "threshold_used": data["threshold_used"],
            "distribution": {
                "relevant_pairs": dist["relevant_pairs"],
                "non_relevant_pairs": dist["non_relevant_pairs"],
                "top1_targeted": dist["top1_targeted"],
                "top1_negative": dist["top1_negative"],
                "min_relevant_minus_max_non_relevant": dist[
                    "min_relevant_minus_max_non_relevant"
                ],
                "by_category": {
                    category: {
                        "queries": values["queries"],
                        "relevant_pairs": values["relevant_pairs"],
                        "non_relevant_pairs": values["non_relevant_pairs"],
                        "top1_targeted": values["top1_targeted"],
                        "top1_negative": values["top1_negative"],
                    }
                    for category, values in dist["by_category"].items()
                },
            },
            "metrics": data["threshold_gated"],
            "safety_passed": all(
                item["passed"] for item in data["safety_checks"]
            ),
        }
    return summary


_b41 = None


def main() -> int:
    global _b41
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    started_at = time.perf_counter()
    sys.dont_write_bytecode = True
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    _b41 = _load_module("memo_b41_original_run", ORIGINAL_RUN_PATH)

    root = Path(tempfile.mkdtemp(prefix="memo-b41-cal-", dir="/tmp"))
    cwd = root / "cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    os.chdir(cwd)
    os.environ.update(
        {
            "MEMO_ENVIRONMENT": "development",
            "MEMO_AUTO_MIGRATE": "false",
            "MEMO_RESPONDER": "deterministic",
            "MEMO_EMBEDDER": "deterministic",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )

    preserved_paths = {
        "original_corpus": ORIGINAL_CORPUS_PATH,
        "original_results": ORIGINAL_RESULTS_PATH,
        "original_docs": ORIGINAL_DOCS_PATH,
        "original_run_script": ORIGINAL_RUN_PATH,
        "strict_qwen_adapter": STRICT_QWEN_PATH,
    }
    preserved_before = {
        name: _artifact_fingerprint(path) for name, path in preserved_paths.items()
    }
    existing_ollama_before = _b41._snapshot_ollama_models()
    script_hash = _sha256_file(SCRIPT_FILE)

    report: dict[str, Any] = {
        "schema": "memo-b4.1-calibration-report/1",
        "executed_at": datetime.now(UTC).isoformat(),
        "host": _b41._host_info(),
        "preserved_artifacts_before": preserved_before,
        "corpora": {},
        "isolation": {
            "temporary_root": str(root),
            "offline_cwd": str(cwd),
            "existing_ollama_models_before": existing_ollama_before,
        },
        "offline": {},
        "freeze": {},
        "qwen": {"status": "not_run"},
        "pg": {"status": "not_run"},
        "teardown": {"all_removed": False},
    }
    runtime = None
    pg_name = None
    exit_code = 0

    try:
        calibration = json.loads(
            CALIBRATION_CORPUS_PATH.read_text(encoding="utf-8")
        )
        validation = json.loads(
            VALIDATION_CORPUS_PATH.read_text(encoding="utf-8")
        )
        original_corpus = json.loads(
            ORIGINAL_CORPUS_PATH.read_text(encoding="utf-8")
        )
        original_results = json.loads(
            ORIGINAL_RESULTS_PATH.read_text(encoding="utf-8")
        )
        b32_corpus = json.loads(B32_CORPUS_PATH.read_text(encoding="utf-8"))

        calibration_checks = _validate_corpus(
            calibration,
            expected_schema="memo-b4.1-calibration-corpus/1",
            expected_split="calibration",
        )
        validation_checks = _validate_corpus(
            validation,
            expected_schema="memo-b4.1-validation-corpus/1",
            expected_split="validation",
        )
        disjointness = _disjointness_checks(
            calibration, validation, original_corpus
        )
        if not disjointness["passed"]:
            raise CalibrationBlocker(f"corpus disjointness failed: {disjointness}")
        calibration_hash = _sha256_file(CALIBRATION_CORPUS_PATH)
        validation_hash = _sha256_file(VALIDATION_CORPUS_PATH)
        report["corpora"] = {
            "calibration": {
                "path": str(CALIBRATION_CORPUS_PATH.relative_to(REPO_ROOT)),
                "sha256": calibration_hash,
                "validation": calibration_checks,
                "disjointness": disjointness,
            },
            "validation": {
                "path": str(VALIDATION_CORPUS_PATH.relative_to(REPO_ROOT)),
                "sha256": validation_hash,
                "validation": validation_checks,
            },
        }
        report["original_b4_1_reused"] = _original_reused_values(original_results)

        mods = _b41._load_app_modules_for_offline()
        cal_items = _collect_texts(calibration, mods)
        val_items = _collect_texts(validation, mods)

        guard_ok = False
        try:
            _b41._cosine_tagged(
                _b41._TaggedVector("space-a", (1.0, 0.0)),
                _b41._TaggedVector("space-b", (1.0, 0.0)),
                mods["cosine_similarity"],
            )
        except ValueError:
            guard_ok = True

        offline: dict[str, Any] = {
            "cross_space_guard_passed": guard_ok,
            "calibration_spaces": {},
            "validation_spaces": {},
            "calibration_timings": {},
            "validation_timings": {},
            "recovery": {},
        }

        # Calibration embeddings: deterministic and MiniLM first.
        det_cal_vectors, det_cal_timing = _b41._embed_deterministic(
            cal_items, mods
        )
        offline["calibration_spaces"]["deterministic_blake2b_1536"] = (
            _calibrate_space(
                calibration,
                det_cal_vectors,
                space="deterministic_blake2b_1536",
                dimension=EXPECTED_DETERMINISTIC_DIM,
                mods=mods,
            )
        )
        offline["calibration_timings"]["deterministic_blake2b_1536"] = (
            det_cal_timing
        )

        minilm_cal_vectors, minilm_cal_timing = _b41._embed_minilm(
            cal_items, root
        )
        offline["calibration_spaces"]["minilm_multilingual_384"] = (
            _calibrate_space(
                calibration,
                minilm_cal_vectors,
                space="minilm_multilingual_384",
                dimension=EXPECTED_MINILM_DIM,
                mods=mods,
            )
        )
        offline["calibration_timings"]["minilm_multilingual_384"] = (
            minilm_cal_timing
        )

        # Qwen path: fresh download into temp cache, isolated loopback CPU
        # runtime, strict 1536 adapter with no fallback, local-only rejection.
        gguf_path, download_info = _b41._download_qwen(root)
        runtime, runtime_info = _b41._start_ollama(root)
        validation_info, qwen_client = _b41._import_and_validate_qwen(
            runtime, gguf_path, download_info
        )
        qwen_cal_vectors, qwen_cal_timing = _embed_qwen_incremental(
            cal_items, qwen_client
        )
        offline["calibration_spaces"]["qwen3_embedding_4b_1536"] = (
            _calibrate_space(
                calibration,
                qwen_cal_vectors,
                space="qwen3_embedding_4b_1536",
                dimension=EXPECTED_QWEN_DIM,
                mods=mods,
            )
        )
        offline["calibration_timings"]["qwen3_embedding_4b_1536"] = (
            qwen_cal_timing
        )

        thresholds = {
            space: float(data["threshold"])
            for space, data in offline["calibration_spaces"].items()
        }
        freeze_payload, frozen_at, freeze_hash = _write_freeze_artifact(
            path=FREEZE_PATH,
            thresholds=thresholds,
            candidate_space="qwen3_embedding_4b_1536",
            calibration_corpus_hash=calibration_hash,
            validation_corpus_hash=validation_hash,
            method=calibration["threshold_method"],
            script_hash=script_hash,
        )
        on_disk_freeze = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))
        if on_disk_freeze != freeze_payload:
            raise CalibrationBlocker("freeze artifact round-trip mismatch")
        if thresholds["qwen3_embedding_4b_1536"] != float(
            freeze_payload["candidate_threshold"]
        ):
            raise CalibrationBlocker("candidate threshold mismatch in freeze")
        report["freeze"] = {
            "path": str(FREEZE_PATH.relative_to(REPO_ROOT)),
            "sha256": freeze_hash,
            "frozen_at": frozen_at,
            "candidate_space": freeze_payload["candidate_space"],
            "candidate_threshold": freeze_payload["candidate_threshold"],
            "thresholds": freeze_payload["thresholds"],
            "threshold_method": freeze_payload["threshold_method"],
            "calibration_corpus_sha256": calibration_hash,
            "validation_corpus_sha256": validation_hash,
            "script_sha256": script_hash,
            "validation_started_at": None,
            "freeze_before_validation": False,
            "freeze_file_present_before_validation": FREEZE_PATH.exists(),
            "freeze_sha256_at_validation_start": None,
        }

        # Validation starts only after the immutable freeze artifact exists.
        validation_started_at = datetime.now(UTC).isoformat()
        freeze_sha_at_validation_start = _sha256_file(FREEZE_PATH)
        report["freeze"]["validation_started_at"] = validation_started_at
        report["freeze"]["freeze_sha256_at_validation_start"] = (
            freeze_sha_at_validation_start
        )
        report["freeze"]["freeze_before_validation"] = bool(
            datetime.fromisoformat(frozen_at)
            <= datetime.fromisoformat(validation_started_at)
            and freeze_sha_at_validation_start == freeze_hash
        )
        frozen_thresholds = {
            key: float(value)
            for key, value in on_disk_freeze["thresholds"].items()
        }

        det_val_vectors, det_val_timing = _b41._embed_deterministic(
            val_items, mods
        )
        offline["validation_spaces"]["deterministic_blake2b_1536"] = (
            _validate_space_with_frozen_threshold(
                validation,
                det_val_vectors,
                space="deterministic_blake2b_1536",
                dimension=EXPECTED_DETERMINISTIC_DIM,
                frozen_threshold=frozen_thresholds[
                    "deterministic_blake2b_1536"
                ],
                mods=mods,
            )
        )
        offline["validation_timings"]["deterministic_blake2b_1536"] = (
            det_val_timing
        )

        minilm_val_vectors, minilm_val_timing = _b41._embed_minilm(
            val_items, root
        )
        offline["validation_spaces"]["minilm_multilingual_384"] = (
            _validate_space_with_frozen_threshold(
                validation,
                minilm_val_vectors,
                space="minilm_multilingual_384",
                dimension=EXPECTED_MINILM_DIM,
                frozen_threshold=frozen_thresholds["minilm_multilingual_384"],
                mods=mods,
            )
        )
        offline["validation_timings"]["minilm_multilingual_384"] = (
            minilm_val_timing
        )

        qwen_val_vectors, qwen_val_timing = _embed_qwen_incremental(
            val_items, qwen_client
        )
        offline["validation_spaces"]["qwen3_embedding_4b_1536"] = (
            _validate_space_with_frozen_threshold(
                validation,
                qwen_val_vectors,
                space="qwen3_embedding_4b_1536",
                dimension=EXPECTED_QWEN_DIM,
                frozen_threshold=frozen_thresholds["qwen3_embedding_4b_1536"],
                mods=mods,
            )
        )
        offline["validation_timings"]["qwen3_embedding_4b_1536"] = (
            qwen_val_timing
        )

        # Offline recovery analysis of the exact erroneous Qwen B3.2 turns.
        demo_memories = original_corpus["b3_2_retrieval_samples"]["memories"]
        recovery_items: list[dict[str, str]] = []
        seen_recovery: set[str] = set()
        for memory in demo_memories:
            text = mods["memory_search_text"](
                title=memory.get("title"), narrative=memory["narrative"]
            )
            if text not in seen_recovery:
                seen_recovery.add(text)
                recovery_items.append({"group": "b32_corpus", "text": text})
        for expected in RECOVERY_TURN_EXPECTATIONS:
            if expected["query"] not in seen_recovery:
                seen_recovery.add(expected["query"])
                recovery_items.append(
                    {"group": "b32_queries", "text": expected["query"]}
                )
        qwen_recovery_vectors, qwen_recovery_timing = _embed_qwen_incremental(
            recovery_items, qwen_client
        )
        original_qwen_threshold = float(
            original_results["offline"]["semantic_spaces"][
                "qwen3_embedding_4b_1536"
            ]["threshold"]
        )
        offline["recovery"] = {
            "qwen3_embedding_4b_1536": {
                "frozen_candidate": _offline_recovery_analysis(
                    vectors=qwen_recovery_vectors,
                    space="qwen3_embedding_4b_1536",
                    threshold=frozen_thresholds["qwen3_embedding_4b_1536"],
                    mods=mods,
                ),
                "original_b4_1_reused": _offline_recovery_analysis(
                    vectors=qwen_recovery_vectors,
                    space="qwen3_embedding_4b_1536",
                    threshold=original_qwen_threshold,
                    mods=mods,
                ),
            },
            "qwen_timing": qwen_recovery_timing,
        }

        offline_client_metrics = qwen_client.metrics
        qwen_client.close()
        validation_info["timing"] = {
            "calibration": qwen_cal_timing,
            "validation": qwen_val_timing,
            "recovery": qwen_recovery_timing,
            "cold_load": validation_info["cold_load"],
        }
        validation_info["runtime"] = {
            **validation_info["runtime"],
            "server_version": runtime_info["server_version"],
            "startup_ms": runtime_info["startup_ms"],
            "binary_command": runtime_info["binary"],
        }
        validation_info["source"] = download_info
        validation_info["strict_contract"]["offline_and_validation_metrics"] = (
            _summarize_strict_metrics(offline_client_metrics)
        )
        validation_info.pop("validation_client_metrics", None)

        snapshot_after_offline = _b41._process_snapshot(runtime.process.pid)
        network_after_offline = _b41._network_evidence(
            snapshot_after_offline["pids"], runtime.port
        )
        if not network_after_offline["loopback_only"] or network_after_offline[
            "non_loopback_connections"
        ]:
            raise _b41.QwenFailure(
                "local_only",
                f"post-offline local check failed: {network_after_offline}",
            )
        validation_info["local_process_evidence"][
            "after_offline_snapshot"
        ] = snapshot_after_offline
        validation_info["local_process_evidence"]["after_offline_network"] = (
            network_after_offline
        )
        monitor_snapshot = {
            "peak_process_tree_rss_bytes": runtime.monitor.peak_rss_bytes,
            "min_mem_available_bytes": runtime.monitor.min_mem_available,
            "samples": runtime.monitor.samples,
        }
        offline["timings"] = {
            "calibration": offline["calibration_timings"],
            "validation": offline["validation_timings"],
        }
        report["offline"] = offline

        # Disposable PostgreSQL phase: deterministic protected samples plus
        # Qwen raw vs evaluation-only threshold-gated recovery of the exact
        # erroneous B3.2 scenario.
        pg_result: dict[str, Any]
        try:
            pg_name, database_url = _b41._start_disposable_postgres()
            report["pg"] = {"status": "starting"}
            _b41._configure_pg_env(database_url)
            pg_result = asyncio.run(
                _pg_phase(
                    database_url=database_url,
                    original_corpus=original_corpus,
                    b32_corpus=b32_corpus,
                    qwen_runtime=runtime,
                    original_qwen_threshold=float(
                        original_results["offline"]["semantic_spaces"][
                            "qwen3_embedding_4b_1536"
                        ]["threshold"]
                    ),
                    b41=_b41,
                )
            )
        except _b41.EvaluationBlocker as exc:
            pg_result = {"status": "blocked", "reason": str(exc)}
        after_pg_snapshot = _b41._process_snapshot(runtime.process.pid)
        after_pg_network = _b41._network_evidence(
            after_pg_snapshot["pids"], runtime.port
        )
        if not after_pg_network["loopback_only"] or after_pg_network[
            "non_loopback_connections"
        ]:
            raise _b41.QwenFailure(
                "local_only",
                f"after-PG local check failed: {after_pg_network}",
            )
        validation_info["local_process_evidence"]["after_pg_snapshot"] = (
            after_pg_snapshot
        )
        validation_info["local_process_evidence"]["after_pg_network"] = (
            after_pg_network
        )
        validation_info["ram"] = {
            **monitor_snapshot,
            "after_offline_process_snapshot": snapshot_after_offline,
            "after_pg_process_snapshot": after_pg_snapshot,
        }
        pg_recovery_modes = (
            pg_result.get("qwen_recovery", {}).get("modes", {})
            if isinstance(pg_result.get("qwen_recovery"), dict)
            else {}
        )
        combined_metrics = {
            "strict_calls_total": int(offline_client_metrics.calls)
            + sum(
                int(item.get("strict_metrics", {}).get("calls", 0))
                for item in pg_recovery_modes.values()
                if isinstance(item, dict)
            ),
            "strict_failures_total": int(offline_client_metrics.failures)
            + sum(
                int(item.get("strict_metrics", {}).get("failures", 0))
                for item in pg_recovery_modes.values()
                if isinstance(item, dict)
            ),
            "fallback_count": 0,
            "no_fallback": True,
            "offline_and_validation_metrics": _summarize_strict_metrics(
                offline_client_metrics
            ),
            "pg_recovery_metrics": {
                mode: item.get("strict_metrics")
                for mode, item in pg_recovery_modes.items()
                if isinstance(item, dict)
            },
        }
        validation_info["strict_contract"]["final_metrics"] = combined_metrics
        report["qwen"] = {"status": "valid", **validation_info}
        report["pg"] = pg_result
    except _b41.QwenFailure as exc:
        report["qwen"] = {
            "status": "failed",
            "stop_reason": {"stage": exc.stage, "reason": exc.reason},
        }
        report["pg"] = {
            "status": "skipped",
            "reason": "Qwen measurement invalid; strict validation failed",
        }
        exit_code = 2
    except Exception as exc:  # noqa: BLE001
        report["evaluation_error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
        }
        exit_code = 2
    finally:
        teardown: dict[str, Any] = {}
        if runtime is not None:
            try:
                pre_stop = _b41._process_snapshot(runtime.process.pid)
            except Exception:
                pre_stop = None
            teardown["ollama"] = runtime.stop()
            if runtime.log_file is not None:
                try:
                    runtime.log_file.close()
                except Exception:
                    pass
            time.sleep(0.3)
            probe = _b41._run_command(["ss", "-ltnp"], timeout=10)
            teardown["ollama_port_closed"] = (
                f":{runtime.port} " not in probe.stdout
                and f":{runtime.port}\t" not in probe.stdout
            )
            teardown["pre_stop_process_snapshot"] = pre_stop
            teardown["ollama_log_tail"] = _b41._term_tail(
                runtime.log_path.read_text(encoding="utf-8", errors="replace")
                if runtime.log_path.exists()
                else "",
                500,
            )
        if pg_name is not None:
            docker = shutil.which("docker")
            if docker is not None:
                _b41._run_command([docker, "rm", "-f", pg_name], timeout=60.0)
                check = _b41._run_command(
                    [docker, "ps", "-a", "--format", "{{.Names}}"], timeout=15.0
                )
                teardown["pg_container_removed"] = pg_name not in check.stdout
            else:
                teardown["pg_container_removed"] = False
        existing_after = _b41._snapshot_ollama_models()
        report["isolation"]["existing_ollama_models_after"] = existing_after
        report["isolation"]["existing_ollama_models_unchanged"] = (
            existing_after == existing_ollama_before
        )
        if not args.keep_temp:
            try:
                shutil.rmtree(root, ignore_errors=False)
                temp_removed = True
            except OSError:
                temp_removed = False
        else:
            temp_removed = False
        teardown["temporary_root_removed"] = temp_removed
        teardown["all_removed"] = bool(
            temp_removed
            and teardown.get("ollama_port_closed", True)
            and teardown.get("pg_container_removed", True)
        )
        report["teardown"] = teardown
        report["preserved_artifacts_after"] = {
            name: _artifact_fingerprint(path)
            for name, path in preserved_paths.items()
        }
        report["preserved_artifacts_unchanged"] = {
            name: (
                preserved_before[name].get("sha256")
                == report["preserved_artifacts_after"][name].get("sha256")
            )
            for name in preserved_paths
        }
        report["duration_ms"] = (time.perf_counter() - started_at) * 1000.0
        report["git"] = _b41._git_info()
        try:
            report["summary"] = _render_summary(report)
        except Exception as exc:  # noqa: BLE001
            report["summary_error"] = f"{type(exc).__name__}: {exc}"

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"B4.1 calibration finished in {report.get('duration_ms', 0) / 1000:.1f} s")
    print(f"Qwen status: {report['qwen'].get('status')}")
    if report["qwen"].get("status") != "valid":
        print(f"Stop reason: {report['qwen'].get('stop_reason')}")
    if report.get("evaluation_error"):
        print(f"Error: {report['evaluation_error']}")
    print(f"Freeze: {FREEZE_PATH}")
    print(f"Raw JSON: {RESULTS_PATH}")
    return exit_code


def _summarize_strict_metrics(metrics: Any) -> dict[str, Any]:
    sys.path.insert(0, str(SCRIPT_DIR))
    from strict_qwen import summarize_metrics

    return summarize_metrics(metrics)


if __name__ == "__main__":
    raise SystemExit(main())
