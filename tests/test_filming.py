"""Isolated process-level checks of filming controls and real collector code.

No request is made to Encar. Test data is clearly synthetic and disposable.
"""
from contextlib import closing
import json
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/filming.py"


class FilmingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="encar-filming-test-")
        cls.session = Path(cls.tmp.name).resolve() / "session"
        cls.cli("new")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        cls.server = subprocess.Popen([sys.executable, str(SCRIPT), "serve", "--session", str(cls.session),
                                       "--port", str(cls.port)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(80):
            if cls.server.poll() is not None:
                raise RuntimeError(cls.server.stderr.read().decode())
            try:
                with urllib.request.urlopen(cls.base + "/__filming", timeout=1) as r:
                    cls.token = re.search(r"token='([a-f0-9]+)'", r.read().decode()).group(1)
                break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Filming server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=20)
        cls.server.stderr.close()
        cls.tmp.cleanup()

    @classmethod
    def cli(cls, command, *args, expected=0):
        result = subprocess.run([sys.executable, str(SCRIPT), command, "--session", str(cls.session), *args],
                                capture_output=True, text=True, timeout=45)
        if result.returncode != expected:
            raise AssertionError(result.stdout + result.stderr)
        return result.stdout

    def request(self, path, method="GET", data=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def control(self, data, token=True):
        return self.request("/__filming/action", "POST", data,
                            {"X-Filming-Token": self.token} if token else {})

    def login(self, email="demo@example.test"):
        code, result = self.request("/api/auth/login", "POST", {"email": email, "password": "filming-only-123"})
        self.assertEqual(code, 200)
        return {"Authorization": "Bearer " + result["token"]}

    def test_new_arrival_is_real_insert_and_old_price_does_not_count(self):
        user = self.login()
        _, collection = self.request("/api/collections", "POST", {"name": "All test cars", "filters": {}, "notify": True}, user)
        cid = collection["id"]
        count = lambda: self.request(f"/api/collections/{cid}/new", headers=user)[1]["count"]
        self.assertEqual(count(), 0)
        self.assertEqual(self.control({"action": "price"})[0], 200)
        self.assertEqual(count(), 0)
        self.assertEqual(self.control({"action": "new"})[0], 200)
        self.assertEqual(count(), 1)
        self.assertEqual(self.request("/api/cars")[1]["total"], 56)
        self.assertEqual(self.control({"action": "new"})[0], 409)
        self.assertEqual(self.request(f"/api/collections/{cid}/seen", "POST", {}, user)[0], 200)
        self.assertEqual(count(), 0)
        self.assertEqual(self.request(f"/api/collections/{cid}/new", headers=self.login("second@example.test"))[0], 404)

    def test_faults_are_clearable_and_preserve_note_input_in_storage(self):
        user = self.login()
        self.request("/api/notes/5000", "PUT", {"text": "Before failure"}, user)
        self.assertEqual(self.control({"action": "fault", "preset": "note"})[0], 200)
        self.assertEqual(self.request("/api/notes/5000", "PUT", {"text": "After failure"}, user)[0], 503)
        self.assertEqual(self.request("/api/cars/5000", headers=user)[1]["note"], "Before failure")
        self.control({"action": "fault", "preset": "none"})
        self.assertEqual(self.request("/api/notes/5000", "PUT", {"text": "After retry"}, user)[0], 200)
        self.control({"action": "fault", "preset": "empty"})
        self.assertEqual(self.request("/api/cars")[1]["total"], 0)
        self.control({"action": "fault", "preset": "none"})
        self.assertGreaterEqual(self.request("/api/cars")[1]["total"], 55)

    def test_controls_require_token_and_live_database_stays_empty(self):
        self.assertEqual(self.control({"action": "price"}, token=False)[0], 403)
        with closing(sqlite3.connect(self.session / "live/catalog.db")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM cars").fetchone()[0], 0)
        self.assertEqual(self.control({"action": "run"})[0], 400)
        self.cli("new", expected=1)
        self.assertFalse((ROOT / "catalog.db").exists())

    def test_pipeline_resumes_refreshes_and_retries_failed_storage(self):
        args = ("--mode", "pipeline")
        self.cli("run", *args, "--stop-after", "2", expected=1)
        checkpoint = lambda phase: json.loads((self.session / "pipeline" / f"{phase}.json").read_text())
        self.assertEqual(len(checkpoint("initial")["done"]), 2)
        output = self.cli("run", *args)
        self.assertIn('"saved_this_run": 3', output)
        self.assertTrue(checkpoint("initial")["complete"])
        self.cli("run", *args, "--phase", "refresh", "--fault", "storage", expected=1)
        failed = checkpoint("refresh")
        self.assertEqual((len(failed["done"]), list(failed["errors"])), (4, ["7005"]))
        output = self.cli("run", *args, "--phase", "refresh")
        self.assertIn('"saved_this_run": 1', output)
        evidence_files = sorted((self.session / "pipeline/evidence").glob("*.json"))
        evidence = json.loads(evidence_files[-1].read_text())
        self.assertEqual(evidence["comparison"]["unique_ids"], 5)
        self.assertTrue(evidence["comparison"]["first_seen_preserved"])
        output = self.cli("run", *args, "--phase", "refresh", "--fault", "network")
        self.assertIn("Synthetic transient TimeoutError", output)
        self.assertIn('"saved_this_run": 5', output)

    def test_symlink_database_is_rejected_before_write(self):
        from tools.filming import validate
        target = self.session / "pipeline" / "outside-link"
        target.symlink_to(ROOT / "encar.db")
        try:
            with self.assertRaises(ValueError):
                validate(self.session, "pipeline")
        finally:
            target.unlink()

    def test_server_route_rejects_synthetic_data_before_connecting(self):
        output = self.cli("run", "--mode", "pipeline", "--transport", "server", expected=1)
        self.assertIn("limited to real filming data", output)
        output = self.cli("run", "--mode", "live", "--transport", "server", "--fault", "storage", expected=1)
        self.assertIn("limited to real filming data", output)


if __name__ == "__main__":
    unittest.main()
