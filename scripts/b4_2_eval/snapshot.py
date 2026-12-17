"""B4.2 pre-run snapshot of the working tree and existing Ollama model store.

Read-only evaluation helper. It never modifies product files, services, .env or
existing models. Output is written only under scripts/b4_2_eval/results/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
RESULTS = SCRIPT_DIR / "results"
OUT = RESULTS / "b4_2_snapshot.json"
PROTECTED_FILES = [
    REPO_ROOT / "app" / "llm" / "deterministic.py",
    REPO_ROOT / "app" / "llm" / "prompt_builder.py",
    REPO_ROOT / "scripts" / "b3_2_eval" / "corpus.json",
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(args: list[str]) -> str:
    proc = subprocess.run(args, cwd=REPO_ROOT, capture_output=True, text=True)
    return proc.stdout.strip()


def snapshot_working_tree() -> dict:
    protected = {}
    for path in PROTECTED_FILES:
        protected[str(path.relative_to(REPO_ROOT))] = {
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
    resources = {}
    recursos_dir = REPO_ROOT / "recursos"
    if recursos_dir.exists():
        for path in sorted(
            item for item in recursos_dir.rglob("*") if item.is_file()
        ):
            resources[str(path.relative_to(REPO_ROOT))] = {
                "sha256": sha256_file(path),
                "size": path.stat().st_size,
            }
    env_path = REPO_ROOT / ".env"
    env_meta = None
    if env_path.exists():
        stat = env_path.stat()
        env_meta = {
            "exists": True,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": sha256_file(env_path),
        }
    branch = run(["git", "branch", "--show-current"])
    head = run(["git", "rev-parse", "HEAD"])
    status = run(["git", "status", "--porcelain=v1"]).splitlines()
    diff_stat = run(["git", "diff", "--stat"]).splitlines()
    diff_names = run(["git", "diff", "--name-only"]).splitlines()
    return {
        "branch": branch,
        "head": head,
        "dirty": bool(status),
        "status_porcelain": status,
        "diff_stat": diff_stat,
        "diff_name_only": diff_names,
        "protected_files": protected,
        "recursos": resources,
        "env_file": env_meta,
    }


def snapshot_model_store() -> dict:
    root = Path.home() / ".ollama" / "models"
    if not root.exists():
        return {"exists": False, "digest": None, "files": []}
    entries = []
    digest = hashlib.sha256()
    total = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = str(path.relative_to(root))
        size = path.stat().st_size
        total += size
        entries.append({"path": rel, "size": size})
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        # Full content hash of all files in the existing store (one-time snapshot).
        if path.stat().st_size <= 64 * 1024 * 1024:
            digest.update(sha256_file(path).encode("ascii"))
        else:
            digest.update(sha256_file(path).encode("ascii"))
    manifests = {}
    manifest_root = root / "manifests"
    if manifest_root.exists():
        for path in sorted(manifest_root.rglob("*")):
            if path.is_file():
                manifests[str(path.relative_to(root))] = json.loads(
                    path.read_text(encoding="utf-8")
                )
    return {
        "exists": True,
        "root": str(root),
        "file_count": len(entries),
        "total_bytes": total,
        "digest": digest.hexdigest(),
        "files": entries,
        "manifests": manifests,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    out = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "memo-b4.2-snapshot/1",
        "created_at": datetime.now(UTC).isoformat(),
        "working_tree": snapshot_working_tree(),
        "ollama_model_store": snapshot_model_store(),
    }
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "out": str(out),
        "head": payload["working_tree"]["head"],
        "dirty": payload["working_tree"]["dirty"],
        "protected": payload["working_tree"]["protected_files"],
        "model_store_digest": payload["ollama_model_store"]["digest"],
        "model_store_total_bytes": payload["ollama_model_store"]["total_bytes"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
