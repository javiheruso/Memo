"""JSON and Markdown rendering for the B2 retrieval lab."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_MAX_CELL = 320


def _cell(value: Any, *, limit: int = _MAX_CELL) -> str:
    if value is None:
        text = "—"
    elif isinstance(value, (list, tuple)):
        text = ", ".join(str(item) for item in value) or "—"
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        text = str(value)
    text = text.replace("|", "\\|").replace("\n", " ").strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _num(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _stats_row(label: str, value: dict[str, Any]) -> str:
    return (
        f"| {label} | {value.get('n', 0)} | {_num(value.get('mean'))} | "
        f"{_num(value.get('p50'))} | {_num(value.get('p95'))} | "
        f"{_num(value.get('min'))} | {_num(value.get('max'))} |"
    )


def render_markdown(report: dict[str, Any]) -> str:
    metrics = report["metrics"]
    lines: list[str] = []
    lines.append("# Relational Retrieval Lab (B2)")
    lines.append("")
    lines.append(
        "Retrieval-level evaluation of the isolated B2 one-hop retriever. "
        "**A0** is `max_hops=0` (retrieval no-op; not the B0 conversation "
        "baseline). **B-safe** is `max_hops=1` with the production-safe default "
        "scope (`allow_unclassified=False`). **B-lab** is `max_hops=1` with the "
        "case's explicit lab opt-in. No conversation pipeline, natural-language "
        "parser, real LLM, real database, migration or `.env` is used."
    )
    lines.append("")
    lines.append(f"- Schema: `{report['schema_version']}`")
    lines.append(f"- Python: `{report['environment']['python']}`")
    lines.append(f"- Platform: `{report['environment']['platform']}`")
    lines.append(f"- Database: `{report['environment']['database']}`")
    lines.append(f"- A mode: `{report['environment']['a_mode']}`")
    lines.append(f"- B-safe mode: `{report['environment'].get('b_safe_mode')}`")
    lines.append(f"- B-lab mode: `{report['environment']['b_mode']}`")
    lines.append(f"- Cases: **{report['case_count']}**")
    lines.append(f"- Repetitions per case: `{report['environment']['repetitions']}`")
    lines.append("")

    lines.append("## Capability boundary")
    lines.append("")
    lines.append("| Capability | Status | Description |")
    lines.append("|---|---|---|")
    for key, item in report["capabilities"].items():
        lines.append(f"| `{key}` | {item['status']} | {_cell(item['description'])} |")
    lines.append("")

    lines.append("## Aggregate retrieval metrics")
    lines.append("")
    lines.append(
        "Micro precision/recall aggregate counters over positive cases. Macro "
        "recall averages per-case recall (an abstention on a positive case is "
        "0.0). Macro precision averages only cases that authorized something, "
        "and its abstention count is reported so a mean of 1.0 is never shown "
        "without context. A zero precision denominator is N/A, never 1.0. "
        "Negative/security cases are scored by false-positive rate and correct "
        "abstention only. Evidence volume counts distinct backing record ids "
        "(``Evidence`` or ``FactEvidence``), counted once per report. Path "
        "precision compares the real ``PathHop`` kind/type/role/origin/target "
        "and evidence ids, so the same target through the wrong path scores 0."
    )
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("|---|---:|")
    for key in (
        "case_count",
        "retrieval_positive_case_count",
        "negative_case_count",
        "authorization_accuracy",
        "authorization_safe_negative_accuracy",
        "ambiguity_accuracy",
        "resolution_accuracy",
        "candidate_accuracy",
        "block_accuracy",
        "blocked_target_accuracy",
        "fact_accuracy",
        "exclusion_accuracy",
        "sensitivity_accuracy",
        "trust_accuracy",
        "retrieval_micro_precision_a",
        "retrieval_micro_precision_b_safe",
        "retrieval_micro_precision_b",
        "retrieval_micro_recall_a",
        "retrieval_micro_recall_b_safe",
        "retrieval_micro_recall_b",
        "retrieval_macro_recall_a",
        "retrieval_macro_recall_b_safe",
        "retrieval_macro_recall_b",
        "retrieval_macro_precision_a",
        "retrieval_macro_precision_b_safe",
        "retrieval_macro_precision_b",
        "retrieval_macro_precision_abstentions_a",
        "retrieval_macro_precision_abstentions_b_safe",
        "retrieval_macro_precision_abstentions_b",
        "case_resolution_rate_a",
        "case_resolution_rate_b_safe",
        "case_resolution_rate_b",
        "negative_false_positive_rate_b_safe",
        "negative_false_positive_rate_b",
        "negative_correct_abstention_rate_b_safe",
        "negative_correct_abstention_rate_b",
        "retrieval_recall_a_mean",
        "retrieval_recall_b_mean",
        "retrieval_recall_b_safe_mean",
        "retrieval_precision_a_mean",
        "retrieval_precision_b_mean",
        "retrieval_precision_b_safe_mean",
        "path_precision_a_mean",
        "path_precision_b_mean",
        "path_precision_b_safe_mean",
        "irrelevance_a_total",
        "irrelevance_b_total",
        "irrelevance_b_safe_total",
        "false_positive_b_rate_negatives",
        "false_positive_b_safe_rate_negatives",
        "duplicates_a_total",
        "duplicates_b_total",
        "duplicates_b_safe_total",
        "evidence_pressure_a_mean",
        "evidence_pressure_b_mean",
        "evidence_pressure_b_safe_mean",
        "evidence_examined_volume_a_total",
        "evidence_examined_volume_b_total",
        "evidence_examined_volume_b_safe_total",
        "authorized_unclassified_total",
        "authorized_classified_total",
        "authorized_unclassified_b_safe_total",
        "authorized_classified_b_safe_total",
        "incremental_sql_mean",
        "incremental_latency_mean",
        "incremental_result_size_mean",
    ):
        value = metrics.get(key)
        if isinstance(value, float):
            value = f"{value:.3f}"
        lines.append(f"| `{key}` | {_cell(value)} |")
    lines.append("")

    lines.append("### Block reasons")
    lines.append("")
    if metrics["blocked_reason_counts"]:
        lines.append("| Reason | Count |")
        lines.append("|---|---:|")
        for reason, count in sorted(metrics["blocked_reason_counts"].items()):
            lines.append(f"| `{reason}` | {count} |")
    else:
        lines.append("No blocked evidence.")
    lines.append("")

    lines.append("### Trust labels of authorized evidence")
    lines.append("")
    if metrics["trust_counts"]:
        lines.append("| Trust | Count |")
        lines.append("|---|---:|")
        for trust, count in sorted(metrics["trust_counts"].items()):
            lines.append(f"| `{trust}` | {count} |")
    else:
        lines.append("No authorized evidence.")
    lines.append("")

    lines.append("### Safety invariants")
    lines.append("")
    lines.append("| Invariant | Pass rate |")
    lines.append("|---|---:|")
    for key, value in metrics["safety"].items():
        lines.append(f"| `{key}` | {_num(value)} |")
    lines.append("")

    lines.append("### B-safe default safety invariants")
    lines.append("")
    lines.append("| Invariant | Pass rate |")
    lines.append("|---|---:|")
    for key, value in metrics.get("safety_safe", {}).items():
        lines.append(f"| `{key}` | {_num(value)} |")
    lines.append("")

    lines.append("### Measured distributions")
    lines.append("")
    lines.append("| Series | n | mean | p50 | p95 | min | max |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    lines.append(_stats_row("A0 latency (ms)", metrics["latency_a_ms"]))
    lines.append(_stats_row("B-safe latency (ms)", metrics["latency_b_safe_ms"]))
    lines.append(_stats_row("B-lab latency (ms)", metrics["latency_b_ms"]))
    lines.append(_stats_row("A0 SQL SELECT", metrics["sql_select_a"]))
    lines.append(_stats_row("B-safe SQL SELECT", metrics["sql_select_b_safe"]))
    lines.append(_stats_row("B-lab SQL SELECT", metrics["sql_select_b"]))
    lines.append(_stats_row("A0 result size", metrics["result_size_a"]))
    lines.append(_stats_row("B-safe result size", metrics["result_size_b_safe"]))
    lines.append(_stats_row("B-lab result size", metrics["result_size_b"]))
    lines.append("")

    lines.append("## Per-case A/B")
    lines.append("")
    lines.append(
        "| Case | Op | Expected targets | A0 targets | B-safe targets | B-lab targets | "
        "Recall B-lab | Precision B-lab | Path precision B-lab | Blocked B-lab | "
        "Resolution | Ambiguity |"
    )
    lines.append("|---|---|---|---|---|---|---:|---:|---:|---:|---|---|")
    for case in report["cases"]:
        expected = case["expected"]
        metrics_case = case["metrics"]
        lines.append(
            "| `{id}` | `{op}` | {exp} | {a} | {bs} | {b} | {rec} | {prec} | "
            "{path} | {blocked} | {res} | {amb} |".format(
                id=case["id"],
                op=case["operation"],
                exp=_cell(expected["targets"]),
                a=_cell(case["actual"]["a_targets"]),
                bs=_cell(case["actual"].get("b_safe_targets")),
                b=_cell(case["actual"]["b_targets"]),
                rec=_num(metrics_case["coverage_b"]),
                prec=_num(metrics_case["precision_b"]),
                path=_num(metrics_case.get("path_precision_b")),
                blocked=case["actual"]["blocked"],
                res=case["actual"]["resolution"],
                amb=case["actual"]["ambiguity"],
            )
        )
    lines.append("")

    lines.append("## Checks and blocked reasons")
    lines.append("")
    lines.append("| Case | Checks | Block reasons | Blocked count | Facts |")
    lines.append("|---|---|---|---|---|")
    for case in report["cases"]:
        passed = [name for name, value in case["checks"].items() if value is True]
        failed = [name for name, value in case["checks"].items() if value is False]
        checks = f"pass={len(passed)}"
        if failed:
            checks += f", fail={','.join(failed)}"
        lines.append(
            f"| `{case['id']}` | {checks} | "
            f"{_cell(case['actual']['block_reasons'])} | "
            f"{case['actual'].get('b_blocked_count', 0)} | "
            f"{_cell(case['actual']['facts'])} |"
        )
    lines.append("")

    lines.append("## Case descriptions")
    lines.append("")
    for case in report["cases"]:
        lines.append(f"### `{case['id']}`")
        lines.append("")
        lines.append(case["description"])
        lines.append("")
        lines.append(
            f"- Scope: allow_unclassified=`{case['allow_unclassified']}`, "
            f"require_verified=`{case['require_verified']}`"
        )
        lines.append(
            f"- Expected: targets=`{_cell(case['expected']['targets'])}`, "
            f"resolution=`{case['expected']['resolution']}`, "
            f"ambiguity=`{case['expected']['ambiguity']}`"
        )
        lines.append(
            f"- A: targets=`{_cell(case['actual']['a_targets'])}`; "
            f"B: targets=`{_cell(case['actual']['b_targets'])}`"
        )
        lines.append("")

    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append(
        "env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= "
        "MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development "
        "PYTHONDONTWRITEBYTECODE=1 \\"
    )
    lines.append(
        "  .venv/bin/python -m benchmarks.relational_retrieval_b2.run --repetitions 3"
    )
    lines.append("```")
    lines.append("")
    lines.append(
        "Reports are written to `/tmp/memo-relational-b2/` by default. The "
        "runner is isolated and never touches `.env` or `recursos/`."
    )
    lines.append("")
    return "\n".join(lines)


def write_report(
    report: dict[str, Any],
    *,
    json_path: Path,
    markdown_path: Path,
) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(render_markdown(report) + "\n", encoding="utf-8")


__all__ = ["render_markdown", "write_report"]
