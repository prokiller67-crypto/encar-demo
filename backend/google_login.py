"""Google Identity Services login with browser-bound, one-use OIDC nonces."""
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

import jwt
from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

import auth
import passkeys
import userdb

PATH = "/api/auth/google"
COOKIE = "encar_google_challenge"
TTL = 600
router = APIRouter(prefix=PATH)
# Keys are fetched only from Google's fixed endpoint, never from token headers.
KEYS = jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs", lifespan=3600, timeout=5)


def settings():
    client = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    origin = os.environ.get("GOOGLE_ORIGIN", "").strip().rstrip("/")
    if not client and not origin:
        return None
    parsed = urlsplit(origin)
    local = parsed.hostname in {"localhost", "127.0.0.1"} and auth.config.APP_ENV != "production"
    if (not re.fullmatch(r"[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com", client)
            or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username
            or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))):
        raise RuntimeError("Set GOOGLE_CLIENT_ID and the exact public HTTPS GOOGLE_ORIGIN together")
    return client, origin


def enabled(request=None):
    config = settings()
    if not config:
        raise HTTPException(503, "Вход через Google пока не настроен")
    if request is not None and request.headers.get("origin") != config[1]:
        raise HTTPException(403, "Откройте вход на сайте Encar")
    return config


def seal(proof):
    body = auth._b64(json.dumps(proof, separators=(",", ":")).encode())
    return body + "." + auth._sign("google:" + body)


def read_proof(request, origin):
    try:
        value = request.cookies.get(COOKIE, "")
        if len(value) > 2048:
            raise ValueError()
        body, signature = value.split(".")
        if not hmac.compare_digest(signature, auth._sign("google:" + body)):
            raise ValueError()
        proof = json.loads(auth._unb64(body))
        if (proof["origin"] != origin or proof["purpose"] not in {"login", "link", "password"}
                or proof["exp"] <= time.time() or proof["iat"] > time.time() + 15
                or proof["exp"] - proof["iat"] != TTL):
            raise ValueError()
        return proof
    except (KeyError, ValueError, TypeError):
        raise HTTPException(401, "Подтверждение Google истекло. Повторите вход.") from None


def verify_credential(credential, client, nonce):
    try:
        header = jwt.get_unverified_header(credential)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError()
        key = KEYS.get_signing_key_from_jwt(credential).key
        claims = jwt.decode(credential, key, algorithms=["RS256"], audience=client,
                            issuer=["https://accounts.google.com", "accounts.google.com"],
                            options={"require": ["iss", "aud", "exp", "iat", "sub", "nonce", "email", "email_verified"]})
        if (claims.get("azp", client) != client or claims["aud"] != client
                or not isinstance(claims["nonce"], str) or not hmac.compare_digest(claims["nonce"], nonce)
                or not isinstance(claims["sub"], str) or not 1 <= len(claims["sub"]) <= 255
                or claims["email_verified"] is not True or not isinstance(claims["email"], str)
                or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", claims["email"])
                or len(claims["email"]) > 254):
            raise ValueError()
        return claims["sub"], claims["email"].strip().lower()
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(503, "Нет связи с Google. Повторите попытку или войдите по паролю.") from None
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        raise HTTPException(401, "Google не подтвердил вход. Повторите попытку.") from None


class BeginIn(BaseModel):
    purpose: str = Field(default="login", pattern="^(login|link|password)$")
    password: str = Field(default="", max_length=256)


class CompleteIn(BaseModel):
    credential: str = Field(min_length=20, max_length=16384)
    password: str = Field(default="", max_length=256)


@router.get("/config")
def configuration(response: Response):
    response.headers["Cache-Control"] = "no-store"
    config = settings()
    return {"enabled": bool(config), "client_id": config[0] if config else None}


@router.post("/begin")
def begin(body: BeginIn, request: Request, response: Response, authorization: str = Header(None)):
    client, origin = enabled(request)
    current = passkeys.session(authorization)
    extra = {}
    if body.purpose == "login":
        if current:
            raise HTTPException(409, "Вы уже вошли. Подключить Google можно в аккаунте.")
    else:
        uid, version = passkeys.require_session(authorization)
        user = userdb.get_user(uid)
        if body.purpose == "link":
            passkeys.password_session(authorization, body.password)
            if user["google_connected"]:
                raise HTTPException(409, "Google уже подключён")
        elif user["has_password"] or not user["google_connected"]:
            raise HTTPException(409, "Запасной пароль уже создан или Google не подключён")
        extra = {"uid": uid, "ver": version}
    now = int(time.time())
    proof = {"nonce": secrets.token_urlsafe(32), "iat": now, "exp": now + TTL,
             "purpose": body.purpose, "origin": origin, **extra}
    response.set_cookie(COOKIE, seal(proof), max_age=TTL, httponly=True,
                        secure=origin.startswith("https:"), samesite="strict", path=PATH)
    response.headers["Cache-Control"] = "no-store"
    return {"client_id": client, "nonce": proof["nonce"]}


@router.post("/complete")
def complete(body: CompleteIn, request: Request, response: Response, authorization: str = Header(None)):
    client, origin = enabled(request)
    proof = read_proof(request, origin)
    current = passkeys.session(authorization)
    if proof["purpose"] == "login":
        if current:
            raise HTTPException(409, "Вы уже вошли в аккаунт")
    elif current != (proof["uid"], proof["ver"]):
        raise HTTPException(401, "Сессия изменилась. Повторите вход.")
    password_hash = None
    if proof["purpose"] == "password":
        if len(body.password) < 8 or not body.password.strip():
            raise HTTPException(422, "Новый пароль должен содержать не менее 8 символов")
        password_hash = auth.hash_password(body.password)
    subject, email = verify_credential(body.credential, client, proof["nonce"])
    try:
        uid, version = userdb.complete_google(proof, subject, email, password_hash)
    except userdb.GoogleEmailConflict:
        raise HTTPException(409, "Аккаунт с этой почтой уже есть. Войдите по паролю, откройте «Аккаунт» и подключите Google.") from None
    except userdb.InvalidGoogle:
        raise HTTPException(409, "Подтверждение уже использовано или аккаунт изменился. Повторите действие.") from None
    response.delete_cookie(COOKIE, path=PATH, secure=origin.startswith("https:"), httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"token": auth.make_token(uid, version), "user": userdb.get_user(uid)}


@router.delete("")
def disconnect(body: passkeys.PasswordIn, request: Request, response: Response, authorization: str = Header(None)):
    enabled(request)
    uid, version, _ = passkeys.password_session(authorization, body.password)
    try:
        version = userdb.disconnect_google(uid, version)
    except userdb.InvalidGoogle:
        raise HTTPException(409, "Аккаунт изменился. Обновите страницу.") from None
    response.headers["Cache-Control"] = "no-store"
    return {"token": auth.make_token(uid, version), "user": userdb.get_user(uid)}
