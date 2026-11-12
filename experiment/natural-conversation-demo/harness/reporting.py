"""Write the experiment report outside version control.

Reports contain scores and ids, never vectors, and the experiment directory
ignores ``reports/`` so no generated artifact can be committed accidentally.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

STAGES = (
    "raw",
    "after_sensitivity",
    "after_sensitive_topics",
    "status_counterfactual",
)


def write_reports(report: dict[str, Any], report_dir: str | Path) -> tuple[Path, Path]:
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "minilm_contextual_memory_report.json"
    markdown_path = directory / "minilm_contextual_memory_report.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, markdown_path


def _fmt(value: float | int | None, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, int):
        return str(value)
    return f"{value:.{digits}f}"


def _metrics_cell(metrics: dict[str, Any]) -> str:
    return (
        f"{_fmt(metrics['hit_at_1'])} / {_fmt(metrics['hit_at_3'])} / "
        f"{_fmt(metrics['mrr'])} / {_fmt(metrics['precision_macro'])}"
    )


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    experiment = report["experiment"]
    lines.append("# Fictional Spanish contextual-memory retrieval experiment")
    lines.append("")
    lines.append(
        "Isolated, text-only, in-memory experiment. No production pipeline, DB, "
        "`Memory`/`Media` embeddings, `.env`, or external API is used."
    )
    lines.append("")
    lines.append("## Experiment contract")
    lines.append("")
    lines.append(f"- Fictional memories: {experiment['fixture_memory_count']}")
    lines.append(f"- Calibration queries: {experiment['calibration_query_count']}")
    lines.append(f"- Scored queries: {experiment['scored_query_count']}")
    lines.append(f"- Shadow queries: {experiment['shadow_query_count']}")
    lines.append(f"- Top-k limit: {experiment['limit']}")
    lines.append(
        "- Raw scores are model-internal. Cross-model raw-score comparison is "
        "forbidden; only rank-derived or threshold-gated metrics are compared."
    )
    lines.append("")
    manifest = report.get("model_manifest") or {}
    model = manifest.get("model", {})
    if model:
        lines.append("## Model isolation")
        lines.append("")
        lines.append(f"- Model: `{model.get('id')}`")
        lines.append(f"- Revision: `{model.get('revision')}`")
        lines.append(f"- License: `{model.get('license')}` (model card evidence)")
        lines.append(f"- Dimension: {model.get('dimension')}")
        lines.append(f"- Device: {model.get('device')}")
        lines.append(
            "- Runtime: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, "
            "`local_files_only=True`"
        )
        packages = manifest.get("packages", {})
        if packages:
            lines.append(
                "- Packages: "
                + ", ".join(f"{name}=={version}" for name, version in packages.items())
            )
        lines.append("")

    lines.append("## Frozen thresholds")
    lines.append("")
    lines.append("| Model space | Dimension | Threshold |")
    lines.append("|---|---:|---:|")
    for name, model_report in report["models"].items():
        lines.append(
            f"| `{name}` | {model_report['space']['dimension']} | "
            f"{_fmt(model_report['threshold']['value'], 6)} |"
        )
    lines.append("")
    lines.append(
        "Each threshold was calibrated on the calibration split only, then "
        "frozen before the scored split was evaluated."
    )
    lines.append("")

    lines.append("## Scored metrics by policy stage")
    lines.append("")
    lines.append(
        "Cells are `Hit@1 / Hit@3 / MRR / precision_macro` for targeted queries."
    )
    lines.append("")
    header = "| Model space | Stage | Hit@1 / Hit@3 / MRR / precision | FP items | "
    header += "No-target FP rate |"
    lines.append(header)
    lines.append("|---|---|---|---:|---:|")
    for name, model_report in report["models"].items():
        for stage in STAGES:
            aggregate = model_report["scored"][stage]["aggregate"]
            lines.append(
                f"| `{name}` | `{stage}` | {_metrics_cell(aggregate)} | "
                f"{aggregate['false_positive_items']} | "
                f"{_fmt(aggregate['no_target_false_positive_rate'])} |"
            )
    lines.append("")
    lines.append(
        "`after_sensitivity` and `after_sensitive_topics` are post-policy sets. "
        "`status_counterfactual` is diagnostic only: current production retrieval "
        "does not filter MemoryStatus."
    )
    lines.append("")

    lines.append("## Metrics by query category (final policy stage)")
    lines.append("")
    lines.append("| Model space | Category | Targeted | Hit@1 | Hit@3 | MRR | Precision | No-target FP rate |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for name, model_report in report["models"].items():
        by_category = model_report["scored"]["after_sensitive_topics"]["by_category"]
        for category, aggregate in by_category.items():
            lines.append(
                f"| `{name}` | `{category}` | {aggregate['targeted_queries']} | "
                f"{_fmt(aggregate['hit_at_1'])} | {_fmt(aggregate['hit_at_3'])} | "
                f"{_fmt(aggregate['mrr'])} | {_fmt(aggregate['precision_macro'])} | "
                f"{_fmt(aggregate['no_target_false_positive_rate'])} |"
            )
    lines.append("")

    lines.append("## Sensitivity and status probe")
    lines.append("")
    lines.append("| Model space | Raw archived ids | Final archived ids | Raw candidate ids | Final candidate ids | Filtered sensitive ids | Topic-removed ids |")
    lines.append("|---|---|---|---|---|---|---|")
    for name, model_report in report["models"].items():
        probe = model_report["sensitive_status_probe"]
        lines.append(
            f"| `{name}` | {len(probe['raw_archived_ids'])} | "
            f"{len(probe['final_archived_ids'])} | "
            f"{len(probe['raw_candidate_ids'])} | "
            f"{len(probe['final_candidate_ids'])} | "
            f"{len(probe['filtered_sensitive_ids'])} | "
            f"{len(probe['removed_by_sensitive_topics_ids'])} |"
        )
    lines.append("")
    lines.append(
        "Production status policy: "
        f"`{report['production_status_policy']['filter']}`. "
        + " ".join(report["production_status_policy"]["evidence"])
    )
    lines.append("")

    lines.append("## General-chat shadow selection")
    lines.append("")
    lines.append("| Model space | Eligible | Latent recall@3 | False promotions | False-promotion rate | Raw forbidden | Post-policy forbidden | Status-risky |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for name, model_report in report["models"].items():
        shadow = model_report["shadow"]
        lines.append(
            f"| `{name}` | {len(shadow['eligible_query_ids'])} | "
            f"{_fmt(shadow['latent_recall_at_3'])} | "
            f"{shadow['false_promotion_count']} | "
            f"{_fmt(shadow['false_promotion_rate'])} | "
            f"{shadow['raw_forbidden_suggestion_count']} | "
            f"{shadow['post_policy_forbidden_suggestion_count']} | "
            f"{shadow['status_risky_suggestion_count']} |"
        )
    lines.append("")
    lines.append(
        "Shadow selection only ranks for intents currently routed to "
        "`general_chat`/`unknown`; explicit memory/person/event/orientation "
        "queries are excluded. It never calls `ConversationService`, a responder, "
        "or an LLM."
    )
    lines.append("")

    lines.append("## Latency")
    lines.append("")
    lines.append("| Model space | Load s | Corpus s | Query embed mean ms | Rank mean ms | Policy mean ms |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for name, model_report in report["models"].items():
        latency = model_report["latency_ms"]
        lines.append(
            f"| `{name}` | {_fmt(model_report['load_seconds'])} | "
            f"{_fmt(model_report['corpus_embedding_seconds'])} | "
            f"{_fmt(latency['query_embedding']['mean'])} | "
            f"{_fmt(latency['ranking']['mean'])} | "
            f"{_fmt(latency['policy_filtering']['mean'])} |"
        )
    lines.append("")
    lines.append(
        "Latency is CPU-only, single-process, and corpus-dependent; it is not a "
        "production SLO benchmark."
    )
    lines.append("")

    lines.append("## Limitations")
    lines.append("")
    lines.append("- Fictional corpus only; labels are hand-authored, not user-validated.")
    lines.append("- 38 short memories are enough for a directional probe, not a benchmark.")
    lines.append("- MiniLM truncates to its observed 128-token limit.")
    lines.append("- Threshold calibration uses a small calibration split.")
    lines.append("- The experiment does not exercise the production SQL/pgvector path.")
    lines.append("- Shadow selection is offline and never changes a response.")
    lines.append("- No vectors or reports are committed; reports live under `reports/`.")
    lines.append("")
    return "\n".join(lines)
