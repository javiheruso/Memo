"""Command line entry point for the disposable natural-conversation demo.

Commands::

    python -m demo.natural_conversation.cli seed
    python -m demo.natural_conversation.cli run
    python -m demo.natural_conversation.cli reset
    python -m demo.natural_conversation.cli eval
    python -m demo.natural_conversation.cli check-llm

The demo database is always an explicit ``*.sqlite3`` file whose name contains
``demo``. No command reads ``.env``, contacts a remote provider, applies
migrations to the ordinary database, or starts/downloads a model server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.base import Base
from demo.natural_conversation.seed import (
    DEFAULT_DEMO_DB_PATH,
    NaturalDemoUniverse,
    UnsafeDemoDatabase,
    ensure_safe_demo_path,
    has_persons,
    seed_natural_demo,
)

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LLM_SCAN_BASES = (
    "http://127.0.0.1:11434/v1",
    "http://127.0.0.1:1234/v1",
    "http://127.0.0.1:8080/v1",
    "http://127.0.0.1:8001/v1",
    "http://127.0.0.1:5000/v1",
)


def _database_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path}"


def _remove_database_files(path: Path) -> None:
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if candidate.exists():
            candidate.unlink()


async def _open_engine(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(_database_url(path))
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine


async def _seed_file(path: Path, *, reset: bool) -> NaturalDemoUniverse:
    path = ensure_safe_demo_path(path)
    if reset:
        _remove_database_files(path)
    engine = await _open_engine(path)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            if await has_persons(session):
                raise RuntimeError(
                    "The demo database already contains persons. "
                    "Run `reset` first (or use --reset)."
                )
            return await seed_natural_demo(session)
    finally:
        await engine.dispose()


async def _ensure_seeded(path: Path, *, reset: bool) -> NaturalDemoUniverse | None:
    path = ensure_safe_demo_path(path)
    if reset:
        _remove_database_files(path)
    engine = await _open_engine(path)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            if await has_persons(session):
                return None
            return await seed_natural_demo(session)
    finally:
        await engine.dispose()


def _print_counts(universe: NaturalDemoUniverse) -> None:
    print("Fictional Spanish demo database seeded.")
    print(f"  persons:       {len(universe.person_ids)}")
    print(f"  relationships: {len(universe.relationship_ids)}")
    print(f"  facts:         {len(universe.fact_ids)}")
    print(f"  memories:      {len(universe.memory_ids)}")
    print(f"  events:        {len(universe.event_ids)}")
    print(f"  media:         {len(universe.media_ids)}")
    print(f"  profile:       {universe.profile_id}")


def _command_seed(args: argparse.Namespace) -> int:
    path = ensure_safe_demo_path(args.database)
    try:
        universe = asyncio.run(_seed_file(path, reset=args.reset))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    _print_counts(universe)
    print(f"Database: {path}")
    print("Reset with: python -m demo.natural_conversation.cli reset")
    return 0


def _command_reset(args: argparse.Namespace) -> int:
    path = ensure_safe_demo_path(args.database)
    _remove_database_files(path)
    print(f"Removed disposable demo database: {path}")
    return 0


def _command_run(args: argparse.Namespace) -> int:
    path = ensure_safe_demo_path(args.database)
    asyncio.run(_ensure_seeded(path, reset=args.reset))

    llm_base_url = args.llm_base_url.strip()
    llm_model = args.llm_model.strip()
    if llm_base_url:
        if not _is_loopback(llm_base_url):
            print(
                "Refusing a non-loopback LLM URL. The demo only talks to a "
                "local server; no remote or paid provider is contacted.",
                file=sys.stderr,
            )
            return 2
        if not llm_model:
            print(
                "--llm-model is required with --llm-base-url.",
                file=sys.stderr,
            )
            return 2

    stt_base_url = args.stt_base_url.strip()
    stt_model = args.stt_model.strip()
    if stt_base_url:
        if not _is_loopback(stt_base_url):
            print(
                "Refusing a non-loopback STT URL. The demo only talks to a "
                "local server; no remote or paid provider is contacted.",
                file=sys.stderr,
            )
            return 2
        if not stt_model:
            print(
                "--stt-model is required with --stt-base-url.",
                file=sys.stderr,
            )
            return 2

    # These values are set before importing the application settings. They
    # explicitly keep the demo local and SQLite-only. The responder stays
    # deterministic unless a loopback LLM endpoint was requested explicitly.
    os.environ["MEMO_DATABASE_URL"] = _database_url(path)
    os.environ["MEMO_ENVIRONMENT"] = "development"
    os.environ["MEMO_EMBEDDER"] = "deterministic"
    os.environ["MEMO_AUTO_MIGRATE"] = "false"
    # Do not reuse any local admin/chat secret or provider configuration.
    os.environ["MEMO_ADMIN_PASSWORD"] = ""
    os.environ["MEMO_CHAT_SESSION_SECRET"] = ""
    os.environ["MEMO_INTERPRETER"] = ""
    os.environ["MEMO_INTERPRETER_BASE_URL"] = ""
    os.environ["MEMO_INTERPRETER_API_KEY"] = ""
    os.environ["MEMO_INTERPRETER_MODEL"] = ""
    os.environ["MEMO_EMBEDDER_BASE_URL"] = ""
    os.environ["MEMO_EMBEDDER_API_KEY"] = ""
    # The demo is speech-to-text only. Pin TTS off so a value inherited from
    # the developer .env can never trigger a paid or external speech provider.
    os.environ["MEMO_TTS"] = "disabled"
    if stt_base_url:
        os.environ["MEMO_STT"] = "openai_compatible"
        os.environ["MEMO_STT_BASE_URL"] = stt_base_url
        os.environ["MEMO_STT_MODEL"] = stt_model
        os.environ["MEMO_STT_API_KEY"] = ""
        os.environ["MEMO_STT_LANGUAGE"] = "es"
    else:
        os.environ["MEMO_STT"] = "disabled"
        os.environ["MEMO_STT_BASE_URL"] = ""
        os.environ["MEMO_STT_MODEL"] = ""
        os.environ["MEMO_STT_API_KEY"] = ""
    if llm_base_url:
        os.environ["MEMO_RESPONDER"] = "openai_compatible"
        os.environ["MEMO_LLM_BASE_URL"] = llm_base_url
        os.environ["MEMO_LLM_MODEL"] = llm_model
        os.environ["MEMO_LLM_API_KEY"] = ""
    else:
        os.environ["MEMO_RESPONDER"] = "deterministic"
        os.environ["MEMO_LLM_BASE_URL"] = ""
        os.environ["MEMO_LLM_MODEL"] = ""
        os.environ["MEMO_LLM_API_KEY"] = ""

    import uvicorn

    from app.main import app

    print("Memo natural-conversation demo (fictional data only)")
    print(f"  database: {path}")
    print("  embedder: deterministic")
    print(
        "  responder: "
        + (f"openai_compatible ({llm_model} at {llm_base_url})" if llm_base_url else "deterministic")
    )
    print(
        "  stt:       "
        + (
            f"openai_compatible ({stt_model} at {stt_base_url}, es)"
            if stt_base_url
            else "disabled"
        )
    )
    print("  tts:       disabled")
    print(f"  chat UI:  http://{args.host}:{args.port}/chat")
    print(f"  API:      http://{args.host}:{args.port}/api/v1/chat")
    print("  stop with Ctrl+C; reset with "
          "`python -m demo.natural_conversation.cli reset`")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _command_eval(_: argparse.Namespace) -> int:
    from demo.natural_conversation import chat_eval

    return asyncio.run(chat_eval.main())


def _is_loopback(base_url: str) -> bool:
    host = urlparse(base_url).hostname
    return host in _LOOPBACK_HOSTS


def _parse_strict_json(content: str) -> dict:
    value = json.loads(content.strip())
    if not isinstance(value, dict):
        raise TypeError("response content is not a JSON object")
    return value


async def _probe_llm(base_url: str, model: str | None) -> int:
    if not _is_loopback(base_url):
        print(
            "Refusing to probe a non-loopback URL. Only local servers are "
            "allowed; no remote or paid provider will be contacted.",
            file=sys.stderr,
        )
        return 2
    url = base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            models_response = await client.get(f"{url}/models")
            models_response.raise_for_status()
            payload = models_response.json()
        except (httpx.HTTPError, ValueError) as exc:
            print(f"No usable OpenAI-compatible endpoint at {url}: {type(exc).__name__}")
            print(
                "The demo remains fully runnable with the deterministic "
                "responder/embedder."
            )
            return 0

        model_ids = [
            item.get("id")
            for item in payload.get("data", [])
            if isinstance(item, dict) and item.get("id")
        ]
        print(f"Local OpenAI-compatible endpoint: {url}")
        print(f"Models: {', '.join(model_ids) if model_ids else '(none listed)'}")
        if model is None:
            print(
                "Pass --model <id> to send one harmless chat request and "
                "measure strict-JSON latency. No request was sent."
            )
            return 0

        request = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": 'Responde únicamente con este JSON: {"ok": true}',
                }
            ],
            "temperature": 0,
            "max_tokens": 32,
            # Mirror the responder: require the same JSON object shape from
            # the server so the probe measures the real request contract.
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "memo_reply",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {
                            "ok": {"type": "boolean"},
                        },
                        "required": ["ok"],
                        "additionalProperties": False,
                    },
                },
            },
        }
        try:
            started = asyncio.get_running_loop().time()
            response = await client.post(f"{url}/chat/completions", json=request)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            latency_ms = (asyncio.get_running_loop().time() - started) * 1000
            parsed = _parse_strict_json(content)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            print(f"Local probe failed: {type(exc).__name__}")
            return 1
        print(f"Strict JSON response: {parsed}")
        print(f"Latency: {latency_ms:.1f} ms")
        return 0


def _command_check_llm(args: argparse.Namespace) -> int:
    if args.base_url:
        return asyncio.run(_probe_llm(args.base_url, args.model))

    async def scan() -> int:
        found = False
        async with httpx.AsyncClient(timeout=1.0) as client:
            for base in _LLM_SCAN_BASES:
                try:
                    response = await client.get(f"{base}/models")
                except httpx.HTTPError:
                    continue
                if response.status_code != 200:
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    continue
                model_ids = [
                    item.get("id")
                    for item in payload.get("data", [])
                    if isinstance(item, dict) and item.get("id")
                ]
                found = True
                print(f"Local endpoint: {base}")
                print(f"  models: {', '.join(model_ids) if model_ids else '(none listed)'}")
        if not found:
            print("No local OpenAI-compatible server was found on the checked ports.")
            print(
                "The demo runs with the deterministic responder/embedder. "
                "To use a local server, start it yourself and pass "
                "`--base-url http://127.0.0.1:<port>/v1 --model <id>`."
            )
        return 0

    return asyncio.run(scan())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the disposable fictional Spanish Memo demo. The ordinary "
            "development/production database is never targeted."
        )
    )
    parser.add_argument(
        "--database",
        default=str(DEFAULT_DEMO_DB_PATH),
        help="explicit demo *.sqlite3 path (default: %(default)s)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed = subparsers.add_parser("seed", help="create the demo database")
    seed.add_argument("--reset", action="store_true", help="delete it first")
    seed.set_defaults(handler=_command_seed)

    run = subparsers.add_parser("run", help="seed if needed and run the app")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=8099)
    run.add_argument("--reset", action="store_true", help="delete it first")
    run.add_argument(
        "--llm-base-url",
        default="",
        help="optional loopback OpenAI-compatible base URL (for example "
        "http://127.0.0.1:11434/v1)",
    )
    run.add_argument(
        "--llm-model",
        default="",
        help="model id to use with --llm-base-url (for example qwen2.5:7b-instruct)",
    )
    run.add_argument(
        "--stt-base-url",
        default="",
        help="optional loopback OpenAI-compatible STT base URL (for example "
        "http://127.0.0.1:8001/v1)",
    )
    run.add_argument(
        "--stt-model",
        default="",
        help="STT model id to use with --stt-base-url (for example "
        "Systran/faster-whisper-small)",
    )
    run.set_defaults(handler=_command_run)

    reset = subparsers.add_parser("reset", help="delete the demo database")
    reset.set_defaults(handler=_command_reset)

    eval_parser = subparsers.add_parser(
        "eval", help="run the non-network scripted conversation evaluation"
    )
    eval_parser.set_defaults(handler=_command_eval)

    check = subparsers.add_parser(
        "check-llm", help="probe a local-only OpenAI-compatible server"
    )
    check.add_argument("--base-url", default="")
    check.add_argument("--model", default=None)
    check.set_defaults(handler=_command_check_llm)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except UnsafeDemoDatabase as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
