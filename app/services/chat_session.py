"""Typed boundary validation for signed v2 chat-session cookies (S3.2).

This module is additive to :mod:`app.security`. It does not replace or alter
the existing cookie issuer/validator: the boundary passes the raw cookie value
and the expected instance id once, and receives either a typed
:class:`ValidatedChatSession` or ``None``. A freshly minted session UUID from
``resolve_chat_session_id`` is never a :class:`ValidatedChatSession`.

The typed result carries an opaque server-side proof bound to the signing key
id, instance id, session id and v2 proof domain. Only code holding the
configured server secret can produce a proof that the scope builder accepts.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from dataclasses import dataclass, field

from app.security import _chat_session_verification_secret, read_chat_session_id

_PROOF_DOMAIN = "memo-chat-session-proof|v2"


@dataclass(frozen=True, slots=True)
class ValidatedChatSession:
    """A v2 cookie session whose signature and instance binding were verified.

    Only the additive validation helper should build this type at the HTTP
    edge. The builder consumes it as a typed authorization input instead of
    accepting a raw cookie, a ``Request`` or a bare session-id string. The
    opaque ``proof`` is verified against the configured active or previous
    signing key; it is excluded from ``repr`` and never contains the secret.
    """

    instance_id: uuid.UUID
    session_id: uuid.UUID
    key_id: str
    proof: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.instance_id, uuid.UUID):
            raise TypeError("instance_id must be a UUID")
        if not isinstance(self.session_id, uuid.UUID):
            raise TypeError("session_id must be a UUID")
        if not isinstance(self.key_id, str):
            raise TypeError("key_id must be a string")
        if not self.key_id or self.key_id != self.key_id.strip() or "." in self.key_id:
            raise ValueError("key_id must be a non-empty cookie key id")
        if not isinstance(self.proof, str):
            raise TypeError("proof must be a string")


def _compute_proof(
    secret: str,
    key_id: str,
    instance_id: uuid.UUID,
    session_id: uuid.UUID,
) -> str:
    payload = f"{_PROOF_DOMAIN}|{key_id}|{instance_id}|{session_id}"
    return hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _proof_for_session(
    key_id: str,
    instance_id: uuid.UUID,
    session_id: uuid.UUID,
) -> str | None:
    try:
        secret = _chat_session_verification_secret(key_id)
    except RuntimeError:
        return None
    if secret is None:
        return None
    return _compute_proof(secret, key_id, instance_id, session_id)


def validate_chat_session_cookie(
    cookie_value: str | None,
    instance_id: uuid.UUID,
) -> ValidatedChatSession | None:
    """Return a typed session only for a valid v2 cookie for this instance.

    Delegates all signature, domain-separation, rotation and instance-binding
    checks to :func:`app.security.read_chat_session_id`. Missing cookies, legacy
    v1 values, tampered values, other-instance cookies and retired/unknown keys
    all return ``None``.
    """
    if not isinstance(cookie_value, str) or not isinstance(instance_id, uuid.UUID):
        return None
    session_id = read_chat_session_id(cookie_value, instance_id)
    if session_id is None:
        return None
    parts = cookie_value.split(".")
    if len(parts) != 4:
        return None
    key_id = parts[0]
    proof = _proof_for_session(key_id, instance_id, session_id)
    if proof is None:
        return None
    try:
        return ValidatedChatSession(
            instance_id=instance_id,
            session_id=session_id,
            key_id=key_id,
            proof=proof,
        )
    except (TypeError, ValueError):
        return None


def verify_chat_session_proof(chat_session: ValidatedChatSession) -> bool:
    """Verify the opaque proof against the active or a previous signing key."""
    if not isinstance(chat_session, ValidatedChatSession):
        return False
    key_id = getattr(chat_session, "key_id", None)
    if (
        not isinstance(key_id, str)
        or not key_id
        or key_id != key_id.strip()
        or "." in key_id
    ):
        return False
    instance_id = getattr(chat_session, "instance_id", None)
    session_id = getattr(chat_session, "session_id", None)
    proof = getattr(chat_session, "proof", None)
    if not isinstance(instance_id, uuid.UUID) or not isinstance(session_id, uuid.UUID):
        return False
    if not isinstance(proof, str) or not proof:
        return False
    expected = _proof_for_session(key_id, instance_id, session_id)
    if expected is None:
        return False
    return hmac.compare_digest(
        proof.encode("utf-8"),
        expected.encode("utf-8"),
    )


__all__ = [
    "ValidatedChatSession",
    "validate_chat_session_cookie",
    "verify_chat_session_proof",
]
