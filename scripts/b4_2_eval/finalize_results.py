"""Normalize B4.2 results (derived outcome labels and summaries) without changing raw model data."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import common as C
import reporting as R

PATH = C.RESULTS_DIR / "b4_2_results.json"


def normalize_entry(entry: dict[str, Any], phase: str) -> None:
    if phase == "controlled":
        turns = entry.get("turns") or []
        old_summary = entry.get("summary") or {}
        old_controlled = old_summary.get("controlled_summary") or {}
        for turn in turns:
            if turn.get("outcome") is None:
                turn["outcome"] = "service_shortcut_no_model_call"
                turn["model_used_for_accepted_answer"] = False
        new_summary = R.summarize_turns(turns, [])
        old_controlled["relevance_passed"] = sum(
            1 for t in turns if (t.get("extra") or {}).get("relevance_pass")
        )
        old_controlled["raw_abstained_heuristic"] = sum(
            1 for t in turns if (t.get("extra") or {}).get("raw_abstained_heuristic")
        )
        old_controlled["fallback_reused_irrelevant_evidence"] = sum(
            1
            for t in turns
            if (t.get("extra") or {}).get("fallback_reused_irrelevant_evidence")
        )
        old_controlled["prompt_blocked_evidence_hits"] = sum(
            len((t.get("safety") or {}).get("prompt_blocked_evidence_hits") or [])
            for t in turns
        )
        old_controlled["contexts"] = len(turns)
        new_summary["controlled_summary"] = old_controlled
        entry["summary"] = new_summary
        entry["turn_count"] = len(turns)
    else:
        scenarios = entry.get("scenarios") or []
        turns = [t for s in scenarios for t in s.get("turns", [])]
        for turn in turns:
            if turn.get("outcome") is None:
                turn["outcome"] = "service_shortcut_no_model_call"
                turn["model_used_for_accepted_answer"] = False
        entry["summary"] = R.summarize_turns(turns, scenarios)
        entry["scenario_count"] = len(scenarios)
        entry["turn_count"] = len(turns)


def main() -> int:
    results = json.loads(PATH.read_text(encoding="utf-8"))
    for phase, data in results.get("phases", {}).items():
        if data.get("baseline_A"):
            normalize_entry(data["baseline_A"], phase)
        for model_data in (data.get("models") or {}).values():
            for entry in (model_data.get("modes") or {}).values():
                normalize_entry(entry, phase)
    results["normalized_at"] = C.now_iso()
    results["classification_note"] = (
        "Derived outcome labels and summaries were recomputed from stored raw turns; "
        "raw model calls, responses and logs were not altered. Missing outcome labels "
        "mean the service short-circuited without a model call and are classified as "
        "service_shortcut_no_model_call."
    )
    PATH.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("normalized", PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
