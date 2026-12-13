"""Command-line entry point for the B0 relational retrieval baseline.

Usage::

    env -u MEMO_TEST_DATABASE_URL MEMO_ADMIN_PASSWORD= \
      MEMO_CHAT_SESSION_SECRET= MEMO_ENVIRONMENT=development \
      PYTHONDONTWRITEBYTECODE=1 \
      .venv/bin/python -m benchmarks.relational_retrieval_baseline.run

The runner is isolated: it forces a development app environment, clears the
admin/session secrets for the process, ignores ``MEMO_TEST_DATABASE_URL`` unless
an explicit database URL is passed, and never reads or writes ``.env``. Reports
go to ``/tmp/memo-relational-baseline/`` by default.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

DEFAULT_OUTPUT_DIR = Path("/tmp/memo-relational-baseline")


def _prepare_environment() -> None:
    """Force a process-local development profile before importing app code.

    These values never read or modify ``.env``. They keep the isolated runner
    independent from whatever security settings the developer has locally.
    """
    os.environ["MEMO_ENVIRONMENT"] = "development"
    os.environ["MEMO_ADMIN_PASSWORD"] = ""
    os.environ["MEMO_CHAT_SESSION_SECRET"] = ""
    os.environ.pop("MEMO_TEST_DATABASE_URL", None)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the isolated B0 relational retrieval baseline."
    )
    parser.add_argument(
        "--repetitions",
        type=int,
        default=3,
        help="Fresh-conversation repetitions per case (default: 3).",
    )
    parser.add_argument(
        "--case",
        default=None,
        help="Comma-separated case ids (default: all).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=DEFAULT_OUTPUT_DIR / "baseline_report.json",
        help="JSON report path.",
    )
    parser.add_argument(
        "--markdown",
        type=Path,
        default=DEFAULT_OUTPUT_DIR / "baseline_report.md",
        help="Markdown report path.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=(
            "Optional explicit database URL. External URLs must contain 'test' "
            "and require --allow-external."
        ),
    )
    parser.add_argument(
        "--allow-external",
        action="store_true",
        help="Allow an external test database URL.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when there are unexpected failures or B0 is not ready.",
    )
    parser.add_argument(
        "--include-protected-free-text",
        action="store_true",
        help=(
            "Persist protected grounding/naturality free text (answers, query, "
            "setup turns, context/fact/memory text) in the reports. The default "
            "report is minimal and never persists that content."
        ),
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    _prepare_environment()

    from benchmarks.relational_retrieval_baseline.cases import select_cases
    from benchmarks.relational_retrieval_baseline.harness import run_benchmark
    from benchmarks.relational_retrieval_baseline.report import write_report

    case_ids = None
    if args.case:
        case_ids = tuple(item.strip() for item in args.case.split(",") if item.strip())
        # Validate early so a typo does not start a long run.
        select_cases(case_ids)

    report = asyncio.run(
        run_benchmark(
            case_ids=case_ids,
            repetitions=args.repetitions,
            database_url=args.database_url,
            allow_external=args.allow_external,
        )
    )
    write_report(
        report,
        json_path=args.json.resolve(),
        markdown_path=args.markdown.resolve(),
        include_free_text=args.include_protected_free_text,
    )

    metrics = report["metrics"]
    acceptance = report["acceptance"]
    print(f"Cases: {report['case_count']}")
    print(f"Repetitions per case: {report['environment']['repetitions']}")
    print(
        f"Baseline ready for B1: {acceptance['baseline_ready_for_b']} "
        f"({acceptance['summary']['b0_met']}/{acceptance['summary']['b0']} B0 criteria)"
    )
    print(f"Unexpected failures: {metrics['unexpected_failures']}")
    print(f"Known limitation cases: {metrics['known_limitation_case_count']}")
    print(f"Supported case pass rate: {_fmt(metrics['supported_case_pass_rate'])}")
    print(
        "Latency ms p50/p95: "
        f"{_fmt(metrics['latency_ms']['p50'])}/"
        f"{_fmt(metrics['latency_ms']['p95'])}"
    )
    print(f"SQL statements mean: {_fmt(metrics['sql']['total']['mean'])}")
    print(
        "Context chars p50/p95: "
        f"{_fmt(metrics['context']['chars']['p50'])}/"
        f"{_fmt(metrics['context']['chars']['p95'])}"
    )
    print(f"Sensitive leaks: {metrics['sensitive_leak_count']}")
    print(f"JSON report: {args.json.resolve()}")
    print(f"Markdown report: {args.markdown.resolve()}")

    if args.strict and (
        metrics["unexpected_failures"] > 0 or not acceptance["baseline_ready_for_b"]
    ):
        return 1
    return 0


def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
