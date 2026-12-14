"""
Authentication primitives: password hashing and signed session tokens.

Design goals
------------
* Passwords are stored with Argon2id (memory-hard, current OWASP recommendation).
* Legacy plaintext passwords (from the pre-hardening schema) still verify once,
  and callers are told to re-persist an upgraded hash — transparent migration.
* Session tokens are signed JWTs (HS256) with an expiry. API requests also check
  the current user's active state and session version to enforce revocation.

The signing secret comes from ``APP_SECRET_KEY``. In production this MUST be set
to a long random value; a process-stable fallback is generated for local dev so
the app still boots, but every restart invalidates existing tokens.
"""
from __future__ import annotations

import hmac
import secrets
import time
from typing import Optional

import jwt
from settings import get_settings
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# ── Constants ─────────────────────────────────────────────────────────────────

_JWT_ALGORITHM = "HS256"
_TOKEN_TYPE_ACCESS = "access"
_TOKEN_TYPE_REFRESH = "refresh"

# The frontend renews short-lived access tokens through the refresh endpoint.
_ACCESS_TTL_SECONDS = get_settings().ACCESS_TOKEN_TTL_SECONDS
_REFRESH_TTL_SECONDS = get_settings().REFRESH_TOKEN_TTL_SECONDS

_ARGON2_PREFIX = "$argon2"

_ph = PasswordHasher()


def _dev_fallback_secret() -> str:
    """A process-stable random secret used only when APP_SECRET_KEY is unset.

    Tokens signed with this do not survive a restart, which is acceptable for
    local development but never for production.
    """
    global _CACHED_DEV_SECRET
    try:
        return _CACHED_DEV_SECRET
    except NameError:
        pass
    _CACHED_DEV_SECRET = secrets.token_urlsafe(48)
    print(
        "[security] WARNING: APP_SECRET_KEY is not set. Using an ephemeral "
        "development secret — set APP_SECRET_KEY in production."
    )
    return _CACHED_DEV_SECRET


def _secret() -> str:
    secret = get_settings().APP_SECRET_KEY.strip()
    production = get_settings().production
    if production and len(secret) < 32:
        raise RuntimeError('Production requires APP_SECRET_KEY with at least 32 random characters')
    return secret or _dev_fallback_secret()


# ── Password hashing ──────────────────────────────────────────────────────────

def hash_password(plain: str) -> str:
    """Return an Argon2id hash for ``plain``."""
    if plain is None:
        plain = ""
    return _ph.hash(plain)


def is_hashed(stored: str) -> bool:
    """True when ``stored`` already looks like an Argon2 hash (not legacy plaintext)."""
    return bool(stored) and stored.startswith(_ARGON2_PREFIX)


def verify_password(stored: Optional[str], plain: str) -> tuple[bool, Optional[str]]:
    """Verify ``plain`` against ``stored``.

    Returns ``(ok, upgraded_hash)``. ``upgraded_hash`` is a new Argon2 hash the
    caller should persist when the stored value was legacy plaintext or used
    outdated Argon2 parameters; it is ``None`` when no rewrite is needed.
    """
    if not stored:
        return False, None

    if is_hashed(stored):
        try:
            _ph.verify(stored, plain or "")
        except (VerificationError, InvalidHashError):
            return False, None
        if _ph.check_needs_rehash(stored):
            return True, hash_password(plain or "")
        return True, None

    # Legacy plaintext row — constant-time compare, then signal an upgrade.
    if hmac.compare_digest(stored.encode('utf-8'), (plain or '').encode('utf-8')):
        return True, hash_password(plain or "")
    return False, None


# ── Session tokens ────────────────────────────────────────────────────────────

def _create_token(user_id: int, email: str, token_type: str, ttl: int, session_version: int = 0, session_id: str | None = None) -> str:
    now = int(time.time())
    payload = {
        "sub": str(int(user_id)),
        "email": email or "",
        "type": token_type,
        "version": session_version,
        "sid": session_id,
        "iat": now,
        "exp": now + ttl,
    }
    return jwt.encode(payload, _secret(), algorithm=_JWT_ALGORITHM)


def create_access_token(user_id: int, email: str, session_version: int = 0, session_id: str | None = None) -> str:
    return _create_token(user_id, email, _TOKEN_TYPE_ACCESS, _ACCESS_TTL_SECONDS, session_version, session_id)


def create_refresh_token(user_id: int, email: str, session_version: int = 0, session_id: str | None = None) -> str:
    return _create_token(user_id, email, _TOKEN_TYPE_REFRESH, _REFRESH_TTL_SECONDS, session_version, session_id)


def _decode(token: str, expected_type: str) -> Optional[dict]:
    if not token:
        return None
    try:
        payload = jwt.decode(token, _secret(), algorithms=[_JWT_ALGORITHM], options={"require": ["exp", "iat", "sub", "type"]})
    except jwt.PyJWTError:
        return None
    if payload.get("type") != expected_type:
        return None
    sub = payload.get("sub")
    if not (isinstance(sub, str) and sub.isdigit()):
        return None
    version = payload.get('version', 0)
    if type(version) is not int or version < 0:
        return None
    return {"user_id": int(sub), "email": payload.get("email") or "", "session_version": version, "session_id": payload.get("sid")}


def decode_access_token(token: str) -> Optional[dict]:
    """Return identity and session-version claims for a valid access token."""
    return _decode(token, _TOKEN_TYPE_ACCESS)


def decode_refresh_token(token: str) -> Optional[dict]:
    return _decode(token, _TOKEN_TYPE_REFRESH)


def extract_bearer(authorization: Optional[str]) -> Optional[str]:
    """Pull the raw token out of an ``Authorization: Bearer <token>`` header."""
    if not authorization:
        return None
    value = authorization.strip()
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return value or None


def session_matches(claims, user):
    """Check current account state on every authenticated request, including refresh."""
    return bool(claims and user and user.get('is_active') == 1
                and claims['user_id'] == user['id']
                and claims.get('session_version', 0) == user.get('session_version', 0))
