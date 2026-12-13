"""Command-line entry point for the isolated B2 retrieval lab.

Usage::

    env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
      MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
      PYTHONDONTWRITEBYTECODE=1 \
      .venv/bin/python -m benchmarks.relational_retrieval_b2.run

The runner forces a process-local development profile, clears the admin/session
secrets, ignores ``MEMO_TEST_DATABASE_URL`` and never reads or writes ``.env``.
Reports go to ``/tmp/memo-relational-b2/`` by default.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

DEFAULT_OUTPUT_DIR = Path("/tmp/memo-relational-b2")


def _prepare_environment() -> None:
    os.environ["MEMO_ENVIRONMENT"] = "development"
    os.environ["MEMO_ADMIN_PASSWORD"] = ""
    os.environ["MEMO_CHAT_SESSION_SECRET"] = ""
    os.environ.pop("MEMO_TEST_DATABASE_URL", None)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the isolated B2 relational-retrieval lab."
    )
    parser.add_argument(
        "--repetitions",
        type=int,
        default=3,
        help="Measured repetitions per case (default: 3).",
    )
    parser.add_argument(
        "--case",
        default=None,
        help="Comma-separated case ids (default: all 15).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=DEFAULT_OUTPUT_DIR / "b2_report.json",
        help="JSON report path.",
    )
    parser.add_argument(
        "--markdown",
        type=Path,
        default=DEFAULT_OUTPUT_DIR / "b2_report.md",
        help="Markdown report path.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when a case check or a safety invariant fails.",
    )
    return parser.parse_args()


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def main() -> int:
    args = _parse_args()
    _prepare_environment()

    from benchmarks.relational_retrieval_b2.cases import CASES_BY_ID
    from benchmarks.relational_retrieval_b2.harness import run_benchmark
    from benchmarks.relational_retrieval_b2.report import write_report

    case_ids = None
    if args.case:
        case_ids = tuple(item.strip() for item in args.case.split(",") if item.strip())
        missing = [case_id for case_id in case_ids if case_id not in CASES_BY_ID]
        if missing:
            raise SystemExit(f"unknown case id(s): {', '.join(missing)}")

    report = asyncio.run(run_benchmark(case_ids=case_ids, repetitions=args.repetitions))
    write_report(
        report,
        json_path=args.json.resolve(),
        markdown_path=args.markdown.resolve(),
    )

    metrics = report["metrics"]
    print(f"Cases: {report['case_count']}")
    print(f"Repetitions per case: {report['environment']['repetitions']}")
    print(f"Authorization accuracy: {_fmt(metrics['authorization_accuracy'])}")
    print(f"Ambiguity accuracy: {_fmt(metrics['ambiguity_accuracy'])}")
    print(f"Resolution accuracy: {_fmt(metrics['resolution_accuracy'])}")
    print(
        "Retrieval micro recall A0/B-safe/B-lab (positive cases): "
        f"{_fmt(metrics['retrieval_micro_recall_a'])}/"
        f"{_fmt(metrics['retrieval_micro_recall_b_safe'])}/"
        f"{_fmt(metrics['retrieval_micro_recall_b'])}"
    )
    print(
        "Retrieval micro precision A0/B-safe/B-lab (positive cases): "
        f"{_fmt(metrics['retrieval_micro_precision_a'])}/"
        f"{_fmt(metrics['retrieval_micro_precision_b_safe'])}/"
        f"{_fmt(metrics['retrieval_micro_precision_b'])}"
    )
    print(
        "Retrieval macro precision B-safe/B-lab (abstentions): "
        f"{_fmt(metrics['retrieval_macro_precision_b_safe'])} "
        f"({metrics['retrieval_macro_precision_abstentions_b_safe']})/"
        f"{_fmt(metrics['retrieval_macro_precision_b'])} "
        f"({metrics['retrieval_macro_precision_abstentions_b']})"
    )
    print(
        "Case resolution rate B-safe/B-lab: "
        f"{_fmt(metrics['case_resolution_rate_b_safe'])}/"
        f"{_fmt(metrics['case_resolution_rate_b'])}"
    )
    print(
        "Negative false-positive/abstention (B-safe): "
        f"{_fmt(metrics['negative_false_positive_rate_b_safe'])}/"
        f"{_fmt(metrics['negative_correct_abstention_rate_b_safe'])}"
    )
    print(
        "False-positive rate on negatives (B-safe/B-lab): "
        f"{_fmt(metrics['false_positive_b_safe_rate_negatives'])}/"
        f"{_fmt(metrics['false_positive_b_rate_negatives'])}"
    )
    print(
        "Latency p50/p95 A0: "
        f"{_fmt(metrics['latency_a_ms']['p50'])}/"
        f"{_fmt(metrics['latency_a_ms']['p95'])} ms"
    )
    print(
        "Latency p50/p95 B-safe: "
        f"{_fmt(metrics['latency_b_safe_ms']['p50'])}/"
        f"{_fmt(metrics['latency_b_safe_ms']['p95'])} ms"
    )
    print(
        "Latency p50/p95 B-lab: "
        f"{_fmt(metrics['latency_b_ms']['p50'])}/"
        f"{_fmt(metrics['latency_b_ms']['p95'])} ms"
    )
    print(
        "SQL SELECT mean A0/B-safe/B-lab: "
        f"{_fmt(metrics['sql_select_a']['mean'])}/"
        f"{_fmt(metrics['sql_select_b_safe']['mean'])}/"
        f"{_fmt(metrics['sql_select_b']['mean'])}"
    )
    print(f"Blocked reasons: {metrics['blocked_reason_counts']}")
    print(f"JSON report: {args.json.resolve()}")
    print(f"Markdown report: {args.markdown.resolve()}")

    failed_checks = [
        (case["id"], name)
        for case in report["cases"]
        for name, value in case["checks"].items()
        if value is False
    ]
    failed_safety = [
        f"{prefix}.{key}"
        for prefix, values in (
            ("b_lab", metrics["safety"]),
            ("b_safe", metrics.get("safety_safe", {})),
        )
        for key, value in values.items()
        if value is not None and value < 1.0
    ]
    print(f"Failed case checks: {failed_checks}")
    print(f"Failed safety invariants: {failed_safety}")
    if args.strict and (failed_checks or failed_safety):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
