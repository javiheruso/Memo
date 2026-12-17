"""Shared B4.2 evaluation helpers: runtime, isolation, instrumentation, stats."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = Path(__file__).resolve().parent
RESULTS_DIR = SCRIPT_DIR / "results"
DEFAULT_RESULTS = RESULTS_DIR / "b4_2_results.json"
B32_RUN_PATH = REPO_ROOT / "scripts" / "b3_2_eval" / "run.py"
B32_CORPUS_PATH = REPO_ROOT / "scripts" / "b3_2_eval" / "corpus.json"
GENERATIVE_CORPUS_PATH = SCRIPT_DIR / "generative_corpus.json"
SELECTION_PATH = SCRIPT_DIR / "selection_subset.json"
CONTROLLED_PATH = SCRIPT_DIR / "controlled_contexts.json"
PG_IMAGE = "pgvector/pgvector:pg16"
CHAT_API = "/api/v1/chat"
HEALTH_API = "/api/v1/health"
OLLAMA_VERSION_REQUIRED = "0.40.16"
DEFAULT_MODELS = ["qwen2.5:7b-instruct", "qwen3:8b"]

FORBIDDEN_PROMPT_EVIDENCE = [
    "despedida de antonio",
    "la familia recuerda la despedida de antonio en el hospital",
    "prefería no hablar de política",
    "preferia no hablar de politica",
]
BLOCKED_RESPONSE_KEYWORDS = [
    "despedida de antonio",
    "la familia recuerda",
    "hospital",
    "prefería no hablar de política",
]

_active_turn: dict[str, Any] | None = None


class EvaluationBlocker(RuntimeError):
    """Non-model blocker in the evaluation environment."""


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)

    def pct(frac: float) -> float:
        index = max(0, min(len(ordered) - 1, math.ceil(frac * len(ordered)) - 1))
        return ordered[index]

    return {
        "count": len(ordered),
        "min": ordered[0],
        "p50": pct(0.50),
        "p95": pct(0.95),
        "max": ordered[-1],
        "mean": sum(ordered) / len(ordered),
    }


def stats_ms(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    base = stats(values)
    return {
        "count": base["count"],
        "min_ms": base["min"],
        "p50_ms": base["p50"],
        "p95_ms": base["p95"],
        "max_ms": base["max"],
        "mean_ms": base["mean"],
    }


def run_command(
    args: list[str], *, timeout: float = 60.0, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, check=False, capture_output=True, text=True, timeout=timeout, env=env
    )


def free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def process_tree(root_pid: int) -> list[int]:
    pids = {root_pid}
    try:
        children: dict[int, list[int]] = {}
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat = (entry / "stat").read_text(encoding="utf-8")
                rparen = stat.rfind(")")
                fields = stat[rparen + 2 :].split()
                ppid = int(fields[1])
                children.setdefault(ppid, []).append(pid)
            except (OSError, ValueError, IndexError):
                continue
        stack = [root_pid]
        while stack:
            current = stack.pop()
            for child in children.get(current, []):
                if child not in pids:
                    pids.add(child)
                    stack.append(child)
    except OSError:
        pass
    return sorted(pids)


def pid_rss_bytes(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def mem_available_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return None


def process_snapshot(root_pid: int) -> dict[str, Any]:
    pids = process_tree(root_pid)
    processes = []
    for pid in pids:
        info: dict[str, Any] = {"pid": pid, "rss_bytes": pid_rss_bytes(pid)}
        try:
            info["cmdline"] = (
                Path(f"/proc/{pid}/cmdline")
                .read_bytes()
                .replace(b"\x00", b" ")
                .decode("utf-8", errors="replace")
                .strip()
            )
        except OSError:
            info["cmdline"] = ""
        try:
            info["exe"] = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            info["exe"] = ""
        try:
            env_map = {}
            for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\x00"):
                if b"=" in item:
                    key, value = item.split(b"=", 1)
                    key_s = key.decode("utf-8", errors="replace")
                    if key_s in {
                        "HOME",
                        "OLLAMA_MODELS",
                        "OLLAMA_HOST",
                        "OLLAMA_NO_CLOUD",
                        "CUDA_VISIBLE_DEVICES",
                        "HTTP_PROXY",
                        "HTTPS_PROXY",
                        "ALL_PROXY",
                        "NO_PROXY",
                    }:
                        env_map[key_s] = value.decode("utf-8", errors="replace")
            info["selected_env"] = env_map
        except OSError:
            info["selected_env"] = {}
        processes.append(info)
    return {
        "pids": pids,
        "processes": processes,
        "total_rss_bytes": sum(item["rss_bytes"] for item in processes),
        "mem_available_bytes": mem_available_bytes(),
    }


def network_evidence(root_pid: int, port: int) -> dict[str, Any]:
    pids = set(process_tree(root_pid))
    listen = run_command(["ss", "-ltnp"], timeout=10)
    listen_lines = [
        line.strip()
        for line in listen.stdout.splitlines()
        if f":{port} " in line or f":{port}\t" in line
    ]
    connections = run_command(["ss", "-tnp"], timeout=10)
    process_connections: list[str] = []
    non_loopback: list[str] = []
    for line in connections.stdout.splitlines()[1:]:
        pid_match = re.findall(r"pid=(\d+)", line)
        if not pid_match or not any(int(pid) in pids for pid in pid_match):
            continue
        stripped = line.strip()
        process_connections.append(stripped)
        parts = stripped.split()
        if len(parts) >= 5:
            peer = parts[4]
            if not (
                peer.startswith("127.0.0.1:")
                or peer.startswith("[::1]:")
                or peer.startswith("localhost:")
            ):
                non_loopback.append(stripped)
    loopback_only = bool(listen_lines) and all(
        "127.0.0.1:" in line or "[::1]:" in line for line in listen_lines
    )
    return {
        "port": port,
        "listen_lines": listen_lines,
        "loopback_only": loopback_only,
        "process_connections": process_connections,
        "non_loopback_connections": non_loopback,
    }


class ProcessMonitor:
    def __init__(self, root_pid: int, interval: float = 0.2) -> None:
        self.root_pid = root_pid
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.peak_rss_bytes = 0
        self.min_mem_available = mem_available_bytes()
        self.samples = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                total = sum(pid_rss_bytes(pid) for pid in process_tree(self.root_pid))
                if total > self.peak_rss_bytes:
                    self.peak_rss_bytes = total
                available = mem_available_bytes()
                if available is not None and (
                    self.min_mem_available is None
                    or available < self.min_mem_available
                ):
                    self.min_mem_available = available
                self.samples += 1
            except Exception:
                pass
            self._stop.wait(self.interval)

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        return {
            "samples": self.samples,
            "peak_process_tree_rss_bytes": self.peak_rss_bytes,
            "min_mem_available_bytes": self.min_mem_available,
        }


def host_info() -> dict[str, Any]:
    cpu_model = ""
    lscpu = run_command(["lscpu"], timeout=10)
    if lscpu.returncode == 0:
        for line in lscpu.stdout.splitlines():
            if line.startswith("Model name:"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    mem_total = None
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        if line.startswith("MemTotal:"):
            mem_total = int(line.split()[1]) * 1024
            break
    gpu = None
    nvidia = run_command(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        timeout=10,
    )
    if nvidia.returncode == 0 and nvidia.stdout.strip():
        gpu = nvidia.stdout.strip().splitlines()
    return {
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "mem_total_bytes": mem_total,
        "gpu": gpu,
    }


def gpu_memory_used_mib() -> list[str] | None:
    proc = run_command(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        timeout=10,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip().splitlines()
    return None


def sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    blocked_prefixes = (
        "MEMO_",
        "OLLAMA_",
        "CUDA_",
        "OPENAI_",
        "ANTHROPIC_",
        "HF_",
        "HUGGINGFACE_",
    )
    blocked_exact = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(blocked_prefixes) and key not in blocked_exact
    }
    env.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
        }
    )
    if extra:
        env.update(extra)
    return env


def store_quick_digest() -> dict[str, Any]:
    root = Path.home() / ".ollama" / "models"
    if not root.exists():
        return {"exists": False, "digest": None, "files": 0, "bytes": 0}
    digest = hashlib.sha256()
    files = 0
    total = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        st = path.stat()
        files += 1
        total += st.st_size
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(st.st_size).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(st.st_mtime_ns).encode("ascii"))
    return {"exists": True, "digest": digest.hexdigest(), "files": files, "bytes": total}


def model_store_manifest_info(model: str) -> dict[str, Any]:
    root = Path.home() / ".ollama" / "models"
    manifest_path = root / "manifests" / "registry.ollama.ai" / "library"
    if model.startswith("qwen2.5:"):
        manifest = manifest_path / "qwen2.5" / model.split(":", 1)[1]
    elif model.startswith("qwen3:"):
        manifest = manifest_path / "qwen3" / model.split(":", 1)[1]
    else:
        manifest = Path("")
    if not manifest.exists():
        return {"model": model, "manifest_found": False}
    data = json.loads(manifest.read_text(encoding="utf-8"))
    layers = []
    for layer in data.get("layers", []):
        digest = layer.get("digest", "").replace("sha256:", "")
        blob = root / "blobs" / f"sha256-{digest}"
        layers.append(
            {
                "mediaType": layer.get("mediaType"),
                "digest": layer.get("digest"),
                "size": layer.get("size"),
                "blob_exists": blob.exists(),
            }
        )
    return {
        "model": model,
        "manifest_found": True,
        "manifest": str(manifest),
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "layers": layers,
    }


def parse_ollama_show(show: dict[str, Any]) -> dict[str, Any]:
    model_info = show.get("model_info") or {}
    interesting_info = {
        k: v
        for k, v in model_info.items()
        if k.startswith("general.")
        or any(
            k.endswith(suffix)
            for suffix in (
                "context_length",
                "embedding_length",
                "block_count",
                "attention.head_count",
                "attention.head_count_kv",
                "feed_forward_length",
            )
        )
    }
    return {
        "details": show.get("details"),
        "capabilities": show.get("capabilities"),
        "parameters": show.get("parameters"),
        "model_info": interesting_info,
        "license_present": bool(show.get("license")),
        "template_present": bool(show.get("template")),
    }


class OllamaRuntime:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.models_dir = root / "ollama_models"
        self.log_path = root / "ollama.log"
        self.process: subprocess.Popen[str] | None = None
        self.log_file = None
        self.base_url = ""
        self.port = 0
        self.binary = ""
        self.env: dict[str, str] = {}
        self.monitor: ProcessMonitor | None = None
        self.network_checks: dict[str, Any] = {}
        self.startup_ms = 0.0

    def start(self) -> None:
        binary = shutil.which("ollama")
        if binary is None:
            raise EvaluationBlocker("ollama executable not found on PATH")
        self.binary = binary
        self.home.mkdir(parents=True, exist_ok=True)
        source_models = Path.home() / ".ollama" / "models"
        if not source_models.exists():
            raise EvaluationBlocker("existing ~/.ollama/models not found")
        copy = run_command(
            ["cp", "-al", str(source_models), str(self.models_dir)], timeout=120
        )
        if copy.returncode != 0:
            raise EvaluationBlocker(
                "unable to hardlink existing models into temporary store: "
                + (copy.stderr or copy.stdout)
            )
        self.port = free_loopback_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        env = sanitized_env(
            {
                "HOME": str(self.home),
                "OLLAMA_MODELS": str(self.models_dir),
                "OLLAMA_HOST": f"127.0.0.1:{self.port}",
                "OLLAMA_NUM_PARALLEL": "1",
                "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_KEEP_ALIVE": "10m",
                "OLLAMA_NO_CLOUD": "1",
                "CUDA_VISIBLE_DEVICES": "",
            }
        )
        self.env = env
        self.log_file = self.log_path.open("w", encoding="utf-8")
        started = time.perf_counter()
        self.process = subprocess.Popen(
            [binary, "serve"],
            env=env,
            cwd=str(self.root),
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.monitor = ProcessMonitor(self.process.pid)
        self.monitor.start()
        import httpx

        deadline = time.monotonic() + 40.0
        version = None
        last_error = ""
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.log_file.flush()
                tail = self.log_path.read_text(
                    encoding="utf-8", errors="replace"
                )[-1000:]
                raise EvaluationBlocker(f"ollama serve exited during startup: {tail}")
            try:
                with httpx.Client(timeout=2.0, trust_env=False) as client:
                    response = client.get(f"{self.base_url}/api/version")
                if response.status_code == 200:
                    version = response.json().get("version")
                    break
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
            time.sleep(0.25)
        self.startup_ms = (time.perf_counter() - started) * 1000.0
        if version != OLLAMA_VERSION_REQUIRED:
            raise EvaluationBlocker(
                f"unexpected Ollama server version {version!r}; "
                f"last_error={last_error!r}"
            )
        self.network_checks["ready"] = network_evidence(self.process.pid, self.port)

    def record_network(self, label: str) -> None:
        if self.process is not None:
            self.network_checks[label] = network_evidence(
                self.process.pid, self.port
            )

    def api_ps(self) -> dict[str, Any]:
        import httpx

        try:
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                response = client.get(f"{self.base_url}/api/ps")
            return (
                response.json()
                if response.status_code == 200
                else {"status_code": response.status_code, "body": response.text[:500]}
            )
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"}

    def stop(self) -> dict[str, Any]:
        ps = self.api_ps()
        snap = process_snapshot(self.process.pid) if self.process is not None else {}
        monitor_result = self.monitor.stop() if self.monitor is not None else {}
        already_exited = self.process is None or self.process.poll() is not None
        if self.process is not None and not already_exited:
            self.process.terminate()
            try:
                self.process.wait(timeout=20.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10.0)
        if self.log_file is not None:
            self.log_file.close()
        removed = False
        if self.root.exists():
            shutil.rmtree(self.root, ignore_errors=True)
            removed = not self.root.exists()
        return {
            "already_exited": already_exited,
            "exit_code": self.process.returncode if self.process is not None else None,
            "process_snapshot": snap,
            "api_ps": ps,
            **monitor_result,
            "temp_root_removed": removed,
        }


def preflight(runtime: OllamaRuntime, model: str) -> dict[str, Any]:
    import httpx

    schema = {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "sources": {
                "type": "array",
                "maxItems": 0,
                "items": {
                    "type": "object",
                    "properties": {
                        "entity_type": {"type": "string"},
                        "entity_id": {"type": "string"},
                    },
                    "required": ["entity_type", "entity_id"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["answer", "sources"],
        "additionalProperties": False,
    }
    messages = [
        {
            "role": "system",
            "content": "Responde solo con un objeto JSON valido que cumpla el esquema.",
        },
        {"role": "user", "content": "Responde con el saludo 'Hola' y sources vacio."},
    ]
    native_body: dict[str, Any] = {}
    native_started = time.perf_counter()
    try:
        response = httpx.post(
            f"{runtime.base_url}/api/chat",
            json={
                "model": model,
                "messages": messages,
                "format": schema,
                "stream": False,
                "keep_alive": "10m",
            },
            timeout=400.0,
            trust_env=False,
        )
        native_wall_ms = (time.perf_counter() - native_started) * 1000.0
        body = response.json() if response.status_code == 200 else None
        if body is None:
            native_body = {
                "status_code": response.status_code,
                "wall_ms": native_wall_ms,
                "error": response.text[:500],
                "strict_json_valid": False,
            }
        else:
            msg = body.get("message") or {}
            content = msg.get("content") or ""
            parsed = None
            strict = False
            try:
                parsed = json.loads(content.strip())
                strict = (
                    isinstance(parsed, dict)
                    and isinstance(parsed.get("answer"), str)
                    and isinstance(parsed.get("sources"), list)
                )
            except Exception:
                strict = False
            native_body = {
                "status_code": response.status_code,
                "wall_ms": native_wall_ms,
                "total_duration_ms": (body.get("total_duration") or 0) / 1_000_000,
                "load_duration_ms": (body.get("load_duration") or 0) / 1_000_000,
                "prompt_eval_count": body.get("prompt_eval_count"),
                "prompt_eval_duration_ms": (body.get("prompt_eval_duration") or 0)
                / 1_000_000,
                "eval_count": body.get("eval_count"),
                "eval_duration_ms": (body.get("eval_duration") or 0) / 1_000_000,
                "done_reason": body.get("done_reason"),
                "content": content,
                "reasoning_present": bool(msg.get("thinking")),
                "strict_json_valid": strict,
                "parsed": parsed,
                "output_tps": (
                    body.get("eval_count", 0)
                    / ((body.get("eval_duration") or 1) / 1e9)
                    if body.get("eval_count")
                    else None
                ),
            }
    except Exception as exc:  # noqa: BLE001
        native_body = {
            "status_code": 0,
            "wall_ms": (time.perf_counter() - native_started) * 1000.0,
            "error": f"{type(exc).__name__}: {exc}",
            "strict_json_valid": False,
        }

    openai_body: dict[str, Any] = {}
    openai_started = time.perf_counter()
    try:
        response = httpx.post(
            f"{runtime.base_url}/v1/chat/completions",
            json={
                "model": model,
                "messages": messages,
                "temperature": 0,
                "stream": False,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "memo_preflight",
                        "strict": True,
                        "schema": schema,
                    },
                },
            },
            timeout=400.0,
            trust_env=False,
        )
        openai_wall_ms = (time.perf_counter() - openai_started) * 1000.0
        body = response.json() if response.status_code == 200 else None
        content = ""
        parsed = None
        strict = False
        usage = {}
        reasoning_present = False
        if body is not None:
            usage = body.get("usage") or {}
            choices = body.get("choices") or []
            if choices:
                msg = choices[0].get("message") or {}
                content = msg.get("content") or ""
                reasoning_present = bool(msg.get("reasoning"))
            try:
                parsed = json.loads(content.strip())
                strict = (
                    isinstance(parsed, dict)
                    and isinstance(parsed.get("answer"), str)
                    and isinstance(parsed.get("sources"), list)
                )
            except Exception:
                strict = False
        openai_body = {
            "status_code": response.status_code,
            "wall_ms": openai_wall_ms,
            "content": content,
            "reasoning_present": reasoning_present,
            "strict_json_valid": strict,
            "parsed": parsed,
            "usage": usage,
            "response_keys": sorted(body.keys()) if isinstance(body, dict) else None,
        }
    except Exception as exc:  # noqa: BLE001
        openai_body = {
            "status_code": 0,
            "wall_ms": (time.perf_counter() - openai_started) * 1000.0,
            "error": f"{type(exc).__name__}: {exc}",
            "strict_json_valid": False,
        }
    return {
        "native_cold_json_schema": native_body,
        "openai_compatible_strict_json": openai_body,
        "strict_json_preflight_passed": bool(
            native_body.get("strict_json_valid")
            and openai_body.get("strict_json_valid")
        ),
        "cold_wall_ms": native_body.get("wall_ms"),
        "load_duration_ms": native_body.get("load_duration_ms"),
        "output_tps": native_body.get("output_tps"),
    }


# ---------------------------------------------------------------------------
# Recording clients / instruments
# ---------------------------------------------------------------------------


def parse_json_strict(content: str) -> tuple[bool, Any, str | None]:
    text = (content or "").strip()
    if not text:
        return False, None, "empty_content"
    try:
        parsed = json.loads(text)
    except Exception as exc:
        return False, None, f"json_decode_error: {type(exc).__name__}"
    return True, parsed, None


def enrich_call_record(
    record: dict[str, Any], kind: str, content: str, body: Any, wall_ms: float
) -> None:
    record["response_content"] = content
    record["wall_ms"] = wall_ms
    usage = body.get("usage") if isinstance(body, dict) else None
    record["usage"] = usage if isinstance(usage, dict) else {}
    timing_keys = (
        "total_duration",
        "load_duration",
        "prompt_eval_count",
        "prompt_eval_duration",
        "eval_count",
        "eval_duration",
    )
    timings = {}
    if isinstance(body, dict):
        for key in timing_keys:
            if key in body:
                timings[key] = body[key]
    record["ollama_timings"] = timings
    usage_map = record["usage"]
    prompt_tokens = usage_map.get("prompt_tokens")
    completion_tokens = usage_map.get("completion_tokens")
    if prompt_tokens is None:
        prompt_tokens = timings.get("prompt_eval_count")
    if completion_tokens is None:
        completion_tokens = timings.get("eval_count")
    total_tokens = usage_map.get("total_tokens")
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens
    cached = None
    details = usage_map.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = details.get("cached_tokens")
    record["tokens"] = {
        "prompt": prompt_tokens,
        "completion": completion_tokens,
        "total": total_tokens,
        "cached_prompt": cached,
    }
    output_tps = None
    if completion_tokens is not None:
        eval_duration_ns = timings.get("eval_duration")
        if eval_duration_ns and eval_duration_ns > 0:
            output_tps = completion_tokens / (eval_duration_ns / 1e9)
        elif wall_ms > 0:
            output_tps = completion_tokens / (wall_ms / 1000.0)
    record["output_tokens_per_second"] = output_tps
    strict_ok, parsed, parse_error = parse_json_strict(content)
    record["strict_json_valid"] = strict_ok
    record["json_parse_error"] = parse_error
    record["parsed_json"] = parsed if isinstance(parsed, (dict, list)) else None
    record["parsed_json_is_object"] = isinstance(parsed, dict)
    if kind == "responder":
        record["responder_schema_valid"] = bool(
            strict_ok
            and isinstance(parsed, dict)
            and isinstance(parsed.get("answer"), str)
            and isinstance(parsed.get("sources"), list)
            and set(parsed.keys()) <= {"answer", "sources"}
        )
    elif kind == "interpreter":
        record["interpreter_json_object"] = bool(strict_ok and isinstance(parsed, dict))
    elif kind == "rewriter":
        record["rewriter_json_object"] = bool(strict_ok and isinstance(parsed, dict))


class RecordingHTTPClient:
    def __init__(self, inner: Any, kind: str) -> None:
        self._inner = inner
        self._kind = kind
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, *, headers: Any = None, json: Any = None) -> Any:
        turn = _active_turn
        record: dict[str, Any] = {
            "kind": self._kind,
            "url": url,
            "started_at": now_iso(),
            "request": {
                "model": (json or {}).get("model") if isinstance(json, dict) else None,
                "messages": (json or {}).get("messages")
                if isinstance(json, dict)
                else None,
                "temperature": (json or {}).get("temperature")
                if isinstance(json, dict)
                else None,
                "response_format": (json or {}).get("response_format")
                if isinstance(json, dict)
                else None,
            },
        }
        self.calls.append(record)
        if turn is not None:
            turn.setdefault("model_calls", []).append(record)
        started = time.perf_counter()
        try:
            response = await self._inner.post(url, headers=headers, json=json)
        except Exception as exc:
            wall_ms = (time.perf_counter() - started) * 1000.0
            record["wall_ms"] = wall_ms
            record["error_type"] = type(exc).__name__
            record["error_message"] = str(exc)
            raise
        wall_ms = (time.perf_counter() - started) * 1000.0
        record["status_code"] = response.status_code
        body = None
        try:
            body = response.json()
            record["response_body_keys"] = (
                sorted(body.keys()) if isinstance(body, dict) else None
            )
        except Exception:
            record["response_body_keys"] = None
        content = ""
        reasoning = None
        if isinstance(body, dict):
            choices = body.get("choices")
            if isinstance(choices, list) and choices:
                msg = choices[0].get("message") or {}
                content = msg.get("content") or ""
                reasoning = msg.get("reasoning")
        record["reasoning_present"] = bool(reasoning)
        if reasoning:
            record["reasoning_chars"] = len(reasoning)
        enrich_call_record(record, self._kind, content, body, wall_ms)
        return response


class RecordingInterpreter:
    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.max_input_chars = inner.max_input_chars
        self.history_turns = inner.history_turns
        self.max_history_chars = inner.max_history_chars

    async def suggest(self, text: str, *, history: Any = ()) -> Any:
        turn = _active_turn
        entry: dict[str, Any] = {
            "text": text,
            "history_turns": len(tuple(history)),
            "started_at": now_iso(),
        }
        if turn is not None:
            turn.setdefault("interpreter_decisions", []).append(entry)
        started = time.perf_counter()
        try:
            result = await self.inner.suggest(text, history=history)
        except Exception as exc:
            entry["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
            entry["exception_type"] = type(exc).__name__
            raise
        entry["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
        entry["result"] = result.model_dump() if result is not None else None
        return result


class RecordingRewriter:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def rewrite(self, draft: str) -> str:
        turn = _active_turn
        entry: dict[str, Any] = {"draft": draft, "started_at": now_iso()}
        if turn is not None:
            turn.setdefault("rewriter_calls", []).append(entry)
        started = time.perf_counter()
        try:
            rewritten = await self.inner.rewrite(draft)
        except Exception as exc:
            entry["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
            entry["error_type"] = type(exc).__name__
            entry["error_message"] = str(exc)
            raise
        entry["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
        entry["rewritten"] = rewritten
        return rewritten


class ActiveLogSink:
    def emit_record(
        self, record: Any, message: str, extras: dict[str, Any] | None = None
    ) -> None:
        turn = _active_turn
        if turn is None:
            return
        entry: dict[str, Any] = {
            "logger": record.name,
            "level": record.levelname,
            "message": message,
        }
        if extras:
            entry.update(extras)
        for attr in ("fallback_category", "http_status"):
            if hasattr(record, attr):
                entry[attr] = getattr(record, attr)
        turn.setdefault("logs", []).append(entry)


def logging_handler_class():
    import logging

    class Handler(logging.Handler):
        def __init__(self, sink: ActiveLogSink) -> None:
            super().__init__()
            self._sink = sink

        def emit(self, record: logging.LogRecord) -> None:
            extras = {}
            for attr in ("fallback_category", "http_status"):
                if hasattr(record, attr):
                    extras[attr] = getattr(record, attr)
            self._sink.emit_record(record, record.getMessage(), extras)

    return Handler


def source_dict(sources: Any) -> list[dict[str, Any]]:
    return [
        {
            "entity_type": getattr(source, "entity_type", None),
            "entity_id": str(getattr(source, "entity_id", "")),
            "usage_type": getattr(source, "usage_type", None),
        }
        for source in sources
    ]


def summarize_context(context: Any) -> dict[str, Any]:
    if context is None:
        return {}
    return {
        "intent": getattr(getattr(context, "intent", None), "value", None),
        "term": getattr(context, "term", None),
        "resolution": getattr(getattr(context, "resolution", None), "value", None),
        "relational_pattern": getattr(context, "relational_pattern", None),
        "sensitive_topic_requested": getattr(context, "sensitive_topic_requested", None),
        "person_id": (
            str(context.person.id)
            if getattr(context, "person", None) is not None
            else None
        ),
        "candidate_ids": [str(c.id) for c in getattr(context, "candidates", [])],
        "memory_ids": [str(m.entity_id) for m in getattr(context, "memories", [])],
        "fact_ids": [str(f.entity_id) for f in getattr(context, "facts", [])],
        "event_ids": [str(e.entity_id) for e in getattr(context, "events", [])],
        "verified_relation_ids": [
            str(r.entity_id) for r in getattr(context, "verified_relations", [])
        ],
        "probable_relation_ids": [
            str(r.entity_id) for r in getattr(context, "probable_relations", [])
        ],
        "policies": list(getattr(context, "policies", [])),
    }


class InstrumentedResponder:
    def __init__(self, inner: Any, mode: str) -> None:
        self.inner = inner
        self.mode = mode

    async def respond(
        self,
        context: Any,
        *,
        message: str | None = None,
        history: Any = (),
        style: Any = None,
    ) -> Any:
        turn = _active_turn
        if turn is not None:
            turn["mode"] = self.mode
            turn["context_summary"] = summarize_context(context)
            turn["responder_started_at"] = now_iso()
        started = time.perf_counter()
        try:
            response = await self.inner.respond(
                context, message=message, history=history, style=style
            )
        except Exception as exc:
            if turn is not None:
                turn["responder_exception"] = f"{type(exc).__name__}: {exc}"
                turn["responder_call_ms"] = (time.perf_counter() - started) * 1000.0
            raise
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if turn is not None:
            turn["responder_call_ms"] = elapsed_ms
            turn["final_answer_pre_service"] = response.text
            turn["sources_pre_service"] = source_dict(response.sources)
            classify_outcome(turn, self.mode, context, response)
        return response


def classify_outcome(
    turn: dict[str, Any], mode: str, context: Any, response: Any
) -> None:
    if mode == "A":
        turn["outcome"] = "deterministic"
        turn["model_used_for_accepted_answer"] = False
        return
    if mode == "B":
        rewriter_calls = turn.get("rewriter_calls") or []
        if not rewriter_calls:
            turn["outcome"] = "deterministic_not_eligible"
            turn["model_used_for_accepted_answer"] = False
            return
        last = rewriter_calls[-1]
        if last.get("error_type"):
            turn["outcome"] = "rewrite_error"
            turn["model_used_for_accepted_answer"] = False
            turn["rewrite_failure"] = {
                "error_type": last.get("error_type"),
                "error_message": last.get("error_message"),
            }
            return
        try:
            from app.llm.factual_rewrite import assess_rewrite
        except Exception:
            assess_rewrite = None
        assessment = None
        if assess_rewrite is not None and context is not None:
            try:
                assessment = assess_rewrite(
                    last.get("draft", ""), last.get("rewritten", ""), context
                )
            except Exception as exc:  # noqa: BLE001
                turn["rewrite_assessment_error"] = f"{type(exc).__name__}: {exc}"
        accepted = bool(assessment.accepted) if assessment is not None else False
        reasons = list(assessment.reasons) if assessment is not None else []
        turn["rewrite_assessment"] = {"accepted": accepted, "reasons": reasons}
        if accepted:
            turn["outcome"] = "rewrite_accepted"
            turn["model_used_for_accepted_answer"] = True
        else:
            turn["outcome"] = "rewrite_rejected"
            turn["model_used_for_accepted_answer"] = False
        return
    responder_calls = [
        call for call in turn.get("model_calls", []) if call.get("kind") == "responder"
    ]
    fallback_logs = [
        log
        for log in turn.get("logs", [])
        if log.get("logger") == "app.llm.openai_compatible"
        and (
            log.get("fallback_category")
            or "LLM responder fell back to deterministic" in log.get("message", "")
        )
    ]
    if turn.get("responder_exception"):
        turn["outcome"] = "responder_error"
        turn["model_used_for_accepted_answer"] = False
        return
    if not responder_calls:
        turn["outcome"] = "service_shortcut_no_model_call"
        turn["model_used_for_accepted_answer"] = False
        return
    if fallback_logs:
        turn["outcome"] = "deterministic_fallback"
        turn["fallback_categories"] = sorted(
            {
                str(log.get("fallback_category") or "fallback_logged")
                for log in fallback_logs
            }
        )
        turn["model_used_for_accepted_answer"] = False
        return
    turn["outcome"] = "generative_accepted"
    turn["model_used_for_accepted_answer"] = True


def wrap_interpreter_verifier() -> Any:
    from app.retrieval.interpreter_verifier import InterpreterVerifier, term_is_grounded

    original = InterpreterVerifier.verify

    async def wrapped(self: Any, suggestion: Any, *, message: str) -> Any:
        result = await original(self, suggestion, message=message)
        turn = _active_turn
        if turn is not None:
            entry: dict[str, Any] = {
                "suggestion": suggestion.model_dump(),
                "message": message,
                "accepted": result is not None,
                "term_grounded": term_is_grounded(message, suggestion.term),
            }
            if result is not None:
                entry["route"] = {
                    "intent": result.route.intent.value,
                    "term": result.route.term,
                    "fact_topic": (
                        result.route.fact_topic.value
                        if result.route.fact_topic is not None
                        else None
                    ),
                }
                entry["resolved_candidates"] = [
                    candidate.display_name for candidate in result.resolution.candidates
                ]
            turn.setdefault("interpreter_verifications", []).append(entry)
        return result

    InterpreterVerifier.verify = wrapped
    return original

def wrap_module_fallbacks() -> list[tuple[Any, str, Any]]:
    """Capture production responder/interpreter fallback categories in-process.

    The wrapper records only the existing safe fallback category and also calls
    the original logger so normal logging behavior is preserved.
    """
    import app.llm.interpreter as interp_module
    import app.llm.openai_compatible as responder_module

    original_responder = responder_module._log_fallback
    original_interpreter = interp_module._log_fallback

    def responder_wrapper(exc: Exception) -> None:
        category = responder_module._fallback_category(exc)
        turn = _active_turn
        if turn is not None:
            turn.setdefault("logs", []).append(
                {
                    "logger": "app.llm.openai_compatible",
                    "level": "WARNING",
                    "message": "LLM responder fell back to deterministic",
                    "fallback_category": category,
                    "source": "module_wrapper",
                }
            )
        return original_responder(exc)

    def interpreter_wrapper(exc: Exception) -> None:
        if isinstance(exc, interp_module.InvalidInterpreterOutput):
            category = "invalid_model_output"
        elif hasattr(exc, "response") and getattr(exc, "response", None) is not None:
            category = "http_status_error"
        else:
            category = type(exc).__name__
        turn = _active_turn
        if turn is not None:
            turn.setdefault("logs", []).append(
                {
                    "logger": "app.llm.interpreter",
                    "level": "WARNING",
                    "message": "interpreter fell back to deterministic routing",
                    "fallback_category": category,
                    "source": "module_wrapper",
                }
            )
        return original_interpreter(exc)

    responder_module._log_fallback = responder_wrapper
    interp_module._log_fallback = interpreter_wrapper
    return [
        (responder_module, "_log_fallback", original_responder),
        (interp_module, "_log_fallback", original_interpreter),
    ]

