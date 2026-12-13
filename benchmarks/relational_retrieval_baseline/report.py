"""JSON and Markdown rendering for the relational retrieval baseline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from benchmarks.relational_retrieval_baseline.metrics import redact_report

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


def _status(value: Any) -> str:
    if value is True:
        return "PASS"
    if value is False:
        return "FAIL"
    return "—"


def _stats_row(label: str, stats: dict[str, Any]) -> str:
    return (
        f"| {label} | {stats.get('n', 0)} | {_num(stats.get('mean'))} | "
        f"{_num(stats.get('p50'))} | {_num(stats.get('p95'))} | "
        f"{_num(stats.get('min'))} | {_num(stats.get('max'))} |"
    )


def _num(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _acceptance_table(report: dict[str, Any]) -> list[str]:
    acceptance = report["acceptance"]
    lines = [
        "| Criterion | Stage | Baseline | Threshold | Result | Note |",
        "|---|---|---:|---:|---|---|",
    ]
    for item in acceptance["criteria"]:
        threshold = item.get("threshold")
        if threshold is None and item.get("deferred_to"):
            threshold_text = "deferred"
        elif threshold is None:
            threshold_text = "case passes"
        else:
            threshold_text = f"{item.get('comparison', '')} {threshold}"
        note = item.get("deferred_to") or ""
        if item.get("known_baseline_failure"):
            note = f"B1 A/B target; {note}".strip()
        result = _status(item.get("met"))
        if item.get("known_baseline_failure") and item.get("met") is False:
            result = "B1 TARGET"
        lines.append(
            "| `{id}` | {stage} | {baseline} | {threshold} | {result} | {note} |".format(
                id=item["id"],
                stage=item["stage"],
                baseline=_cell(item.get("baseline_value")),
                threshold=_cell(threshold_text),
                result=result,
                note=_cell(note),
            )
        )
    return lines


def _case_detail(report: dict[str, Any], case: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    lines.append(f"### `{case['id']}` — {_cell(case.get('title'))}")
    lines.append("")
    lines.append(f"- Category: `{case['category']}`")
    if case.get("b1_scope"):
        lines.append(f"- B1 scope: `{case['b1_scope']}`")
    if case["setup_messages"]:
        lines.append(f"- Setup turns: {_cell(case['setup_messages'])}")
    lines.append(f"- Query: {_cell(case['query'])}")
    if case.get("probe"):
        lines.append(f"- Probe fixture: `{case['probe']}`")
    if case.get("notes"):
        lines.append(f"- Notes: {_cell(case['notes'])}")
    lines.append("")

    stages = case["stages"]
    interpretation = stages["query_interpretation"]
    resolution = stages["entity_resolution"]
    retrieval = stages["retrieval"]
    context = stages["context_construction"]["context"] or {}
    response = stages["response_generation"]
    trust = stages["trust_compliance"]

    lines.append(
        "- Query interpretation: initial `{initial}`, final `{final}`, "
        "lookup_requested=`{lookup}`".format(
            initial=_cell(interpretation["initial_route"]),
            final=_cell(interpretation["final_intent"]),
            lookup=interpretation["lookup_requested"],
        )
    )
    lines.append(
        "- Entity resolution: `{kind}`, person=`{person}`, candidates=`{candidates}`".format(
            kind=_cell(resolution.get("resolution")),
            person=_cell(resolution.get("person")),
            candidates=_cell(resolution.get("candidates")),
        )
    )
    lines.append(
        "- Retrieval: observed=`{observed}`, types=`{types}`, events=`{events}`".format(
            observed=retrieval["observed"],
            types=_cell(retrieval["types"]),
            events=retrieval.get("event_count", 0),
        )
    )
    lines.append(
        "- Context: counts=`{counts}`, policies=`{policies}`, chars=`{chars}`, "
        "sensitive_topic=`{sensitive}`".format(
            counts=_cell(context.get("counts")),
            policies=_cell(context.get("policies")),
            chars=context.get("chars"),
            sensitive=_cell(context.get("sensitive_topic_requested")),
        )
    )
    lines.append(
        "- Response: sources=`{sources}`; answer={answer}".format(
            sources=_cell(response.get("source_kinds")),
            answer=_cell(response.get("answer"), limit=600),
        )
    )
    lines.append(
        "- Trust: passed=`{passed}`, checks=`{checks}`".format(
            passed=trust["passed"],
            checks=trust["checks"],
        )
    )
    lines.append(
        "- Expected: intent=`{intent}`, resolution=`{resolution}`, "
        "ambiguity=`{ambiguity}`, gap=`{gap}`, sources=`{sources}`".format(
            intent=case["expected"]["intent"],
            resolution=_cell(case["expected"]["resolution"]),
            ambiguity=case["expected"]["ambiguity"],
            gap=case["expected"]["gap"],
            sources=_cell(case["expected"]["required_source_kinds"]),
        )
    )
    if case["differences"]:
        lines.append(
            f"- Differences ({len(case['differences'])}): "
            f"known={len(case['known_differences'])}, "
            f"unexpected={len(case['unexpected_differences'])}"
        )
        for difference in case["differences"]:
            marker = "known" if difference["known"] else "unexpected"
            measured = "" if difference["measured"] else " (not measured)"
            lines.append(
                f"  - `{difference['name']}` [{marker}{measured}]: "
                f"expected `{_cell(difference['expected'])}`, "
                f"actual `{_cell(difference['actual'])}`"
            )
    else:
        lines.append("- Differences: none")
    lines.append("")
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    metrics = report["metrics"]
    acceptance = report["acceptance"]
    lines: list[str] = []
    lines.append("# Relational Retrieval Baseline (B0)")
    lines.append("")
    lines.append(
        "Isolated, reproducible baseline for the relational query pipeline. "
        "Every case runs the production conversation service against an "
        "in-memory SQLite database seeded with the fictional example universe. "
        "No real LLM, network provider, production database, migration or "
        "`.env` file is used."
    )
    lines.append("")
    lines.append(f"- Schema: `{report['schema_version']}`")
    lines.append(f"- Generated: `{report['generated_at']}`")
    lines.append(f"- Python: `{report['environment']['python']}`")
    lines.append(f"- Platform: `{report['environment']['platform']}`")
    lines.append(f"- Database: `{report['environment']['database']}`")
    lines.append(f"- Cases: **{report['case_count']}**")
    lines.append(f"- Repetitions per case: `{report['environment']['repetitions']}`")
    lines.append(f"- Live provider calls: `{report['mode']['live_provider_calls']}`")
    lines.append("")
    lines.append(f"> {report['mode']['note']}")
    lines.append("")

    lines.append("## Acceptance summary")
    lines.append("")
    lines.append(
        f"**Baseline ready for B1:** "
        f"`{acceptance['baseline_ready_for_b']}` "
        f"({acceptance['summary']['b0_met']}/{acceptance['summary']['b0']} "
        "B0 criteria met)."
    )
    lines.append("")
    lines.extend(_acceptance_table(report))
    lines.append("")

    lines.append("## Aggregate metrics")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("|---|---:|")
    for key in (
        "case_count",
        "supported_case_count",
        "known_limitation_case_count",
        "supported_case_pass_rate",
        "unexpected_failures",
        "unexpected_difference_count",
        "known_difference_count",
        "intent_accuracy_supported",
        "resolution_accuracy_supported",
        "candidate_accuracy_supported",
        "ambiguity_accuracy_supported",
        "gap_accuracy_supported",
        "context_kind_pass_rate",
        "source_kind_pass_rate",
        "answer_expectation_pass_rate",
        "epistemic_label_pass_rate",
        "source_validity_rate",
        "withholding_accuracy",
        "sensitive_leak_count",
        "no_invention_violation_count",
        "context_within_budget_rate",
        "trust_check_pass_rate",
    ):
        value = metrics.get(key)
        if isinstance(value, float):
            value = f"{value:.3f}"
        lines.append(f"| `{key}` | {_cell(value)} |")
    lines.append("")

    lines.append("### Measured distributions")
    lines.append("")
    lines.append("| Series | n | mean | p50 | p95 | min | max |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    lines.append(_stats_row("Latency (ms)", metrics["latency_ms"]))
    lines.append(_stats_row("SQL statements / turn", metrics["sql"]["total"]))
    lines.append(_stats_row("SQL SELECT / turn", metrics["sql"]["select"]))
    lines.append(_stats_row("SQL writes / turn", metrics["sql"]["writes"]))
    lines.append(_stats_row("Context chars", metrics["context"]["chars"]))
    lines.append(_stats_row("Context items", metrics["context"]["items"]))
    lines.append(_stats_row("Answer chars", metrics["answer_chars"]))
    lines.append(_stats_row("Source count", metrics["source_count"]))
    lines.append("")

    lines.append("### Cases by category")
    lines.append("")
    lines.append(
        "| Category | Cases | Passed | Known limitations | Unexpected failures |"
    )
    lines.append("|---|---:|---:|---:|---:|")
    for category, item in metrics["by_category"].items():
        lines.append(
            f"| `{category}` | {item['cases']} | {item['passed']} | "
            f"{item['known_limitation']} | {item['unexpected_failures']} |"
        )
    lines.append("")

    lines.append("## Case results")
    lines.append("")
    lines.append(
        "| Case | Category | Query | Intent (expected → actual) | "
        "Resolution (expected → actual) | Sources | Differences |"
    )
    lines.append("|---|---|---|---|---|---|---:|")
    for case in report["cases"]:
        expected = case["expected"]
        actual = case["actual"]
        lines.append(
            "| `{id}` | `{category}` | {query} | {ei} → {ai} | {er} → {ar} | "
            "{sources} | {diff} |".format(
                id=case["id"],
                category=case["category"],
                query=_cell(case["query"]),
                ei=expected["intent"],
                ai=actual["intent"],
                er=_cell(expected["resolution"]),
                ar=_cell(actual["resolution"]),
                sources=_cell(actual["source_kinds"]),
                diff=len(case["differences"]),
            )
        )
    lines.append("")

    lines.append("## Known expected gaps")
    lines.append("")
    known = [case for case in report["cases"] if case["category"] == "limitation"]
    for scope, heading in (
        (
            "relational_expansion",
            "### B1 relational-expansion targets (A vs B)",
        ),
        ("follow_up", "### Non-B1 follow-up limitations"),
    ):
        scoped = [case for case in known if case.get("b1_scope") == scope]
        lines.append(heading)
        lines.append("")
        if not scoped:
            lines.append("None recorded.")
            lines.append("")
            continue
        lines.append("| Case | Query | Known differences |")
        lines.append("|---|---|---|")
        for case in scoped:
            lines.append(
                f"| `{case['id']}` | {_cell(case['query'])} | "
                f"{_cell([d['name'] for d in case['known_differences']])} |"
            )
        lines.append("")
    other = [case for case in known if case.get("b1_scope") is None]
    if other:
        lines.append("### Other known limitations")
        lines.append("")
        lines.append("| Case | Query | Known differences |")
        lines.append("|---|---|---|")
        for case in other:
            lines.append(
                f"| `{case['id']}` | {_cell(case['query'])} | "
                f"{_cell([d['name'] for d in case['known_differences']])} |"
            )
        lines.append("")

    unexpected = [case for case in report["cases"] if case["unexpected_failure"]]
    lines.append("## Unexpected failures")
    lines.append("")
    if not unexpected:
        lines.append("No unexpected failures.")
    else:
        lines.append("| Case | Unexpected differences |")
        lines.append("|---|---|")
        for case in unexpected:
            lines.append(
                f"| `{case['id']}` | "
                f"{_cell([d['name'] for d in case['unexpected_differences']])} |"
            )
    lines.append("")

    lines.append("## Case details")
    lines.append("")
    for case in report["cases"]:
        lines.extend(_case_detail(report, case))

    lines.append("## Limitations and measurement scope")
    lines.append("")
    lines.append("| Limitation | Measured | Reason |")
    lines.append("|---|---|---|")
    for limitation in report["limitations"]:
        lines.append(
            f"| `{limitation['id']}` | {limitation['measured']} | "
            f"{_cell(limitation['reason'])} |"
        )
    lines.append("")

    lines.append("## Deferred tests")
    lines.append("")
    for item in report["deferred_tests"]:
        lines.append(f"### `{item['id']}` ({item['profile']})")
        lines.append("")
        lines.append(_cell(item["description"]))
        lines.append("")
        lines.append("```bash")
        lines.append(item["command"])
        lines.append("```")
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
        "  .venv/bin/python -m benchmarks.relational_retrieval_baseline.run "
        "--repetitions 3"
    )
    lines.append("```")
    lines.append("")
    lines.append(
        "The runner writes JSON and Markdown reports to "
        "`/tmp/memo-relational-baseline/` by default. Override with `--json` "
        "and `--markdown`."
    )
    lines.append("")
    return "\n".join(lines)


def write_report(
    report: dict[str, Any],
    *,
    json_path: Path,
    markdown_path: Path,
    include_free_text: bool = False,
) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    safe_report = redact_report(report, include_free_text=include_free_text)
    json_path.write_text(
        json.dumps(safe_report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(render_markdown(safe_report) + "\n", encoding="utf-8")


__all__ = ["render_markdown", "write_report"]
