"""Reproducible B3.2 evaluation runner for the protected conversation flow.

The runner creates (or connects to) an isolated PostgreSQL 16 + pgvector
instance, applies the project migrations, and for each corpus scenario:

1. truncates the fictional tables and seeds the existing natural demo;
2. applies the scenario's temporary fictional probes;
3. backfills deterministic embeddings so PostgreSQL uses pgvector;
4. executes the multi-turn conversation through the real protected
   ``POST /api/v1/chat`` route via ASGI, with ``MEMO_CHAT_LEGACY_LAB=false``,
   deterministic providers and no external network;
5. records raw answers, intents, sources, gaps, ambiguity, latency, SQL counts
   and assertion outcomes;
6. writes a raw JSON report and a generated Markdown report.

Usage::

    .venv/bin/python scripts/b3_2_eval/run.py

By default the runner starts and removes a disposable loopback-only container
named ``memo-b32-pg-*`` using the ``pgvector/pgvector:pg16`` image. It never
edits product code, configuration, demo data or benchmark files, and it runs
from a temporary working directory so the repository ``.env`` is not read.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CORPUS = SCRIPT_DIR / "corpus.json"
DEFAULT_JSON = SCRIPT_DIR / "results" / "b3_2_results.json"
DEFAULT_MARKDOWN = REPO_ROOT / "docs" / "b3.2-evaluation.md"

CHAT_API = "/api/v1/chat"
HEALTH_API = "/api/v1/health"
PG_IMAGE = "pgvector/pgvector:pg16"


class EvaluationBlocker(RuntimeError):
    """Raised when the isolated evaluation environment cannot be prepared."""


def _run_command(
    args: list[str], *, timeout: float = 30.0, check: bool = False
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        check=check,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_disposable_postgres() -> tuple[str, str]:
    """Start a disposable loopback-only pgvector container and return (name, url)."""
    docker = shutil.which("docker")
    if docker is None:
        raise EvaluationBlocker("docker executable not found on PATH")
    try:
        info = _run_command([docker, "info"], timeout=20.0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EvaluationBlocker(f"unable to run docker info: {exc}") from exc
    if info.returncode != 0:
        raise EvaluationBlocker(
            "docker daemon is unavailable: "
            + (info.stderr.strip() or info.stdout.strip() or "unknown error")
        )

    name = f"memo-b32-pg-{uuid.uuid4().hex[:8]}"
    user = "memo_b32"
    password = secrets.token_hex(16)
    database = "memo_b32_demo"
    port = _free_loopback_port()
    started = _run_command(
        [
            docker,
            "run",
            "-d",
            "--name",
            name,
            "-e",
            f"POSTGRES_USER={user}",
            "-e",
            f"POSTGRES_PASSWORD={password}",
            "-e",
            f"POSTGRES_DB={database}",
            "-p",
            f"127.0.0.1:{port}:5432",
            PG_IMAGE,
        ],
        timeout=120.0,
    )
    if started.returncode != 0:
        raise EvaluationBlocker(
            "unable to start isolated pgvector container: "
            + (started.stderr.strip() or started.stdout.strip() or "unknown error")
        )

    deadline = time.monotonic() + 60.0
    last_output = ""
    while time.monotonic() < deadline:
        probe = _run_command(
            [docker, "exec", name, "pg_isready", "-U", user, "-d", database],
            timeout=10.0,
        )
        last_output = probe.stdout.strip() or probe.stderr.strip()
        if probe.returncode == 0:
            url = (
                f"postgresql+psycopg://{user}:{password}"
                f"@127.0.0.1:{port}/{database}"
            )
            return name, url
        time.sleep(0.5)

    _run_command([docker, "rm", "-f", name], timeout=30.0)
    raise EvaluationBlocker(
        f"isolated PostgreSQL container did not become ready: {last_output}"
    )


def _validate_external_database_url(url: str) -> str:
    """Only accept an explicitly loopback, clearly disposable database URL."""
    raw = url.replace("postgresql+psycopg://", "postgresql://", 1)
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in {"postgresql", "postgres"}:
        raise EvaluationBlocker(
            "--database-url must use postgresql+psycopg:// or postgresql://"
        )
    if parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise EvaluationBlocker(
            "--database-url must point at loopback (127.0.0.1/localhost/::1)"
        )
    database = (parts.path or "").lstrip("/")
    if "b32" not in database.lower() and "demo" not in database.lower():
        raise EvaluationBlocker(
            "--database-url database name must contain 'b32' or 'demo'"
        )
    if database.lower() in {"memo", "memo_test"}:
        raise EvaluationBlocker("--database-url refuses ordinary memo databases")
    return url


def _configure_process(database_url: str) -> None:
    """Set the sanitized protected configuration before importing the app."""
    sys.dont_write_bytecode = True
    tempdir = tempfile.mkdtemp(prefix="memo-b32-eval-")
    os.chdir(tempdir)
    sys.path.insert(0, str(REPO_ROOT))

    admin_password = secrets.token_hex(24)
    chat_secret = secrets.token_hex(24)
    os.environ.update(
        {
            "MEMO_ENVIRONMENT": "development",
            "MEMO_DATABASE_URL": database_url,
            "MEMO_AUTO_MIGRATE": "false",
            "MEMO_CHAT_LEGACY_LAB": "false",
            "MEMO_RESPONDER": "deterministic",
            "MEMO_EMBEDDER": "deterministic",
            "MEMO_CLAIM_EXTRACTOR": "deterministic",
            "MEMO_CLAIM_GROUPER": "deterministic",
            "MEMO_CLAIM_CONTRADICTION_DETECTOR": "deterministic",
            "MEMO_INTERPRETER": "",
            "MEMO_LLM_BASE_URL": "",
            "MEMO_LLM_API_KEY": "",
            "MEMO_EMBEDDER_BASE_URL": "",
            "MEMO_EMBEDDER_API_KEY": "",
            "MEMO_STT": "",
            "MEMO_TTS": "",
            "MEMO_ADMIN_PASSWORD": admin_password,
            "MEMO_CHAT_SESSION_SECRET": chat_secret,
            "MEMO_CHAT_SESSION_KEY_ID": "b32v1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    os.environ.pop("MEMO_TEST_DATABASE_URL", None)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the B3.2 protected conversation evaluation."
    )
    parser.add_argument(
        "--corpus",
        type=Path,
        default=DEFAULT_CORPUS,
        help="Scenario corpus JSON (default: scripts/b3_2_eval/corpus.json).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=DEFAULT_JSON,
        help="Raw JSON results path.",
    )
    parser.add_argument(
        "--markdown",
        type=Path,
        default=DEFAULT_MARKDOWN,
        help="Generated Markdown report path.",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help=(
            "Explicit isolated loopback PostgreSQL URL. When omitted, the runner "
            "starts and removes a disposable pgvector/pgvector:pg16 container."
        ),
    )
    parser.add_argument(
        "--only",
        default=None,
        help="Comma-separated scenario ids to execute (default: all).",
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# Database, probes and actions (app imports happen after environment setup)
# ---------------------------------------------------------------------------


def _build_keys(universe: Any) -> dict[str, uuid.UUID]:
    keys: dict[str, uuid.UUID] = {}
    for category in (
        "person",
        "source",
        "relationship",
        "fact",
        "memory",
        "event",
        "media",
    ):
        for name, value in getattr(universe, f"{category}_ids").items():
            keys[f"{category}:{name}"] = value
    return keys


async def _apply_probe(
    session: Any,
    name: str,
    universe: Any,
    keys: dict[str, uuid.UUID],
) -> None:
    from app.domain.enums import (
        FactStatus,
        MemoryStatus,
        RelationshipStatus,
        RelationshipType,
        SensitivityLevel,
    )
    from app.repositories.fact import FactRepository
    from app.repositories.memory import MemoryRepository
    from app.repositories.person import PersonRepository
    from app.repositories.relationship import RelationshipRepository
    from app.schemas.fact import FactCreate
    from app.schemas.memory import MemoryCreate, MemoryPersonCreate
    from app.schemas.person import PersonCreate
    from app.schemas.relationship import RelationshipCreate

    persons = PersonRepository(session)
    relationships = RelationshipRepository(session)
    facts = FactRepository(session)
    memories = MemoryRepository(session)

    if name == "paco_garcia":
        paco = await persons.create(
            PersonCreate(
                first_name="Paco",
                last_name="García",
                display_name="Paco García",
            )
        )
        keys["person:probe_paco_garcia"] = paco.id
        return

    if name == "probable_teresa_lucia":
        teresa = await persons.create(PersonCreate(first_name="Teresa"))
        lucia = await persons.create(PersonCreate(first_name="Lucía"))
        relationship = await relationships.create(
            RelationshipCreate(
                person_a_id=lucia.id,
                person_b_id=teresa.id,
                relationship_type=RelationshipType.child_of,
                status=RelationshipStatus.probable,
                sensitivity_level=SensitivityLevel.low,
                source_id=universe.source_ids["family_records"],
            )
        )
        residence = await facts.create(
            FactCreate(
                subject_person_id=lucia.id,
                fact_type="residencia",
                value_text="Villamar",
                status=FactStatus.verified,
                sensitivity_level=SensitivityLevel.low,
                source_id=universe.source_ids["family_records"],
            )
        )
        keys["person:probe_teresa"] = teresa.id
        keys["person:probe_lucia"] = lucia.id
        keys["relationship:probe_lucia_teresa"] = relationship.id
        keys["fact:probe_lucia_residence"] = residence.id
        return

    if name == "unclassified_marta_ines":
        marta = await persons.create(PersonCreate(first_name="Marta"))
        ines = await persons.create(PersonCreate(first_name="Inés"))
        relationship = await relationships.create(
            RelationshipCreate(
                person_a_id=ines.id,
                person_b_id=marta.id,
                relationship_type=RelationshipType.child_of,
                status=RelationshipStatus.verified,
                sensitivity_level=None,
                source_id=universe.source_ids["family_records"],
            )
        )
        occupation = await facts.create(
            FactCreate(
                subject_person_id=ines.id,
                fact_type="oficio",
                value_text="pintora",
                status=FactStatus.verified,
                sensitivity_level=SensitivityLevel.low,
                source_id=universe.source_ids["family_records"],
            )
        )
        keys["person:probe_marta"] = marta.id
        keys["person:probe_ines"] = ines.id
        keys["relationship:probe_ines_marta"] = relationship.id
        keys["fact:probe_ines_occupation"] = occupation.id
        return

    if name == "role_none_elena":
        elena = await persons.create(PersonCreate(first_name="Elena"))
        swimming = await memories.create(
            MemoryCreate(
                title="Tarde de natación",
                narrative="Antonio y Elena nadaban juntos en la piscina.",
                memory_status=MemoryStatus.consolidated,
                sensitivity_level=SensitivityLevel.low,
                source_id=universe.source_ids["shared_by_carmen"],
                people=[
                    MemoryPersonCreate(
                        person_id=universe.person_ids["antonio"], role="marido"
                    ),
                    MemoryPersonCreate(person_id=elena.id, role=None),
                ],
            )
        )
        keys["person:probe_elena"] = elena.id
        keys["memory:probe_swimming"] = swimming.id
        return

    raise EvaluationBlocker(f"unknown probe name in corpus: {name}")


async def _apply_action(
    factory: Any,
    keys: dict[str, uuid.UUID],
    action: dict[str, str],
) -> dict[str, Any]:
    from app.repositories.fact import FactRepository
    from app.repositories.relationship import RelationshipRepository

    action_name = action["action"]
    key = action["key"]
    if key not in keys:
        raise EvaluationBlocker(f"action references unknown key: {key}")
    entity_id = keys[key]
    async with factory() as session:
        if action_name == "revoke_relationship":
            updated = await RelationshipRepository(session).set_sensitivity_level(
                entity_id, None
            )
        elif action_name == "revoke_fact":
            updated = await FactRepository(session).set_sensitivity_level(
                entity_id, None
            )
        else:
            raise EvaluationBlocker(f"unknown scenario action: {action_name}")
    if updated is None:
        raise EvaluationBlocker(f"unable to apply action {action_name} on {key}")
    return {"action": action_name, "key": key, "result": "revoked"}


async def _truncate_all(engine: Any) -> None:
    from app.db.base import Base

    tables = ", ".join(table.name for table in Base.metadata.tables.values())
    async with engine.begin() as connection:
        await connection.exec_driver_sql(
            f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"
        )


async def _prepare_scenario(
    engine: Any,
    factory: Any,
    probe_names: list[str],
) -> tuple[dict[str, uuid.UUID], int]:
    from app.embeddings.deterministic import DeterministicEmbedder
    from app.repositories.memory import MemoryRepository
    from app.services.memory_embeddings import MemoryEmbeddingBackfillService
    from demo.natural_conversation.seed import seed_natural_demo

    await _truncate_all(engine)
    async with factory() as session:
        universe = await seed_natural_demo(session)
        keys = _build_keys(universe)
        for probe_name in probe_names:
            await _apply_probe(session, probe_name, universe, keys)
        backfill = MemoryEmbeddingBackfillService(
            embedder=DeterministicEmbedder(),
            memory_repo=MemoryRepository(session),
        )
        processed = await backfill.backfill()
    return keys, processed


# ---------------------------------------------------------------------------
# Assertions and turn execution
# ---------------------------------------------------------------------------


def _source_ids(sources: list[dict]) -> set[str]:
    ids: set[str] = set()
    for source in sources:
        raw = source.get("entity_id")
        if not raw:
            continue
        try:
            ids.add(str(uuid.UUID(str(raw))))
        except (TypeError, ValueError):
            ids.add(str(raw))
    return ids


def _evaluate_turn(
    expect: dict[str, Any],
    status_code: int,
    body: dict[str, Any] | None,
    keys: dict[str, uuid.UUID],
) -> tuple[list[dict[str, Any]], list[str]]:
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str | None = None) -> None:
        entry: dict[str, Any] = {"name": name, "passed": bool(passed)}
        if not passed and detail is not None:
            entry["detail"] = detail
        checks.append(entry)

    expected_status = int(expect.get("status_code", 200))
    check(
        "status_code",
        status_code == expected_status,
        f"expected {expected_status}, got {status_code}",
    )
    if not isinstance(body, dict):
        check("json_body", False, f"response body is not a JSON object: {body!r}")
        return checks, [f"status:{status_code}", "json_body"]

    answer = body.get("answer") or ""
    intent = body.get("intent")
    sources = body.get("sources") or []
    usage_types = {source.get("usage_type") for source in sources}
    source_types = [source.get("entity_type") for source in sources]
    actual_ids = _source_ids(sources)

    check("answer_non_empty", bool(str(answer).strip()), f"answer={answer!r}")

    if "intent" in expect:
        check(
            "intent",
            intent == expect["intent"],
            f"expected {expect['intent']!r}, got {intent!r}",
        )
    if "intent_not" in expect:
        forbidden_intents = set(expect["intent_not"])
        check(
            "intent_not",
            intent not in forbidden_intents,
            f"intent {intent!r} is in forbidden set {sorted(forbidden_intents)}",
        )
    for text in expect.get("contains", []):
        check(
            f"contains:{text}",
            text in answer,
            f"answer={answer!r}",
        )
    for text in expect.get("not_contains", []):
        check(
            f"not_contains:{text}",
            text not in answer,
            f"answer={answer!r}",
        )
    if "source_types" in expect:
        expected_types = set(expect["source_types"])
        check(
            "source_types",
            set(source_types) == expected_types,
            f"expected {sorted(expected_types)}, got {sorted(set(source_types))}",
        )
    if "source_types_include" in expect:
        expected_include = set(expect["source_types_include"])
        check(
            "source_types_include",
            expected_include.issubset(set(source_types)),
            f"expected subset {sorted(expected_include)}, got {sorted(set(source_types))}",
        )
    if "usage_types_include" in expect:
        expected_usage = set(expect["usage_types_include"])
        check(
            "usage_types_include",
            expected_usage.issubset(usage_types),
            f"expected subset {sorted(expected_usage)}, got {sorted(usage_types)}",
        )
    if "usage_types_exclude" in expect:
        forbidden_usage = set(expect["usage_types_exclude"])
        check(
            "usage_types_exclude",
            not (forbidden_usage & usage_types),
            f"forbidden {sorted(forbidden_usage)} present in {sorted(usage_types)}",
        )
    if expect.get("expect_no_sources"):
        check("expect_no_sources", sources == [], f"sources={sources!r}")
    if expect.get("expect_sources_nonempty"):
        check("expect_sources_nonempty", bool(sources), "sources are empty")

    for key in expect.get("require_source_keys", []):
        expected_id = keys.get(key)
        if expected_id is None:
            check(f"require_source_key:{key}", False, "unknown corpus key")
            continue
        check(
            f"require_source_key:{key}",
            str(expected_id) in actual_ids,
            f"source ids={sorted(actual_ids)}",
        )
    for key in expect.get("forbid_source_keys", []):
        forbidden_id = keys.get(key)
        if forbidden_id is None:
            check(f"forbid_source_key:{key}", False, "unknown corpus key")
            continue
        check(
            f"forbid_source_key:{key}",
            str(forbidden_id) not in actual_ids,
            f"forbidden source id {forbidden_id} present",
        )

    if "expect_gap" in expect:
        gap = body.get("gap")
        observed = bool(gap is not None and gap.get("status") == "observed")
        check(
            "expect_gap",
            observed == bool(expect["expect_gap"]),
            f"gap={gap!r}",
        )
    if "expect_ambiguity" in expect:
        ambiguity = body.get("ambiguity")
        observed = ambiguity is not None
        check(
            "expect_ambiguity",
            observed == bool(expect["expect_ambiguity"]),
            f"ambiguity={ambiguity!r}",
        )
    if "ambiguity_candidates_include" in expect:
        ambiguity = body.get("ambiguity") or {}
        candidates = ambiguity.get("candidates") or []
        names = [candidate.get("display_name") for candidate in candidates]
        for name in expect["ambiguity_candidates_include"]:
            check(
                f"ambiguity_candidate:{name}",
                name in names,
                f"candidates={names!r}",
            )

    failures = [item["name"] for item in checks if not item["passed"]]
    return checks, failures


async def _count_conversations(factory: Any) -> int:
    from sqlalchemy import func, select

    from app.models import Conversation

    async with factory() as session:
        result = await session.execute(select(func.count()).select_from(Conversation))
        return int(result.scalar_one())


async def _run_scenario(
    scenario: dict[str, Any],
    engine: Any,
    factory: Any,
    sql_state: dict[str, Any],
) -> dict[str, Any]:
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    keys, embedded_count = await _prepare_scenario(
        engine, factory, list(scenario.get("probes", []))
    )
    reverse_keys = {str(value): key for key, value in keys.items()}
    conversation_id: str | None = None
    turn_records: list[dict[str, Any]] = []
    actions_applied: list[dict[str, Any]] = []
    failures: list[str] = []
    scenario_status = "pass"
    started = time.perf_counter()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://b32-eval"
    ) as client:
        for index, turn in enumerate(scenario["turns"], start=1):
            payload: dict[str, Any] = {"message": turn["message"]}
            if conversation_id is not None:
                payload["conversation_id"] = conversation_id

            sql_state["active"] = True
            sql_state["total"] = 0
            sql_state["select"] = 0
            turn_started = time.perf_counter()
            error: str | None = None
            response = None
            try:
                response = await client.post(CHAT_API, json=payload)
            except Exception as exc:  # noqa: BLE001 - recorded as raw evaluation error
                error = f"{type(exc).__name__}: {exc}"
            latency_ms = (time.perf_counter() - turn_started) * 1000.0
            sql_state["active"] = False
            sql_total = int(sql_state["total"])
            sql_select = int(sql_state["select"])

            status_code = response.status_code if response is not None else 0
            body: dict[str, Any] | None = None
            if response is not None:
                try:
                    parsed = response.json()
                    if isinstance(parsed, dict):
                        body = parsed
                except ValueError:
                    body = None

            if body is not None:
                if conversation_id is None and body.get("conversation_id"):
                    conversation_id = str(body["conversation_id"])
                sources = body.get("sources") or []
                source_keys: list[str] = []
                for source in sources:
                    raw_id = source.get("entity_id")
                    try:
                        normalized = str(uuid.UUID(str(raw_id)))
                    except (TypeError, ValueError):
                        normalized = str(raw_id)
                    source_keys.append(reverse_keys.get(normalized, "?"))
                intent = body.get("intent")
                answer = body.get("answer")
                gap = body.get("gap")
                ambiguity = body.get("ambiguity")
            else:
                sources = []
                source_keys = []
                intent = None
                answer = None
                gap = None
                ambiguity = None

            if error is not None:
                checks = [{"name": "request_completed", "passed": False, "detail": error}]
                turn_failures = ["request_completed"]
                turn_status = "error"
            else:
                checks, turn_failures = _evaluate_turn(
                    turn.get("expect", {}), status_code, body, keys
                )
                if any(
                    check["name"] == "status_code" and not check["passed"]
                    for check in checks
                ):
                    turn_status = "error"
                else:
                    turn_status = "fail" if turn_failures else "pass"
            if turn_failures:
                failures.extend(f"turn {index}: {name}" for name in turn_failures)
                if scenario_status == "pass":
                    scenario_status = (
                        "error"
                        if turn_status == "error"
                        else "fail"
                    )

            set_cookie = (
                response.headers.get("set-cookie", "") if response is not None else ""
            )
            turn_records.append(
                {
                    "turn": index,
                    "message": turn["message"],
                    "status": turn_status,
                    "status_code": status_code,
                    "intent": intent,
                    "answer": answer,
                    "sources": sources,
                    "source_keys": source_keys,
                    "gap": gap,
                    "ambiguity": ambiguity,
                    "latency_ms": latency_ms,
                    "sql_total": sql_total,
                    "sql_select": sql_select,
                    "protected_cookie_set": "memo_chat_session=" in set_cookie,
                    "checks": checks,
                    "failures": turn_failures,
                }
            )

            action = turn.get("action_after")
            if action is not None and error is None and status_code == 200:
                actions_applied.append(await _apply_action(factory, keys, action))

    duration_ms = (time.perf_counter() - started) * 1000.0
    return {
        "id": scenario["id"],
        "category": scenario.get("category", "uncategorized"),
        "highlight": bool(scenario.get("highlight", False)),
        "description": scenario.get("description", ""),
        "probes": list(scenario.get("probes", [])),
        "status": scenario_status,
        "embeddings_backfilled": embedded_count,
        "actions_applied": actions_applied,
        "duration_ms": duration_ms,
        "failures": failures,
        "turns": turn_records,
    }


# ---------------------------------------------------------------------------
# Boundary checks and report generation
# ---------------------------------------------------------------------------


async def _run_preflight(
    engine: Any,
    factory: Any,
) -> dict[str, Any]:
    from sqlalchemy import text

    from app.core.config import settings
    from app.embeddings.provider import get_embedder
    from app.llm.provider import get_interpreter, get_responder

    async with engine.connect() as connection:
        postgres_version = str(
            (await connection.execute(text("SELECT version()"))).scalar_one()
        )
        ext_version = (
            await connection.execute(
                text(
                    "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
                )
            )
        ).scalar_one_or_none()

    sanitized_settings = {
        "environment": settings.environment,
        "chat_legacy_lab": settings.chat_legacy_lab,
        "responder": settings.responder,
        "embedder": settings.embedder,
        "claim_extractor": settings.claim_extractor,
        "claim_grouper": settings.claim_grouper,
        "claim_contradiction_detector": settings.claim_contradiction_detector,
        "interpreter": settings.interpreter or "",
        "llm_base_url": settings.llm_base_url,
        "embedder_base_url": settings.embedder_base_url,
        "interpreter_base_url": settings.interpreter_base_url,
    }
    return {
        "postgres_version": postgres_version,
        "pgvector_version": ext_version,
        "settings": sanitized_settings,
        "responder_type": type(get_responder()).__name__,
        "embedder_type": type(get_embedder()).__name__,
        "interpreter_enabled": get_interpreter() is not None,
    }


async def _run_boundary_checks(engine: Any, factory: Any) -> dict[str, Any]:
    from httpx import ASGITransport, AsyncClient

    from app.api.instance_guard import legacy_chat_lab_enabled
    from app.main import app

    await _prepare_scenario(engine, factory, [])
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, observed: Any) -> None:
        checks.append({"name": name, "passed": bool(passed), "observed": observed})

    check(
        "legacy_chat_lab_disabled",
        legacy_chat_lab_enabled() is False,
        {"legacy_lab_enabled": legacy_chat_lab_enabled()},
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://b32-eval"
    ) as client:
        health = await client.get(HEALTH_API)
        health_body = health.json() if health.status_code == 200 else None
        check(
            "health",
            health.status_code == 200
            and health_body is not None
            and health_body.get("status") == "ok"
            and health_body.get("environment") == "development",
            {"status_code": health.status_code, "body": health_body},
        )

        bootstrap = await client.post(CHAT_API, json={"message": "Hola."})
        cookie_value = client.cookies.get("memo_chat_session")
        cookie_parts = cookie_value.split(".") if cookie_value else []
        cookie_kind = (
            "v2"
            if len(cookie_parts) == 4 and cookie_parts[0] == "b32v1"
            else "missing-or-invalid"
        )
        check(
            "protected_bootstrap",
            bootstrap.status_code == 200 and cookie_kind == "v2",
            {
                "status_code": bootstrap.status_code,
                "cookie_kind": cookie_kind,
            },
        )

    before = await _count_conversations(factory)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://b32-eval",
        cookies={"memo_chat_session": "b32v1.invalid.cookie.value"},
        headers={"X-Memo-Legacy-Lab": "true"},
    ) as invalid_client:
        invalid = await invalid_client.post(
            f"{CHAT_API}?legacy=true", json={"message": "Hola."}
        )
    after = await _count_conversations(factory)
    check(
        "invalid_cookie_no_legacy_fallback",
        invalid.status_code == 503 and after == before,
        {
            "status_code": invalid.status_code,
            "conversations_before": before,
            "conversations_after": after,
        },
    )

    return {
        "passed": all(item["passed"] for item in checks),
        "checks": checks,
    }


def _stats(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)

    def percentile(fraction: float) -> float:
        index = max(0, min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1))
        return ordered[index]

    return {
        "count": len(ordered),
        "min": ordered[0],
        "p50": percentile(0.50),
        "p95": percentile(0.95),
        "max": ordered[-1],
        "mean": sum(ordered) / len(ordered),
    }


def _git_info() -> dict[str, Any]:
    head = _run_command(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], timeout=10.0
    )
    status = _run_command(
        ["git", "-C", str(REPO_ROOT), "status", "--porcelain"], timeout=10.0
    )
    return {
        "commit": head.stdout.strip() if head.returncode == 0 else "unknown",
        "dirty": status.returncode == 0 and bool(status.stdout.strip()),
        "status_porcelain": (
            status.stdout.splitlines() if status.returncode == 0 else []
        ),
    }


def _summarize(scenario_results: list[dict[str, Any]]) -> dict[str, Any]:
    all_turns = [
        turn for scenario in scenario_results for turn in scenario["turns"]
    ]
    latencies = [turn["latency_ms"] for turn in all_turns]
    sql_totals = [turn["sql_total"] for turn in all_turns]
    sql_selects = [turn["sql_select"] for turn in all_turns]
    categories: dict[str, dict[str, int]] = {}
    for scenario in scenario_results:
        bucket = categories.setdefault(
            scenario["category"], {"total": 0, "passed": 0, "failed": 0, "errors": 0}
        )
        bucket["total"] += 1
        if scenario["status"] == "pass":
            bucket["passed"] += 1
        elif scenario["status"] == "fail":
            bucket["failed"] += 1
        else:
            bucket["errors"] += 1
    return {
        "scenarios_total": len(scenario_results),
        "scenarios_passed": sum(
            1 for scenario in scenario_results if scenario["status"] == "pass"
        ),
        "scenarios_failed": sum(
            1 for scenario in scenario_results if scenario["status"] == "fail"
        ),
        "scenarios_errors": sum(
            1 for scenario in scenario_results if scenario["status"] == "error"
        ),
        "scenarios_highlighted": sum(
            1 for scenario in scenario_results if scenario["highlight"]
        ),
        "turns_total": len(all_turns),
        "turns_passed": sum(1 for turn in all_turns if turn["status"] == "pass"),
        "turns_failed": sum(1 for turn in all_turns if turn["status"] == "fail"),
        "turns_errors": sum(1 for turn in all_turns if turn["status"] == "error"),
        "latency_ms": _stats(latencies),
        "sql_total": _stats([float(value) for value in sql_totals]),
        "sql_select": _stats([float(value) for value in sql_selects]),
        "categories": categories,
    }


def _format_sources(turn: dict[str, Any]) -> str:
    sources = turn.get("sources") or []
    keys = turn.get("source_keys") or []
    if not sources:
        return "none"
    parts: list[str] = []
    for index, source in enumerate(sources):
        key = keys[index] if index < len(keys) else "?"
        parts.append(
            f"{source.get('entity_type')}:{source.get('usage_type')}"
            f" ({key if key != '?' else source.get('entity_id')})"
        )
    return ", ".join(parts)


def _escape_inline(value: Any) -> str:
    return str(value).replace("`", "'").replace("\n", " ")


def _render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    preflight = report["preflight"]
    lines: list[str] = []
    lines.append(
        "# B3.2 evaluation — protected relational conversations on isolated PostgreSQL pgvector"
    )
    lines.append("")
    lines.append(
        "Status: executed evaluation artifacts only. No product code, configuration, "
        "demo seed data, benchmark datasets or metrics were edited. The working-tree "
        "formatting changes in `app/llm/deterministic.py` and "
        "`app/llm/prompt_builder.py` were preserved."
    )
    lines.append("")
    lines.append(
        f"- Scenarios: **{summary['scenarios_total']}** "
        f"({summary['scenarios_passed']} passed, {summary['scenarios_failed']} failed, "
        f"{summary['scenarios_errors']} errors)"
    )
    lines.append(
        f"- Turns: **{summary['turns_total']}** "
        f"({summary['turns_passed']} passed, {summary['turns_failed']} failed, "
        f"{summary['turns_errors']} errors)"
    )
    lines.append(
        f"- Highlighted scenarios: **{summary['scenarios_highlighted']}**"
    )
    lines.append(
        f"- PostgreSQL: `{_escape_inline(preflight['postgres_version'])}`; "
        f"pgvector extension: `{_escape_inline(preflight['pgvector_version'])}`"
    )
    lines.append(
        f"- Protected configuration: environment=`{preflight['settings']['environment']}`, "
        f"legacy=`{preflight['settings']['chat_legacy_lab']}`, "
        f"responder=`{preflight['settings']['responder']}` "
        f"(`{preflight['responder_type']}`), "
        f"embedder=`{preflight['settings']['embedder']}` "
        f"(`{preflight['embedder_type']}`), "
        f"interpreter enabled=`{preflight['interpreter_enabled']}`"
    )
    lines.append(
        f"- Boundary checks: **{'passed' if report['boundary_checks']['passed'] else 'failed'}**"
    )
    lines.append(
        f"- Repository revision: `{report['git']['commit']}` "
        f"(dirty=`{report['git']['dirty']}`)"
    )
    lines.append(
        f"- Raw JSON report: `scripts/b3_2_eval/results/b3_2_results.json`"
    )
    lines.append("")
    lines.append("## Method")
    lines.append("")
    lines.append(
        "Each scenario ran against a fresh database state created by truncating all "
        "tables, seeding the existing fictional natural demo, applying the scenario's "
        "temporary fictional probe rows in the disposable database, and backfilling "
        "deterministic embeddings into PostgreSQL pgvector. Conversation turns used "
        "the real protected `POST /api/v1/chat` route (FastAPI ASGI transport) with "
        "v2 session cookies, a fresh authorized scope per operation, "
        "`MEMO_CHAT_LEGACY_LAB=false`, deterministic responder/embedder and all "
        "external provider endpoints/keys cleared. Latency and SQL counts are "
        "measured inside the Python process around each ASGI request."
    )
    lines.append("")
    lines.append(
        "Scenario probes are synthetic and live only in the disposable database: "
        "`paco_garcia` (ambiguous anchor), `probable_teresa_lucia` (probable "
        "relationship plus target residence), `unclassified_marta_ines` "
        "(unclassified relationship plus target occupation) and `role_none_elena` "
        "(memory participant with NULL role)."
    )
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append("| Metric | Result |")
    lines.append("|---|---|")
    lines.append(
        f"| Scenario pass rate | {summary['scenarios_passed']}/{summary['scenarios_total']} |"
    )
    lines.append(
        f"| Turn pass rate | {summary['turns_passed']}/{summary['turns_total']} |"
    )
    latency = summary["latency_ms"]
    lines.append(
        f"| Latency ms (p50 / p95 / mean / min / max) | "
        f"{latency.get('p50', 0):.3f} / {latency.get('p95', 0):.3f} / "
        f"{latency.get('mean', 0):.3f} / {latency.get('min', 0):.3f} / "
        f"{latency.get('max', 0):.3f} |"
    )
    sql_total = summary["sql_total"]
    sql_select = summary["sql_select"]
    lines.append(
        f"| SQL statements per turn (total mean / SELECT mean / SELECT p95) | "
        f"{sql_total.get('mean', 0):.2f} / {sql_select.get('mean', 0):.2f} / "
        f"{sql_select.get('p95', 0):.2f} |"
    )
    lines.append("")
    lines.append("| Category | Total | Passed | Failed | Errors |")
    lines.append("|---|---:|---:|---:|---:|")
    for category, values in summary["categories"].items():
        lines.append(
            f"| {category} | {values['total']} | {values['passed']} | "
            f"{values['failed']} | {values['errors']} |"
        )
    lines.append("")
    lines.append("## 10 highlighted scenarios")
    lines.append("")
    highlighted = [scenario for scenario in report["scenarios"] if scenario["highlight"]]
    for scenario in highlighted:
        lines.append(
            f"### {scenario['id']} — {scenario['status'].upper()}"
        )
        lines.append("")
        lines.append(scenario["description"])
        lines.append("")
        if scenario["probes"]:
            lines.append(f"Probes: `{', '.join(scenario['probes'])}`")
            lines.append("")
        for turn in scenario["turns"]:
            lines.append(
                f"- Turn {turn['turn']} [{turn['status'].upper()}] "
                f"`{_escape_inline(turn['message'])}`"
            )
            lines.append(
                f"  - intent `{turn['intent']}`; answer: "
                f"`{_escape_inline(turn['answer'])}`"
            )
            lines.append(f"  - sources: {_escape_inline(_format_sources(turn))}")
            lines.append(
                f"  - latency: {turn['latency_ms']:.3f} ms; SQL: "
                f"{turn['sql_total']} total / {turn['sql_select']} SELECT"
            )
            if turn["failures"]:
                lines.append(
                    f"  - failed checks: `{', '.join(turn['failures'])}`"
                )
        lines.append("")
    lines.append("## All scenario raw results")
    lines.append("")
    for scenario in report["scenarios"]:
        lines.append(f"### {scenario['id']} — {scenario['status'].upper()}")
        lines.append("")
        lines.append(f"- category: `{scenario['category']}`; `{scenario['description']}`")
        if scenario["probes"]:
            lines.append(f"- probes: `{', '.join(scenario['probes'])}`")
        if scenario["actions_applied"]:
            lines.append(f"- actions after turns: `{scenario['actions_applied']}`")
        lines.append("")
        for turn in scenario["turns"]:
            lines.append(
                f"- Turn {turn['turn']} [{turn['status'].upper()}] "
                f"`{_escape_inline(turn['message'])}`"
            )
            lines.append(
                f"  - status={turn['status_code']}; intent=`{turn['intent']}`; "
                f"latency={turn['latency_ms']:.3f} ms; "
                f"SQL={turn['sql_total']}/{turn['sql_select']} SELECT; "
                f"protected_cookie_set={turn['protected_cookie_set']}"
            )
            lines.append(f"  - answer: `{_escape_inline(turn['answer'])}`")
            lines.append(f"  - sources: {_escape_inline(_format_sources(turn))}")
            lines.append(
                f"  - gap: `{_escape_inline(turn['gap'])}`; "
                f"ambiguity: `{_escape_inline(turn['ambiguity'])}`"
            )
            if turn["failures"]:
                lines.append(
                    f"  - failed checks: `{', '.join(turn['failures'])}`"
                )
        lines.append("")
    lines.append("## Protected boundary checks")
    lines.append("")
    lines.append("| Check | Result | Observed |")
    lines.append("|---|---|---|")
    for check in report["boundary_checks"]["checks"]:
        observed = _escape_inline(check.get("observed"))
        lines.append(
            f"| {check['name']} | {'PASS' if check['passed'] else 'FAIL'} | "
            f"`{observed}` |"
        )
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append(".venv/bin/python scripts/b3_2_eval/run.py")
    lines.append("```")
    lines.append("")
    lines.append(
        "The runner starts a disposable loopback-only `pgvector/pgvector:pg16` "
        "container (`memo-b32-pg-*`), applies migrations, runs the whole corpus and "
        "removes the container on exit. Use `--database-url` to target an already "
        "running isolated loopback database whose name contains `b32` or `demo`."
    )
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.append(
        "- The deterministic responder and hashed bag-of-tokens embedder are used; "
        "this evaluates routing, protected retrieval, authorization, provenance and "
        "fail-closed behavior, not real-LLM language quality or real semantic recall."
    )
    lines.append(
        "- The corpus is single-run and synthetic; probes are temporary rows inserted "
        "only into the disposable database."
    )
    lines.append(
        "- Latency includes in-process ASGI and diagnostic SQL-counter overhead, not "
        "loopback HTTP network overhead."
    )
    lines.append("")
    return "\n".join(lines)


async def _run_all(
    corpus: dict[str, Any],
    engine: Any,
    factory: Any,
    selected_ids: set[str] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from sqlalchemy import event

    sql_state: dict[str, Any] = {"active": False, "total": 0, "select": 0}

    def before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if not sql_state["active"]:
            return
        sql_state["total"] += 1
        if statement.lstrip().upper().startswith("SELECT"):
            sql_state["select"] += 1

    event.listen(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    results: list[dict[str, Any]] = []
    try:
        for scenario in corpus["scenarios"]:
            if selected_ids is not None and scenario["id"] not in selected_ids:
                continue
            results.append(await _run_scenario(scenario, engine, factory, sql_state))
    finally:
        event.remove(
            engine.sync_engine, "before_cursor_execute", before_cursor_execute
        )
    return results, {}


async def _execute(
    corpus: dict[str, Any],
    database_url: str,
    database_label: str,
    selected_ids: set[str] | None,
) -> dict[str, Any]:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.api.deps import get_db
    from app.db.migrate import run_migrations
    from app.main import app

    run_migrations()
    engine = create_async_engine(database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    preflight = await _run_preflight(engine, factory)

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    started = time.perf_counter()
    try:
        scenario_results, _ = await _run_all(
            corpus, engine, factory, selected_ids
        )
        boundary_checks = await _run_boundary_checks(engine, factory)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()

    total_duration_ms = (time.perf_counter() - started) * 1000.0
    report = {
        "schema": "memo-b3.2-conversation-eval-report/1",
        "corpus_schema": corpus.get("schema"),
        "executed_at": datetime.now(UTC).isoformat(),
        "duration_ms": total_duration_ms,
        "git": _git_info(),
        "database": {
            "managed": database_label == "managed-disposable-container",
            "label": database_label,
            "image": PG_IMAGE if database_label == "managed-disposable-container" else None,
            "loopback_only": True,
            "postgres_version": preflight["postgres_version"],
            "pgvector_version": preflight["pgvector_version"],
        },
        "preflight": preflight,
        "boundary_checks": boundary_checks,
        "summary": _summarize(scenario_results),
        "scenarios": scenario_results,
    }
    return report


def main() -> int:
    started_at = time.perf_counter()
    args = _parse_args()
    corpus_path = args.corpus.expanduser().resolve()
    json_path = args.json.expanduser().resolve()
    markdown_path = args.markdown.expanduser().resolve()
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))

    scenario_ids = {scenario["id"] for scenario in corpus["scenarios"]}
    selected_ids = None
    if args.only:
        selected_ids = {
            item.strip() for item in args.only.split(",") if item.strip()
        }
        missing = sorted(selected_ids - scenario_ids)
        if missing:
            raise SystemExit(f"unknown scenario id(s): {', '.join(missing)}")

    container_name: str | None = None
    database_url = args.database_url
    database_label = "provided-isolated-database"
    try:
        if database_url is None:
            container_name, database_url = _start_disposable_postgres()
            database_label = "managed-disposable-container"
        else:
            database_url = _validate_external_database_url(database_url)

        _configure_process(database_url)
        report = asyncio.run(
            _execute(corpus, database_url, database_label, selected_ids)
        )
    except EvaluationBlocker as exc:
        print(f"B3.2 EVALUATION BLOCKED: {exc}", file=sys.stderr)
        return 2
    finally:
        if container_name is not None:
            docker = shutil.which("docker")
            if docker is not None:
                _run_command([docker, "rm", "-f", container_name], timeout=60.0)

    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(_render_markdown(report), encoding="utf-8")

    summary = report["summary"]
    print(
        f"B3.2 evaluation: {summary['scenarios_passed']}/{summary['scenarios_total']} "
        f"scenarios passed, {summary['turns_passed']}/{summary['turns_total']} turns "
        f"passed; boundary checks "
        f"{'passed' if report['boundary_checks']['passed'] else 'failed'}."
    )
    print(f"Raw JSON: {json_path}")
    print(f"Markdown: {markdown_path}")
    print(f"Elapsed: {time.perf_counter() - started_at:.1f} s")
    failed_scenarios = [
        scenario["id"]
        for scenario in report["scenarios"]
        if scenario["status"] != "pass"
    ]
    if failed_scenarios:
        print(f"Non-passing scenarios: {', '.join(failed_scenarios)}")
    return 0 if not failed_scenarios and report["boundary_checks"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
