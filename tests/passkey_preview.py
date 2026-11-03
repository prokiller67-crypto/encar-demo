"""Temporary loopback-only catalog for browser WebAuthn tests. No auth bypass."""
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    with tempfile.TemporaryDirectory(prefix="encar-passkey-browser-") as directory:
        os.environ.update(DB_BACKEND="sqlite", DB_PATH=str(Path(directory)/"test.db"), APP_ENV="development",
            APP_SECRET="isolated-passkey-fixture-never-production", PASSKEY_ORIGIN="http://localhost:8141",
            HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", NO_PROXY="localhost,127.0.0.1")
        import uvicorn
        from backend import main as api
        api.storage.init(); api.userdb.init()
        api.storage.upsert_cars([{"id": 1, "make": "Test", "model": "Synthetic car", "price": 100, "year": 2020}])
        print("Isolated passkey fixture: http://localhost:8141; temporary data only", flush=True)
        uvicorn.run(api.app, host="127.0.0.1", port=8141, log_level="warning")


if __name__ == "__main__":
    main()
