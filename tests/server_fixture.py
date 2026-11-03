"""Fake transport inside an explicitly isolated server smoke-test container."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

sys.path.insert(0, "/app")
import config
import refresh
import scraper
from deploy.server import catalog


def main():
    parsed = urlparse(config.POSTGRES_URL)
    if (os.environ.get("ENCAR_CONTAINER_TEST") != "1" or parsed.hostname != "postgres"
            or not parsed.path.startswith("/encar_test_")):
        raise RuntimeError("Fixture is restricted to the disposable test database")
    second = sys.argv[1] == "second"
    with catalog.connection() as conn:
        count = catalog.status(conn)["cars"]
        if count != (2 if second else 0):
            raise RuntimeError("Unexpected database contents; refusing fixture import")
    price = 1900 if second else 1800
    def get(url, headers=None):
        if "/search/" in url:
            return 200, json.dumps({"Count": 2, "SearchResults": [{"Id": 20}, {"Id": 10}]})
        return 200, json.dumps({"category": {"modelName": "Fixture", "manufacturerName": "Test", "yearMonth": 202101},
                                "spec": {"mileage": 42000}, "advertisement": {"price": price},
                                "contents": {"text": "Container smoke fixture"}})
    ids = json.loads(Path("/state/acceptance-ids.json").read_text()) if second else None
    checkpoint = Path("/state/acceptance-refresh.json" if second else "/state/refresh.json")
    with patch.object(scraper, "sleep_jitter", lambda: None):
        result = refresh.run_cycle(get, checkpoint=checkpoint, limit=2, ids=ids)
    assert result["status"] == "ok" and result["saved_this_run"] == 2
    print("Fake transport cycle: PASS; no request was sent to Encar")


if __name__ == "__main__":
    main()
