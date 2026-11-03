"""WebAuthn passkeys with user verification and single-use browser-bound challenges."""
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import urlsplit

import webauthn
from webauthn.helpers import options_to_json, structs
from webauthn.helpers.exceptions import WebAuthnException
from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

import auth
import userdb

PATH = "/api/auth/passkeys"
COOKIE = "encar_passkey_challenge"
TTL = 300
router = APIRouter(prefix=PATH)


def settings():
    origin = os.environ.get("PASSKEY_ORIGIN", "").strip().rstrip("/")
    if not origin:
        return None
    parsed = urlsplit(origin)
    local = parsed.hostname in {"localhost", "127.0.0.1"}
    if (not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username
            or (parsed.scheme != "https" and not (local and parsed.scheme == "http" and auth.config.APP_ENV != "production"))):
        raise RuntimeError("PASSKEY_ORIGIN must be the exact public HTTPS origin")
    return origin, parsed.hostname


def enabled(request=None):
    config = settings()
    if not config:
        raise HTTPException(503, "Вход по ключу доступа пока не настроен")
    if request is not None and request.headers.get("origin") != config[0]:
        raise HTTPException(403, "Откройте вход на сайте Encar")
    return config


def session(authorization):
    claims = auth.read_session(authorization[7:]) if authorization and authorization.lower().startswith("bearer ") else None
    return claims if claims and userdb.session_is_current(*claims) else None


def require_session(authorization):
    result = session(authorization)
    if not result:
        raise HTTPException(401, "Сначала войдите в аккаунт")
    return result


def seal(payload):
    body = auth._b64(json.dumps(payload, separators=(",", ":")).encode())
    return body + "." + auth._sign("passkey:" + body)


def begin(response, purpose, origin, **extra):
    now = int(time.time())
    proof = {"nonce": secrets.token_urlsafe(32), "iat": now, "exp": now + TTL,
             "purpose": purpose, "origin": origin, **extra}
    response.set_cookie(COOKIE, seal(proof), max_age=TTL, httponly=True,
                        secure=origin.startswith("https:"), samesite="strict", path=PATH)
    response.headers["Cache-Control"] = "no-store"
    return proof


def read_proof(request, purpose, origin):
    try:
        value = request.cookies.get(COOKIE, "")
        if len(value) > 2048:
            raise ValueError()
        body, signature = value.split(".")
        if not hmac.compare_digest(signature, auth._sign("passkey:" + body)):
            raise ValueError()
        proof = json.loads(auth._unb64(body))
        if (proof["purpose"] != purpose or proof["origin"] != origin or proof["exp"] <= time.time()
                or proof["iat"] > time.time() + 15 or proof["exp"] - proof["iat"] != TTL):
            raise ValueError()
        return proof
    except (KeyError, ValueError, TypeError):
        raise HTTPException(401, "Подтверждение истекло. Повторите действие.") from None


def done(response, origin):
    response.delete_cookie(COOKIE, path=PATH, secure=origin.startswith("https:"), httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"


class PasswordIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class CredentialIn(BaseModel):
    credential: dict


def password_session(authorization, password):
    uid, version = require_session(authorization)
    user = userdb.get_user(uid)
    stored = userdb.get_user_by_email(user["email"])
    if not auth.verify_password(password, stored["password_hash"]):
        raise HTTPException(401, "Неверный пароль")
    return uid, version, user


def checked_credential(body):
    credential = body.credential
    if (len(json.dumps(credential)) > 32768 or not isinstance(credential.get("id"), str) or len(credential["id"]) > 1400
            or not isinstance(credential.get("response"), dict)):
        raise HTTPException(422, "Некорректный ключ доступа")
    try:
        client = json.loads(auth._unb64(credential["response"]["clientDataJSON"]))
        if not isinstance(client, dict) or client.get("crossOrigin", False) is not False:
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise HTTPException(422, "Откройте Encar в отдельной вкладке и повторите действие.") from None
    return credential


@router.get("/config")
def configuration(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": bool(settings())}


@router.get("")
def list_keys(response: Response, authorization: str = Header(None)):
    uid, _ = require_session(authorization)
    response.headers["Cache-Control"] = "no-store"
    return {"items": userdb.list_passkeys(uid)}


@router.post("/register/options")
def registration_options(body: PasswordIn, request: Request, response: Response, authorization: str = Header(None)):
    origin, rp_id = enabled(request)
    uid, version, user = password_session(authorization, body.password)
    keys = userdb.list_passkeys(uid)
    if len(keys) >= 10:
        raise HTTPException(409, "Уже сохранено 10 ключей. Удалите ненужный ключ.")
    handle = auth._b64(hmac.new(auth.SECRET.encode(), f"passkey-user:{rp_id}:{uid}".encode(), hashlib.sha256).digest())
    proof = begin(response, "register", origin, uid=uid, ver=version, handle=handle)
    options = webauthn.generate_registration_options(rp_id=rp_id, rp_name="Encar", user_name=user["email"],
        user_id=auth._unb64(handle), challenge=auth._unb64(proof["nonce"]), timeout=120000,
        exclude_credentials=[structs.PublicKeyCredentialDescriptor(id=auth._unb64(k["credential_id"])) for k in keys],
        authenticator_selection=structs.AuthenticatorSelectionCriteria(resident_key=structs.ResidentKeyRequirement.REQUIRED,
            require_resident_key=True, user_verification=structs.UserVerificationRequirement.REQUIRED))
    return json.loads(options_to_json(options))


@router.post("/register/verify")
def registration_verify(body: CredentialIn, request: Request, response: Response, authorization: str = Header(None)):
    origin, rp_id = enabled(request)
    proof = read_proof(request, "register", origin)
    if require_session(authorization) != (proof["uid"], proof["ver"]):
        raise HTTPException(401, "Сессия изменилась. Повторите вход.")
    credential = checked_credential(body)
    try:
        result = webauthn.verify_registration_response(credential=credential, expected_challenge=auth._unb64(proof["nonce"]),
            expected_rp_id=rp_id, expected_origin=origin, require_user_verification=True)
        userdb.register_passkey(proof, auth._b64(result.credential_id), auth._b64(result.credential_public_key), result.sign_count)
    except (WebAuthnException, ValueError, TypeError, userdb.InvalidPasskey):
        raise HTTPException(400, "Не удалось сохранить ключ. Повторите действие или войдите по паролю.") from None
    done(response, origin)
    return {"user": userdb.get_user(proof["uid"])}


@router.post("/login/options")
def login_options(request: Request, response: Response, authorization: str = Header(None)):
    origin, rp_id = enabled(request)
    if session(authorization):
        raise HTTPException(409, "Вы уже вошли в аккаунт")
    proof = begin(response, "login", origin)
    options = webauthn.generate_authentication_options(rp_id=rp_id, challenge=auth._unb64(proof["nonce"]),
        timeout=120000, user_verification=structs.UserVerificationRequirement.REQUIRED)
    return json.loads(options_to_json(options))


@router.post("/login/verify")
def login_verify(body: CredentialIn, request: Request, response: Response, authorization: str = Header(None)):
    origin, rp_id = enabled(request)
    proof = read_proof(request, "login", origin)
    if session(authorization):
        raise HTTPException(409, "Вы уже вошли в аккаунт")
    credential = checked_credential(body)
    record = userdb.get_passkey(credential["id"])
    try:
        if not record:
            raise ValueError()
        handle = auth._unb64(credential.get("response", {}).get("userHandle") or "")
        if not hmac.compare_digest(handle, auth._unb64(record["user_handle"])):
            raise ValueError()
        result = webauthn.verify_authentication_response(credential=credential, expected_challenge=auth._unb64(proof["nonce"]),
            expected_rp_id=rp_id, expected_origin=origin, credential_public_key=auth._unb64(record["public_key"]),
            credential_current_sign_count=record["sign_count"], require_user_verification=True)
        uid, version = userdb.authenticate_passkey(proof, record, result.new_sign_count)
    except (WebAuthnException, ValueError, TypeError, userdb.InvalidPasskey):
        raise HTTPException(401, "Ключ не подтвердил вход. Повторите попытку или войдите по паролю.") from None
    done(response, origin)
    return {"token": auth.make_token(uid, version), "user": userdb.get_user(uid)}


@router.delete("/{credential_id}")
def delete_key(credential_id: str, body: PasswordIn, request: Request, authorization: str = Header(None)):
    enabled(request)
    uid, version, _ = password_session(authorization, body.password)
    try:
        version = userdb.remove_passkey(uid, version, credential_id)
    except userdb.InvalidPasskey:
        raise HTTPException(409, "Ключ или сессия изменились. Обновите страницу.") from None
    return {"token": auth.make_token(uid, version), "user": userdb.get_user(uid)}
