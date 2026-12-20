"""Reusable R1 pre-import gate for isolated pure/opt-in test harnesses.

This helper runs before any Memo/Alembic import in a test module. It fails
closed: premature Memo/Alembic imports and initialized SQLAlchemy objects are
rejected, ambient ``MEMO_*``/proxy configuration is removed and restored,
imports run in an empty temporary working directory that is cleaned up
afterwards, and no database target is used unless an explicit marker-bound
disposable target is supplied with the live opt-in enabled.

There is no automatic bypass for preloaded application modules (for example an
ordinary pytest invocation that loaded ``tests/conftest.py`` first). A harness
that needs to run these tests must start from a fresh interpreter without
application imports, such as an explicit ``--noconftest`` process or a fresh
subprocess harness.
"""

from __future__ import annotations

import os
import secrets
import shutil
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = REPO_ROOT / "scripts" / "b4_2_eval"
OPT_IN_ENV = "MEMO_R1_RUN_DISPOSABLE_PG"
_FORBIDDEN_PREFIXES = ("app", "alembic", "migrations")
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


class R1TestGateError(RuntimeError):
    """Raised when a test harness violates the R1 pre-import boundary."""


@dataclass
class R1TestGateState:
    """Observable evidence for one pre-import gate execution."""

    original_cwd: Path
    temp_cwd: Path | None = None
    ambient_memo_keys: tuple[str, ...] = ()
    ambient_proxy_keys: tuple[str, ...] = ()
    ambient_other_keys: tuple[str, ...] = ()
    opt_in_enabled: bool = False
    disposable_target_required: bool = False
    container_verified: bool = False
    isolated_environment_applied: bool = False
    temp_cwd_was_empty: bool = False
    preloaded_memo_modules_checked: tuple[str, ...] = ()
    preloaded_sqlalchemy_objects_checked: tuple[str, ...] = ()
    restored_environment: bool = False
    restored_cwd: bool = False
    cleaned_temp_cwd: bool = False
    disposable_target_evidence: dict[str, Any] | None = None
    db_access_allowed: bool = False
    _saved_environment: dict[str, str | None] = field(default_factory=dict, repr=False)
    _db_env_module: Any = field(default=None, repr=False)

    def evidence(self) -> dict[str, Any]:
        return {
            "temp_cwd_created": self.temp_cwd is not None,
            "temp_cwd_outside_repository": (
                self.temp_cwd is not None
                and self.temp_cwd.resolve() != REPO_ROOT.resolve()
                and not self.temp_cwd.resolve().is_relative_to(REPO_ROOT.resolve())
            ),
            "temp_cwd_was_empty": self.temp_cwd_was_empty,
            "ambient_memo_keys_removed": list(self.ambient_memo_keys),
            "ambient_proxy_keys_removed": list(self.ambient_proxy_keys),
            "ambient_other_keys_removed": list(self.ambient_other_keys),
            "opt_in_enabled": self.opt_in_enabled,
            "disposable_target_required": self.disposable_target_required,
            "container_verified": self.container_verified,
            "isolated_environment_applied": self.isolated_environment_applied,
            "preloaded_memo_modules_checked": list(self.preloaded_memo_modules_checked),
            "preloaded_sqlalchemy_objects_checked": list(
                self.preloaded_sqlalchemy_objects_checked
            ),
            "restored_environment": self.restored_environment,
            "restored_cwd": self.restored_cwd,
            "cleaned_temp_cwd": self.cleaned_temp_cwd,
            "disposable_target": self.disposable_target_evidence,
            "db_access_allowed": self.db_access_allowed,
            "ambient_database_fallback": False,
        }


def _forbidden_loaded_modules() -> list[str]:
    return sorted(
        name
        for name in sys.modules
        if any(
            name == prefix or name.startswith(prefix + ".")
            for prefix in _FORBIDDEN_PREFIXES
        )
    )


def _loaded_sqlalchemy_modules() -> list[str]:
    return sorted(
        name
        for name in sys.modules
        if name == "sqlalchemy" or name.startswith("sqlalchemy.")
    )


def assert_no_premature_memo_imports() -> None:
    forbidden = _forbidden_loaded_modules()
    if forbidden:
        raise R1TestGateError(
            "premature Memo/Alembic import before R1 test gate: "
            + ", ".join(forbidden[:12])
        )


def assert_no_premature_sqlalchemy_imports() -> None:
    sqlalchemy_modules = _loaded_sqlalchemy_modules()
    if sqlalchemy_modules:
        raise R1TestGateError(
            "premature SQLAlchemy import before R1 test gate: "
            + ", ".join(sqlalchemy_modules[:12])
        )


def _load_db_env() -> Any:
    added = False
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
        added = True
    try:
        import db_env as db_env_module

        return db_env_module
    finally:
        if added and str(SCRIPT_DIR) in sys.path:
            sys.path.remove(str(SCRIPT_DIR))


def assert_disposable_target_identity(target: Any) -> dict[str, Any]:
    """Fail closed unless ``target`` is marker-bound and disposable."""
    db_env = _load_db_env()
    try:
        db_env.validate_disposable_target(target)
        db_env.validate_disposable_database_url(
            target.url, expected=target, marker=target.marker
        )
    except Exception as exc:  # pragma: no cover - concrete type is harness-owned
        raise R1TestGateError(
            f"explicit marker-bound disposable target validation failed: {exc}"
        ) from exc
    return target.evidence()


def _isolated_environment_values() -> dict[str, str]:
    admin_password = secrets.token_hex(24)
    chat_secret = secrets.token_hex(24)
    return {
        "MEMO_ENVIRONMENT": "development",
        # Explicit empty URL: never fall back to ambient or default databases.
        "MEMO_DATABASE_URL": "",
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
        "MEMO_CHAT_SESSION_KEY_ID": "r1testv1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


@contextmanager
def r1_pre_import_gate(
    *,
    disposable_target: Any | None = None,
    require_disposable_target: bool = False,
    verify_container: bool = False,
) -> Iterator[R1TestGateState]:
    """Enter an isolated pre-import boundary and restore/clean up on exit."""
    state = R1TestGateState(original_cwd=Path.cwd())
    state._db_env_module = _load_db_env()

    assert_no_premature_memo_imports()
    try:
        state._db_env_module.assert_no_premature_state()
    except Exception as exc:
        raise R1TestGateError(str(exc)) from exc
    assert_no_premature_sqlalchemy_imports()
    state.preloaded_memo_modules_checked = (
        *_forbidden_loaded_modules(),
        *_loaded_sqlalchemy_modules(),
    )
    initialized_objects: tuple[Any, ...] = ()
    try:
        initialized = getattr(
            state._db_env_module, "_initialized_sqlalchemy_objects", None
        )
        if callable(initialized):
            initialized_objects = tuple(initialized())
    except (AttributeError, TypeError, ValueError):
        initialized_objects = ()
    state.preloaded_sqlalchemy_objects_checked = tuple(
        str(item) for item in initialized_objects
    )

    opt_in = os.environ.get(OPT_IN_ENV) == "1"
    state.opt_in_enabled = opt_in
    state.disposable_target_required = require_disposable_target
    if require_disposable_target and not opt_in:
        raise R1TestGateError(
            f"explicit marker-bound disposable target requires opt-in {OPT_IN_ENV}=1"
        )
    if require_disposable_target and disposable_target is None:
        raise R1TestGateError(
            "explicit marker-bound disposable target is required; no ambient fallback"
        )
    if disposable_target is not None and not opt_in:
        raise R1TestGateError(
            f"database access/target use requires opt-in {OPT_IN_ENV}=1"
        )

    affected_keys = {
        key
        for key in os.environ
        if key.startswith("MEMO_")
        or key in _PROXY_ENV_KEYS
        or key == "PYTHONDONTWRITEBYTECODE"
    }
    state.ambient_memo_keys = tuple(
        sorted(key for key in affected_keys if key.startswith("MEMO_"))
    )
    state.ambient_proxy_keys = tuple(
        sorted(key for key in affected_keys if key in _PROXY_ENV_KEYS)
    )
    state.ambient_other_keys = tuple(
        sorted(
            key
            for key in affected_keys
            if not key.startswith("MEMO_") and key not in _PROXY_ENV_KEYS
        )
    )
    state._saved_environment = {key: os.environ.get(key) for key in affected_keys}

    temp_cwd = Path(tempfile.mkdtemp(prefix="memo-r1-test-import-"))
    state.temp_cwd = temp_cwd
    repo_root = REPO_ROOT.resolve()
    try:
        temp_resolved = temp_cwd.resolve()
        state.temp_cwd_was_empty = not any(temp_cwd.iterdir())
        if (
            temp_resolved == repo_root
            or temp_resolved.is_relative_to(repo_root)
            or not state.temp_cwd_was_empty
            or (temp_cwd / ".env").exists()
        ):
            raise R1TestGateError("temporary working directory is not clean/isolated")
    except Exception:
        shutil.rmtree(temp_cwd, ignore_errors=True)
        raise

    try:
        for key in list(os.environ):
            if key.startswith("MEMO_") or key in _PROXY_ENV_KEYS:
                os.environ.pop(key, None)
        os.environ.update(_isolated_environment_values())
        state.isolated_environment_applied = True
        if disposable_target is not None:
            evidence = assert_disposable_target_identity(disposable_target)
            if verify_container:
                db_env = state._db_env_module or _load_db_env()
                state._db_env_module = db_env
                evidence = db_env.verify_disposable_container(disposable_target)
                state.container_verified = True
            state.disposable_target_evidence = evidence
            state.db_access_allowed = True
            os.environ["MEMO_DATABASE_URL"] = disposable_target.url
            if state._db_env_module is not None:
                state._db_env_module.set_active_target(disposable_target)
        os.chdir(temp_cwd)
        yield state
    finally:
        if state._db_env_module is not None:
            state._db_env_module.clear_active_target()
        try:
            os.chdir(state.original_cwd)
        except OSError:
            pass
        for key in list(os.environ):
            if (
                key.startswith("MEMO_")
                or key in _PROXY_ENV_KEYS
                or key == "PYTHONDONTWRITEBYTECODE"
            ):
                os.environ.pop(key, None)
        for key, value in state._saved_environment.items():
            if value is not None:
                os.environ[key] = value
        state.restored_environment = all(
            os.environ.get(key) == value
            for key, value in state._saved_environment.items()
        ) and not any(
            key.startswith("MEMO_") or key in _PROXY_ENV_KEYS
            for key in os.environ
            if key not in state._saved_environment
        )
        try:
            state.restored_cwd = Path.cwd().resolve() == state.original_cwd.resolve()
        except OSError:
            state.restored_cwd = False
        shutil.rmtree(temp_cwd, ignore_errors=True)
        state.cleaned_temp_cwd = not temp_cwd.exists()


__all__ = [
    "OPT_IN_ENV",
    "R1TestGateError",
    "R1TestGateState",
    "assert_disposable_target_identity",
    "assert_no_premature_memo_imports",
    "assert_no_premature_sqlalchemy_imports",
    "r1_pre_import_gate",
]
