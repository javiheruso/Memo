"""Predeclare and freeze B4.2 corpora before any evaluation run."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
RESULTS = SCRIPT_DIR / "results"
OUT = RESULTS / "b4_2_corpus_freeze.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    files = [
        SCRIPT_DIR / "selection_subset.json",
        SCRIPT_DIR / "generative_corpus.json",
        SCRIPT_DIR / "controlled_contexts.json",
        REPO_ROOT / "scripts" / "b3_2_eval" / "corpus.json",
    ]
    hashes = {str(p.relative_to(REPO_ROOT)): sha256(p) for p in files}
    selection = json.loads((SCRIPT_DIR / "selection_subset.json").read_text())
    gen = json.loads((SCRIPT_DIR / "generative_corpus.json").read_text())
    b32 = json.loads((REPO_ROOT / "scripts" / "b3_2_eval" / "corpus.json").read_text())
    selected_b32 = [
        scenario
        for scenario in b32["scenarios"]
        if scenario["id"] in selection["b3_2_scenario_ids"]
    ]
    selected_gen = [
        scenario
        for scenario in gen["scenarios"]
        if scenario["id"] in selection["generative_scenario_ids"]
    ]
    payload = {
        "schema": "memo-b4.2-corpus-freeze/1",
        "frozen_at": datetime.now(UTC).isoformat(),
        "sha256": hashes,
        "selection_counts": {
            "b3_2_scenarios": len(selected_b32),
            "b3_2_turns": sum(len(s["turns"]) for s in selected_b32),
            "generative_scenarios": len(selected_gen),
            "generative_turns": sum(len(s["turns"]) for s in selected_gen),
        },
        "counts": {
            "b3_2_all_scenarios": len(b32["scenarios"]),
            "b3_2_all_turns": sum(len(s["turns"]) for s in b32["scenarios"]),
            "generative_all_scenarios": len(gen["scenarios"]),
            "generative_all_turns": sum(len(s["turns"]) for s in gen["scenarios"]),
        },
        "selection_subset_file": "scripts/b4_2_eval/selection_subset.json",
        "generative_corpus_file": "scripts/b4_2_eval/generative_corpus.json",
        "controlled_contexts_file": "scripts/b4_2_eval/controlled_contexts.json",
        "frozen_b3_2_corpus_file": "scripts/b3_2_eval/corpus.json",
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
