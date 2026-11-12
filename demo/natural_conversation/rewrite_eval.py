"""Bounded real-model evaluation of the experimental factual rewriter.

The harness drives the real ``POST /api/v1/chat`` route with a disposable
in-memory SQLite database and the fictional natural-conversation seed. It
captures the exact ``AnswerContext`` and deterministic draft for each scripted
turn, then asks the local OpenAI-compatible model to restyle only the eligible
verified person/fact drafts. Each attempt records the draft, the rewrite, the
acceptance decision and reasons, the detected alteration classes, whether the
source list stayed identical, the latency and a small naturalness heuristic.

Only fictional demo data is used. The report is written under
``/tmp/memo-rewrite-eval`` by default and is not a tracked repository artifact.

Run it explicitly, with a local server already serving the model::

    python -m demo.natural_conversation.rewrite_eval \
        --base-url http://127.0.0.1:11434/v1 \
        --model qwen2.5:7b-instruct \
        --attempts 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

# Pin a disposable, non-network database before importing application settings.
os.environ["MEMO_ENVIRONMENT"] = "development"
os.environ["MEMO_DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["MEMO_RESPONDER"] = "deterministic"
os.environ["MEMO_EMBEDDER"] = "deterministic"
os.environ["MEMO_AUTO_MIGRATE"] = "false"
os.environ["MEMO_INTERPRETER"] = ""
os.environ["MEMO_INTERPRETER_BASE_URL"] = ""
os.environ["MEMO_INTERPRETER_API_KEY"] = ""
os.environ["MEMO_INTERPRETER_MODEL"] = ""
os.environ["MEMO_EMBEDDER_BASE_URL"] = ""
os.environ["MEMO_EMBEDDER_API_KEY"] = ""
os.environ["MEMO_TTS"] = "disabled"
os.environ["MEMO_STT"] = "disabled"
os.environ["MEMO_STT_BASE_URL"] = ""
os.environ["MEMO_STT_MODEL"] = ""
os.environ["MEMO_STT_API_KEY"] = ""
os.environ.pop("MEMO_LLM_BASE_URL", None)
os.environ.pop("MEMO_LLM_API_KEY", None)

import httpx
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.db.base import Base
from app.domain.conversation_context import ConversationStyle, ConversationTurn
from app.llm.base import Responder, Response
from app.llm.deterministic import DeterministicResponder
from app.llm.factual_rewrite import (
    FactualRewriter,
    apply_rewrite,
    is_rewrite_eligible,
)
from app.llm.provider import get_responder
from app.main import app
from app.retrieval.context_builder import AnswerContext
from demo.natural_conversation.scenarios import API
from demo.natural_conversation.seed import seed_natural_demo

DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_MODEL = "qwen2.5:7b-instruct"
DEFAULT_OUTPUT_DIR = Path(tempfile.gettempdir()) / "memo-rewrite-eval"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Every message targets one independent turn. Each becomes a fresh
# conversation, so no history or follow-up state influences the draft.
# Person and fact turns are the only classes the rewriter may touch.
SCRIPTED_TURNS: tuple[tuple[str, str], ...] = (
    ("person_antonio", "¿Quién era Antonio?"),
    ("person_carmen", "¿Quién era Carmen?"),
    ("person_maria", "¿Quién es María?"),
    ("person_javi", "¿Quién es Javi?"),
    ("person_paco", "¿Quién es Paco Navarro?"),
    ("fact_antonio_hobby", "¿Qué aficiones tiene Antonio?"),
    ("fact_antonio_occupation", "¿Cuál era el oficio de Antonio?"),
    ("fact_antonio_residence", "¿Dónde vivió Antonio?"),
    ("fact_antonio_general", "¿Qué datos tienes de Antonio?"),
    ("fact_carmen_preference", "¿Qué aficiones tiene Carmen?"),
    ("fact_carmen_move", "¿Dónde vivió Carmen?"),
    ("fact_carmen_general", "¿Qué datos tienes de Carmen?"),
    ("fact_maria_occupation", "¿Cuál era el oficio de María?"),
    ("fact_maria_general", "¿Qué datos tienes de María?"),
)


@dataclass
class DraftCapture:
    label: str
    intent: str
    context: AnswerContext
    draft: Response


class CapturingDeterministicResponder(Responder):
    """Run the real deterministic responder and record what it produced."""

    def __init__(self) -> None:
        self._inner = DeterministicResponder()
        self.captures: list[DraftCapture] = []

    async def respond(
        self,
        context: AnswerContext,
        *,
        message: str | None = None,
        history: Sequence[ConversationTurn] = (),
        style: ConversationStyle | None = None,
    ) -> Response:
        response = await self._inner.respond(
            context, message=message, history=history, style=style
        )
        self.captures.append(
            DraftCapture(
                label="",
                intent=context.intent.value,
                context=context,
                draft=response,
            )
        )
        return response


@dataclass
class AttemptRecord:
    index: int
    label: str
    intent: str
    draft: str
    rewritten: str
    accepted: bool
    reasons: list[str]
    sources_equal: bool
    source_count: int
    latency_ms: float
    naturalness: str
    defect: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "label": self.label,
            "intent": self.intent,
            "draft": self.draft,
            "rewritten": self.rewritten,
            "accepted": self.accepted,
            "reasons": self.reasons,
            "sources_equal": self.sources_equal,
            "source_count": self.source_count,
            "latency_ms": round(self.latency_ms, 1),
            "naturalness": self.naturalness,
            "defect": self.defect,
        }


def _normalized(text: str) -> str:
    return " ".join(text.split())


def _naturalness(draft: str, rewritten: str, accepted: bool) -> str:
    if not accepted:
        return "not_assessed_rejected"
    left = _normalized(draft)
    right = _normalized(rewritten)
    if left == right:
        return "identical"
    if sorted(left.lower().split()) == sorted(right.lower().split()):
        return "reordered_same_words"
    if len(right) > len(left) + 15:
        return "expanded_framing"
    return "function_words_changed"


def _sources_equal(left, right) -> bool:
    return [
        (source.entity_type, source.entity_id, source.usage_type)
        for source in left
    ] == [
        (source.entity_type, source.entity_id, source.usage_type)
        for source in right
    ]


async def _capture_drafts(factory: async_sessionmaker[AsyncSession]) -> list[DraftCapture]:
    responder = CapturingDeterministicResponder()

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_responder] = lambda: responder
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://demo"
        ) as client:
            for label, message in SCRIPTED_TURNS:
                before = len(responder.captures)
                response = await client.post(API, json={"message": message})
                if response.status_code != 200:
                    raise RuntimeError(
                        f"{label} returned HTTP {response.status_code}"
                    )
                if len(responder.captures) == before:
                    continue
                capture = responder.captures[-1]
                capture.label = label
    finally:
        app.dependency_overrides.clear()
    return responder.captures


async def run_evaluation(
    base_url: str,
    model: str,
    *,
    timeout_seconds: float = 60.0,
    attempts: int = 2,
) -> dict[str, object]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            await seed_natural_demo(session)

        captures = await _capture_drafts(factory)
        eligible = [
            capture
            for capture in captures
            if is_rewrite_eligible(capture.context, capture.draft)
        ]
        ineligible = [capture for capture in captures if capture not in eligible]

        rewriter = FactualRewriter(
            base_url=base_url,
            model=model,
            timeout_seconds=timeout_seconds,
        )
        records: list[AttemptRecord] = []
        index = 0
        for capture in eligible:
            for _ in range(attempts):
                index += 1
                started = time.perf_counter()
                try:
                    rewritten = await rewriter.rewrite(capture.draft.text)
                    latency_ms = (time.perf_counter() - started) * 1000
                except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
                    latency_ms = (time.perf_counter() - started) * 1000
                    records.append(
                        AttemptRecord(
                            index=index,
                            label=capture.label,
                            intent=capture.intent,
                            draft=capture.draft.text,
                            rewritten="",
                            accepted=False,
                            reasons=["model_error"],
                            sources_equal=True,
                            source_count=len(capture.draft.sources),
                            latency_ms=latency_ms,
                            naturalness="not_assessed_rejected",
                            defect="model_error",
                        )
                    )
                    continue

                result, assessment = apply_rewrite(
                    capture.draft, rewritten, capture.context
                )
                accepted = assessment.accepted
                records.append(
                    AttemptRecord(
                        index=index,
                        label=capture.label,
                        intent=capture.intent,
                        draft=capture.draft.text,
                        rewritten=rewritten.strip(),
                        accepted=accepted,
                        reasons=list(assessment.reasons),
                        sources_equal=_sources_equal(
                            result.sources, capture.draft.sources
                        ),
                        source_count=len(result.sources),
                        latency_ms=latency_ms,
                        naturalness=_naturalness(
                            capture.draft.text, rewritten, accepted
                        ),
                    )
                )

        return _summarize(
            records,
            base_url=base_url,
            model=model,
            captures=captures,
            eligible=eligible,
            ineligible=ineligible,
            attempts_per_draft=attempts,
        )
    finally:
        await engine.dispose()


def _summarize(
    records: list[AttemptRecord],
    *,
    base_url: str,
    model: str,
    captures: list[DraftCapture],
    eligible: list[DraftCapture],
    ineligible: list[DraftCapture],
    attempts_per_draft: int,
) -> dict[str, object]:
    latencies = [record.latency_ms for record in records]
    p95_index = max(0, round(0.95 * (len(latencies) - 1)))
    reasons: dict[str, int] = {}
    naturalness: dict[str, int] = {}
    for record in records:
        for reason in record.reasons:
            reasons[reason] = reasons.get(reason, 0) + 1
        naturalness[record.naturalness] = naturalness.get(record.naturalness, 0) + 1
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "base_url": base_url,
        "model": model,
        "attempts_per_draft": attempts_per_draft,
        "scripted_turns": len(captures),
        "eligible_drafts": len(eligible),
        "ineligible_drafts": len(ineligible),
        "attempts": len(records),
        "accepted": sum(1 for record in records if record.accepted),
        "rejected": sum(1 for record in records if not record.accepted),
        "acceptance_rate": round(
            sum(1 for record in records if record.accepted) / len(records), 3
        )
        if records
        else 0.0,
        "source_list_violations": sum(
            1 for record in records if not record.sources_equal
        ),
        "reason_counts": reasons,
        "naturalness_counts": naturalness,
        "latency_ms": {
            "mean": round(statistics.fmean(latencies), 1) if latencies else 0.0,
            "p95": round(sorted(latencies)[p95_index], 1) if latencies else 0.0,
            "max": round(max(latencies), 1) if latencies else 0.0,
        },
        "eligible_labels": [capture.label for capture in eligible],
        "records": [record.as_dict() for record in records],
    }


def _print_report(report: dict[str, object]) -> None:
    print(f"Factual rewriter evaluation ({report['model']} at {report['base_url']})")
    print("=" * 72)
    for record in report["records"]:  # type: ignore[index]
        status = "accepted" if record["accepted"] else "rejected"
        reasons = ",".join(record["reasons"]) or "-"
        print(
            f"[{record['index']:02d}] {record['label']:<26} "
            f"{record['latency_ms']:>8.1f} ms  {status:<8} {reasons}"
        )
    print("=" * 72)
    print(
        f"Eligible drafts: {report['eligible_drafts']} "
        f"({', '.join(report['eligible_labels'])})"
    )
    print(f"Attempts: {report['attempts']}")
    print(
        f"Accepted: {report['accepted']} "
        f"Rejected: {report['rejected']} "
        f"Rate: {report['acceptance_rate']:.1%}"
    )
    print(f"Reasons: {report['reason_counts']}")
    print(f"Naturalness: {report['naturalness_counts']}")
    print(f"Source-list violations: {report['source_list_violations']}")
    print(f"Latency: {report['latency_ms']}")


def _is_loopback(base_url: str) -> bool:
    return urlparse(base_url).hostname in _LOOPBACK_HOSTS


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument(
        "--attempts",
        type=int,
        default=2,
        help="rewrite attempts per eligible draft (minimum 20 total required)",
    )
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    args = parser.parse_args(argv)

    if not _is_loopback(args.base_url):
        print(
            "Refusing a non-loopback URL; no remote provider is contacted.",
            file=sys.stderr,
        )
        return 2
    if args.attempts < 1:
        print("--attempts must be at least 1", file=sys.stderr)
        return 2

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            probe = await client.get(f"{args.base_url.rstrip('/')}/models")
            probe.raise_for_status()
    except (httpx.HTTPError, ValueError) as exc:
        print(
            f"Local model server is unavailable at {args.base_url} "
            f"({type(exc).__name__}). Start it first; this script never does.",
            file=sys.stderr,
        )
        return 1

    report = await run_evaluation(
        args.base_url, args.model, timeout_seconds=args.timeout, attempts=args.attempts
    )
    if report["attempts"] < 20:
        print(
            f"Only {report['attempts']} attempts were made; the required "
            "minimum is 20. Increase --attempts.",
            file=sys.stderr,
        )
        return 3
    _print_report(report)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_path = output_dir / f"rewrite-eval-{stamp}.json"
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"Report: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
