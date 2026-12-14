"""Minimal shared admin authentication.

A single shared admin password gates both the server-rendered admin UI
(``/admin``) and the JSON admin API (``/api/v1/admin``).

- When ``MEMO_ADMIN_PASSWORD`` is unset or empty the surface is fail-open:
  every admin route works without credentials, preserving local/dev
  ergonomics and the default test suite.
- When set, the browser flow requires a signed session cookie issued by
  ``POST /admin/login``, and the API flow requires the password itself as an
  ``Authorization: Bearer <password>`` header.

There are no user accounts, no JWT, no database sessions and no new
dependencies: the cookie is an HMAC-SHA256-signed expiry timestamp keyed with
the admin password (stdlib ``hmac``), and the bearer token is the password
compared in constant time.

The public chat surface separately uses ``memo_chat_session`` to prove that a
browser owns a conversation. The v2 cookie is signed with a dedicated
``MEMO_CHAT_SESSION_SECRET`` and never with the admin password, so the public
endpoints cannot be used as a signing oracle for the admin credential. It is
bound to the database-local instance identity and uses a v2 domain separator;
legacy v1 cookies are always rejected. Every cookie carries an explicit key id
so a deployment can rotate the signing key while still accepting unexpired v2
cookies signed by configured prior keys.
"""

import hashlib
import hmac
import time
import uuid
from typing import Annotated

from fastapi import Header, HTTPException, Request, Response

from app.core.config import settings

SESSION_COOKIE_NAME = "memo_admin_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
CSRF_FORM_FIELD = "csrf_token"
CHAT_SESSION_COOKIE_NAME = "memo_chat_session"
CHAT_CONVERSATION_COOKIE_NAME = "memo_chat_conversation"
_DEV_CHAT_SESSION_KEY_ID = "development"
_DEV_CHAT_SESSION_SECRET = "memo-development-chat-session-secret"
_LOGIN_URL = "/admin/login"
_CSRF_TOKEN_DOMAIN = "memo-admin-csrf|v1"
_SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class LoginRequired(Exception):
    """Raised by the UI dependency when a valid session cookie is missing.

    Converted into a redirect to ``/admin/login`` by an app-level exception
    handler so browser requests never see a bare 401/403.
    """


def admin_auth_enabled() -> bool:
    """True when a shared admin password is configured (auth is on)."""
    return bool(settings.admin_password)


def cookie_secure() -> bool:
    """True when session cookies should carry the ``Secure`` flag.

    Local development runs over plain HTTP, so ``Secure`` is omitted there;
    any non-development environment is assumed to sit behind TLS and gets the
    flag.
    """
    return settings.environment != "development"


def verify_password(submitted: str) -> bool:
    """Constant-time check of a submitted password against the configured one."""
    return _constant_time_eq(submitted, settings.admin_password)


def _constant_time_eq(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _sign(password: str, payload: str) -> str:
    return hmac.new(
        password.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def issue_session_cookie() -> str:
    """Build the signed session cookie value: ``<expiry>.<hmac-hex>``."""
    expiry = int(time.time()) + SESSION_TTL_SECONDS
    payload = f"memo-admin-session|{expiry}"
    return f"{expiry}.{_sign(settings.admin_password, payload)}"


def validate_session_cookie(value: str | None) -> bool:
    """Verify a session cookie against the admin password and its expiry."""
    if not admin_auth_enabled():
        return True
    if not value:
        return False
    parts = value.split(".")
    if len(parts) != 2:
        return False
    expiry_raw, signature = parts
    try:
        expiry = int(expiry_raw)
    except ValueError:
        return False
    if expiry < int(time.time()):
        return False
    expected = _sign(settings.admin_password, f"memo-admin-session|{expiry}")
    return _constant_time_eq(signature, expected)


def _csrf_token_signature(session_cookie: str) -> str:
    return _sign(settings.admin_password, f"{_CSRF_TOKEN_DOMAIN}|{session_cookie}")


def issue_csrf_token(session_cookie: str | None) -> str:
    """Build a CSRF token bound to a valid admin session cookie.

    The HMAC uses a domain separator distinct from the session-cookie
    signature, so a token cannot be confused with the cookie signature and a
    token minted for one session is rejected for any other session. Returns an
    empty string when auth is disabled or the cookie is not valid.
    """
    if not admin_auth_enabled() or not session_cookie:
        return ""
    if not validate_session_cookie(session_cookie):
        return ""
    return _csrf_token_signature(session_cookie)


def validate_csrf_token(session_cookie: str | None, token: str | None) -> bool:
    """Verify a CSRF token in constant time against a valid session cookie."""
    if not admin_auth_enabled() or not session_cookie or not token:
        return False
    if not validate_session_cookie(session_cookie):
        return False
    expected = _csrf_token_signature(session_cookie)
    return _constant_time_eq(token, expected)


async def require_admin_csrf(request: Request) -> None:
    """Require a valid CSRF token for unsafe admin UI requests.

    Fail-open only when admin authentication is disabled. When auth is on,
    missing/invalid session auth raises ``LoginRequired`` before the token is
    checked so browsers keep the login redirect instead of receiving a bare
    403. Login itself is exempt: it runs before a session cookie exists and is
    what establishes the cookie this token is bound to.
    """
    if not admin_auth_enabled():
        return
    require_admin_ui(request)
    if request.method.upper() in _SAFE_HTTP_METHODS:
        return
    form = await request.form()
    token = form.get(CSRF_FORM_FIELD)
    if not isinstance(token, str) or not validate_csrf_token(
        request.cookies.get(SESSION_COOKIE_NAME), token
    ):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")


def _active_chat_session_key() -> tuple[str, str]:
    """Return the active ``(key_id, secret)`` used to sign new chat cookies.

    A configured ``MEMO_CHAT_SESSION_SECRET`` always wins. Local development
    without one uses a fixed, non-production key so the public chat still works
    out of the box. That fallback deliberately ignores ``admin_password``: the
    admin credential must never become a public-cookie signing key.
    """
    secret = settings.chat_session_secret.strip()
    if secret:
        return settings.chat_session_key_id.strip(), secret
    if settings.environment.strip().lower() == "development":
        return _DEV_CHAT_SESSION_KEY_ID, _DEV_CHAT_SESSION_SECRET
    raise RuntimeError(
        "MEMO_CHAT_SESSION_SECRET must be set when MEMO_ENVIRONMENT is not "
        "'development'"
    )


def _chat_session_verification_secret(key_id: str) -> str | None:
    """Return the secret configured for ``key_id``, or ``None`` if unknown."""
    active_key_id, active_secret = _active_chat_session_key()
    if key_id == active_key_id:
        return active_secret
    for previous_key_id, previous_secret in settings.chat_session_previous_keys.items():
        if previous_key_id.strip() == key_id:
            secret = previous_secret.strip()
            return secret or None
    return None


_CHAT_SESSION_V2_DOMAIN = "memo-chat-session|v2"


def _chat_session_signature(
    key_id: str,
    secret: str,
    raw_instance_id: str,
    raw_session_id: str,
) -> str:
    payload = f"{_CHAT_SESSION_V2_DOMAIN}|{key_id}|{raw_instance_id}|{raw_session_id}"
    return _sign(secret, payload)


def issue_chat_session_cookie(session_id: uuid.UUID, instance_id: uuid.UUID) -> str:
    """Build a v2 chat-session cookie.

    Format: ``<key-id>.<instance-uuid>.<session-uuid>.<hmac-hex>``. The
    signature uses the v2 domain separator and binds the instance id so a
    cookie from another database/instance is never accepted.
    """
    key_id, secret = _active_chat_session_key()
    raw_instance = str(instance_id)
    raw_session = str(session_id)
    signature = _chat_session_signature(key_id, secret, raw_instance, raw_session)
    return f"{key_id}.{raw_instance}.{raw_session}.{signature}"


def read_chat_session_id(value: str | None, instance_id: uuid.UUID) -> uuid.UUID | None:
    """Return the signed v2 chat-session id, or ``None`` when not valid.

    Legacy three-part v1 cookies, malformed values, invalid UUIDs, unknown or
    retired key ids, invalid signatures and cookies bound to another instance
    are all rejected. Previous keys are only accepted in the v2 format.
    """
    if not value:
        return None
    parts = value.split(".")
    if len(parts) != 4:
        return None
    key_id, raw_instance, raw_session, signature = parts
    if not key_id:
        return None
    try:
        parsed_instance = uuid.UUID(raw_instance)
        session_id = uuid.UUID(raw_session)
    except ValueError:
        return None
    secret = _chat_session_verification_secret(key_id)
    if secret is None:
        return None
    expected = _chat_session_signature(key_id, secret, raw_instance, raw_session)
    if not _constant_time_eq(signature, expected):
        return None
    if parsed_instance != instance_id:
        return None
    return session_id


def resolve_chat_session_id(request: Request, instance_id: uuid.UUID) -> uuid.UUID:
    """Reuse a valid signed v2 session for this instance or mint a fresh one."""
    return (
        read_chat_session_id(request.cookies.get(CHAT_SESSION_COOKIE_NAME), instance_id)
        or uuid.uuid4()
    )


def set_chat_session_cookie(
    response: Response, session_id: uuid.UUID, instance_id: uuid.UUID
) -> None:
    response.set_cookie(
        CHAT_SESSION_COOKIE_NAME,
        issue_chat_session_cookie(session_id, instance_id),
        httponly=True,
        samesite="lax",
        secure=cookie_secure(),
        path="/",
    )


def read_chat_conversation_id(value: str | None) -> uuid.UUID | None:
    """Return the conversation pointer cookie value, or ``None`` when invalid."""
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def set_chat_conversation_cookie(
    response: Response, conversation_id: uuid.UUID
) -> None:
    """Keep the browser pointed at the conversation it owns.

    The signed session cookie proves ownership; this plain pointer cookie only
    selects which conversation the public chat surface loads. Both the text
    fallback and the voice endpoint set it so a spoken turn continues the same
    thread.
    """
    response.set_cookie(
        CHAT_CONVERSATION_COOKIE_NAME,
        str(conversation_id),
        httponly=True,
        samesite="lax",
        secure=cookie_secure(),
        path="/",
    )


def require_admin_ui(request: Request) -> None:
    """Dependency for server-rendered admin pages: fail-open or signed cookie."""
    if not admin_auth_enabled():
        return
    if not validate_session_cookie(request.cookies.get(SESSION_COOKIE_NAME)):
        raise LoginRequired()


def require_admin_api(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Dependency for the JSON admin API: fail-open or bearer password."""
    if not admin_auth_enabled():
        return
    if authorization is None or not authorization.startswith("Bearer "):
        raise _unauthorized()
    token = authorization[len("Bearer ") :].strip()
    if not token or not _constant_time_eq(token, settings.admin_password):
        raise _unauthorized()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Unauthorized",
        headers={"WWW-Authenticate": "Bearer"},
    )


__all__ = [
    "CHAT_CONVERSATION_COOKIE_NAME",
    "CHAT_SESSION_COOKIE_NAME",
    "CSRF_FORM_FIELD",
    "SESSION_COOKIE_NAME",
    "SESSION_TTL_SECONDS",
    "LoginRequired",
    "admin_auth_enabled",
    "cookie_secure",
    "issue_chat_session_cookie",
    "issue_csrf_token",
    "issue_session_cookie",
    "read_chat_conversation_id",
    "read_chat_session_id",
    "require_admin_api",
    "require_admin_csrf",
    "require_admin_ui",
    "resolve_chat_session_id",
    "set_chat_conversation_cookie",
    "set_chat_session_cookie",
    "validate_csrf_token",
    "validate_session_cookie",
    "verify_password",
]
