"""Self-contained API integration smoke test using an isolated SQLite database."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ProductApiSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory(prefix="encar-api-test-")
        cls.db_path = Path(cls.tempdir.name) / "test.db"
        cls.log = tempfile.TemporaryFile(mode="w+")

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]

        env = os.environ.copy()
        env.update({
            "APP_ENV": "production",
            "APP_SECRET": "test-only-secret-with-at-least-32-characters",
            "DB_BACKEND": "sqlite",
            "DB_PATH": str(cls.db_path),
            "CORS_ORIGINS": "http://127.0.0.1:5173",
        })
        cls.env = env
        cls.process = subprocess.Popen(
            [
                sys.executable, "-m", "uvicorn", "backend.main:app",
                "--host", "127.0.0.1", "--port", str(cls.port),
                "--log-level", "warning",
            ],
            cwd=ROOT,
            env=env,
            stdout=cls.log,
            stderr=subprocess.STDOUT,
        )

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if cls.process.poll() is not None:
                break
            try:
                cls._request("/api/health")
                break
            except (OSError, AssertionError):
                time.sleep(0.1)
        else:
            cls._stop_server()
            raise RuntimeError("API did not become ready within 15 seconds")

        if cls.process.poll() is not None:
            cls.log.seek(0)
            output = cls.log.read()
            cls._stop_server()
            raise RuntimeError(f"API exited during startup:\n{output}")

        cls._insert_car(1001, "Hyundai")

    @classmethod
    def tearDownClass(cls):
        cls._stop_server()
        cls.log.close()
        cls.tempdir.cleanup()

    @classmethod
    def _stop_server(cls):
        process = getattr(cls, "process", None)
        if not process or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    @classmethod
    def _insert_car(cls, car_id, model):
        with closing(sqlite3.connect(cls.db_path)) as con:
            con.execute(
                """INSERT INTO cars (
                    id, make, manufacturer_en, model, model_group_en, year,
                    price, mileage, fuel, transmission, color, car_type,
                    address, photo_urls, description, modify_dt
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    car_id, "현대", "Hyundai", model, "Avante", 2021,
                    18000000, 42000, "가솔린", "오토", "검정색", "승용차",
                    "서울", "[]", "Test description", "2026-09-03T12:00:00Z",
                ),
            )
            con.commit()

    @classmethod
    def _request(cls, path, method="GET", payload=None, token=None, expected=200):
        headers = {}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                status = exc.code
                raw = exc.read()
            finally:
                exc.close()
        if status != expected:
            raise AssertionError(f"{method} {path}: expected {expected}, got {status}: {raw!r}")
        return json.loads(raw) if raw else None

    def test_complete_product_flow(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=3) as response:
            root_body = response.read().decode()
            root_content_type = response.headers.get("Content-Type", "")
        if (ROOT / "frontend" / "dist" / "index.html").is_file():
            self.assertIn("text/html", root_content_type)
            self.assertIn('<div id="root"></div>', root_body)
        else:
            self.assertEqual(json.loads(root_body)["frontend"], "not-built")

        health = self._request("/api/health")
        self.assertEqual(health["backend"], "sqlite")
        self.assertEqual(health["inventory_count"], 1)

        meta = self._request("/api/meta")
        self.assertEqual(meta["bounds"]["total"], 1)
        listing = self._request("/api/cars?q=Hyundai")
        self.assertEqual(listing["total"], 1)
        self.assertEqual(listing["items"][0]["id"], 1001)
        self._request("/api/cars/999999", expected=404)
        self._request("/api/favorites", expected=401)

        creds = {"email": "smoke@example.test", "password": "secret123"}
        schema = self._request("/openapi.json")
        self.assertIn("/api/auth/register", schema["paths"])
        registered = self._request("/api/auth/register", "POST", creds, expected=201)
        self.assertEqual(self._request("/api/auth/me", token=registered["token"])["email"], creds["email"])
        logged_in = self._request("/api/auth/login", "POST", creds)
        token = logged_in["token"]
        me = self._request("/api/auth/me", token=token)
        self.assertEqual(me["email"], creds["email"])
        self._request("/api/favorites/999999", "POST", token=token, expected=404)

        self._request("/api/favorites/1001", "POST", token=token)
        favorites = self._request("/api/favorites", token=token)
        self.assertEqual(favorites["total"], 1)

        self._request(
            "/api/notes/1001", "PUT", {"text": "Check the inspection"}, token,
        )
        card = self._request("/api/cars/1001", token=token)
        self.assertEqual(card["note"], "Check the inspection")

        collection = self._request(
            "/api/collections", "POST",
            {"name": "Hyundai", "filters": {"make": "현대"}, "notify": True},
            token,
        )
        collection_id = collection["id"]
        self._insert_car(1002, "Sonata")
        fresh = self._request(f"/api/collections/{collection_id}/new", token=token)
        self.assertEqual(fresh["count"], 1)
        self._request(f"/api/collections/{collection_id}/seen", "POST", token=token)
        fresh = self._request(f"/api/collections/{collection_id}/new", token=token)
        self.assertEqual(fresh["count"], 0)
        self._request(f"/api/collections/{collection_id}", "DELETE", token=token)

        self._request("/api/favorites/1001", "DELETE", token=token)
        favorites = self._request("/api/favorites", token=token)
        self.assertEqual(favorites["total"], 0)

    def test_production_requires_persistent_secret(self):
        env = os.environ.copy()
        env.update({"APP_ENV": "production", "APP_SECRET": ""})
        result = subprocess.run(
            [sys.executable, "-c", "import backend.auth"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("APP_SECRET is required", result.stderr)

        env["APP_SECRET"] = "replace-with-a-new-secret-of-at-least-32-characters"
        result = subprocess.run([sys.executable, "-c", "import backend.auth"], cwd=ROOT,
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("template placeholder", result.stderr)

    def test_registration_validation_and_duplicate_race(self):
        for email in ("missing-at.example.com", "a@", "@example.com", "a@localhost", "a@@example.com",
                      "a b@example.com", "a@-example.com", "a@example..com", ".a@example.com", "a..b@example.com"):
            with self.subTest(email=email):
                self._request("/api/auth/register", "POST", {"email": email, "password": "valid-password"}, expected=422)
        for password in ("short", "1234567", " " * 8, "x" * 257):
            self._request("/api/auth/register", "POST", {"email": "invalid-password@example.test", "password": password}, expected=422)
        credentials = {"email": "  New.User@Example.TEST  ", "password": "new-user-password"}
        account = self._request("/api/auth/register", "POST", credentials, expected=201)
        self.assertEqual(account["user"]["email"], "new.user@example.test")
        self._request("/api/auth/register", "POST", {**credentials, "email": "new.user@example.test", "password": "different-password"}, expected=409)
        self._request("/api/auth/login", "POST", credentials)
        self._request("/api/auth/login", "POST", {**credentials, "password": "different-password"}, expected=401)
        self.assertEqual(self._request("/api/favorites", token=account["token"])["total"], 0)

        def create(_):
            request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/auth/register",
                data=json.dumps({"email": "race@example.test", "password": "race-password"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                error.close()
                return error.code
        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(create, range(6)))
        self.assertEqual(sorted(statuses), [201, 409, 409, 409, 409, 409])
        with closing(sqlite3.connect(self.db_path)) as con:
            row = con.execute("SELECT COUNT(*), password_hash FROM users WHERE email=?", ("race@example.test",)).fetchone()
            self.assertEqual(row[0], 1)
            self.assertNotEqual(row[1], "race-password")

    def test_support_password_reset_revokes_sessions_and_preserves_data(self):
        import base64
        import hashlib
        import hmac

        creds = {"email": "recovery@example.test", "password": "old-test-password"}
        registered = self._request("/api/auth/register", "POST", creds, expected=201)
        uid, token = registered["user"]["id"], registered["token"]
        # Tokens issued before the upgrade had no version claim.
        b64 = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
        body = b64(json.dumps({"uid": uid, "exp": int(time.time()) + 3600}).encode())
        legacy = body + "." + b64(hmac.new(self.env["APP_SECRET"].encode(), body.encode(), hashlib.sha256).digest())
        self._request("/api/auth/me", token=legacy)
        self._request("/api/favorites/1001", "POST", token=token)
        self._request("/api/notes/1001", "PUT", {"text": "Recovery keeps this"}, token)
        collection = self._request("/api/collections", "POST", {"name": "Keep", "filters": {}}, token)["id"]
        command = [sys.executable, "-m", "backend.reset_password", "--email", creds["email"], "--password-stdin"]
        def reset(password, args=command):
            return subprocess.run(args, cwd=ROOT, env=self.env, input=password + "\n",
                                  capture_output=True, text=True, timeout=10)
        refused = reset("replacement-test-password")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("identity-verified", refused.stderr)
        verified = [*command, "--identity-verified"]
        for password in ("short", " " * 8, "x" * 257, creds["password"]):
            self.assertNotEqual(reset(password, verified).returncode, 0)
        self._request("/api/auth/me", token=token)
        changed = reset("replacement-test-password", verified)
        self.assertEqual(changed.returncode, 0, changed.stderr)
        self.assertIn("sessions revoked", changed.stdout)
        self.assertNotIn("replacement-test-password", changed.stdout + changed.stderr)
        for old in (token, legacy):
            self._request("/api/auth/me", token=old, expected=401)
            self._request("/api/notes/1001", "PUT", {"text": "denied"}, old, expected=401)
        self._request("/api/auth/login", "POST", creds, expected=401)
        creds["password"] = "replacement-test-password"
        new_token = self._request("/api/auth/login", "POST", creds)["token"]
        self.assertEqual(self._request("/api/favorites", token=new_token)["total"], 1)
        self.assertEqual(self._request("/api/cars/1001", token=new_token)["note"], "Recovery keeps this")
        self.assertEqual(self._request("/api/collections", token=new_token)["items"][0]["id"], collection)
        with closing(sqlite3.connect(self.db_path)) as con:
            self.assertEqual(con.execute("SELECT auth_version FROM users WHERE id=?", (uid,)).fetchone()[0], 1)
            con.execute("DELETE FROM users WHERE id=?", (uid,))
            con.commit()
        self._request("/api/favorites", token=new_token, expected=401)
        missing = reset("another-test-password", verified)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("User not found", missing.stderr)

    def test_user_auth_migration_and_stale_reset(self):
        with tempfile.TemporaryDirectory(prefix="encar-auth-upgrade-") as directory:
            env = {**self.env, "DB_PATH": str(Path(directory) / "legacy.db")}
            code = '''
import sys
sys.path.insert(0, 'backend')
import storage, carsdb, userdb
storage.init()
con = carsdb._connect()
con.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, created_at TEXT)')
con.execute("INSERT INTO users VALUES (1, 'legacy@example.test', 'old-hash', 'unchanged')")
con.commit(); con.close()
userdb.init()
old = userdb.get_user_by_email('legacy@example.test')
assert old['auth_version'] == 0 and userdb.session_is_current(1, 0)
assert userdb.reset_password(old, 'new-hash')
assert not userdb.reset_password(old, 'stale-hash')
userdb.init()
new = userdb.get_user_by_email('legacy@example.test')
assert new['password_hash'] == 'new-hash' and new['auth_version'] == 1
assert new['created_at'] == 'unchanged'
assert not userdb.session_is_current(1, 0) and userdb.session_is_current(1, 1)
print('PASS: legacy migration, repeated startup and stale reset protection')
'''
            result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_z_scenario_regressions(self):
        creds = {"email": "scenarios@example.test", "password": "secret123"}
        provisioned = subprocess.run([sys.executable, "-m", "backend.create_user", "--email", creds["email"], "--password-stdin"],
                                    cwd=ROOT, env=self.env, input=creds["password"] + "\n", capture_output=True, text=True)
        self.assertEqual(provisioned.returncode, 0)
        token = self._request("/api/auth/login", "POST", creds)["token"]
        for query in ("year_min=2024&year_max=2020", "price_min=2&price_max=1",
                      "mileage_max=-1", "page=0", "page_size=0"):
            self._request("/api/cars?" + query, expected=422)
        self.assertEqual(self._request("/api/cars?price_max=0")["total"], 0)
        self._request("/api/collections", "POST", {"name": "bad", "filters": {"year_min": "wrong"}}, token, expected=422)
        collection = self._request("/api/collections", "POST", {"name": "New arrivals", "filters": {"q": "Scenario"}}, token)["id"]
        for cid in range(2000, 2105):
            self._insert_car(cid, "Scenario")
        fresh = self._request(f"/api/collections/{collection}/new", token=token)
        self.assertEqual(fresh["count"], 105)
        self.assertEqual(len(fresh["items"]), 100)
        self._request(f"/api/collections/{collection}/seen", "POST", token=token)
        self._insert_car(900, "Scenario")
        fresh = self._request(f"/api/collections/{collection}/new", token=token)
        self.assertEqual(fresh["count"], 1)
        self.assertEqual(fresh["items"][0]["id"], 900)
        with closing(sqlite3.connect(self.db_path)) as con:
            con.execute("UPDATE cars SET model='Scenario', price=19000000 WHERE id=1001")
            con.commit()
        self.assertEqual(self._request(f"/api/collections/{collection}/new", token=token)["count"], 1)
        page1 = self._request("/api/cars?q=Scenario&sort=price_asc&page_size=24")
        page2 = self._request("/api/cars?q=Scenario&sort=price_asc&page_size=24&page=2")
        self.assertFalse({c["id"] for c in page1["items"]} & {c["id"] for c in page2["items"]})
        self.assertEqual(page1, self._request("/api/cars?q=Scenario&sort=price_asc&page_size=24"))
        self.assertEqual(self._request("/api/cars?car_type=missing")["total"], 0)

        second = {"email": "second@example.test", "password": "secret123"}
        result = subprocess.run([sys.executable, "-m", "backend.create_user", "--email", second["email"], "--password-stdin"],
                                cwd=ROOT, env=self.env, input=second["password"] + "\n", capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        other = self._request("/api/auth/login", "POST", second)["token"]
        self._request("/api/auth/login", "POST", {**second, "password": "incorrect"}, expected=401)
        self._request("/api/notes/1001", "PUT", {"text": "Private note"}, token)
        self._request("/api/favorites/1001", "POST", token=token)
        self.assertIsNone(self._request("/api/cars/1001", token=other)["note"])
        self.assertNotIn("note", self._request("/api/cars/1001"))
        self.assertEqual(self._request("/api/favorites", token=other)["total"], 0)
        self._request(f"/api/collections/{collection}/new", token=other, expected=404)
        self._request(f"/api/collections/{collection}/seen", "POST", token=other, expected=404)
        self._request(f"/api/collections/{collection}", "DELETE", token=other)
        self.assertEqual(self._request(f"/api/collections/{collection}/new", token=token)["count"], 1)
        self._request("/api/notes/1001", "PUT", {"text": "Edited"}, token)
        self.assertEqual(self._request("/api/cars/1001", token=token)["note"], "Edited")
        self._request("/api/notes/1001", "PUT", {"text": ""}, token)
        self.assertIsNone(self._request("/api/cars/1001", token=token)["note"])
        self._request(f"/api/collections/{collection}/seen", "POST", token=token)
        self.assertEqual(self._request(f"/api/collections/{collection}/new", token=token)["count"], 0)
        self.assertIn("last_success", self._request("/api/meta")["refresh"])

    def test_sorting_all_modes_and_missing_values(self):
        values = [(9000, 2020, 100, 20000, "2026-10-01"),
                  (9001, 2019, 200, 10000, "2026-10-03"),
                  (9002, 2021, 100, 30000, "2026-10-02"),
                  (9003, None, None, None, None)]
        for cid, year, price, mileage, date in values:
            self._insert_car(cid, "Sortcase")
            with closing(sqlite3.connect(self.db_path)) as con:
                con.execute("UPDATE cars SET year=?,price=?,mileage=?,modify_dt=? WHERE id=?", (year, price, mileage, date, cid))
                con.commit()
        expected = {"price_asc": [9002, 9000, 9001, 9003], "price_desc": [9001, 9002, 9000, 9003],
                    "year_asc": [9001, 9000, 9002, 9003], "year_desc": [9002, 9000, 9001, 9003],
                    "mileage_asc": [9001, 9000, 9002, 9003], "mileage_desc": [9002, 9000, 9001, 9003],
                    "fresh": [9001, 9002, 9000, 9003]}
        for sort, ids in expected.items():
            with self.subTest(sort=sort):
                result = self._request("/api/cars?q=Sortcase&sort=" + sort)
                self.assertEqual([c["id"] for c in result["items"]], ids)


if __name__ == "__main__":
    unittest.main(verbosity=2)
