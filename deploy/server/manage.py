#!/usr/bin/env python3
"""Explicit, scoped Docker operations for the Encar server. No collection on up."""
import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "deploy" / "server"
POSTGRES_BASE = "postgres:16-alpine@sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea"


def domain_name(value):
    if len(value) > 253 or "." not in value or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
        for part in value.split(".")
    ):
        raise ValueError("Use a DNS hostname without a scheme, path or port")
    return value


def private_write(path, text, *, replace=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if replace else os.O_EXCL)
    with os.fdopen(os.open(path, flags, 0o600), "w") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(text)


def read_env(path):
    if path.stat().st_mode & 0o077:
        raise ValueError("Server environment must be private: chmod 600 the env file")
    values = {}
    for line in path.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        if key in values:
            raise ValueError(f"Duplicate environment key: {key}")
        values[key] = value
    for key in ("APP_SECRET", "POSTGRES_PASSWORD"):
        if not re.fullmatch(r"[0-9a-f]{64}", values.get(key, "")):
            raise ValueError(f"{key} must be an independently generated 64-character hex secret")
    if values["APP_SECRET"] == values["POSTGRES_PASSWORD"]:
        raise ValueError("Application and database secrets must differ")
    domain_name(values["APP_DOMAIN"])
    if not 1024 <= int(values["APP_PORT"]) <= 65535:
        raise ValueError("APP_PORT must be an unprivileged TCP port")
    if not 1 <= int(values.get("CATALOG_REFRESH_LIMIT", "100")) <= 100:
        raise ValueError("This shared-host release is limited to at most 100 cars per cycle")
    for key in ("POSTGRES_USER", "POSTGRES_DB"):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", values[key]):
            raise ValueError(f"Invalid {key}")
    return values


def initialize(path, domain, port, release):
    domain_name(domain)
    if not 1024 <= port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_.-]+", release):
        raise ValueError("Invalid port or release tag")
    private_write(path, "\n".join([
        f"APP_DOMAIN={domain}", f"APP_PORT={port}",
        f"APP_SECRET={secrets.token_hex(32)}", f"POSTGRES_PASSWORD={secrets.token_hex(32)}",
        "POSTGRES_USER=encar", "POSTGRES_DB=encar", "CORS_ORIGINS=",
        f"APP_IMAGE=encar-web:{release}", f"RUNNER_IMAGE=encar-runner:{release}", f"APP_REVISION={release}",
        f"POSTGRES_IMAGE=encar-postgres:{release}",
        "CATALOG_REFRESH_LIMIT=100", "",
    ]))
    print(f"Created private configuration: {path}; secrets were not printed")


def compose(path, project):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("Invalid Compose project name")
    # Do not let a developer's exported DB credentials or COMPOSE_PROFILES
    # silently override the reviewed server environment.
    values = read_env(path)
    child_env = {key: value for key, value in os.environ.items()
                 if key not in values and not key.startswith(("COMPOSE_", "MT_"))
                 and key not in {"ENCAR_PROXY_ENV_FILE", "CATALOG_PROXY_URL", "BACKFILL_PROXY_URL",
                                 "ENCAR_TRANSLATION_ENV_FILE", "GOOGLE_TRANSLATE_API_KEY", "MYMEMORY_EMAIL"}}
    proxy_file = path.parent / "proxy.env"
    if proxy_file.exists() and proxy_file.stat().st_mode & 0o077:
        raise ValueError("Proxy configuration must be private: chmod 600 the proxy file")
    child_env["ENCAR_PROXY_ENV_FILE"] = str(proxy_file)
    translation_file = path.parent / "translation.env"
    if translation_file.exists() and translation_file.stat().st_mode & 0o077:
        raise ValueError("Translation configuration must be private: chmod 600 the file")
    child_env["ENCAR_TRANSLATION_ENV_FILE"] = str(translation_file)
    return ["docker", "compose", "--project-name", project, "--env-file", str(path),
            "-f", str(ROOT / "compose.production.yml")], child_env, values


def execute(base, env, *args, **kwargs):
    return subprocess.run([*base, *args], env=env, cwd=ROOT, check=True, **kwargs)


def translate_descriptions(base, env, project, *, apply=False):
    job = "translation-job" if apply else "translation-status"
    execute(base, env, "run", "--rm", "-T", "--no-deps", "--pull", "never",
            "--name", f"{project}-{job}", "--entrypoint", "python", "runner",
            "/app/translate.py", "--state-dir", "/state/translation", *(["--apply"] if apply else []))


def backup(base, env, values, destination):
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = destination.with_suffix(destination.suffix + ".partial")
    if destination.exists():
        raise ValueError("Refusing to replace an existing backup")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
            execute(base, env, "exec", "-T", "postgres", "pg_dump", "-U", values["POSTGRES_USER"],
                    "-d", values["POSTGRES_DB"], "--format=custom", "--no-owner", "--no-privileges",
                    stdout=output)
            output.flush()
            os.fsync(output.fileno())
        if temporary.stat().st_size < 100:
            raise ValueError("Database backup is unexpectedly small")
        temporary.rename(destination)
    finally:
        temporary.unlink(missing_ok=True)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    print(json.dumps({"backup": str(destination), "bytes": destination.stat().st_size, "sha256": digest}))


def retain_backups(directory, keep):
    # Only prune our timestamp-named dumps after a new backup has succeeded.
    files = sorted(path for path in directory.glob("*.dump")
                   if re.fullmatch(r"\d{8}T\d{6}Z\.dump", path.name))
    for path in files[:-keep]:
        path.unlink()


def restore(base, env, values, source):
    # Never drop a live database. Recovery uses a new, empty Encar volume/project.
    result = execute(base, env, "exec", "-T", "postgres", "psql", "-U", values["POSTGRES_USER"],
        "-d", values["POSTGRES_DB"], "-v", "ON_ERROR_STOP=1", "-Atc",
        "SELECT count(*) FROM pg_tables WHERE schemaname='public'", capture_output=True, text=True)
    if result.stdout.strip() != "0":
        raise ValueError("Restore requires an empty database; existing data will not be replaced")
    with source.open("rb") as data:
        execute(base, env, "exec", "-T", "postgres", "pg_restore", "-U", values["POSTGRES_USER"],
                "-d", values["POSTGRES_DB"], "--single-transaction", "--no-owner", "--no-privileges", stdin=data)
    print("Restore completed into the empty Encar database")


def render(values, destination):
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("nginx-http.conf", "nginx-https.conf"):
        text = (SERVER / name).read_text().replace("APP_DOMAIN", values["APP_DOMAIN"])
        text = text.replace("APP_PORT", values["APP_PORT"])
        (destination / name).write_text(text)
    print(f"Rendered Nginx sites: {destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=SERVER / ".env")
    parser.add_argument("--project", default="encar")
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--domain", required=True)
    init.add_argument("--port", type=int, default=8018)
    init.add_argument("--release", default="local")
    for name in ("validate", "build", "up", "db-up", "stop", "status", "check-source",
                 "refresh", "refresh-daily", "freeze", "refresh-same", "verify", "set-proxy", "render-nginx",
                 "translation-status", "translate"):
        sub.add_parser(name)
    translation_key = sub.add_parser("set-translation-key")
    translation_key.add_argument("--key-stdin", action="store_true")
    translation_free = sub.add_parser("set-translation-free")
    translation_free.add_argument("--email-stdin", action="store_true")
    user = sub.add_parser("create-user")
    user.add_argument("--email", required=True)
    user.add_argument("--password-stdin", action="store_true")
    save = sub.add_parser("backup")
    save.add_argument("--output", type=Path, help="Custom backup path; never pruned automatically")
    evidence = sub.add_parser("evidence")
    evidence.add_argument("--output", type=Path, required=True)
    load = sub.add_parser("restore")
    load.add_argument("source", type=Path)
    args = parser.parse_args()
    path = args.env_file.resolve()
    if args.action == "init":
        initialize(path, args.domain, args.port, args.release)
        return
    base, env, values = compose(path, args.project)
    if args.action == "set-translation-free":
        email = (sys.stdin.read() if args.email_stdin else input("MyMemory contact email (blank for anonymous): ")).strip()
        if email and not re.fullmatch(r"[^\s@=]+@[^\s@=]+\.[^\s@=]+", email):
            raise ValueError("Invalid contact email")
        private_write(path.parent / "translation.env",
                      f"MT_PROVIDER=mymemory\nMYMEMORY_EMAIL={email}\nMT_MAX_CHARS_24H={45000 if email else 4500}\n", replace=True)
        print("Saved private MyMemory configuration; no key, card or paid fallback")
    elif args.action == "set-translation-key":
        value = (sys.stdin.read() if args.key_stdin else getpass.getpass("Google Translation API key (hidden): ")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,256}", value):
            raise ValueError("Invalid API key format")
        private_write(path.parent / "translation.env",
                      f"MT_PROVIDER=google\nGOOGLE_TRANSLATE_API_KEY={value}\nMT_MAX_CHARS_31D=450000\n", replace=True)
        print("Saved private translation configuration; key was not printed")
    elif args.action in {"translation-status", "translate"}:
        translate_descriptions(base, env, args.project, apply=args.action == "translate")
    elif args.action == "set-proxy":
        value = getpass.getpass("Authenticated HTTP(S) proxy URL (hidden): ").strip()
        proxy = urlparse(value)
        if proxy.scheme not in {"http", "https"} or not all((proxy.hostname, proxy.username, proxy.password)):
            raise ValueError("An authenticated HTTP(S) proxy is required")
        if any(character in value for character in "\r\n\x00"):
            raise ValueError("Proxy URL must be one line")
        private_write(path.parent / "proxy.env", f"CATALOG_PROXY_URL={value}\n", replace=True)
        print("Saved private runner-only proxy configuration")
    elif args.action == "render-nginx":
        render(values, path.parent / "generated")
    elif args.action == "validate":
        execute(base, env, "config", "--quiet")
        print("Server configuration valid; no services started")
    elif args.action == "build":
        execute(base, env, "-f", str(ROOT / "compose.build.yml"), "build", "app", "runner")
        subprocess.run(["docker", "pull", "--platform", "linux/amd64", POSTGRES_BASE], check=True)
        subprocess.run(["docker", "tag", POSTGRES_BASE, values["POSTGRES_IMAGE"]], check=True)
    elif args.action in {"up", "db-up"}:
        execute(base, env, "up", "-d", "--no-build", "--pull", "never", "--wait",
                "--wait-timeout", "120", "app" if args.action == "up" else "postgres")
    elif args.action == "stop":
        execute(base, env, "stop", "app", "postgres")
    elif args.action == "status":
        execute(base, env, "ps")
        execute(base, env, "exec", "-T", "app", "python", "-m", "deploy.server.catalog", "status")
    elif args.action == "create-user":
        options = ["-T"] if args.password_stdin else []
        execute(base, env, "exec", *options, "app", "python", "-m", "backend.create_user",
                "--email", args.email, *(["--password-stdin"] if args.password_stdin else []))
    elif args.action in {"freeze", "verify"}:
        execute(base, env, "run", "--rm", "-T", "--no-deps", "--pull", "never", "--entrypoint", "python",
                "runner", "-m", "deploy.server.catalog", args.action)
    elif args.action == "evidence":
        result = execute(base, env, "run", "--rm", "-T", "--no-deps", "--pull", "never", "--entrypoint", "python",
                         "runner", "-m", "deploy.server.catalog", "evidence", capture_output=True, text=True)
        value = json.loads(result.stdout)
        private_write(args.output.resolve(), json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        print(f"Saved acceptance evidence: {args.output.resolve()}")
    elif args.action in {"check-source", "refresh", "refresh-daily", "refresh-same"}:
        command = ["--check-source"] if args.action == "check-source" else ["--limit", values["CATALOG_REFRESH_LIMIT"]]
        if args.action == "refresh-same":
            command += ["--ids-file", "/state/acceptance-ids.json", "--checkpoint", "/state/acceptance-refresh.json"]
        elif args.action == "refresh-daily":
            command += ["--maintain-size", "--checkpoint", "/state/daily-refresh.json"]
        execute(base, env, "run", "--rm", "-T", "--no-deps", "--pull", "never", "--name", f"{args.project}-refresh-job",
                "runner", *command)
        if args.action == "refresh-daily" and Path(env["ENCAR_TRANSLATION_ENV_FILE"]).exists():
            translate_descriptions(base, env, args.project, apply=True)
    elif args.action == "backup":
        destination = args.output or path.parent / "backups" / (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + ".dump")
        backup(base, env, values, destination.resolve())
        if args.output is None:
            retain_backups(destination.parent, 7)
    elif args.action == "restore":
        restore(base, env, values, args.source.resolve())


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError, FileExistsError, PermissionError) as exc:
        raise SystemExit(str(exc)) from None
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
