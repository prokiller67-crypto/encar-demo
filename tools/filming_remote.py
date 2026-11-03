"""Run the five-ID filming collector in an isolated remote container.

Private connection settings live in ignored output/filming/server.json. No
production database/volume is mounted. Only the existing proxy env file is read.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = "config.py refresh.py scraper.py storage.py storage_sqlite.py storage_postgres.py postgres_connection.py backfill.py gating.py i18n_ru.py tools/filming.py".split()


def run_remote(path, phase, stop_after):
    from filming import validate, snapshot, comparison, write_json, stamp
    directory, manifest = validate(path, "live")
    settings_file = ROOT / "output/filming/server.json"
    if not settings_file.exists():
        raise ValueError("Server filming is not configured; see docs/ivr-filming-guide.md")
    settings = json.loads(settings_file.read_text())
    identity = Path(settings["identity"]).expanduser().resolve()
    if not identity.is_file():
        raise ValueError("Configured SSH identity is unavailable")
    host = settings["host"]
    if host.startswith("-") or any(c.isspace() for c in host):
        raise ValueError("Invalid SSH host")
    key = hashlib.sha256(manifest["secret"].encode()).hexdigest()[:20]
    remote = f"/opt/encar-filming/{key}"
    image = settings["image"]
    proxy_file = settings["proxy_env"]
    options = ["-i", str(identity), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15", "-o", "IPQoS=none",
               "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
               "-o", "ControlMaster=auto", "-o", "ControlPersist=120",
               "-o", "ControlPath=/private/tmp/encar-filming-%C"]
    ssh = ["ssh", *options, host]
    print("Connecting to the isolated server filming workspace...", flush=True)
    stop_requested = False
    def stop_remote(*_):
        nonlocal stop_requested
        stop_requested = True
        print("Stop requested for the isolated filming container; waiting for its checkpoint...", flush=True)
        subprocess.run([*ssh, "docker kill --signal=SIGINT " + shlex.quote("encar-filming-" + key)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop_remote)

    def execute(code, capture=False):
        result = subprocess.run([*ssh, "python3 -c " + shlex.quote(code)],
                                capture_output=capture, text=True, timeout=750)
        if result.returncode:
            raise RuntimeError("Remote filming operation failed; local public data is unchanged")
        return result.stdout

    # An unfinished remote operation must not be overwritten by another upload.
    execute("from pathlib import Path; p=Path(" + repr(remote) + "); "
            "p.parent.mkdir(mode=0o700,exist_ok=True); p.mkdir(mode=0o700,exist_ok=True); "
            "assert not p.is_symlink()")
    with tempfile.TemporaryDirectory(prefix="encar-film-transfer-") as temporary:
        temporary = Path(temporary)
        upload = temporary / "input.tar"
        with tarfile.open(upload, "w") as tar:
            for relative in SOURCES:
                tar.add(ROOT / relative, arcname="source/" + relative, recursive=False)
            tar.add(path / "session.json", arcname="session/session.json", recursive=False)
            # sqlite backup produces a consistent seed while the UI is open.
            seed = temporary / "catalog.db"
            with closing(sqlite3.connect(f"file:{directory / 'catalog.db'}?mode=ro", uri=True)) as src, closing(sqlite3.connect(seed)) as dst:
                src.backup(dst)
            tar.add(seed, arcname="session/live/catalog.db", recursive=False)
        subprocess.run(["scp", *options, "-q", str(upload), host + ":" + remote + "/input.tar"], check=True, timeout=60)
        before = snapshot(directory)
        if stop_requested:
            return 1
        print("Server filming: isolated SQLite, five IDs, 0.25 CPU / 256 MiB; no production volume", flush=True)
        program = f'''
from pathlib import Path
import fcntl,json,subprocess,tarfile
p=Path({remote!r})
with (p/'operation.lock').open('a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 with tarfile.open(p/'input.tar') as tar:
  for member in tar.getmembers():
   target=p/member.name
   assert member.isfile() and target.resolve().is_relative_to(p.resolve())
   if member.name.startswith('session/') and target.exists(): continue
   target.parent.mkdir(parents=True,exist_ok=True)
   with tar.extractfile(member) as source: target.write_bytes(source.read())
 container='encar-filming-{key}'
 args=['timeout','--signal=INT','--kill-after=30s','660s','docker','run','--rm','--name',container,
       '--user','0:0','--memory','256m','--cpus','0.25','--pids-limit','64','--read-only',
       '--tmpfs','/tmp:rw,noexec,nosuid,size=16m',
       '--cap-drop','ALL','--security-opt','no-new-privileges',
       '--env-file',{proxy_file!r},'-v',str(p/'source')+':/app:ro',
       '-v',str(p/'session')+':/private/tmp/encar-filming-{key}:rw',
       '--entrypoint','python',{image!r},'/app/tools/filming.py','run',
       '--session','/private/tmp/encar-filming-{key}','--mode','live','--phase',{phase!r},
       '--stop-after',{str(stop_after)!r},'--transport','proxy']
 with (p/'job.log').open('w') as log:
  process=subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
  for line in process.stdout:
   print(line,end='',flush=True);log.write(line);log.flush()
  code=process.wait()
 (p/'result.json').write_text(json.dumps({{'exit_code':code}}))
 with tarfile.open(p/'result.tar','w') as tar:
  for source in (p/'session/live').rglob('*'):
   if source.is_file() and (source.name=='catalog.db' or source.suffix=='.json'):
    tar.add(source,arcname=str(source.relative_to(p/'session')),recursive=False)
  tar.add(p/'result.json',arcname='result.json')
'''
        execute(program)
        download = temporary / "result.tar"
        subprocess.run(["scp", *options, "-q", host + ":" + remote + "/result.tar", str(download)], check=True, timeout=60)
        extracted = temporary / "returned"
        extracted.mkdir()
        with tarfile.open(download) as tar:
            for member in tar.getmembers():
                target = extracted / member.name
                if (not member.isfile() or not target.resolve().is_relative_to(extracted.resolve())
                        or not (member.name == "result.json" or member.name.startswith("live/"))):
                    raise ValueError("Invalid remote result archive")
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as stream:
                    target.write_bytes(stream.read())
        incoming = extracted / "live/catalog.db"
        with closing(sqlite3.connect(f"file:{incoming}?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("SELECT COUNT(*) FROM cars").fetchone()[0] > 5:
                raise ValueError("Remote filming database validation failed")
        # Merge only catalog/run tables; preserve accounts, notes and collections
        # created locally while the remote collector was running.
        with closing(sqlite3.connect(directory / "catalog.db")) as db, db:
            db.execute("ATTACH DATABASE ? AS incoming", (str(incoming),))
            for table in ("cars", "runs"):
                columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
                names = ','.join('"'+c+'"' for c in columns)
                updates = ','.join(f'"{c}"=excluded."{c}"' for c in columns if c not in {"id", "first_seen"})
                db.execute(f"INSERT INTO {table} ({names}) SELECT {names} FROM incoming.{table} WHERE true ON CONFLICT(id) DO UPDATE SET {updates}")
        for source in (extracted / "live").rglob("*.json"):
            target = directory / source.relative_to(extracted / "live")
            target.parent.mkdir(parents=True, exist_ok=True)
            write_json(target, json.loads(source.read_text()))
        result = json.loads((extracted / "result.json").read_text())
        write_json(directory / "remote-result.json", {"at": stamp(), "remote_session": key,
                   **result, "comparison": comparison(before, snapshot(directory))})
        print("Server result copied to the isolated local catalog", flush=True)
        return result["exit_code"]
