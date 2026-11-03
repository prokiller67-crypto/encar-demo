"""WebAuthn cryptographic checks against isolated API/SQLite; no real authenticator."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from backend import main

pk, users, auth = main.passkeys, main.userdb, main.auth
ORIGIN = "https://encar.example.test"
RP = "encar.example.test"


class PasskeyTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="encar-passkey-test-"))
        self.stack.enter_context(patch.dict(os.environ, PASSKEY_ORIGIN=ORIGIN))
        for target, name, value in [(main.db.config, "DB_BACKEND", "sqlite"),
                (main.db.config, "DB_PATH", str(Path(directory)/"test.db")), (main.db.config, "APP_ENV", "production"),
                (main.db, "PH", "?"), (users, "PH", "?"), (users, "_PG", False), (users, "_PK", "INTEGER PRIMARY KEY AUTOINCREMENT")]:
            self.stack.enter_context(patch.object(target, name, value))
        self.client = self.stack.enter_context(TestClient(main.app, base_url=ORIGIN, headers={"Origin": ORIGIN}))
        r = self.client.post("/api/auth/register", json={"email": "test@example.test", "password": "password123"})
        self.uid, self.session = r.json()["user"]["id"], r.json()["token"]
        self.headers = {"Authorization": "Bearer " + self.session}
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.cid = secrets.token_bytes(32)

    def options(self, purpose="register", **kwargs):
        r = self.client.post(pk.PATH + f"/{purpose}/options", json={"password": "password123"} if purpose == "register" else {},
                             headers=self.headers if purpose == "register" else {}, **kwargs)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def credential(self, options, purpose="register", *, origin=ORIGIN, rp=RP, flags=None, count=0, handle=None, cross=False):
        client = json.dumps({"type": "webauthn.create" if purpose == "register" else "webauthn.get",
                             "challenge": options["challenge"], "origin": origin, "crossOrigin": cross}).encode()
        flags = (0x45 if purpose == "register" else 0x05) if flags is None else flags
        data = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
        if purpose == "register":
            public = self.private.public_key().public_numbers()
            cose = {1: 2, 3: -7, -1: 1, -2: public.x.to_bytes(32, "big"), -3: public.y.to_bytes(32, "big")}
            data += bytes(16) + len(self.cid).to_bytes(2, "big") + self.cid + cbor2.dumps(cose)
            response = {"attestationObject": auth._b64(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}))}
        else:
            signature = self.private.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
            response = {"authenticatorData": auth._b64(data), "signature": auth._b64(signature), "userHandle": handle}
        response["clientDataJSON"] = auth._b64(client)
        return {"id": auth._b64(self.cid), "rawId": auth._b64(self.cid), "type": "public-key", "response": response}

    def complete(self, credential, purpose="register", client=None, headers=None):
        return (client or self.client).post(pk.PATH + f"/{purpose}/verify", json={"credential": credential},
            headers=headers if headers is not None else self.headers if purpose == "register" else {})

    def enroll(self):
        options = self.options()
        self.handle = options["user"]["id"]
        r = self.complete(self.credential(options))
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def test_real_registration_and_login_preserve_user_data(self):
        users.add_favorite(self.uid, 42); users.set_note(self.uid, 42, "private")
        cid = users.add_collection(self.uid, "My cars", {"q": "kia"})
        self.assertEqual(self.enroll().json()["user"]["passkey_count"], 1)
        r = self.complete(self.credential(self.options("login"), "login", handle=self.handle, count=1), "login")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["user"]["id"], self.uid)
        self.assertEqual(auth.read_session(r.json()["token"]), (self.uid, 0))
        self.assertEqual(users.list_favorite_ids(self.uid), [42])
        self.assertEqual(users.get_note(self.uid, 42), "private")
        self.assertEqual(users.get_collection(self.uid, cid)["name"], "My cars")
        self.assertEqual(users.get_passkey(auth._b64(self.cid))["sign_count"], 1)
        self.assertEqual(self.client.post("/api/auth/login", json={"email": "test@example.test", "password": "password123"}).status_code, 200)

    def test_fresh_password_session_and_user_verification_required(self):
        endpoint = pk.PATH + "/register/options"
        self.assertEqual(self.client.post(endpoint, json={"password": "password123"}).status_code, 401)
        self.assertEqual(self.client.post(endpoint, json={"password": "wrong"}, headers=self.headers).status_code, 401)
        options = self.options()
        self.assertEqual(options["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(options["authenticatorSelection"]["residentKey"], "required")
        self.assertEqual(options["attestation"], "none")
        self.assertNotIn("authenticatorAttachment", options["authenticatorSelection"])
        self.assertEqual(self.complete(self.credential(options, flags=0x41)).status_code, 400)
        users._exec("UPDATE users SET auth_version=1")
        self.assertEqual(self.complete(self.credential(options)).status_code, 401)

    def test_registration_rejects_wrong_origin_rp_challenge_cross_frame_and_duplicate(self):
        options = self.options()
        for changes in [{"origin": "https://evil.example"}, {"rp": "evil.example"}, {"cross": True}]:
            self.assertIn(self.complete(self.credential(options, **changes)).status_code, [400, 422])
        wrong = dict(options, challenge=auth._b64(b"wrong-challenge"))
        self.assertEqual(self.complete(self.credential(wrong)).status_code, 400)
        self.enroll()
        duplicate = self.options()
        self.assertEqual(duplicate["excludeCredentials"][0]["id"], auth._b64(self.cid))
        self.assertEqual(self.complete(self.credential(duplicate)).status_code, 400)
        self.assertEqual(len(users.list_passkeys(self.uid)), 1)

    def test_login_signature_origin_rp_challenge_uv_and_handle(self):
        self.enroll()
        options = self.options("login")
        for changes in [{"origin": "https://evil.example"}, {"rp": "evil.example"}, {"flags": 1}, {"cross": True}, {"handle": "wrong"}]:
            kwargs = {"handle": self.handle, "count": 1, **changes}
            self.assertIn(self.complete(self.credential(options, "login", **kwargs), "login").status_code, [401, 422])
        wrong = dict(options, challenge=auth._b64(b"wrong"))
        self.assertEqual(self.complete(self.credential(wrong, "login", handle=self.handle), "login").status_code, 401)
        credential = self.credential(options, "login", handle=self.handle)
        credential["response"]["signature"] = auth._b64(bytes(64))
        self.assertEqual(self.complete(credential, "login").status_code, 401)
        credential = self.credential(options, "login", handle=None)
        self.assertEqual(self.complete(credential, "login").status_code, 401)

    def test_single_use_browser_binding_and_expiry(self):
        self.enroll()
        options = self.options("login")
        cookie = self.client.cookies.get(pk.COOKIE)
        credential = self.credential(options, "login", handle=self.handle)
        other = self.stack.enter_context(TestClient(main.app, base_url=ORIGIN, headers={"Origin": ORIGIN}))
        self.assertEqual(self.complete(credential, "login", client=other).status_code, 401)
        self.assertEqual(self.complete(credential, "login").status_code, 200)
        self.assertEqual(self.complete(credential, "login", headers={"Cookie": f"{pk.COOKIE}={cookie}"}).status_code, 401)
        body, signature = cookie.split("."); payload = json.loads(auth._unb64(body))
        payload["iat"] -= 400; payload["exp"] -= 400
        for invalid in [cookie + "x", pk.seal(payload)]:
            self.assertEqual(self.complete(credential, "login", headers={"Cookie": f"{pk.COOKIE}={invalid}"}).status_code, 401)

    def test_origin_disabled_cookie_and_no_account_switch(self):
        for value in ["https://evil.example", "null", ""]:
            r = self.client.post(pk.PATH + "/login/options", json={}, headers={"Origin": value})
            self.assertEqual(r.status_code, 403)
        r = self.client.post(pk.PATH + "/login/options", json={})
        for value in ["Secure", "HttpOnly", "SameSite=strict", "Max-Age=300"]:
            self.assertIn(value, r.headers["set-cookie"])
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(self.client.post(pk.PATH + "/login/options", json={}, headers=self.headers).status_code, 409)
        with patch.dict(os.environ, PASSKEY_ORIGIN=""):
            self.assertEqual(self.client.get(pk.PATH + "/config").json(), {"enabled": False})
            self.assertEqual(self.client.post(pk.PATH + "/login/options", json={}).status_code, 503)

    def test_counter_replay_and_zero_counter_synced_passkeys(self):
        self.enroll()
        for count, expected in [(0, 200), (0, 200), (2, 200), (1, 401), (2, 401), (3, 200)]:
            r = self.complete(self.credential(self.options("login"), "login", handle=self.handle, count=count), "login")
            self.assertEqual(r.status_code, expected)

    def test_delete_revokes_other_sessions_and_never_deletes_another_users_key(self):
        self.enroll()
        other = users.create_user("other@example.test", auth.hash_password("password123"))
        endpoint = pk.PATH + "/" + auth._b64(self.cid)
        r = self.client.request("DELETE", endpoint, json={"password": "password123"}, headers={"Authorization": "Bearer " + auth.make_token(other)})
        self.assertEqual(r.status_code, 409)
        self.assertTrue(users.session_is_current(other, 0))
        self.assertEqual(self.client.request("DELETE", endpoint, json={"password": "wrong"}, headers=self.headers).status_code, 401)
        r = self.client.request("DELETE", endpoint, json={"password": "password123"}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(auth.read_session(r.json()["token"]), (self.uid, 1))
        self.assertFalse(users.session_is_current(self.uid, 0))
        self.assertEqual(users.list_passkeys(self.uid), [])

    def test_recovery_removes_old_passkeys_and_stale_completions(self):
        self.enroll()
        options = self.options("login")
        credential = self.credential(options, "login", handle=self.handle)
        user = users.get_user_by_email("test@example.test")
        self.assertTrue(users.reset_password(user, auth.hash_password("new-password123")))
        self.assertFalse(users.session_is_current(self.uid, 0))
        self.assertEqual(self.complete(credential, "login").status_code, 401)
        self.assertEqual(users.list_passkeys(self.uid), [])

    def test_additive_migration_preserves_legacy_user_and_private_key_is_not_stored(self):
        before = dict(users.get_user_by_email("test@example.test"))
        self.enroll(); users.init(); users.init()
        self.assertEqual(dict(users.get_user_by_email("test@example.test")), before)
        items = self.client.get(pk.PATH, headers=self.headers).json()["items"]
        self.assertEqual(set(items[0]), {"credential_id", "created_at", "last_used_at"})
        self.assertEqual(self.client.get(pk.PATH).status_code, 401)
        key = cbor2.loads(auth._unb64(users.get_passkey(auth._b64(self.cid))["public_key"]))
        self.assertNotIn(-4, key)  # COSE private scalar is never stored.


if __name__ == "__main__":
    unittest.main()
