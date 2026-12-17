"""R1 isolation regression checks for the B4.2 experimental harness.

These tests are fail-closed checks for the B4.2 import-order/database-target
incident. They do not start containers, connect to databases, run migrations,
or call models unless the explicitly opt-in disposable PostgreSQL test is
enabled with MEMO_R1_RUN_DISPOSABLE_PG=1.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "scripts" / "b4_2_eval"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import common as C
import db_env as D


def _marker(seed: str = "0123456789abcdef") -> str:
    return (seed * 2)[:32]


def make_target(**overrides: Any) -> D.DisposableTarget:
    marker = overrides.get("marker", _marker())
    fields: dict[str, Any] = {
        "container_name": f"memo-b42-pg-{marker[:8]}",
        "container_id": "a" * 64,
        "image": C.PG_IMAGE,
        "host": "127.0.0.1",
        "port": 55432,
        "database": f"memo_b42_{marker[:12]}",
        "user": f"memo_b42_{marker[:8]}",
        "password": "f" * 48,
        "marker": marker,
    }
    fields.update(overrides)
    return D.DisposableTarget(**fields)


def _fake_settings(target: D.DisposableTarget, **overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "database_url": target.url,
        "test_database_url": None,
        "environment": "development",
        "auto_migrate": False,
        "chat_legacy_lab": False,
        "responder": "deterministic",
        "embedder": "deterministic",
        "claim_extractor": "deterministic",
        "claim_grouper": "deterministic",
        "claim_contradiction_detector": "deterministic",
        "interpreter": "",
        "llm_base_url": "",
        "embedder_base_url": "",
        "stt": "",
        "tts": "",
        "admin_password": "a" * 16,
        "chat_session_secret": "b" * 16,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _clean_env(target: D.DisposableTarget) -> dict[str, str]:
    return {"MEMO_DATABASE_URL": target.url}


def _container_inspect_payload(target: D.DisposableTarget) -> list[dict[str, Any]]:
    return [
        {
            "Id": target.container_id,
            "Name": f"/{target.container_name}",
            "State": {"Running": True, "Status": "running"},
            "Config": {
                "Image": target.image,
                "Labels": {
                    D.R1_ROLE_LABEL: D.R1_ROLE_VALUE,
                    D.R1_MARKER_LABEL: target.marker,
                },
                "Env": [
                    f"{D.R1_MARKER_ENV}={target.marker}",
                    f"POSTGRES_USER={target.user}",
                    f"POSTGRES_PASSWORD={target.password}",
                    f"POSTGRES_DB={target.database}",
                ],
            },
            "NetworkSettings": {
                "Ports": {
                    "5432/tcp": [
                        {
                            "HostIp": "127.0.0.1",
                            "HostPort": str(target.port),
                        }
                    ]
                }
            },
        }
    ]


class _Completed:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _subprocess_env(
    tmp_path: Path, extra: dict[str, str] | None = None
) -> dict[str, str]:
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{SCRIPT_DIR}{os.pathsep}{ROOT}",
    }
    env.update(extra or {})
    return env


def _run_python(
    code: str, tmp_path: Path, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(tmp_path),
        env=_subprocess_env(tmp_path, extra_env),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_target_validation_accepts_explicit_disposable_identity() -> None:
    target = make_target()

    D.validate_disposable_target(target)
    D.validate_disposable_database_url(
        target.url, expected=target, marker=target.marker
    )

    evidence = target.evidence()
    assert evidence["container_name"] == target.container_name
    assert evidence["container_id"] == target.container_id
    assert evidence["database"] == target.database
    assert evidence["marker"] == target.marker
    assert "password" not in evidence
    assert target.password not in json.dumps(evidence)


@pytest.mark.parametrize(
    ("url_factory", "message"),
    [
        (lambda t: t.url.replace("127.0.0.1", "10.0.0.5"), "loopback"),
        (lambda t: t.url.replace("127.0.0.1", "0.0.0.0"), "loopback"),
        (lambda t: t.url.replace(f":{t.port}/", ":5432/"), "ambient/default port"),
        (lambda t: t.url.replace(f":{t.port}/", ":5433/"), "ambient/default port"),
        (
            lambda t: t.url.replace(f"/{t.database}", "/memo"),
            "ambient/default database",
        ),
        (
            lambda t: t.url.replace(f"/{t.database}", "/postgres"),
            "ambient/default database",
        ),
        (
            lambda t: t.url.replace(f"{t.user}:{t.password}@", "memo:memo@"),
            "ambient/default",
        ),
        (
            lambda t: t.url.replace(f"{t.user}:{t.password}@", f"{t.user}:short@"),
            "exclusive run credential",
        ),
        (lambda t: t.url.replace("postgresql+psycopg://", "sqlite:///"), "postgresql"),
        (
            lambda t: t.url.replace(f"@127.0.0.1:{t.port}", "@127.0.0.1"),
            "explicit port",
        ),
        (lambda t: t.url.replace(f":{t.password}@", "@"), "explicit credentials"),
        (
            lambda t: t.url.replace(f"/{t.database}", f"/{t.database}?options=bad"),
            "query or fragment",
        ),
    ],
)
def test_validate_disposable_url_rejects_wrong_destinations(
    url_factory, message
) -> None:
    target = make_target()
    with pytest.raises(C.EvaluationBlocker, match=message.replace("/", r"\/")):
        D.validate_disposable_database_url(url_factory(target), expected=target)


@pytest.mark.parametrize(
    "override",
    [
        {"port": 55433},
        {"database": "memo_b42_ffffffffffff"},
        {"user": "memo_b42_ffffffff"},
        {"host": "localhost"},
    ],
)
def test_validate_disposable_url_rejects_target_mismatch(override) -> None:
    target = make_target()
    other = make_target(**override)
    with pytest.raises(
        C.EvaluationBlocker, match="does not match expected disposable target"
    ):
        D.validate_disposable_database_url(other.url, expected=target)


def test_validate_disposable_target_rejects_invalid_identity() -> None:
    with pytest.raises(C.EvaluationBlocker, match="random hex marker"):
        D.validate_disposable_target(make_target(marker="not-a-marker"))
    with pytest.raises(C.EvaluationBlocker, match="container id"):
        D.validate_disposable_target(make_target(container_id="b" * 63))
    with pytest.raises(C.EvaluationBlocker, match="container name"):
        D.validate_disposable_target(make_target(container_name="memo-postgres"))
    with pytest.raises(C.EvaluationBlocker, match="image"):
        D.validate_disposable_target(make_target(image="postgres:16"))
    with pytest.raises(C.EvaluationBlocker, match="database identifier"):
        D.validate_disposable_target(
            make_target(database="memo_b42_invalid; DROP DATABASE memo")
        )
    with pytest.raises(C.EvaluationBlocker, match="database does not bind"):
        D.validate_disposable_target(make_target(database="memo_b42_000000000000"))
    with pytest.raises(C.EvaluationBlocker, match="user does not bind"):
        D.validate_disposable_target(make_target(user="memo_b42_00000000"))


def test_assert_memo_settings_configured_accepts_matching_env(
    tmp_path: Path,
) -> None:
    target = make_target()
    cwd = tmp_path / "run"
    cwd.mkdir()
    D.assert_memo_settings_configured(
        target,
        settings_obj=_fake_settings(target),
        env=_clean_env(target),
        cwd=cwd,
    )


@pytest.mark.parametrize(
    ("settings_override", "env_mutation", "error"),
    [
        (
            {"database_url": "postgresql+psycopg://memo:memo@localhost:5432/memo"},
            {},
            "database_url",
        ),
        ({"environment": "production"}, {}, "environment"),
        ({"auto_migrate": True}, {}, "auto_migrate"),
        ({"chat_legacy_lab": True}, {}, "chat_legacy_lab"),
        ({"responder": "llm"}, {}, "responder"),
        ({"interpreter": "llm"}, {}, "interpreter"),
        (
            {"test_database_url": "postgresql+psycopg://memo:memo@localhost:5432/memo"},
            {},
            "test_database_url",
        ),
        ({"admin_password": "", "chat_session_secret": "b" * 16}, {}, "secrets"),
        ({"admin_password": "same", "chat_session_secret": "same"}, {}, "secrets"),
        ({}, {"MEMO_DATABASE_URL": "ambient"}, "MEMO_DATABASE_URL"),
        ({}, {"MEMO_TEST_DATABASE_URL": "present"}, "MEMO_TEST_DATABASE_URL"),
        ({}, {"HTTPS_PROXY": "http://proxy.invalid"}, "proxy environment"),
    ],
)
def test_assert_memo_settings_rejects_wrong_env(
    settings_override, env_mutation, error, tmp_path: Path
) -> None:
    target = make_target()
    env = _clean_env(target)
    env.update(env_mutation)
    cwd = tmp_path / "run"
    cwd.mkdir()
    with pytest.raises(C.EvaluationBlocker, match=error):
        D.assert_memo_settings_configured(
            target,
            settings_obj=_fake_settings(target, **settings_override),
            env=env,
            cwd=cwd,
        )


def test_assert_memo_settings_rejects_repository_cwd_and_env_file(
    tmp_path: Path,
) -> None:
    target = make_target()
    with pytest.raises(C.EvaluationBlocker, match="temporary directory"):
        D.assert_memo_settings_configured(
            target,
            settings_obj=_fake_settings(target),
            env=_clean_env(target),
            cwd=ROOT,
        )
    cwd = tmp_path / "run"
    cwd.mkdir()
    (cwd / ".env").write_text("MEMO_DATABASE_URL=ambient\n", encoding="utf-8")
    with pytest.raises(C.EvaluationBlocker, match="must not expose"):
        D.assert_memo_settings_configured(
            target,
            settings_obj=_fake_settings(target),
            env=_clean_env(target),
            cwd=cwd,
        )


def test_configure_requires_explicit_target_and_matching_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Bypass only the module import-state check so this test can exercise the
    # target requirement itself inside the pytest process.
    monkeypatch.setattr(D, "assert_no_premature_state", lambda: None)
    target = make_target()
    with pytest.raises(
        C.EvaluationBlocker, match="explicit disposable container target"
    ):
        D.configure_app_process(target.url)
    with pytest.raises(C.EvaluationBlocker, match="does not match disposable target"):
        D.configure_app_process(
            target.url.replace("127.0.0.1", "localhost"), target=target
        )


def test_configure_rejects_premature_memo_or_alembic_imports(tmp_path: Path) -> None:
    target = make_target()
    for import_line in (
        "import app.core.config",
        "import alembic",
        "import app.db.migrate",
    ):
        code = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(SCRIPT_DIR)!r})
import db_env as D
target = D.DisposableTarget(
    container_name={target.container_name!r},
    container_id={target.container_id!r},
    image={target.image!r},
    host={target.host!r},
    port={target.port!r},
    database={target.database!r},
    user={target.user!r},
    password={target.password!r},
    marker={target.marker!r},
)
{import_line}
try:
    D.configure_app_process(target.url, target=target)
except D.C.EvaluationBlocker as exc:
    assert "premature Memo/Alembic import" in str(exc), str(exc)
    print("REJECTED")
else:
    raise SystemExit("premature import was accepted")
"""
        result = _run_python(code, tmp_path)
        assert result.returncode == 0, result.stderr + result.stdout
        assert "REJECTED" in result.stdout


def test_configure_rejects_premature_initialized_connection(tmp_path: Path) -> None:
    target = make_target()
    code = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(SCRIPT_DIR)!r})
import db_env as D
target = D.DisposableTarget(
    container_name={target.container_name!r},
    container_id={target.container_id!r},
    image={target.image!r},
    host={target.host!r},
    port={target.port!r},
    database={target.database!r},
    user={target.user!r},
    password={target.password!r},
    marker={target.marker!r},
)
from sqlalchemy.ext.asyncio import create_async_engine
engine = create_async_engine("sqlite+aiosqlite:///:memory:")
try:
    D.configure_app_process(target.url, target=target)
except D.C.EvaluationBlocker as exc:
    assert "premature initialized SQLAlchemy" in str(exc), str(exc)
    print("REJECTED")
else:
    raise SystemExit("premature connection was accepted")
"""
    result = _run_python(code, tmp_path)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "REJECTED" in result.stdout


def test_configure_sets_isolated_env_before_memo_import(tmp_path: Path) -> None:
    target = make_target()
    code = f"""
import json
import os
import shutil
import sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(SCRIPT_DIR)!r})
import db_env as D
target = D.DisposableTarget(
    container_name={target.container_name!r},
    container_id={target.container_id!r},
    image={target.image!r},
    host={target.host!r},
    port={target.port!r},
    database={target.database!r},
    user={target.user!r},
    password={target.password!r},
    marker={target.marker!r},
)
tempdir = D.configure_app_process(target.url, target=target)
from app.core.config import settings
D.assert_memo_settings_configured(target)
print(json.dumps({{
    "cwd": os.getcwd(),
    "tempdir": str(tempdir),
    "db": os.environ.get("MEMO_DATABASE_URL"),
    "settings_db": settings.database_url,
    "auto_migrate": os.environ.get("MEMO_AUTO_MIGRATE"),
    "legacy": os.environ.get("MEMO_CHAT_LEGACY_LAB"),
    "test_db_present": "MEMO_TEST_DATABASE_URL" in os.environ,
    "proxy_present": any(k in os.environ for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")),
}}))
original = {str(tmp_path)!r}
os.chdir(original)
shutil.rmtree(tempdir, ignore_errors=True)
"""
    result = _run_python(
        code,
        tmp_path,
        extra_env={
            "MEMO_DATABASE_URL": "postgresql+psycopg://memo:memo@localhost:5432/memo",
            "MEMO_TEST_DATABASE_URL": "postgresql+psycopg://memo:memo@localhost:5432/memo_test",
            "HTTP_PROXY": "http://proxy.invalid",
            "HTTPS_PROXY": "http://proxy.invalid",
            "NO_PROXY": "localhost",
            "MEMO_ENVIRONMENT": "production",
        },
    )
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["cwd"] == payload["tempdir"]
    assert payload["cwd"] != str(ROOT)
    assert payload["db"] == target.url
    assert payload["settings_db"] == target.url
    assert payload["auto_migrate"] == "false"
    assert payload["legacy"] == "false"
    assert payload["test_db_present"] is False
    assert payload["proxy_present"] is False


def test_validate_effective_identity_rejects_invalid_values() -> None:
    target = make_target()
    D.validate_effective_identity(
        target,
        database=target.database,
        user=target.user,
        marker=target.marker,
    )
    with pytest.raises(C.EvaluationBlocker, match="database does not match"):
        D.validate_effective_identity(
            target, database="memo", user=target.user, marker=target.marker
        )
    with pytest.raises(C.EvaluationBlocker, match="user does not match"):
        D.validate_effective_identity(
            target,
            database=target.database,
            user="postgres",
            marker=target.marker,
        )
    with pytest.raises(C.EvaluationBlocker, match="per-run marker does not match"):
        D.validate_effective_identity(
            target,
            database=target.database,
            user=target.user,
            marker="0" * 32,
        )
    with pytest.raises(C.EvaluationBlocker, match="per-run marker does not match"):
        D.validate_effective_identity(
            target,
            database=target.database,
            user=target.user,
            marker=None,
        )


def test_verify_disposable_container_accepts_matching_fake_identity() -> None:
    target = make_target()
    payload = json.dumps(_container_inspect_payload(target))
    evidence = D.verify_disposable_container(
        target,
        docker="/usr/bin/docker",
        run_command=lambda args, timeout=20: _Completed(0, payload),
    )
    assert evidence["container_id"] == target.container_id
    assert evidence["marker"] == target.marker


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p[0].update({"Id": "b" * 64}), "replaced"),
        (
            lambda p: p[0].update({"State": {"Running": False, "Status": "exited"}}),
            "not running",
        ),
        (
            lambda p: p[0]["Config"].update({"Image": "postgres:16"}),
            "image does not match",
        ),
        (
            lambda p: p[0]["Config"]["Labels"].update({D.R1_MARKER_LABEL: "0" * 32}),
            "labels do not match",
        ),
        (
            lambda p: p[0]["Config"]["Env"].__setitem__(
                0, f"{D.R1_MARKER_ENV}={'0' * 32}"
            ),
            "environment does not match",
        ),
        (
            lambda p: p[0]["NetworkSettings"]["Ports"]["5432/tcp"][0].update(
                {"HostPort": "5432"}
            ),
            "port binding does not match",
        ),
        (
            lambda p: p[0]["NetworkSettings"]["Ports"]["5432/tcp"][0].update(
                {"HostIp": "0.0.0.0"}
            ),
            "port binding does not match",
        ),
    ],
)
def test_verify_disposable_container_rejects_invalid_or_replaced_identity(
    mutate, message
) -> None:
    target = make_target()
    payload = _container_inspect_payload(target)
    mutate(payload)
    with pytest.raises(C.EvaluationBlocker, match=message):
        D.verify_disposable_container(
            target,
            docker="/usr/bin/docker",
            run_command=lambda args, timeout=20: _Completed(0, json.dumps(payload)),
        )


def test_verify_disposable_container_rejects_deleted_container() -> None:
    target = make_target()
    with pytest.raises(C.EvaluationBlocker, match="deleted or inaccessible"):
        D.verify_disposable_container(
            target,
            docker="/usr/bin/docker",
            run_command=lambda args, timeout=20: _Completed(1, stderr="No such object"),
        )


class _FakeUrl:
    def __init__(self, url: str) -> None:
        self._url = url

    def render_as_string(self, hide_password: bool = True) -> str:
        return self._url


class _FakeResult:
    def __init__(self, row: tuple[Any, ...]) -> None:
        self._row = row

    def one(self) -> tuple[Any, ...]:
        return self._row


class _FakeConnection:
    def __init__(self, row: tuple[Any, ...]) -> None:
        self._row = row

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, statement: Any) -> _FakeResult:
        return _FakeResult(self._row)


class _FakeEngine:
    def __init__(self, url: str, row: tuple[Any, ...]) -> None:
        self.url = _FakeUrl(url)
        self._row = row
        self.connected = False

    def connect(self) -> _FakeConnection:
        self.connected = True
        return _FakeConnection(self._row)


def test_preflight_effective_target_validates_identity_before_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = make_target()
    seen: list[str] = []

    def fake_verify(value: D.DisposableTarget, **kwargs: Any) -> dict[str, Any]:
        seen.append(value.marker)
        return value.evidence()

    monkeypatch.setattr(D, "verify_disposable_container", fake_verify)
    engine = _FakeEngine(target.url, (target.database, target.user, target.marker))
    evidence = asyncio.run(D.preflight_effective_target(engine, target=target))
    assert engine.connected is True
    assert len(seen) == 2
    assert evidence["effective_database"] == target.database
    assert evidence["effective_marker"] == target.marker
    assert "password" not in json.dumps(evidence)


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (("memo", "memo_b42_01234567", _marker()), "database does not match"),
        (("memo_b42_0123456789ab", "postgres", _marker()), "user does not match"),
        (("memo_b42_0123456789ab", "memo_b42_01234567", "0" * 32), "per-run marker"),
        (("memo_b42_0123456789ab", "memo_b42_01234567", None), "per-run marker"),
    ],
)
def test_preflight_effective_target_rejects_invalid_effective_identity(
    row, message, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = make_target()
    monkeypatch.setattr(
        D, "verify_disposable_container", lambda value, **kwargs: value.evidence()
    )
    engine = _FakeEngine(target.url, row)
    with pytest.raises(C.EvaluationBlocker, match=message):
        asyncio.run(D.preflight_effective_target(engine, target=target))


def test_preflight_effective_target_rejects_wrong_engine_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = make_target()
    monkeypatch.setattr(
        D, "verify_disposable_container", lambda value, **kwargs: value.evidence()
    )
    wrong_url = target.url.replace(f":{target.port}/", ":5432/")
    engine = _FakeEngine(wrong_url, (target.database, target.user, target.marker))
    with pytest.raises(C.EvaluationBlocker, match="ambient/default port"):
        asyncio.run(D.preflight_effective_target(engine, target=target))
    assert engine.connected is False


def test_preflight_requires_configured_target_when_none_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    D.clear_active_target()
    target = make_target()
    engine = _FakeEngine(target.url, (target.database, target.user, target.marker))
    with pytest.raises(C.EvaluationBlocker, match="active disposable target"):
        asyncio.run(D.preflight_effective_target(engine))


def test_main_rejects_external_database_url_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import main as main_module

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "main.py",
            "--database-url",
            "postgresql+psycopg://memo:memo@127.0.0.1:5555/memo_b42_demo",
        ],
    )
    with pytest.raises(C.EvaluationBlocker, match="--database-url is disabled"):
        asyncio.run(main_module.amain())


@pytest.mark.skipif(
    os.environ.get("MEMO_R1_RUN_DISPOSABLE_PG") != "1",
    reason="opt-in live disposable PostgreSQL validation; requires MEMO_R1_RUN_DISPOSABLE_PG=1",
)
def test_positive_disposable_postgres_identity_validation() -> None:
    """Minimal opt-in positive validation; never run by the default test suite."""
    from sqlalchemy.ext.asyncio import create_async_engine

    target = D.start_disposable_target()
    try:
        D.set_active_target(target)

        async def validate() -> dict[str, Any]:
            engine = create_async_engine(target.url)
            try:
                return await D.preflight_effective_target(engine, target=target)
            finally:
                await engine.dispose()

        evidence = asyncio.run(validate())
        assert evidence["effective_database"] == target.database
        assert evidence["effective_marker"] == target.marker
    finally:
        D.clear_active_target()
        teardown = D.stop_disposable_postgres(target.container_name)
    assert teardown["removed"] is True
    assert teardown["still_exists"] is False
