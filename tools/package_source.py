#!/usr/bin/env python3
"""Prepare a local source snapshot from explicit paths, without publishing it."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import zipfile
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
FILES = """AGENTS.md README.md requirements.txt .env.example .gitignore .dockerignore Dockerfile
compose.production.yml compose.build.yml docker-compose.yml config.py storage.py
storage_sqlite.py storage_postgres.py postgres_connection.py refresh.py scraper.py
backfill.py backfill_details.py gating.py i18n_ru.py translate.py db.py view.py
report.py liveness.py sample.py pilot.py test_backfill.py run.sh share.sh
final_application.md final_scripts.md changes.md final_video.md
nizhevyasov_application.md nizhevyasov_userscripts.md nizhevyasov_interviews_plan.md
OLD/nizhevyasov_application.md OLD/nizhevyasov_userscripts.md
render.yaml com.encar.scraper.plist web/.gitignore web/vercel.json
frontend/.gitignore frontend/package.json frontend/package-lock.json frontend/index.html frontend/vite.config.js
docs/ivr-report-draft.md docs/ivr-video-script.md docs/ivr-filming-guide.md
docs/ivr-interviews.md docs/ivr-final-checklist-2026-10-19.md
docs/ivr-project-verification-2026-10-15.md docs/server-readiness-2026-10-17.md
docs/google-login.md docs/passkeys.md docs/auth-options-2026-10-23.md
docs/feedback-kostya-2026-10-23.md docs/ivr-interview-results-2026-11-03.md
output/ivr/nizhevyasov_ivr_report_draft.docx output/ivr/video-title-cards.html
output/ivr/build_draft.py output/ivr/README.md""".split()
PATTERNS = ("backend/*.py", "backend/requirements.*", "backend/static/*.html", "frontend/src/**/*.js",
            "frontend/src/**/*.jsx", "frontend/src/**/*.css", "frontend/public/*.html",
            "frontend/tests/*.js", "tests/*.py", "tests/*.cjs", "tests/*.lock", "tools/*.py",
            "tools/*.html", "tools/*.command", ".github/workflows/*.yml", "deploy/*.md",
            "deploy/*.txt", "deploy/*.service", "deploy/*.example", "deploy/server/*.py",
            "deploy/server/*.md", "deploy/server/*.sh", "deploy/server/*.service",
            "deploy/server/*.timer", "deploy/server/*.conf", "deploy/server/*.lock", "deploy/server/*.in")
DEFERRED_DOCUMENTS = {"README.md", "final_video.md", "docs/ivr-report-draft.md",
                      "output/ivr/nizhevyasov_ivr_report_draft.docx", "output/ivr/README.md",
                      "final_report.md", "nizhevyasov_ivr_report.docx",
                      "output/ivr/nizhevyasov_ivr_report.docx"}


def private_values():
    values = set()
    for path in (ROOT / ".env", ROOT / "deploy/server/.env", ROOT / "deploy/server/proxy.env",
                 ROOT / "deploy/server/translation.env"):
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            if line.lstrip().startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip().strip("\"'")
            # This value is the public development default already documented in
            # config.py and docker-compose.yml, not a private deployment secret.
            if key.strip() == "POSTGRES_URL" and value == "postgresql://encar:encar@localhost:5432/encar":
                continue
            if re.search(r"SECRET|PASSWORD|TOKEN|PROXY|POSTGRES_URL|API_KEY", key, re.I) and len(value) >= 8:
                values.add(value.encode())
                if "://" in value:
                    try:
                        password = urlsplit(value).password
                    except ValueError:
                        password = None
                    if password and len(unquote(password)) >= 8:
                        values.add(unquote(password).encode())
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--defer-documents", action="store_true",
                        help="List final report/index documents as pending without copying their current draft bytes")
    parser.add_argument("--document", action="append", default=[],
                        help="Additional repository-relative final document to include (or defer)")
    args = parser.parse_args()
    paths = {ROOT / relative for relative in FILES}
    for pattern in PATTERNS:
        paths.update(ROOT.glob(pattern))
    paths.discard(ROOT / "docs/PROJECT_CONTEXT.md")
    final_documents = DEFERRED_DOCUMENTS | set(args.document)
    for relative in args.document:
        path = ROOT / relative
        if path.is_absolute() and not path.resolve().is_relative_to(ROOT):
            raise SystemExit("Document must be inside the repository")
        paths.add(path)
    deferred = sorted(final_documents) if args.defer_documents else []
    paths.difference_update(ROOT / relative for relative in deferred)
    secrets = private_values()
    payloads = {}
    for path in sorted(paths):
        relative = str(path.relative_to(ROOT))
        if not path.is_file() or path.is_symlink():
            raise SystemExit(f"Missing or linked source: {relative}")
        raw = path.read_bytes()
        # Check DOCX XML as well as ordinary text; never print a matched value.
        blobs = [raw]
        if path.suffix == ".docx":
            with zipfile.ZipFile(path) as doc:
                blobs += [doc.read(n) for n in doc.namelist() if n.endswith((".xml", ".rels"))]
        if any(value in blob for value in secrets for blob in blobs):
            raise SystemExit(f"Private configuration value detected in {relative}; not packaged")
        if any(re.search(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", blob) for blob in blobs):
            raise SystemExit(f"Private key detected in {relative}; not packaged")
        payloads[relative] = raw
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "kind": "working-tree-source-snapshot",
                "published": False, "final_submission": False,
                "report_status": "pending final document hashes" if deferred else "included as on disk; see report for limitations",
                "video_status": "external video link documented in final_video.md",
                "pending_final_documents": {name: None for name in deferred},
                "scope": "Current source, deployment definitions, tests, tools and school documents; no live databases, private environments, QA data or media",
                "known_private_values_scanned": len(secrets),
                "sha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in payloads.items()}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, "x", zipfile.ZIP_DEFLATED) as archive:
        for name, raw in payloads.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if name.endswith((".sh", ".command")) else 0o100644) << 16
            archive.writestr(info, raw)
        archive.writestr("SOURCE-MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"archive": str(args.output), "files": len(payloads), "bytes": args.output.stat().st_size,
                      "sha256": hashlib.sha256(args.output.read_bytes()).hexdigest(),
                      "private_value_scan": "PASS", "published": False}, indent=2))


if __name__ == "__main__":
    main()
