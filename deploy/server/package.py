#!/usr/bin/env python3
"""Package prebuilt amd64 images and an explicit, secret-free runtime allowlist."""
import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_FILES = ["compose.production.yml"] + ["deploy/server/" + name for name in (
    "manage.py", "catalog.py", "README.md", "nginx-http.conf", "nginx-https.conf",
    "encar-refresh.service", "encar-refresh.timer", "encar-backup.service", "encar-backup.timer",
    "acceptance.sh", "encar-acceptance.service",
)]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "output/releases")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.release):
        raise SystemExit("Invalid release tag")
    args.output.mkdir(parents=True, exist_ok=True)
    archive = args.output / f"encar-{args.release}.tar"
    if archive.exists():
        raise SystemExit("Refusing to replace an existing release archive")
    images = [f"encar-{service}:{args.release}" for service in ("web", "runner", "postgres")]
    metadata = []
    for name in images:
        value = json.loads(subprocess.check_output(["docker", "image", "inspect", "--platform", "linux/amd64", name]))[0]
        if (value["Os"], value["Architecture"]) != ("linux", "amd64"):
            raise SystemExit(f"Wrong architecture: {name}")
        metadata.append({"tag": name, "id": value["Id"], "size": value["Size"]})
    with tempfile.TemporaryDirectory(prefix="encar-package-", dir=args.output) as temporary:
        release = Path(temporary) / f"encar-{args.release}"
        release.mkdir()
        for relative in RUNTIME_FILES:
            source = ROOT / relative
            if source.is_symlink():
                raise SystemExit(f"Runtime file must not be a symlink: {relative}")
            target = release / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        # Explicit source hashes identify this dirty checkout without publishing
        # its Git history, local databases, proxy credentials or user documents.
        sources = [ROOT / name for name in (
            "Dockerfile", ".dockerignore", "compose.build.yml", "config.py", "storage.py", "storage_sqlite.py", "storage_postgres.py",
            "postgres_connection.py", "i18n_ru.py", "refresh.py", "scraper.py", "backfill.py", "gating.py", "translate.py",
            "frontend/package.json", "frontend/package-lock.json", "frontend/index.html", "frontend/vite.config.js",
        )]
        sources += list((ROOT / "backend").glob("*.py")) + [ROOT / "backend/requirements.lock"]
        sources += list((ROOT / "frontend/src").rglob("*"))
        sources += [ROOT / relative for relative in RUNTIME_FILES]
        sources += [ROOT / "deploy/server/requirements-runner.lock"]
        hashes = {str(path.relative_to(ROOT)): digest(path) for path in sorted(set(sources)) if path.is_file()}
        manifest = {"release": args.release, "created_at": datetime.now(timezone.utc).isoformat(),
                    "platform": "linux/amd64", "images": metadata, "source_sha256": hashes,
                    "runtime_files": RUNTIME_FILES, "includes_secrets_or_catalog": False}
        with (release / "images.tar.gz").open("xb") as output:
            process = subprocess.Popen(["docker", "save", "--platform", "linux/amd64", *images], stdout=subprocess.PIPE)
            try:
                with gzip.GzipFile(fileobj=output, mode="wb", compresslevel=6, mtime=0) as compressed:
                    shutil.copyfileobj(process.stdout, compressed, length=1024 * 1024)
            finally:
                process.stdout.close()
                code = process.wait()
            if code:
                raise SystemExit("Docker image export failed")
        with tarfile.open(release / "images.tar.gz", "r:gz") as exported:
            descriptors = json.load(exported.extractfile("manifest.json"))
            for item in metadata:
                descriptor = next(value for value in descriptors if item["tag"] in value["RepoTags"])
                with exported.extractfile(descriptor["Config"]) as config:
                    item["config_id"] = "sha256:" + hashlib.file_digest(config, "sha256").hexdigest()
        (release / "RELEASE.json").write_text(json.dumps(manifest, indent=2) + "\n")
        lines = [f"{digest(path)}  {path.relative_to(release)}\n"
                 for path in sorted(release.rglob("*")) if path.is_file()]
        (release / "SHA256SUMS").write_text("".join(lines))
        with tarfile.open(archive, "x") as output:
            output.add(release, arcname=release.name)
    checksum = digest(archive)
    archive.with_suffix(".tar.sha256").write_text(f"{checksum}  {archive.name}\n")
    print(json.dumps({"release": str(archive), "bytes": archive.stat().st_size,
                      "sha256": checksum, "images": metadata}, indent=2))


if __name__ == "__main__":
    main()
