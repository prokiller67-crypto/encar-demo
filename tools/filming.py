#!/usr/bin/env python3
"""Local-only filming workspaces. No production DB or application test hooks.

Each session owns three SQLite databases: live, synthetic UI, and synthetic
collector. Only an explicit live job can contact Encar. Old sessions are kept.
"""
import argparse
from contextlib import ExitStack, asynccontextmanager, closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MODES = ("synthetic", "live", "pipeline")
EMAIL = "demo@example.test"
PASSWORD = "filming-only-123"


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def session_path(value):
    path = Path(value).absolute()
    if path != path.resolve():
        raise ValueError("Session path must not contain symlinks")
    allowed = [ROOT / "output/filming", Path(tempfile.gettempdir()).resolve(), Path("/private/tmp")]
    if not any(path.is_relative_to(base) and path != base for base in allowed):
        raise ValueError("Session must be inside output/filming or a temporary directory")
    return path


def validate(path, mode):
    path = session_path(path)
    if mode not in MODES:
        raise ValueError("Unknown filming environment")
    manifest = path / "session.json"
    if manifest.is_symlink():
        raise ValueError("Invalid session marker")
    data = json.loads(manifest.read_text())
    if data.get("kind") != "encar-filming-v1":
        raise ValueError("Not a filming session")
    directory = path / mode
    # No writable path may be redirected to another session or a real database.
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("Missing isolated directory")
    if any(p.is_symlink() for p in directory.rglob("*")):
        raise ValueError("Symlinks are forbidden in filming state")
    return directory, data


def configure(path, mode):
    directory, manifest = validate(path, mode)
    if "config" in sys.modules:
        raise RuntimeError("Choose isolated storage before importing the application")
    os.environ.update(DB_BACKEND="sqlite", DB_PATH=str(directory / "catalog.db"),
                      POSTGRES_URL="", APP_ENV="production", CORS_ORIGINS="",
                      APP_SECRET=hashlib.sha256((manifest["secret"] + mode).encode()).hexdigest(),
                      PROXY_URL="", HTTP_PROXY="http://127.0.0.1:9",
                      HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="127.0.0.1,localhost")
    return directory, manifest


def car_row(cid, *, new=False):
    import storage
    row = dict.fromkeys(storage.CARS_COLUMNS)
    i = max(0, cid - 5000)
    image = lambda color: "data:image/svg+xml," + quote(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="400"><rect width="640" height="400" fill="{color}"/>'
        '<text x="35" y="210" fill="white" font-size="30">SYNTHETIC TEST CAR</text></svg>')
    row.update(id=cid, make=["현대", "기아", "BMW"][i % 3],
               manufacturer_en=["Hyundai", "Kia", "BMW"][i % 3],
               model="TEST NEW arrival" if new else f"TEST model {i:02}", model_group_en="TEST model",
               year=2015+i % 11, year_month=f"{2015+i % 11}01", price=10000000+i*100000,
               mileage=10000+i*1000, fuel="가솔린", transmission="오토", color="검정색",
               address="서울", car_type="domestic" if i % 3 != 2 else "import",
               displacement=2000, seat_count=5, modify_dt=stamp(), first_seen=stamp(), last_seen=stamp(),
               description="Synthetic filming fixture; not an Encar listing.",
               photo_urls=json.dumps([] if cid == 5054 else [image("#325782"), image("#845532")]))
    return row


def seed(path, mode):
    directory, _ = configure(path, mode)
    if (directory / "catalog.db").exists():
        raise ValueError("Refusing to seed an existing database")
    import storage
    from backend import main as api
    storage.init()
    api.userdb.init()
    for email in (EMAIL, "second@example.test"):
        api.userdb.create_user(email, api.auth.hash_password(PASSWORD))
    if mode == "synthetic":
        storage.upsert_cars([car_row(cid) for cid in range(5000, 5055)])
        for cid in range(5000, 5055):
            storage.update_description_ru(cid, "Синтетическое объявление для демонстрации интерфейса.")
        storage.write_run(stamp(), stamp(), "ok", 55, 200, "Synthetic fixture import; no source request")
    print(json.dumps({"environment": mode, "seeded_cars": 55 if mode == "synthetic" else 0}))


def create_session(path):
    path = session_path(path)
    path.mkdir(parents=True, exist_ok=False)
    os.chmod(path, 0o700)
    write_json(path / "session.json", {"kind": "encar-filming-v1", "created": stamp(),
                                      "secret": secrets.token_hex(32)})
    os.chmod(path / "session.json", 0o600)
    for mode in MODES:
        (path / mode).mkdir()
        subprocess.run([sys.executable, __file__, "seed", "--session", str(path), "--mode", mode], check=True)
    print(f"Session ready: {path}", flush=True)


def snapshot(directory):
    with closing(sqlite3.connect(f"file:{directory / 'catalog.db'}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        cars = [dict(r) for r in db.execute("SELECT id,price,first_seen,last_seen FROM cars ORDER BY id")]
        runs = [dict(r) for r in db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 3")]
    return {"captured_at": stamp(), "count": len(cars), "cars": cars, "runs": runs}


def comparison(before, after):
    old, new = ({r["id"]: r for r in s["cars"]} for s in (before, after))
    shared = old.keys() & new.keys()
    return {"before": len(old), "after": len(new), "unique_ids": len(new),
            "added": sorted(new.keys()-old.keys()), "removed": sorted(old.keys()-new.keys()),
            "first_seen_preserved": all(old[c]["first_seen"] == new[c]["first_seen"] for c in shared),
            "last_seen_increased": sum(new[c]["last_seen"] > old[c]["last_seen"] for c in shared),
            "price_changes": sum(old[c]["price"] != new[c]["price"] for c in shared)}


def collector(path, mode, phase, stop_after=0, fault="none", transport="proxy"):
    if transport == "server":
        if mode != "live" or fault != "none":
            raise ValueError("Server transport is limited to real filming data")
        from filming_remote import run_remote
        return run_remote(path, phase, stop_after)
    if mode == "synthetic" or (mode == "live" and fault != "none"):
        raise ValueError("Fault injection is restricted to the synthetic collector")
    directory, _ = configure(path, mode)
    import refresh
    import scraper
    import storage
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with (directory / "collector.lock").open("a") as lock, ExitStack() as stack:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deadline = threading.Timer(600, stop.set)
        deadline.daemon = True
        deadline.start()
        stack.callback(deadline.cancel)
        initial = directory / "initial.json"
        checkpoint = directory / f"{phase}.json"
        if phase == "initial" and initial.exists() and json.loads(initial.read_text()).get("complete"):
            raise ValueError("Initial cycle already complete; use refresh or create a new session")
        if phase == "refresh" and (not initial.exists() or not json.loads(initial.read_text()).get("complete")):
            raise ValueError("Complete the initial five-car cycle first")
        print(f"Environment: {mode}; phase: {phase}; maximum selected cars: 5", flush=True)
        print("REAL Encar requests" if mode == "live" else "SYNTHETIC RESPONSES; no Encar traffic", flush=True)
        if mode == "live":
            get = refresh.make_client(transport)
        else:
            stack.enter_context(patch.object(scraper, "sleep_jitter", lambda: time.sleep(0.15)))
            calls = 0
            def get(url, headers=None):
                nonlocal calls
                calls += 1
                if fault == "network" and calls == 1:
                    print("Synthetic transient TimeoutError; normal retry policy follows", flush=True)
                    raise TimeoutError("synthetic")
                if "/search/" in url:
                    return 200, json.dumps({"Count": 5, "SearchResults": [{"Id": cid} for cid in range(7001, 7006)]})
                return 200, json.dumps({"category": {"modelName": "SYNTHETIC pipeline", "manufacturerName": "Test", "yearMonth": 202101},
                                        "spec": {"mileage": 42000}, "advertisement": {"price": 1900 if phase == "refresh" else 1800},
                                        "contents": {"text": "Synthetic collector response; not a real listing."}})
        ids_file = directory / "ids.json"
        if not ids_file.exists():
            print("Selecting five source IDs; waiting for source response...", flush=True)
            ids = refresh.discover(get, refresh.config.SEARCH_Q, 5, {"last_code": None})
            if len(ids) != 5:
                raise ValueError("Source did not provide five IDs")
            write_json(ids_file, ids)
        ids = json.loads(ids_file.read_text())
        if len(ids) != 5 or len(set(ids)) != 5 or any(type(i) is not int or i <= 0 for i in ids):
            raise ValueError("Expected five fixed positive IDs")
        saved = 0
        original = storage.upsert_cars
        def save(rows):
            nonlocal saved
            if fault == "storage" and rows[0]["id"] == ids[-1]:
                raise OSError("Synthetic write failure")
            original(rows)
            saved += len(rows)
            if stop_after and saved >= stop_after:
                print(f"Cooperative stop requested after {saved} saved cars", flush=True)
                stop.set()
        stack.enter_context(patch.object(storage, "upsert_cars", save))
        before = snapshot(directory)
        # Avoid ambiguous equal timestamps when a rehearsal is immediately replayed.
        if before["cars"]:
            time.sleep(1.05)
        result = refresh.run_cycle(get, checkpoint=checkpoint, ids=ids, limit=5, stop=stop)
        after = snapshot(directory)
        evidence = {"environment": mode, "phase": phase, "fault": fault, "stop_after": stop_after,
                    "source": "live" if mode == "live" else "synthetic", "before": before,
                    "after": after, "summary": result, "comparison": comparison(before, after),
                    "checkpoint": json.loads(checkpoint.read_text())}
        evidence_dir = directory / "evidence"
        evidence_dir.mkdir(exist_ok=True)
        name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json"
        write_json(evidence_dir / name, evidence)
        print(json.dumps(evidence["comparison"], ensure_ascii=False), flush=True)
        print(f"Evidence saved: {name}", flush=True)
        return 0 if result["status"] == "ok" else 1


def create_app(path, mode):
    directory, manifest = configure(path, mode)
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, JSONResponse
    from backend import main as api
    import storage
    # UI tests use the application's documented FX fallback, without network.
    api.fx._fetch_live = lambda: (None, None)
    state = {"process": None, "log": None}
    mutex = threading.Lock()
    @asynccontextmanager
    async def lifespan(_app):
        yield
        process = state["process"]
        if process is not None and process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if state["log"]:
            state["log"].close()
    app = FastAPI(title="Local filming controls", lifespan=lifespan)
    token = hashlib.sha256((manifest["secret"] + mode + "controls").encode()).hexdigest()
    label = "РЕАЛЬНЫЕ ДАННЫЕ — отдельная съёмочная база" if mode == "live" else "ТЕСТОВЫЙ СТЕНД — СИНТЕТИЧЕСКИЕ ДАННЫЕ"

    @app.middleware("http")
    async def local_only(request, call_next):
        host = request.headers.get("host", "").split(":")[0]
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return JSONResponse({"detail": "Local filming only"}, status_code=403)
        if request.url.path.startswith("/api/") and mode == "synthetic":
            faults = json.loads((directory / "faults.json").read_text()) if (directory / "faults.json").exists() else {}
            if faults.get("empty") and request.url.path == "/api/cars":
                return JSONResponse({"total": 0, "items": [], "page": 1, "page_size": 24})
            if request.method == faults.get("method") and request.url.path.startswith(faults.get("path", "NONE")):
                return JSONResponse({"detail": "Тестовый сбой: повторите действие."}, status_code=503)
        return await call_next(request)

    @app.get("/__filming", response_class=HTMLResponse)
    def panel():
        page = (ROOT / "tools/filming-panel.html").read_text()
        return page.replace("__LABEL__", label).replace("__MODE__", mode).replace("__TOKEN__", token)

    @app.get("/", response_class=HTMLResponse)
    def catalog():
        page = (ROOT / "frontend/dist/index.html").read_text()
        badge = '<div style="position:fixed;bottom:0;left:0;right:0;z-index:2147483647;padding:7px;background:#fff1a6;color:#161616;font:14px Arial;text-align:center">' + label + ' · <a href="/__filming" target="_blank">Панель съёмки</a></div>'
        return page.replace("</body>", badge + "</body>")

    @app.get("/__filming/status")
    def status():
        process = state["process"]
        log = directory / "job.log"
        result = snapshot(directory)
        result.update(environment=mode, session=path.name, busy=process is not None and process.poll() is None,
                      exit_code=process.poll() if process else None,
                      log=log.read_text()[-14000:] if log.exists() else "",
                      checkpoints={p.stem: json.loads(p.read_text()) for p in directory.glob("*.json") if p.stem in {"initial", "refresh"}},
                      faults=json.loads((directory / "faults.json").read_text()) if (directory / "faults.json").exists() else {})
        return result

    @app.post("/__filming/action")
    async def action(request: Request):
        if not secrets.compare_digest(request.headers.get("x-filming-token", ""), token):
            raise HTTPException(403, "Missing local control token")
        data = await request.json()
        name = data.get("action")
        with mutex:
            process = state["process"]
            busy = process is not None and process.poll() is None
            if name == "stop":
                if busy:
                    process.send_signal(signal.SIGINT)
                return {"ok": True, "message": "Остановка запрошена; дождись сохранения прогресса."}
            if busy:
                raise HTTPException(409, "Сбор уже выполняется")
            if name == "run":
                phase, fault = data.get("phase", "initial"), data.get("fault", "none")
                stop_after, transport = data.get("stop_after", 0), data.get("transport", "proxy")
                if mode == "synthetic" or phase not in {"initial", "refresh"} or fault not in {"none", "network", "storage"} or stop_after not in (0, 2) or transport not in {"proxy", "direct", "server"}:
                    raise HTTPException(400, "Invalid collector action")
                if mode == "live" and fault != "none":
                    raise HTTPException(400, "Synthetic faults cannot be used with live data")
                if state["log"]:
                    state["log"].close()
                state["log"] = (directory / "job.log").open("w")
                cmd = [sys.executable, __file__, "run", "--session", str(path), "--mode", mode,
                       "--phase", phase, "--stop-after", str(stop_after), "--fault", fault, "--transport", transport]
                state["process"] = subprocess.Popen(cmd, stdout=state["log"], stderr=subprocess.STDOUT, start_new_session=True)
                return {"ok": True, "message": "Запущен отдельный съёмочный цикл по пяти ID."}
            if mode != "synthetic":
                raise HTTPException(400, "UI fixtures are restricted to the synthetic database")
            if name == "new":
                if api.db.get_car(4000):
                    raise HTTPException(409, "Новинка уже добавлена; для новой записи создай новую сессию")
                user = api.userdb.get_user_by_email(EMAIL)
                if not any(c["filters"] == {} for c in api.userdb.list_collections(user["id"])):
                    raise HTTPException(409, "Сначала войди как demo@example.test и сохрани подборку без фильтров")
                storage.upsert_cars([car_row(4000, new=True)])
            elif name == "price":
                row = api.db.get_car(5000)
                row.update(price=row["price"] + 100000, last_seen=stamp())
                storage.upsert_cars([row])
            elif name == "fault":
                presets = {"none": {}, "empty": {"empty": True}, "catalog": {"method": "GET", "path": "/api/cars"},
                           "card": {"method": "GET", "path": "/api/cars/"}, "favorite": {"method": "POST", "path": "/api/favorites/"},
                           "note": {"method": "PUT", "path": "/api/notes/"}, "collection": {"method": "POST", "path": "/api/collections"},
                           "new": {"method": "GET", "path": "/api/collections/"}}
                if data.get("preset") not in presets:
                    raise HTTPException(400, "Unknown fault")
                write_json(directory / "faults.json", presets[data["preset"]])
            else:
                raise HTTPException(400, "Unknown action")
            return {"ok": True, "message": "Состояние изменено. Повтори действие в каталоге."}

    app.mount("/", api.app)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("new", "seed", "serve", "run"))
    parser.add_argument("--session", type=Path)
    parser.add_argument("--mode", choices=MODES, default="synthetic")
    parser.add_argument("--port", type=int, default=8121)
    parser.add_argument("--phase", choices=("initial", "refresh"), default="initial")
    parser.add_argument("--stop-after", type=int, choices=(0, 2), default=0)
    parser.add_argument("--fault", choices=("none", "network", "storage"), default="none")
    parser.add_argument("--transport", choices=("proxy", "direct", "server"), default="proxy")
    args = parser.parse_args()
    if args.command == "new":
        path = args.session or ROOT / "output/filming" / datetime.now().strftime("session-%Y%m%d-%H%M%S-%f")
        create_session(path)
        return 0
    if not args.session:
        parser.error("--session is required")
    path = session_path(args.session)
    if args.command == "seed":
        seed(path, args.mode)
    elif args.command == "run":
        return collector(path, args.mode, args.phase, args.stop_after, args.fault, args.transport)
    else:
        import uvicorn
        if not (ROOT / "frontend/dist/index.html").exists():
            raise ValueError("Build frontend first: npm --prefix frontend run build")
        print(f"Filming panel: http://127.0.0.1:{args.port}/__filming", flush=True)
        uvicorn.run(create_app(path, args.mode), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Network and DB exception strings can include secrets. Log only safe types.
        message = str(exc) if isinstance(exc, (ValueError, FileExistsError)) else type(exc).__name__
        print(f"Filming stopped: {message}", flush=True)
        raise SystemExit(1)
