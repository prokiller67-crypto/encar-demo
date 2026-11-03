"""Read-only inventory checks and fixed-sample evidence for operator acceptance."""
import argparse
import fcntl
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import config
import postgres_connection


@contextmanager
def connection():
    if config.DB_BACKEND == "postgres":
        conn = postgres_connection.connect(config.POSTGRES_URL)
        conn.cursor().execute("SET TRANSACTION READ ONLY")
    elif config.DB_BACKEND == "sqlite":
        conn = sqlite3.connect(Path(config.DB_PATH).as_uri() + "?mode=ro", uri=True)
        conn.execute("PRAGMA query_only=ON")
    else:
        raise ValueError("Unsupported database backend")
    try:
        yield conn
    finally:
        conn.close()


def query(conn, sql, values=()):
    if config.DB_BACKEND == "sqlite":
        sql = sql.replace("%s", "?")
    cur = conn.cursor()
    cur.execute(sql, values)
    names = [item[0] for item in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def status(conn):
    result = query(conn, "SELECT count(*) AS cars, count(DISTINCT id) AS unique_ids, "
                         "max(last_seen) AS latest_car_observation FROM cars")[0]
    result["last_run"] = next(iter(query(conn, "SELECT ts_start, ts_end, status, "
        "records_collected FROM runs ORDER BY id DESC LIMIT 1")), None)
    result["last_success"] = next(iter(query(conn, "SELECT ts_end FROM runs WHERE "
        "status='ok' ORDER BY id DESC LIMIT 1")), {}).get("ts_end")
    return result


def rows_for(conn, ids):
    marks = ",".join(["%s"] * len(ids))
    rows = query(conn, f"SELECT * FROM cars WHERE id IN ({marks}) ORDER BY id", tuple(ids))
    result = []
    for row in rows:
        content = {key: value for key, value in row.items()
                   if key not in {"first_seen", "last_seen", "description_ru", "raw_json"}}
        digest = hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                           default=str).encode()).hexdigest()
        result.append({key: row.get(key) for key in ("id", "price", "first_seen", "last_seen")}
                      | {"content_hash": digest})
    return result


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)


def completed_sample(path, *, allow_unavailable=False):
    cycle = json.loads(path.read_text())
    ids = cycle.get("ids", [])
    if (not isinstance(ids, list) or not ids or len(ids) > 100
            or any(type(cid) is not int or cid <= 0 for cid in ids) or len(set(ids)) != len(ids)):
        raise ValueError("Expected a unique bounded sample of 1..100 IDs")
    if not cycle.get("complete") or cycle.get("errors") or (cycle.get("gone") and not allow_unavailable):
        raise ValueError("The cycle is incomplete or contains unavailable listings")
    done, gone = cycle.get("done", []), cycle.get("gone", [])
    for entries in (done, gone):
        if (not isinstance(entries, list) or any(type(cid) is not int for cid in entries)
                or len(set(entries)) != len(entries)):
            raise ValueError("Invalid terminal IDs in the checkpoint")
    if not done or set(done) & set(gone) or set(done) | set(gone) != set(ids):
        raise ValueError("Every sample ID must be saved or explicitly unavailable")
    return cycle


def freeze(conn, directory):
    # A listing can disappear between discovery and its first fetch. Freeze only
    # successfully saved cars, retaining the unavailable IDs in the evidence.
    # Once frozen, every ID must succeed again in the second cycle.
    cycle = completed_sample(directory / "refresh.json", allow_unavailable=True)
    baseline = directory / "acceptance-before.json"
    if baseline.exists():
        previous = json.loads(baseline.read_text())
        if previous["cycle_started"] != cycle["started"]:
            raise ValueError("Existing acceptance baseline belongs to another cycle; preserve it first")
        rows = previous["rows"]
    else:
        rows = rows_for(conn, cycle["done"])
        if len(rows) != len(cycle["done"]):
            raise ValueError("Some successfully saved IDs are absent from the database")
        write_json(baseline, {"captured_at": datetime.now(timezone.utc).isoformat(),
                             "cycle_started": cycle["started"],
                             "source_sample_size": len(cycle["ids"]),
                             "unavailable_before_baseline": cycle["gone"], "rows": rows})
    write_json(directory / "acceptance-ids.json", [row["id"] for row in rows])
    return {"sample_frozen": len(rows), "source_sample_size": len(cycle["ids"]),
            "unavailable_before_baseline": cycle["gone"], "baseline": str(baseline)}


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def verify(conn, directory):
    baseline = json.loads((directory / "acceptance-before.json").read_text())
    before = baseline["rows"]
    cycle = completed_sample(directory / "acceptance-refresh.json")
    ids = [row["id"] for row in before]
    if set(cycle["ids"]) != set(ids):
        raise ValueError("The second cycle must use the exact frozen IDs")
    after = {row["id"]: row for row in rows_for(conn, ids)}
    if set(after) != set(ids):
        raise ValueError("A sample listing disappeared from the database")
    for old in before:
        new = after[old["id"]]
        if timestamp(new["last_seen"]) <= timestamp(old["last_seen"]):
            raise ValueError("Some listings have not been fetched again after the baseline")
        if new["first_seen"] != old["first_seen"]:
            raise ValueError("An update changed first_seen")
    overview = status(conn)
    if (overview["cars"] != overview["unique_ids"] or not overview["last_run"]
            or overview["last_run"]["status"] != "ok"):
        raise ValueError("Duplicate IDs or an unsuccessful final run")
    result = {"database_refresh": "PASS", "verified_at": datetime.now(timezone.utc).isoformat(),
              "sample_size": len(ids), "refetched": len(after),
              "source_sample_size": baseline.get("source_sample_size", len(ids)),
              "unavailable_before_baseline": baseline.get("unavailable_before_baseline", []),
              "price_changes": sum(after[r["id"]]["price"] != r["price"] for r in before),
              "content_changes": sum(after[r["id"]]["content_hash"] != r["content_hash"] for r in before),
              "inventory": overview}
    write_json(directory / "acceptance-result.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "freeze", "verify", "evidence"))
    parser.add_argument("--state-dir", type=Path, default=Path("/state"))
    args = parser.parse_args()
    if args.action == "status":
        with connection() as conn:
            result = status(conn)
    else:
        # Share the actual refresh lock; do not capture a half-written cycle.
        with (args.state_dir / "refresh.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with (args.state_dir / "acceptance-refresh.lock").open("a") as second_lock:
                fcntl.flock(second_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with connection() as conn:
                    result = (freeze if args.action == "freeze" else verify)(conn, args.state_dir)
                    if args.action == "evidence":
                        result = {"verification": result, "snapshots": {
                            name: json.loads((args.state_dir / name).read_text()) for name in
                            ("refresh.json", "acceptance-before.json", "acceptance-refresh.json")}}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError, BlockingIOError) as exc:
        raise SystemExit(f"Acceptance check stopped: {exc}") from None
