"""Аутентификация: хэш пароля (PBKDF2) + подписанный токен (HMAC) — только stdlib, без внешних
зависимостей. Токен = base64(payload).base64(hmac_sha256(payload)) — самодостаточный, проверяется
без хранилища сессий. Для постоянного развёртывания SECRET берётся из APP_SECRET;
локально без него создаётся случайный секрет на время процесса.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

import config  # noqa: F401 -- loads the root .env before APP_SECRET is read


def _load_secret():
    value = os.environ.get("APP_SECRET", "")
    if config.APP_ENV == "production":
        if not value:
            raise RuntimeError("APP_SECRET is required when APP_ENV=production")
        if len(value) < 32:
            raise RuntimeError("APP_SECRET must contain at least 32 characters in production")
        if value.lower().startswith(("replace-", "change_me", "changeme")):
            raise RuntimeError("APP_SECRET must not be a template placeholder")
    return value or secrets.token_urlsafe(32)


SECRET = _load_secret()
TOKEN_TTL = 30 * 24 * 3600          # токен живёт 30 дней
_PBKDF2_ROUNDS = 200_000


# ── пароли ────────────────────────────────────────────────────────────────────
def hash_password(password, salt=None):
    """PBKDF2-HMAC-SHA256. Возвращает 'salt_hex$dk_hex' (соль хранится вместе с хэшем)."""
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ROUNDS)
    return salt.hex() + "$" + dk.hex()


def verify_password(password, stored):
    try:
        salt_hex, dk_hex = stored.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), _PBKDF2_ROUNDS)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, TypeError):
        return False


# ── токены ────────────────────────────────────────────────────────────────────
def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(body):
    return _b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())


def make_token(user_id, auth_version=0):
    body = _b64(json.dumps({"uid": int(user_id), "ver": int(auth_version),
                           "exp": int(time.time()) + TOKEN_TTL}).encode())
    return body + "." + _sign(body)


def read_session(token):
    """Read signed session claims; the API must check the stored auth version."""
    try:
        body, sig = (token or "").split(".", 1)
        if not hmac.compare_digest(sig, _sign(body)):
            return None
        payload = json.loads(_unb64(body))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) < time.time():
            return None
        uid, version = int(payload["uid"]), int(payload.get("ver", 0))
        return (uid, version) if uid > 0 and version >= 0 else None
    except (ValueError, TypeError, KeyError):
        return None


def read_token(token):
    """Compatibility helper; session revocation is checked by the API."""
    session = read_session(token)
    return session[0] if session else None
