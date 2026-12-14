"""Public chat-session cookie v2: instance-bound, domain-separated and rotatable."""

import hashlib
import hmac
import uuid

import pytest
from starlette.requests import Request

from app.core.config import settings
from app.security import (
    CHAT_SESSION_COOKIE_NAME,
    issue_chat_session_cookie,
    read_chat_session_id,
    resolve_chat_session_id,
)


def _configure_chat_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    key_id: str,
    secret: str,
    previous_keys: dict[str, str] | None = None,
    admin_password: str = "admin-only-secret",
) -> None:
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "admin_password", admin_password)
    monkeypatch.setattr(settings, "chat_session_secret", secret)
    monkeypatch.setattr(settings, "chat_session_key_id", key_id)
    monkeypatch.setattr(settings, "chat_session_previous_keys", previous_keys or {})


def _signed_cookie(
    key_id: str,
    instance_id: uuid.UUID,
    session_id: uuid.UUID,
    secret: str,
    *,
    domain: str = "memo-chat-session|v2",
) -> str:
    payload = f"{domain}|{key_id}|{instance_id}|{session_id}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{key_id}.{instance_id}.{session_id}.{signature}"


def _legacy_v1_cookie(key_id: str, session_id: uuid.UUID, secret: str) -> str:
    payload = f"memo-chat-session|{key_id}|{session_id}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{key_id}.{session_id}.{signature}"


def _request_with_chat_cookie(value: str) -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "path": "/chat",
            "raw_path": b"/chat",
            "query_string": b"",
            "headers": [
                (b"cookie", f"{CHAT_SESSION_COOKIE_NAME}={value}".encode("ascii"))
            ],
            "client": ("test", 12345),
            "server": ("test", 80),
            "scheme": "http",
        }
    )


def test_configured_chat_cookie_is_v2_instance_bound_and_not_admin_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="dedicated-chat-secret",
    )
    session_id = uuid.uuid4()
    instance_id = uuid.uuid4()

    value = issue_chat_session_cookie(session_id, instance_id)
    parts = value.split(".")
    assert len(parts) == 4
    assert parts[0] == "v2"
    assert parts[1] == str(instance_id)
    assert parts[2] == str(session_id)
    assert read_chat_session_id(value, instance_id) == session_id

    forged = _signed_cookie("v2", instance_id, session_id, "admin-only-secret")
    assert forged != value
    assert read_chat_session_id(forged, instance_id) is None


def test_development_fallback_does_not_reuse_admin_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "admin_password", "admin-only-secret")
    monkeypatch.setattr(settings, "chat_session_secret", "")
    monkeypatch.setattr(settings, "chat_session_key_id", "v1")
    monkeypatch.setattr(settings, "chat_session_previous_keys", {})
    session_id = uuid.uuid4()
    instance_id = uuid.uuid4()

    value = issue_chat_session_cookie(session_id, instance_id)
    key_id = value.split(".", 1)[0]
    assert key_id == "development"
    assert read_chat_session_id(value, instance_id) == session_id

    forged = _signed_cookie(
        key_id,
        instance_id,
        session_id,
        "admin-only-secret",
        domain="memo-chat-session|v2",
    )
    assert read_chat_session_id(forged, instance_id) is None


def test_key_rotation_accepts_configured_previous_key_only_for_v2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = uuid.uuid4()
    instance_id = uuid.uuid4()
    _configure_chat_session(
        monkeypatch,
        key_id="v1",
        secret="first-secret",
    )
    old_cookie = issue_chat_session_cookie(session_id, instance_id)
    old_legacy = _legacy_v1_cookie("v1", session_id, "first-secret")

    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
        previous_keys={"v1": "first-secret"},
    )
    new_cookie = issue_chat_session_cookie(session_id, instance_id)

    assert new_cookie.startswith("v2.")
    assert read_chat_session_id(new_cookie, instance_id) == session_id
    assert read_chat_session_id(old_cookie, instance_id) == session_id
    assert read_chat_session_id(old_legacy, instance_id) is None

    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
        previous_keys={},
    )
    assert read_chat_session_id(old_cookie, instance_id) is None
    assert (
        resolve_chat_session_id(_request_with_chat_cookie(old_cookie), instance_id)
        != session_id
    )
    assert (
        resolve_chat_session_id(_request_with_chat_cookie(old_legacy), instance_id)
        != session_id
    )


def test_unknown_key_id_or_invalid_signature_mints_an_anonymous_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = uuid.uuid4()
    instance_id = uuid.uuid4()
    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
        previous_keys={"v1": "first-secret"},
    )
    valid = issue_chat_session_cookie(session_id, instance_id)
    key_id, raw_instance, raw_session, signature = valid.split(".")
    unknown_key = _signed_cookie("retired", instance_id, session_id, "first-secret")
    tampered = (
        f"{key_id}.{raw_instance}.{raw_session}."
        f"{'0' if signature[0] != '0' else '1'}{signature[1:]}"
    )

    assert read_chat_session_id(unknown_key, instance_id) is None
    assert read_chat_session_id(tampered, instance_id) is None
    assert (
        resolve_chat_session_id(_request_with_chat_cookie(unknown_key), instance_id)
        != session_id
    )
    assert (
        resolve_chat_session_id(_request_with_chat_cookie(tampered), instance_id)
        != session_id
    )
    assert (
        resolve_chat_session_id(_request_with_chat_cookie(valid), instance_id)
        == session_id
    )


def test_cookie_rejects_other_instance_and_invalid_uuids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
    )
    session_id = uuid.uuid4()
    instance_id = uuid.uuid4()
    other_instance_id = uuid.uuid4()
    valid = issue_chat_session_cookie(session_id, instance_id)
    key_id, raw_instance, raw_session, signature = valid.split(".")

    assert read_chat_session_id(valid, other_instance_id) is None
    assert (
        resolve_chat_session_id(_request_with_chat_cookie(valid), other_instance_id)
        != session_id
    )

    bad_instance = f"{key_id}.not-a-uuid.{raw_session}.{signature}"
    bad_session = f"{key_id}.{raw_instance}.not-a-uuid.{signature}"
    extra_part = f"{valid}.extra"
    empty_key = f".{raw_instance}.{raw_session}.{signature}"

    for candidate in (bad_instance, bad_session, extra_part, empty_key):
        assert read_chat_session_id(candidate, instance_id) is None


def test_domain_separation_rejects_v1_and_other_domains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_chat_session(
        monkeypatch,
        key_id="v2",
        secret="second-secret",
    )
    session_id = uuid.uuid4()
    instance_id = uuid.uuid4()

    legacy = _legacy_v1_cookie("v2", session_id, "second-secret")
    wrong_domain = _signed_cookie(
        "v2",
        instance_id,
        session_id,
        "second-secret",
        domain="memo-chat-session|v1",
    )

    assert read_chat_session_id(legacy, instance_id) is None
    assert read_chat_session_id(wrong_domain, instance_id) is None
