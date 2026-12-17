"""B4.2 experimental evaluation entry point (evaluation artifacts only)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import common as C
import controlled as controlled_mod
import db_env as D
import reporting as R


def build_mode_objects(
    *,
    mode: str,
    model: str,
    runtime: C.OllamaRuntime | None,
    responder_timeout: float,
    interpreter_timeout: float,
) -> dict[str, Any]:
    import httpx

    from app.llm.deterministic import DeterministicResponder
    from app.llm.factual_rewrite import FactualRewriter, FactualRewriteResponder
    from app.llm.interpreter import OpenAICompatibleInterpreter
    from app.llm.openai_compatible import OpenAICompatibleResponder

    clients: list[httpx.AsyncClient] = []
    if mode == "A":
        return {
            "responder": C.InstrumentedResponder(DeterministicResponder(), "A"),
            "interpreter": None,
            "clients": clients,
        }
    if runtime is None:
        raise C.EvaluationBlocker(f"mode {mode} requires a local Ollama runtime")
    base_url = runtime.base_url
    if mode == "B":
        http_client = httpx.AsyncClient(timeout=responder_timeout, trust_env=False)
        clients.append(http_client)
        rewriter = C.RecordingRewriter(
            FactualRewriter(
                base_url=f"{base_url}/v1",
                model=model,
                api_key=None,
                timeout_seconds=responder_timeout,
                client=C.RecordingHTTPClient(http_client, "rewriter"),
            )
        )
        return {
            "responder": C.InstrumentedResponder(
                FactualRewriteResponder(
                    draft_responder=DeterministicResponder(), rewriter=rewriter
                ),
                "B",
            ),
            "interpreter": None,
            "clients": clients,
        }
    http_client = httpx.AsyncClient(timeout=responder_timeout, trust_env=False)
    clients.append(http_client)
    responder = C.InstrumentedResponder(
        OpenAICompatibleResponder(
            base_url=f"{base_url}/v1",
            model=model,
            api_key=None,
            timeout_seconds=responder_timeout,
            client=C.RecordingHTTPClient(http_client, "responder"),
        ),
        mode,
    )
    interpreter = None
    if mode == "D":
        interp_http = httpx.AsyncClient(timeout=interpreter_timeout, trust_env=False)
        clients.append(interp_http)
        interpreter = C.RecordingInterpreter(
            OpenAICompatibleInterpreter(
                base_url=f"{base_url}/v1",
                model=model,
                api_key=None,
                timeout_seconds=interpreter_timeout,
                client=C.RecordingHTTPClient(interp_http, "interpreter"),
            )
        )
    return {"responder": responder, "interpreter": interpreter, "clients": clients}


def load_results(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "schema": "memo-b4.2-results/1",
        "started_at": C.now_iso(),
        "updated_at": C.now_iso(),
        "phases": {},
        "models": {},
        "environment": {},
        "boundary_checks": [],
    }


def write_results(path: Path, results: dict[str, Any]) -> None:
    results["updated_at"] = C.now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


def phase_scenarios(
    phase: str,
    selection: dict[str, Any],
    b32: dict[str, Any],
    generative: dict[str, Any],
) -> tuple[list[dict[str, Any]], bool]:
    b32_map = {s["id"]: s for s in b32["scenarios"]}
    gen_map = {s["id"]: s for s in generative["scenarios"]}
    if phase == "selection":
        scenarios = [b32_map[i] for i in selection["b3_2_scenario_ids"]]
        scenarios += [gen_map[i] for i in selection["generative_scenario_ids"]]
        return scenarios, False
    if phase == "full_b3_2":
        return list(b32["scenarios"]), False
    if phase == "supplement":
        return list(generative["scenarios"]), True
    raise C.EvaluationBlocker(f"unknown phase: {phase}")


def merge_mode_result(
    results: dict[str, Any],
    phase: str,
    model: str,
    mode: str,
    scenario_results: list[dict[str, Any]],
) -> None:
    phase_data = results.setdefault("phases", {}).setdefault(phase, {})
    if model == "deterministic_baseline":
        entry = phase_data.setdefault("baseline_A", {})
    else:
        entry = (
            phase_data.setdefault("models", {})
            .setdefault(model, {})
            .setdefault("modes", {})
            .setdefault(mode, {})
        )
    turns = [t for s in scenario_results for t in s.get("turns", [])]
    entry.update(
        {
            "generated_at": C.now_iso(),
            "model": model,
            "mode": mode,
            "scenario_count": len(scenario_results),
            "turn_count": len(turns),
            "summary": R.summarize_turns(turns, scenario_results),
            "scenarios": scenario_results,
        }
    )


async def run_phase_for_model(
    *,
    phase: str,
    model: str,
    mode: str,
    scenarios: list[dict[str, Any]],
    use_custom_evaluator: bool,
    runtime: C.OllamaRuntime | None,
    engine: Any,
    factory: Any,
    sql_state: dict[str, Any],
    b32_module: Any,
    embedder: Any,
    results: dict[str, Any],
    results_path: Path,
    responder_timeout: float,
    interpreter_timeout: float,
    only_scenarios: set[str] | None,
) -> None:
    selected = [
        s for s in scenarios if only_scenarios is None or s["id"] in only_scenarios
    ]
    if not selected:
        return
    objects = build_mode_objects(
        mode=mode,
        model=model,
        runtime=runtime,
        responder_timeout=responder_timeout,
        interpreter_timeout=interpreter_timeout,
    )
    try:
        scenario_results = []
        for scenario in selected:
            result = await D.run_scenario(
                scenario=scenario,
                phase=phase,
                model=model,
                mode=mode,
                responder=objects["responder"],
                interpreter=objects["interpreter"],
                embedder=embedder,
                engine=engine,
                factory=factory,
                sql_state=sql_state,
                b32_module=b32_module,
                use_custom_evaluator=use_custom_evaluator,
            )
            scenario_results.append(result)
        if runtime is not None:
            runtime.record_network(f"post_{phase}_{model}_{mode}".replace(":", "_"))
        merge_mode_result(results, phase, model, mode, scenario_results)
        write_results(results_path, results)
    finally:
        for client in objects["clients"]:
            with contextlib.suppress(Exception):
                await client.aclose()


async def run_controlled_for_model(
    *,
    model: str,
    mode: str,
    runtime: C.OllamaRuntime | None,
    engine: Any,
    factory: Any,
    b32_module: Any,
    embedder: Any,
    results: dict[str, Any],
    results_path: Path,
    controlled: dict[str, Any],
    responder_timeout: float,
    interpreter_timeout: float,
) -> None:
    objects = build_mode_objects(
        mode=mode,
        model=model,
        runtime=runtime,
        responder_timeout=responder_timeout,
        interpreter_timeout=interpreter_timeout,
    )
    try:
        result = await controlled_mod.run_controlled_contexts(
            model=model,
            mode=mode,
            responder=objects["responder"],
            embedder=embedder,
            engine=engine,
            factory=factory,
            b32_module=b32_module,
            controlled=controlled,
        )
        phase_data = results.setdefault("phases", {}).setdefault("controlled", {})
        if model == "deterministic_baseline":
            entry = phase_data.setdefault("baseline_A", {})
        else:
            entry = (
                phase_data.setdefault("models", {})
                .setdefault(model, {})
                .setdefault("modes", {})
                .setdefault(mode, {})
            )
        entry.update(
            {
                "generated_at": C.now_iso(),
                "model": model,
                "mode": mode,
                "context_count": len(result["turns"]),
                "summary": result["summary"],
                "turn_count": len(result["turns"]),
                "turns": result["turns"],
            }
        )
        write_results(results_path, results)
    finally:
        for client in objects["clients"]:
            with contextlib.suppress(Exception):
                await client.aclose()


def model_inventory(runtime: C.OllamaRuntime, model: str) -> dict[str, Any]:
    import httpx

    with httpx.Client(timeout=30.0, trust_env=False) as client:
        version = client.get(f"{runtime.base_url}/api/version")
        show = client.post(f"{runtime.base_url}/api/show", json={"model": model})
    version_body = version.json() if version.status_code == 200 else version.text
    show_body = show.json() if show.status_code == 200 else {}
    return {
        "model": model,
        "server_version": version_body.get("version")
        if isinstance(version_body, dict)
        else version_body,
        "show_status_code": show.status_code,
        "metadata": C.parse_ollama_show(show_body) if show_body else {},
        "store_manifest": C.model_store_manifest_info(model),
        "runtime_env": {
            "OLLAMA_NO_CLOUD": runtime.env.get("OLLAMA_NO_CLOUD"),
            "CUDA_VISIBLE_DEVICES": runtime.env.get("CUDA_VISIBLE_DEVICES"),
            "OLLAMA_HOST": runtime.env.get("OLLAMA_HOST"),
            "OLLAMA_MODELS": runtime.env.get("OLLAMA_MODELS"),
        },
    }


async def _run_isolated_evaluation(
    args: argparse.Namespace,
    target: D.DisposableTarget,
    state: dict[str, Any],
) -> int:
    from sqlalchemy import event, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    D.assert_memo_settings_configured(target)
    engine = create_async_engine(target.url)
    state["engine"] = engine
    factory = async_sessionmaker(engine, expire_on_commit=False)
    preflight_before = await D.preflight_effective_target(engine, target=target)
    from app.db.migrate import run_migrations
    from app.embeddings.deterministic import DeterministicEmbedder
    from app.main import app

    results = load_results(args.results)
    state["results"] = results
    results.setdefault("environment", {})
    results["environment"].update(
        {
            "host": C.host_info(),
            "gpu_memory_used_before_mib": C.gpu_memory_used_mib(),
            "database_mode": "disposable_container",
            "postgres_image": target.image,
            "model_store_quick_digest_before": C.store_quick_digest(),
            "evaluator_started_at": C.now_iso(),
            "responder_timeout_seconds": args.responder_timeout,
            "interpreter_timeout_seconds": args.interpreter_timeout,
            "models_authorized": C.DEFAULT_MODELS,
            "r1_isolation": {
                "target": target.evidence(),
                "preflight_before_migrations": preflight_before,
            },
        }
    )
    results["schema"] = "memo-b4.2-results/1"

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    phases = [p.strip() for p in args.phases.split(",") if p.strip()]
    modes = [m.strip().upper() for m in args.modes.split(",") if m.strip()]
    only_scenarios = (
        {s.strip() for s in args.only_scenarios.split(",") if s.strip()}
        if args.only_scenarios
        else None
    )
    selection = json.loads(C.SELECTION_PATH.read_text(encoding="utf-8"))
    generative = json.loads(C.GENERATIVE_CORPUS_PATH.read_text(encoding="utf-8"))
    b32_corpus = json.loads(C.B32_CORPUS_PATH.read_text(encoding="utf-8"))
    controlled = json.loads(C.CONTROLLED_PATH.read_text(encoding="utf-8"))
    b32_module = D.load_b32_module()

    run_migrations()
    preflight_after = await D.preflight_effective_target(engine, target=target)
    results["environment"].setdefault("r1_isolation", {})[
        "preflight_after_migrations"
    ] = preflight_after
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

    async def override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[D.get_db_ref()] = override_get_db
    embedder = DeterministicEmbedder()

    original_verify = C.wrap_interpreter_verifier()
    fallback_originals = C.wrap_module_fallbacks()
    import logging

    sink = C.ActiveLogSink()
    handler = C.logging_handler_class()(sink)
    attached = []
    for logger_name in (
        "app.llm.openai_compatible",
        "app.llm.interpreter",
        "app.services.conversation",
    ):
        logger = logging.getLogger(logger_name)
        logger.addHandler(handler)
        attached.append(logger)

    runtime: C.OllamaRuntime | None = None
    runtime_root: Path | None = None
    session_record: dict[str, Any] = {}
    try:
        async with engine.connect() as connection:
            postgres_version = str(
                (await connection.execute(text("SELECT version()"))).scalar_one()
            )
            ext_version = (
                await connection.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
            column_type = (
                await connection.execute(
                    text(
                        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                        "WHERE attrelid = 'memories'::regclass AND attname = 'embedding'"
                    )
                )
            ).scalar_one_or_none()
        results["environment"].update(
            {
                "postgres_version": postgres_version,
                "pgvector_version": ext_version,
                "embedding_column_type": column_type,
            }
        )
        if column_type != "vector(1536)":
            raise C.EvaluationBlocker(
                f"memories.embedding column type {column_type!r} != 'vector(1536)'"
            )
        boundary = await D.run_boundary_checks(engine, factory, b32_module)
        results.setdefault("boundary_checks", []).append(
            {"recorded_at": C.now_iso(), **boundary}
        )
        write_results(args.results, results)

        # Deterministic baseline modality A (model-independent).
        if not args.skip_baseline:
            for phase in phases:
                if phase == "controlled":
                    await run_controlled_for_model(
                        model="deterministic_baseline",
                        mode="A",
                        runtime=None,
                        engine=engine,
                        factory=factory,
                        b32_module=b32_module,
                        embedder=embedder,
                        results=results,
                        results_path=args.results,
                        controlled=controlled,
                        responder_timeout=args.responder_timeout,
                        interpreter_timeout=args.interpreter_timeout,
                    )
                else:
                    scenarios, use_custom = phase_scenarios(
                        phase, selection, b32_corpus, generative
                    )
                    await run_phase_for_model(
                        phase=phase,
                        model="deterministic_baseline",
                        mode="A",
                        scenarios=scenarios,
                        use_custom_evaluator=use_custom,
                        runtime=None,
                        engine=engine,
                        factory=factory,
                        sql_state=sql_state,
                        b32_module=b32_module,
                        embedder=embedder,
                        results=results,
                        results_path=args.results,
                        responder_timeout=args.responder_timeout,
                        interpreter_timeout=args.interpreter_timeout,
                        only_scenarios=only_scenarios,
                    )
        if args.baseline_only:
            return 0

        for model in models:
            if model not in C.DEFAULT_MODELS:
                raise C.EvaluationBlocker(
                    f"model {model!r} is not one of the authorized existing models"
                )
            runtime_root = Path(
                tempfile.mkdtemp(
                    prefix="memo-b42-runtime-", dir=str(Path.home() / ".cache")
                )
            )
            runtime = C.OllamaRuntime(runtime_root)
            session_started = C.now_iso()
            digest_before = C.store_quick_digest()
            runtime.start()
            try:
                inventory = model_inventory(runtime, model)
                session_record = {
                    "model": model,
                    "started_at": session_started,
                    "runtime_root": str(runtime_root),
                    "startup_ms": runtime.startup_ms,
                    "network_checks": runtime.network_checks,
                    "inventory": inventory,
                    "store_digest_before": digest_before,
                }
                pre = C.preflight(runtime, model)
                session_record["preflight"] = pre
                if not pre["strict_json_preflight_passed"]:
                    raise C.EvaluationBlocker(
                        f"strict JSON preflight failed for {model}: {pre}"
                    )
                runtime.record_network("post_preflight")
                session_record["gpu_memory_used_after_preflight_mib"] = (
                    C.gpu_memory_used_mib()
                )
                session_record["api_ps_after_preflight"] = runtime.api_ps()
                models_data = results.setdefault("models", {})
                model_entry = models_data.setdefault(model, {})
                if "inventory" not in model_entry:
                    model_entry["inventory"] = inventory
                model_entry.setdefault("preflights", []).append(pre)
                write_results(args.results, results)
                for phase in phases:
                    if phase == "controlled":
                        for mode in modes:
                            if mode == "A":
                                continue
                            await run_controlled_for_model(
                                model=model,
                                mode=mode,
                                runtime=runtime,
                                engine=engine,
                                factory=factory,
                                b32_module=b32_module,
                                embedder=embedder,
                                results=results,
                                results_path=args.results,
                                controlled=controlled,
                                responder_timeout=args.responder_timeout,
                                interpreter_timeout=args.interpreter_timeout,
                            )
                    else:
                        scenarios, use_custom = phase_scenarios(
                            phase, selection, b32_corpus, generative
                        )
                        for mode in modes:
                            if mode == "A":
                                continue
                            await run_phase_for_model(
                                phase=phase,
                                model=model,
                                mode=mode,
                                scenarios=scenarios,
                                use_custom_evaluator=use_custom,
                                runtime=runtime,
                                engine=engine,
                                factory=factory,
                                sql_state=sql_state,
                                b32_module=b32_module,
                                embedder=embedder,
                                results=results,
                                results_path=args.results,
                                responder_timeout=args.responder_timeout,
                                interpreter_timeout=args.interpreter_timeout,
                                only_scenarios=only_scenarios,
                            )
            finally:
                runtime.record_network("pre_teardown")
                stop_info = runtime.stop()
                session_record.update(
                    {
                        "ended_at": C.now_iso(),
                        "network_checks": runtime.network_checks,
                        "teardown": stop_info,
                        "store_digest_after": C.store_quick_digest(),
                    }
                )
                results.setdefault("models", {}).setdefault(model, {}).setdefault(
                    "runtime_sessions", []
                ).append(session_record)
                write_results(args.results, results)
    finally:
        results["environment"]["gpu_memory_used_after_mib"] = C.gpu_memory_used_mib()
        results["environment"]["model_store_quick_digest_after"] = (
            C.store_quick_digest()
        )
        results["environment"]["finished_at"] = C.now_iso()
        write_results(args.results, results)
        event.remove(engine.sync_engine, "before_cursor_execute", before_cursor_execute)
        app.dependency_overrides.clear()
        await engine.dispose()
        state["engine"] = None
        for logger in attached:
            logger.removeHandler(handler)
        with contextlib.suppress(Exception):
            from app.retrieval.interpreter_verifier import InterpreterVerifier

            InterpreterVerifier.verify = original_verify
        for module, attr, original in fallback_originals:
            setattr(module, attr, original)
    return 0


async def amain() -> int:
    parser = argparse.ArgumentParser(description="B4.2 experimental evaluation")
    parser.add_argument("--models", default=",".join(C.DEFAULT_MODELS))
    parser.add_argument("--phases", default="selection,supplement,controlled,full_b3_2")
    parser.add_argument("--modes", default="A,B,C,D")
    parser.add_argument("--results", type=Path, default=C.DEFAULT_RESULTS)
    parser.add_argument("--skip-baseline", action="store_true")
    parser.add_argument("--only-scenarios", default=None)
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--responder-timeout", type=float, default=120.0)
    parser.add_argument("--interpreter-timeout", type=float, default=60.0)
    parser.add_argument("--baseline-only", action="store_true")
    args = parser.parse_args()
    args.results = args.results.expanduser().resolve()
    if args.database_url is not None:
        raise C.EvaluationBlocker(
            "--database-url is disabled: R1 requires a harness-managed "
            "disposable container target with per-run marker"
        )
    D.assert_no_premature_state()
    state: dict[str, Any] = {"target": None, "engine": None, "results": None}
    cwd_temp: Path | None = None
    try:
        target = D.start_disposable_target()
        state["target"] = target
        cwd_temp = D.configure_app_process(target.url, target=target)
        return await _run_isolated_evaluation(args, target, state)
    finally:
        engine = state.get("engine")
        if engine is not None:
            with contextlib.suppress(Exception):
                await engine.dispose()
        cancelled = state.get("target")
        if cancelled is not None:
            try:
                teardown = D.stop_disposable_postgres(cancelled.container_name)
            except Exception as exc:  # noqa: BLE001
                teardown = {
                    "name": cancelled.container_name,
                    "removed": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            results = state.get("results")
            if isinstance(results, dict):
                results.setdefault("environment", {})["postgres_teardown"] = teardown
                with contextlib.suppress(Exception):
                    write_results(args.results, results)
            D.clear_active_target()
        if cwd_temp is not None and cwd_temp.exists():
            shutil.rmtree(cwd_temp, ignore_errors=True)


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    raise SystemExit(main())
