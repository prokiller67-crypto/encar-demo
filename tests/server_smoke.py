"""Test prebuilt server images in disposable Docker projects; no live scraping."""
import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.server import manage


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port, path, method="GET", payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as response:
        raw = response.read()
        return json.loads(raw) if "application/json" in response.headers.get("Content-Type", "") else raw.decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    args = parser.parse_args()
    project = "encar-test-" + secrets.token_hex(5)
    projects = []
    with tempfile.TemporaryDirectory(prefix=project + "-") as temporary:
        directory = Path(temporary)
        env_file = directory / "primary" / ".env"
        port = free_port()
        manage.initialize(env_file, "encar.example.test", port, args.release)
        env_file.write_text(env_file.read_text().replace("POSTGRES_DB=encar", "POSTGRES_DB=encar_test_" + project[-10:]))
        base, env, values = manage.compose(env_file, project)
        projects.append((base, env))
        def op(*command, expected=0, **kwargs):
            result = subprocess.run([sys.executable, str(ROOT / "deploy/server/manage.py"),
                                     "--env-file", str(env_file), "--project", project, *command],
                                    cwd=ROOT, capture_output=True, text=True, **kwargs)
            if result.returncode != expected:
                raise AssertionError(f"{command[0]} failed: {result.stdout}\n{result.stderr}")
            return result.stdout + result.stderr
        def fixture(stage):
            manage.execute(base, env, "run", "--rm", "-T", "--no-deps", "--pull", "never", "--entrypoint", "python",
                           "-e", "ENCAR_CONTAINER_TEST=1", "-v", f"{ROOT / 'tests/server_fixture.py'}:/tmp/server_fixture.py:ro",
                           "runner", "/tmp/server_fixture.py", stage)
        try:
            op("up")
            health = request(port, "/api/health")
            assert health["backend"] == "postgres" and health["inventory_count"] == 0
            assert health["revision"] == args.release
            services = manage.execute(base, env, "ps", "--all", "--services", capture_output=True, text=True).stdout.split()
            assert set(services) == {"app", "postgres"}, "Starting the site must not collect anything"
            page = request(port, "/")
            asset = re.search(r'src="(/assets/[^" ]+\.js)"', page).group(1)
            assert len(request(port, asset)) > 10000
            print("PASS: healthy empty PostgreSQL, matching revision, built frontend, collector not started", flush=True)

            fixture("first")
            assert request(port, "/api/cars")["total"] == 2
            assert request(port, "/api/cars/10")["price_krw"] == 18000000
            op("freeze")
            time.sleep(1.1)
            fixture("second")
            result = op("verify")
            assert '"database_refresh": "PASS"' in result and '"price_changes": 2' in result
            assert request(port, "/api/cars/10")["price_krw"] == 19000000
            evidence = directory / "acceptance.json"
            op("evidence", "--output", str(evidence))
            assert json.loads(evidence.read_text())["verification"]["refetched"] == 2
            print("PASS: two fake refresh cycles, same IDs, changed prices visible through the real API", flush=True)

            creds = {"email": "server-smoke@example.test", "password": secrets.token_urlsafe(24)}
            registered = request(port, "/api/auth/register", "POST", creds)
            assert request(port, "/api/auth/me", token=registered["token"])["email"] == creds["email"]
            def register_again(_):
                try:
                    request(port, "/api/auth/register", "POST", {
                        "email": "race@example.test", "password": "test-race-password"})
                    return 201
                except urllib.error.HTTPError as error:
                    error.close()
                    return error.code
            with ThreadPoolExecutor(max_workers=6) as pool:
                assert sorted(pool.map(register_again, range(6))) == [201, 409, 409, 409, 409, 409]
            print("PASS: public registration, automatic session and atomic duplicate protection on PostgreSQL", flush=True)
            token = request(port, "/api/auth/login", "POST", creds)["token"]
            request(port, "/api/favorites/10", "POST", token=token)
            request(port, "/api/notes/10", "PUT", {"text": "Keep across restarts"}, token)
            op("stop")
            op("up")
            assert request(port, "/api/auth/me", token=token)["email"] == creds["email"]
            assert request(port, "/api/favorites", token=token)["total"] == 1
            assert request(port, "/api/cars/10", token=token)["note"] == "Keep across restarts"
            print("PASS: restart retains catalog, login token, favorite and private note", flush=True)

            old_token, old_password = token, creds["password"]
            creds["password"] = secrets.token_urlsafe(24)
            reset = subprocess.run([*base, "exec", "-T", "app", "python", "backend/reset_password.py",
                                    "--email", creds["email"], "--identity-verified", "--password-stdin"],
                                   env=env, cwd=ROOT, input=creds["password"] + "\n", capture_output=True, text=True)
            assert reset.returncode == 0 and "sessions revoked" in reset.stdout
            for path, payload, expired_token in (("/api/auth/me", None, old_token),
                    ("/api/auth/login", {**creds, "password": old_password}, None)):
                try:
                    request(port, path, "POST" if payload else "GET", payload, expired_token)
                    raise AssertionError("Old credential remained valid after reset")
                except urllib.error.HTTPError as error:
                    error.close()
                    assert error.code == 401
            token = request(port, "/api/auth/login", "POST", creds)["token"]
            assert request(port, "/api/favorites", token=token)["total"] == 1
            assert request(port, "/api/cars/10", token=token)["note"] == "Keep across restarts"
            print("PASS: operator reset on PostgreSQL revokes old sessions and password, preserves private data", flush=True)

            # Missing credentials must fail before either network or database work.
            failed = subprocess.run([*base, "run", "--rm", "-T", "--no-deps", "--pull", "never", "runner", "--check-source"],
                                    env=env, cwd=ROOT, capture_output=True, text=True)
            assert failed.returncode != 0
            assert "proxy" in (failed.stdout + failed.stderr).lower()
            assert request(port, "/api/health")["inventory_count"] == 2

            dump = directory / "backup.dump"
            op("backup", "--output", str(dump))
            assert dump.stat().st_mode & 0o777 == 0o600
            assert "empty database" in op("restore", str(dump), expected=1)
            print("PASS: missing proxy fails closed; private backup; populated database restore refused", flush=True)

            restore_env = directory / "restore" / ".env"
            restore_port = free_port()
            manage.initialize(restore_env, "restore.example.test", restore_port, args.release)
            restore_base, restore_child, restore_values = manage.compose(restore_env, project + "-restore")
            projects.append((restore_base, restore_child))
            manage.execute(restore_base, restore_child, "up", "-d", "--no-build", "--pull", "never", "--wait", "postgres")
            # The image's Unix-socket health check can pass for its temporary
            # init server. Wait for the final TCP listener before restoring.
            deadline = time.monotonic() + 30
            while True:
                ready = subprocess.run([*restore_base, "exec", "-T", "postgres", "sh", "-c",
                    'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT 1"'],
                    env=restore_child, capture_output=True, text=True)
                if ready.returncode == 0:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError("Restore database did not finish initialization: " + ready.stderr)
                time.sleep(0.5)
            manage.restore(restore_base, restore_child, restore_values, dump)
            manage.execute(restore_base, restore_child, "up", "-d", "--no-build", "--pull", "never", "--wait", "app")
            restored = request(restore_port, "/api/auth/login", "POST", creds)["token"]
            assert request(restore_port, "/api/favorites", token=restored)["total"] == 1
            assert request(restore_port, "/api/cars/10", token=restored)["note"] == "Keep across restarts"
            assert request(restore_port, "/api/health")["inventory_count"] == 2
            print("PASS: actual pg_dump/pg_restore recovery preserves catalog, user, favorite and note", flush=True)

            ids = manage.execute(base, env, "ps", "-q", capture_output=True, text=True).stdout.split()
            subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} | {{.MemUsage}} | {{.CPUPerc}}", *ids], check=True)
            print("Server container smoke: PASS (isolated projects; no live source requests)", flush=True)
        finally:
            for scoped_base, scoped_env in reversed(projects):
                # Each project name and env file was created by this test above.
                subprocess.run([*scoped_base, "--profile", "tools", "down", "--volumes", "--remove-orphans"], env=scoped_env,
                               cwd=ROOT, check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
