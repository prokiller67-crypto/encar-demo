"""Isolated browser acceptance fixture. Never point this at an existing database.

Run with a new --data-dir under the OS temporary directory. A faults.json file
there can contain [{"method":"PUT", "path":"/api/notes/", "status":503}].
There are no test controls in the production application.
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8011)
    args = parser.parse_args()
    directory = args.data_dir.resolve()
    if not str(directory).startswith(("/private/tmp/", "/tmp/", str(Path(tempfile.gettempdir()).resolve()) + "/")):
        parser.error("Use an isolated temporary directory")
    directory.mkdir(parents=True, exist_ok=True)
    db_path = directory / "qa.db"
    if db_path.exists():
        parser.error("Database already exists; use a fresh data directory")
    os.environ.update(DB_BACKEND="sqlite", DB_PATH=str(db_path), APP_ENV="production",
                      APP_SECRET="local-acceptance-only-not-a-production-secret",
                      HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9",
                      NO_PROXY="localhost,127.0.0.1")
    import storage
    from backend import main as api
    from starlette.responses import JSONResponse
    import uvicorn

    storage.init()
    api.userdb.init()
    api.userdb.create_user("qa@example.test", api.auth.hash_password("test-only-123"))
    image = lambda color: "data:image/svg+xml," + quote(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="400"><rect width="640" height="400" fill="{color}"/>'
        '<text x="40" y="210" fill="white" font-size="32">Test car photo</text></svg>')
    rows = []
    for i in range(55):
        row = dict.fromkeys(storage.CARS_COLUMNS)
        row.update(id=5000+i, make=["현대", "기아", "BMW"][i % 3], manufacturer_en=["Hyundai", "Kia", "BMW"][i % 3],
                   model=f"QA model {i:02}", model_group_en="QA model", year=2015+i % 11, price=10000000+i*100000,
                   mileage=10000+i*1000, fuel="가솔린", transmission="오토", color="검정색", address="서울",
                   car_type="domestic" if i % 3 != 2 else "import", displacement=2000, seat_count=5,
                   modify_dt=f"2026-10-15T09:{i:02}:00Z", first_seen="2026-10-15T09:00:00+00:00",
                   last_seen="2026-10-15T09:00:00+00:00", description="QA description",
                   photo_urls=json.dumps([] if i == 54 else [image("#325782"), image("#845532")]))
        if i == 54:
            row.update(make="포르쉐", manufacturer_en="Porsche", model="카이엔", model_group_en="Cayenne", description="테스트 차량 설명")
        rows.append(row)
    storage.upsert_cars(rows)
    for r in rows:
        if r["id"] != 5054:
            storage.update_description_ru(r["id"], "Тестовое описание для проверки интерфейса. Это синтетическое объявление.")
    storage.write_run("2026-10-15T09:00:00+00:00", "2026-10-15T09:05:00+00:00", "ok", 55, 200, None)

    @api.app.middleware("http")
    async def faults(request, call_next):
        path = directory / "faults.json"
        try:
            rules = json.loads(path.read_text()) if path.exists() else []
        except ValueError:
            rules = []
        for rule in rules:
            if request.method == rule.get("method", "GET") and request.url.path.startswith(rule["path"]):
                return JSONResponse({"detail": "Тестовый сбой: повторите действие."}, status_code=rule.get("status", 503))
        return await call_next(request)

    print(f"Acceptance fixture: http://127.0.0.1:{args.port}; data: {directory}", flush=True)
    uvicorn.run(api.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
