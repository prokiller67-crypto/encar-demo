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
        self.assertNotIn("/api/auth/register", schema["paths"])
        self._request("/api/auth/register", "POST", creds, expected=405)
        provisioned = subprocess.run(
            [
                sys.executable, "-m", "backend.create_user",
                "--email", creds["email"], "--password-stdin",
            ],
            cwd=ROOT,
            env=self.env,
            input=creds["password"] + "\n",
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(provisioned.returncode, 0, provisioned.stderr)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
