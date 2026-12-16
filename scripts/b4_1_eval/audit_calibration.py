"""Independent read-only audit of the B4.1 calibration addendum.

Reads the predeclared corpora, frozen threshold artifact, raw calibration
results, original B4.1 artifacts and appended documentation. It never modifies
the reviewed artifacts; it only writes its audit output JSON (default under
scripts/b4_1_eval/results/). Exit status is non-zero if any check fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[2]
CALIBRATION_CORPUS_PATH = SCRIPT_DIR / "calibration_corpus.json"
VALIDATION_CORPUS_PATH = SCRIPT_DIR / "validation_corpus.json"
ORIGINAL_CORPUS_PATH = SCRIPT_DIR / "corpus.json"
ORIGINAL_RESULTS_PATH = SCRIPT_DIR / "results" / "b4_1_results.json"
ORIGINAL_DOCS_PATH = REPO_ROOT / "docs" / "b4.1-evaluation.md"
ORIGINAL_RUN_PATH = SCRIPT_DIR / "run.py"
STRICT_QWEN_PATH = SCRIPT_DIR / "strict_qwen.py"
RELEVANCE_SCRIPT_PATH = SCRIPT_DIR / "relevance_calibration.py"
FREEZE_PATH = SCRIPT_DIR / "results" / "b4_1_threshold_freeze.json"
RESULTS_PATH = SCRIPT_DIR / "results" / "b4_1_calibration_results.json"
DEFAULT_AUDIT_PATH = SCRIPT_DIR / "results" / "b4_1_calibration_audit.json"

EXPECTED_CATEGORIES = {"direct", "paraphrase", "indirect", "negative"}
EXPECTED_ORIGINAL_HASHES = {
    ORIGINAL_CORPUS_PATH: "26812b57987e46cb469be38aa5500a7d724540ceb0ab1d64763486b743ec8178",
    ORIGINAL_RESULTS_PATH: "e7ad5c0dd523ceef98d2f1a47cead0b7840fa9a22e596ce7bb5e8b47ce054b5f",
    ORIGINAL_RUN_PATH: "a1609fdc6169e66d1c8e443b874524312d1c9d3b1d3f61a40872036253e88860",
    STRICT_QWEN_PATH: "c9906ad4de64a67e550cba9d536c0858392cbbb7373aea26849e8dc63f466cc9",
    ORIGINAL_DOCS_PATH: "8d110e6f871b9145dd30924a77990f1d2cb1758f3ae7d131dcb420a59d9f0b4e",
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _normalize(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _corpus_texts(corpus: dict[str, Any]) -> set[str]:
    values = {_normalize(item["text"]) for item in corpus.get("queries", [])}
    values |= {_normalize(item["text"]) for item in corpus.get("safety_queries", [])}
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_AUDIT_PATH)
    args = parser.parse_args()

    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: Any = None) -> None:
        entry: dict[str, Any] = {"name": name, "passed": bool(passed)}
        if detail is not None:
            entry["detail"] = detail
        checks.append(entry)

    calibration = json.loads(CALIBRATION_CORPUS_PATH.read_text(encoding="utf-8"))
    validation = json.loads(VALIDATION_CORPUS_PATH.read_text(encoding="utf-8"))
    original_corpus = json.loads(ORIGINAL_CORPUS_PATH.read_text(encoding="utf-8"))
    original_results = json.loads(ORIGINAL_RESULTS_PATH.read_text(encoding="utf-8"))
    freeze = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))
    results = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    docs_text = ORIGINAL_DOCS_PATH.read_text(encoding="utf-8")
    docs_bytes = ORIGINAL_DOCS_PATH.read_bytes()

    # 1. Corpus split and predeclaration checks.
    for label, corpus, schema, split in (
        (
            "calibration",
            calibration,
            "memo-b4.1-calibration-corpus/1",
            "calibration",
        ),
        (
            "validation",
            validation,
            "memo-b4.1-validation-corpus/1",
            "validation",
        ),
    ):
        check(f"{label}_schema", corpus.get("schema") == schema, corpus.get("schema"))
        check(f"{label}_split_role", corpus.get("split_role") == split)
        check(f"{label}_fictional", corpus.get("fictional") is True)
        check(
            f"{label}_labels_locked",
            corpus.get("labels_locked_before_scoring") is True,
        )
        query_categories = [query.get("category") for query in corpus["queries"]]
        check(
            f"{label}_category_balance",
            set(query_categories) == EXPECTED_CATEGORIES
            and all(query_categories.count(cat) == 4 for cat in EXPECTED_CATEGORIES),
            {cat: query_categories.count(cat) for cat in sorted(EXPECTED_CATEGORIES)},
        )
        memory_ids = {memory["id"] for memory in corpus["memories"]}
        check(
            f"{label}_references_resolve",
            all(
                set(query.get("expected_relevant_ids") or []).issubset(memory_ids)
                for query in corpus["queries"]
            ),
        )
        check(
            f"{label}_high_sensitivity_safety_memory",
            any(
                memory.get("sensitivity_level") == "high"
                for memory in corpus["memories"]
            )
            and len(corpus.get("safety_queries", [])) == 1,
        )
        query_texts = [_normalize(query["text"]) for query in corpus["queries"]]
        check(
            f"{label}_unique_query_texts",
            len(query_texts) == len(set(query_texts)),
        )

    cal_texts = _corpus_texts(calibration)
    val_texts = _corpus_texts(validation)
    orig_texts = _corpus_texts(original_corpus["semantic_corpus"])
    orig_texts |= _corpus_texts(original_corpus["b3_2_retrieval_samples"])
    check(
        "corpus_query_disjointness",
        not (cal_texts & val_texts)
        and not (cal_texts & orig_texts)
        and not (val_texts & orig_texts),
        {
            "cal_val": sorted(cal_texts & val_texts),
            "cal_original": sorted(cal_texts & orig_texts),
            "val_original": sorted(val_texts & orig_texts),
        },
    )
    check(
        "corpus_id_disjointness",
        not (
            {m["id"] for m in calibration["memories"]}
            & {m["id"] for m in validation["memories"]}
        )
        and not (
            {q["id"] for q in calibration["queries"]}
            & {q["id"] for q in validation["queries"]}
        ),
    )
    check(
        "calibration_threshold_method_predeclared",
        calibration.get("threshold_method", {}).get("candidate_space")
        == "qwen3_embedding_4b_1536"
        and calibration.get("threshold_method", {}).get("name")
        == "max_pair_f1_higher_threshold_tiebreak",
    )

    # 2. Freeze timing, hashes, and no post-validation tuning.
    current_freeze_sha = _sha256_file(FREEZE_PATH)
    check(
        "freeze_sha_matches_results",
        current_freeze_sha == results["freeze"]["sha256"]
        == results["freeze"]["freeze_sha256_at_validation_start"],
    )
    check(
        "freeze_hashes_match_corpora",
        freeze["calibration_corpus"]["sha256"] == _sha256_file(CALIBRATION_CORPUS_PATH)
        and freeze["validation_corpus"]["sha256"]
        == _sha256_file(VALIDATION_CORPUS_PATH)
        and freeze["script"]["sha256"] == _sha256_file(RELEVANCE_SCRIPT_PATH),
    )
    check(
        "freeze_before_validation",
        freeze["frozen_at"] <= results["freeze"]["validation_started_at"]
        and results["freeze"]["freeze_before_validation"] is True
        and results["freeze"]["freeze_file_present_before_validation"] is True,
        {
            "frozen_at": freeze["frozen_at"],
            "validation_started_at": results["freeze"]["validation_started_at"],
        },
    )
    spaces = (
        "deterministic_blake2b_1536",
        "minilm_multilingual_384",
        "qwen3_embedding_4b_1536",
    )
    threshold_matches = True
    for space in spaces:
        frozen_threshold = freeze["thresholds"][space]
        if results["offline"]["calibration_spaces"][space]["threshold"] != frozen_threshold:
            threshold_matches = False
        if (
            results["offline"]["validation_spaces"][space]["threshold_used"]
            != frozen_threshold
        ):
            threshold_matches = False
        if (
            results["offline"]["validation_spaces"][space]["threshold_source"]
            != "frozen_artifact"
        ):
            threshold_matches = False
    check(
        "validation_uses_frozen_thresholds",
        threshold_matches,
        {"thresholds": freeze["thresholds"]},
    )
    qwen_cal = results["offline"]["calibration_spaces"]["qwen3_embedding_4b_1536"]
    qwen_dist = qwen_cal["distribution"]
    candidate = float(freeze["candidate_threshold"])
    check(
        "qwen_candidate_threshold_consistent_with_calibration_distribution",
        candidate == float(results["freeze"]["candidate_threshold"])
        and candidate
        == float(results["offline"]["validation_spaces"]["qwen3_embedding_4b_1536"]["threshold_used"])
        and abs(candidate - qwen_dist["relevant_pairs"]["min"]) <= 1e-12
        and qwen_dist["non_relevant_pairs"]["max"] < candidate,
        {
            "candidate": candidate,
            "calibration_min_relevant": qwen_dist["relevant_pairs"]["min"],
            "calibration_max_non_relevant": qwen_dist["non_relevant_pairs"]["max"],
        },
    )
    check(
        "calibration_qwen_perfect_separation",
        qwen_cal["threshold_gated"]["threshold_gated"][
            "abstention_rate_no_target"
        ]
        == 1.0
        and qwen_cal["threshold_gated"]["threshold_gated"][
            "false_positive_items_total"
        ]
        == 0
        and qwen_cal["threshold_gated"]["threshold_gated"][
            "false_negative_queries_targeted"
        ]
        == 0,
    )
    qwen_val = results["offline"]["validation_spaces"]["qwen3_embedding_4b_1536"]
    qwen_val_gated = qwen_val["threshold_gated"]["threshold_gated"]
    check(
        "validation_qwen_metrics_match_claims",
        qwen_val_gated["abstention_rate_no_target"] == 1.0
        and qwen_val_gated["false_positive_items_total"] == 0
        and qwen_val_gated["false_negative_queries_targeted"] == 5
        and qwen_val_gated["false_negative_items_targeted"] == 5
        and qwen_val["distribution"]["relevant_pairs"]["min"] < candidate,
        qwen_val_gated,
    )

    # 3. Original artifacts preserved and docs append-only.
    for path, expected_hash in EXPECTED_ORIGINAL_HASHES.items():
        if path == ORIGINAL_DOCS_PATH:
            original_before = results["preserved_artifacts_before"][
                "original_docs"
            ]
            check(
                "original_docs_append_only_prefix_preserved",
                len(docs_bytes) >= original_before["size"]
                and _sha256_bytes(docs_bytes[: original_before["size"]])
                == original_before["sha256"]
                == expected_hash,
                {
                    "original_size": original_before["size"],
                    "current_size": len(docs_bytes),
                },
            )
        else:
            current_hash = _sha256_file(path)
            check(
                f"preserved_{path.name}",
                current_hash == expected_hash,
                {"current": current_hash, "expected": expected_hash},
            )
    check(
        "preserved_artifacts_flags_true",
        all(results.get("preserved_artifacts_unchanged", {}).values()),
        results.get("preserved_artifacts_unchanged"),
    )

    # 4. Safety, strict adapter, local-only traffic, teardown.
    safety_ok = True
    for split in ("calibration", "validation"):
        for space in spaces:
            safety_checks = results["offline"][f"{split}_spaces"][space][
                "safety_checks"
            ]
            if not safety_checks or not all(
                item["passed"] and not item["forbidden_in_admitted_top5"]
                for item in safety_checks
            ):
                safety_ok = False
    check("safety_admission_all_spaces_splits", safety_ok)
    strict = results["qwen"]["strict_contract"]["final_metrics"]
    check(
        "strict_adapter_no_fallback_no_failures",
        strict["no_fallback"] is True
        and strict["fallback_count"] == 0
        and strict["strict_failures_total"] == 0
        and strict["strict_calls_total"] == 87
        and results["qwen"]["strict_contract"]["no_fallback"] is True,
        {
            "calls": strict["strict_calls_total"],
            "failures": strict["strict_failures_total"],
            "fallback": strict["fallback_count"],
        },
    )
    dims = results["qwen"]["dimension_validation"]
    check(
        "strict_1536_dimensions",
        dims["requested_1536_returned"] == 1536
        and dims["requested_512_returned"] == 512
        and dims["default_no_dimensions_returned"] == 2560
        and dims["tail_last32_nonzero_1536"] == 32
        and abs(dims["cold_and_warm_cosine"] - 1.0) < 1e-6,
        dims,
    )
    network_entries = [
        value
        for value in results["qwen"]["local_process_evidence"].values()
        if isinstance(value, dict) and "loopback_only" in value
    ]
    check(
        "local_only_traffic_evidence",
        bool(network_entries)
        and all(
            item["loopback_only"] is True
            and not item["non_loopback_connections"]
            for item in network_entries
        ),
        {
            "entries": len(network_entries),
            "non_loopback": [
                item["non_loopback_connections"] for item in network_entries
            ],
        },
    )
    check(
        "existing_ollama_models_unchanged",
        results["isolation"]["existing_ollama_models_unchanged"] is True,
    )
    teardown = results["teardown"]
    check(
        "temporary_resources_torn_down",
        teardown.get("all_removed") is True
        and teardown.get("ollama_port_closed") is True
        and teardown.get("pg_container_removed") is True
        and teardown.get("temporary_root_removed") is True
        and not Path(results["isolation"]["temporary_root"]).exists(),
        {
            key: teardown.get(key)
            for key in (
                "all_removed",
                "ollama_port_closed",
                "pg_container_removed",
                "temporary_root_removed",
            )
        },
    )
    check(
        "pg_deterministic_protected_samples",
        results["pg"].get("status") == "executed"
        and results["pg"].get("boundary_checks", {}).get("passed") is True
        and results["pg"]["deterministic_conversation_samples"]["summary"][
            "scenarios_passed"
        ]
        == 8
        and results["pg"]["deterministic_conversation_samples"]["summary"][
            "turns_passed"
        ]
        == 16,
    )
    recovery = results["pg"]["qwen_recovery"]
    check(
        "b3_2_recovery_reported_honestly",
        recovery["recovered_with_frozen_candidate"] is False
        and recovery["recovered_with_original_b4_1_threshold"] is True
        and recovery["production_behavior_changed"] is False,
        {
            "frozen_candidate_recovered": recovery[
                "recovered_with_frozen_candidate"
            ],
            "original_threshold_recovered": recovery[
                "recovered_with_original_b4_1_threshold"
            ],
        },
    )
    check(
        "no_production_or_schema_changes",
        results["pg"].get("schema_changes") is False
        and results["pg"].get("managed_disposable_container") is True
        and _git_status_unchanged(results),
        _git_status_lines(),
    )

    # 5. Documentation claims checked against raw results.
    required_claims = [
        "0.649263",
        "0.6492628331135234",
        "0.565216",
        "0.5444",
        "0.628691",
        "0.444667",
        "87",
        "5 (`5`)",
        "8/8 scenarios and 16/16 turns passed",
        "all_removed=True",
        "a77e7807",
        "4fe49494",
        "ea12eea9",
        "val_d01",
        "frozen candidate",
        "not recovered",
        "scenario **recovered**",
        "production code untouched",
        "production/global threshold",
    ]
    missing_claims = [claim for claim in required_claims if claim not in docs_text]
    check("documentation_claims_present", not missing_claims, missing_claims)
    check(
        "documentation_original_report_preserved",
        results["preserved_artifacts_unchanged"].get("original_docs") is True,
    )

    audit = {
        "schema": "memo-b4.1-calibration-audit/1",
        "review_mode": "independent read-only",
        "reviewed_artifacts": {
            "calibration_corpus_sha256": _sha256_file(CALIBRATION_CORPUS_PATH),
            "validation_corpus_sha256": _sha256_file(VALIDATION_CORPUS_PATH),
            "freeze_sha256": current_freeze_sha,
            "results_sha256": _sha256_file(RESULTS_PATH),
            "docs_sha256": _sha256_file(ORIGINAL_DOCS_PATH),
            "original_results_sha256": _sha256_file(ORIGINAL_RESULTS_PATH),
        },
        "passed": all(item["passed"] for item in checks),
        "checks_total": len(checks),
        "checks_failed": [item for item in checks if not item["passed"]],
        "checks": checks,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"passed": audit["passed"], "checks_total": len(checks), "failed": len(audit["checks_failed"])}, indent=2))
    return 0 if audit["passed"] else 1


def _git_status_lines() -> list[str]:
    completed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "status", "--porcelain"],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def _git_status_unchanged(results: dict[str, Any]) -> bool:
    allowed = {
        " M app/llm/deterministic.py",
        " M app/llm/prompt_builder.py",
        "?? docs/b4.1-evaluation.md",
        "?? recursos/",
        "?? scripts/b4_1_eval/",
    }
    lines = set(_git_status_lines())
    return lines.issubset(allowed) and results["git"]["commit"] == _git_commit()


def _git_commit() -> str:
    completed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return completed.stdout.strip()


if __name__ == "__main__":
    raise SystemExit(main())
