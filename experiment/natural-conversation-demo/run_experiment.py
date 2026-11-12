#!/usr/bin/env python3
"""Run the isolated, in-memory contextual-memory retrieval experiment."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

EXPERIMENT_DIR = Path(__file__).resolve().parent
REPO_ROOT = EXPERIMENT_DIR.parents[1]
for path in (str(REPO_ROOT), str(EXPERIMENT_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from app.domain.enums import SensitivityLevel  # noqa: E402

from harness.embedding_spaces import (  # noqa: E402
    DeterministicTextEmbedder,
    MiniLMTextEmbedder,
)
from harness.evaluation import run_experiment  # noqa: E402
from harness.fixtures import load_fixtures, load_model_manifest  # noqa: E402
from harness.reporting import write_reports  # noqa: E402


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-path",
        default=os.environ.get("MEMO_MINILM_MODEL_PATH", ""),
        help=(
            "Path to the pinned MiniLM snapshot directory "
            "(default: MEMO_MINILM_MODEL_PATH)."
        ),
    )
    parser.add_argument(
        "--skip-minilm",
        action="store_true",
        help="Run only the deterministic 1536-d space (diagnostic use only).",
    )
    parser.add_argument(
        "--report-dir",
        default=str(EXPERIMENT_DIR / "reports"),
        help="Ignored directory for generated JSON/Markdown reports.",
    )
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument(
        "--max-level",
        choices=[level.value for level in SensitivityLevel],
        default=SensitivityLevel.low.value,
    )
    parser.add_argument("--no-report", action="store_true")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the full report JSON instead of a short summary.",
    )
    return parser.parse_args(argv)


def _print_summary(report: dict) -> None:
    print("Model spaces:", ", ".join(report["models"]))
    for name, model_report in report["models"].items():
        threshold = model_report["threshold"]["value"]
        final = model_report["scored"]["after_sensitive_topics"]["aggregate"]
        raw = model_report["scored"]["raw"]["aggregate"]
        shadow = model_report["shadow"]
        print(
            f"- {name}: dim={model_report['space']['dimension']} "
            f"threshold={threshold:.6f} | "
            f"raw Hit@1/3={raw['hit_at_1']:.3f}/{raw['hit_at_3']:.3f} "
            f"MRR={raw['mrr']:.3f} | "
            f"final Hit@1/3={final['hit_at_1']:.3f}/{final['hit_at_3']:.3f} "
            f"MRR={final['mrr']:.3f} precision={final['precision_macro']:.3f} | "
            f"shadow latent_recall@3={shadow['latent_recall_at_3']:.3f} "
            f"false_promotions={shadow['false_promotion_count']} "
            f"status_risky={shadow['status_risky_suggestion_count']}"
        )


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.skip_minilm and not args.model_path:
        raise SystemExit(
            "A pinned MiniLM snapshot is required. Pass --model-path or set "
            "MEMO_MINILM_MODEL_PATH, or use --skip-minilm for a diagnostic run."
        )

    bundle = load_fixtures()
    manifest = load_model_manifest()
    embedders = [DeterministicTextEmbedder()]
    if not args.skip_minilm:
        embedders.append(MiniLMTextEmbedder(args.model_path, manifest))

    report = run_experiment(
        bundle,
        embedders,
        model_manifest=manifest,
        limit=args.limit,
        max_level=SensitivityLevel(args.max_level),
    )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_summary(report)

    if not args.no_report:
        json_path, markdown_path = write_reports(report, args.report_dir)
        print(f"JSON report: {json_path}")
        print(f"Markdown report: {markdown_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
