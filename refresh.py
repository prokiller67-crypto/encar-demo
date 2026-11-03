#!/usr/bin/env python3
"""Bounded catalog import/refresh. Resume an interrupted cycle; refresh on the next.

Unlike a one-time backfill, completed IDs are skipped only within the current
cycle. No production run occurs on import. The default transport requires the
existing residential proxy; a direct connection must be selected explicitly.
"""
import argparse
import fcntl
import hashlib
import json
import os
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import config
import scraper
import storage


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_checkpoint(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)


def fetch_json(get_fn, url, state):
    for attempt in range(config.MAX_RETRIES + 1):
        text = scraper.fetch(get_fn, url, state, retry_network=True)
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data, text
        except (ValueError, TypeError):
            if attempt == config.MAX_RETRIES:
                raise scraper.HttpFail("Invalid JSON from Encar") from None
            scraper.time.sleep(config.BACKOFF_SCHEDULE[attempt])


def discover(get_fn, query, limit, state):
    ids = []
    expected = None
    # A bounded sample is not a claim of full-market coverage. Duplicate pages
    # must fail loudly instead of accepting a silently incomplete sample.
    for offset in range(0, limit * 5 + config.PAGE_SIZE, config.PAGE_SIZE):
        sr = f"|{config.SORT_KEY}|{offset}|{config.PAGE_SIZE}"
        url = f"{config.LIST_URL}?count=true&q={quote(query)}&sr={quote(sr)}"
        data, _ = fetch_json(get_fn, url, state)
        count = data.get("Count")
        rows = data.get("SearchResults")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0 or not isinstance(rows, list):
            raise scraper.HttpFail("Invalid Count/SearchResults in Encar response")
        if expected is None:
            expected = min(count, limit)
        for row in rows:
            try:
                cid = int(row["Id"])
            except (KeyError, TypeError, ValueError):
                raise scraper.HttpFail("Invalid listing ID") from None
            if cid > 0 and cid not in ids:
                ids.append(cid)
            if len(ids) == expected:
                return ids
        if not rows:
            break
    if len(ids) < (expected or 0):
        raise scraper.HttpFail(f"Incomplete sample: {len(ids)}/{expected}")
    return ids


def check_source(get_fn, query):
    """Read one list page and one vehicle without opening any database."""
    state = {"last_code": None}
    ids = discover(get_fn, query, 1, state)
    if not ids:
        raise scraper.HttpFail("No listings match the selected query")
    data, _ = fetch_json(get_fn, config.DETAIL_URL.format(id=ids[0]), state)
    parsed = scraper.parse_detail(data)
    if not parsed.get("model") or parsed.get("price") is None:
        raise scraper.HttpFail("Vehicle response is missing required fields")
    result = {"source_check": "ok", "http_status": state["last_code"], "database_changed": False}
    print(json.dumps(result), flush=True)
    return result


def run_cycle(get_fn, *, checkpoint, query=config.SEARCH_Q, limit=100,
              ids=None, new_cycle=False, stop=None, maintain_size=False):
    """Persist each car before acknowledging it in the resumable checkpoint."""
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if ids is not None and (not ids or len(ids) > 1000 or any(type(i) is not int or i <= 0 for i in ids)):
        raise ValueError("ids must contain 1..1000 positive integer IDs")
    if maintain_size and (limit > 100 or (ids is not None and len(set(ids)) > limit)):
        raise ValueError("Maintained samples are limited to 100 available cars")
    stop = stop or threading.Event()
    storage.init()
    if storage.backend_name() == "sqlite":
        destination = config.DB_PATH
    else:
        parsed_url = urlparse(config.POSTGRES_URL)
        destination = [parsed_url.hostname, parsed_url.port or 5432, parsed_url.path]
    scope = [
        1, storage.backend_name(), destination, config.LIST_URL, query, limit, ids,
    ]
    if maintain_size:
        scope += ["maintained-sample-v1", 20]
    fingerprint = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    started = now()
    state = {"last_code": None}
    saved = 0
    failure = None
    cycle = None
    previous_ids = None
    try:
        path = Path(checkpoint)
        if path.exists() and not new_cycle:
            cycle = json.loads(path.read_text())
            if cycle.get("fingerprint") != fingerprint:
                raise ValueError("Checkpoint scope changed; choose a new checkpoint or --new-cycle")
            if cycle.get("complete") or (maintain_size and cycle.get("replacement_exhausted")):
                if maintain_size:
                    previous_ids = cycle["done"]
                    history = path.parent / "daily-history"
                    history.mkdir(exist_ok=True)
                    stamp = datetime.fromisoformat(cycle["started"]).strftime("%Y%m%dT%H%M%SZ")
                    archive = history / f"{stamp}.json"
                    if not archive.exists():
                        save_checkpoint(archive, cycle)
                cycle = None
        if cycle is None:
            if maintain_size:
                selected = previous_ids if previous_ids is not None else (
                    list(dict.fromkeys(ids)) if ids is not None else
                    [row["id"] for row in storage.recent_cars(limit)])
            else:
                selected = list(dict.fromkeys(ids)) if ids is not None else discover(get_fn, query, limit, state)
            if not selected and not maintain_size:
                raise scraper.HttpFail("The selected sample is empty")
            cycle = {"fingerprint": fingerprint, "started": started, "ids": selected,
                     "done": [], "gone": [], "errors": {}, "complete": False}
            save_checkpoint(checkpoint, cycle)
        while True:
            terminal = set(cycle["done"]) | set(cycle["gone"])
            for cid in cycle["ids"]:
                if stop.is_set():
                    break
                if cid in terminal:
                    continue
                try:
                    data, raw = fetch_json(get_fn, config.DETAIL_URL.format(id=cid), state)
                    parsed = scraper.parse_detail(data)
                    if not parsed.get("model") or parsed.get("price") is None or parsed["price"] < 0:
                        raise scraper.HttpFail("Incomplete vehicle details; previous data retained")
                    vid = parsed.get("_vehicle_id")
                    if vid:
                        acc = scraper.fetch_accident(get_fn, vid, parsed.get("vehicle_no"), state)
                        ins = scraper.fetch_inspection(get_fn, vid, state)
                        parsed.update(acc or {})
                        parsed.update(ins or {})
                    storage.upsert_cars([scraper.build_row(cid, raw, parsed, now())])
                    cycle["done"].append(cid)
                    cycle["errors"].pop(str(cid), None)
                    saved += 1
                    print(f"[refresh] saved={len(cycle['done'])}/{limit if maintain_size else len(cycle['ids'])} id={cid}",
                          flush=True)
                except scraper.SourceBlocked:
                    raise
                except Exception as exc:
                    # Never store raw transport/DB exception strings containing credentials.
                    if isinstance(exc, scraper.HttpFail) and state["last_code"] in (404, 410):
                        cycle["gone"].append(cid)
                        cycle["errors"].pop(str(cid), None)
                    else:
                        cycle["errors"][str(cid)] = type(exc).__name__
                    print(f"[refresh] id={cid} error={type(exc).__name__}", flush=True)
                save_checkpoint(checkpoint, cycle)
            if not maintain_size or stop.is_set() or cycle["errors"] or len(cycle["done"]) == limit:
                break
            # Refill only confirmed missing listings or an undersized catalog.
            # Network/parse errors never replace cars or consume an endless feed.
            room = min(limit - len(cycle["done"]), limit + 20 - len(cycle["ids"]))
            if room <= 0:
                break
            if "replacement_candidates" not in cycle:
                cycle["replacement_candidates"] = discover(get_fn, query, limit + 20, state)
            used = set(cycle["ids"])
            extra = [cid for cid in cycle["replacement_candidates"] if cid not in used][:room]
            if not extra:
                break
            cycle["ids"].extend(extra)
            save_checkpoint(checkpoint, cycle)
        remaining = set(cycle["ids"]) - set(cycle["done"]) - set(cycle["gone"])
        enough = not maintain_size or len(cycle["done"]) == limit
        cycle["complete"] = not remaining and not stop.is_set() and enough
        if maintain_size:
            # A depleted finite pool is terminal for this attempt, not a reason
            # for every future daily run to retry an exhausted list forever.
            cycle["replacement_exhausted"] = not enough and not remaining and not stop.is_set()
        save_checkpoint(checkpoint, cycle)
        if remaining or stop.is_set():
            failure = f"Incomplete cycle: {len(remaining)} remaining; interrupted={stop.is_set()}"
        elif not enough:
            failure = f"Available sample below target: {len(cycle['done'])}/{limit}; bounded replacement pool exhausted"
        elif not cycle["done"]:
            failure = "No available listings in selected sample"
    except scraper.SourceBlocked:
        failure = "Encar blocked the network route; old catalog retained, no deletion inferred"
    except Exception as exc:
        failure = f"Refresh failed: {type(exc).__name__}; checkpoint and old catalog retained"
    status = "ok" if failure is None else ("degraded" if saved else "fail")
    storage.write_run(started, now(), status, saved, state["last_code"], failure)
    summary = {"status": status, "saved_this_run": saved,
               "sample_size": len(cycle["ids"]) if cycle else 0,
               "done": len(cycle["done"]) if cycle else 0,
               "gone": len(cycle["gone"]) if cycle else 0,
               "error": failure}
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


def retry_transient_blocks(get_fn, *, wait=None):
    """Give a transient proxy/CDN block the same bounded backoff as HTTP errors.

    Return the final blocked response unchanged so the existing SourceBlocked
    guard still stops the cycle without marking the listing gone.
    """
    wait = wait or scraper.time.sleep

    def get(url, headers=None):
        delays = tuple(config.BACKOFF_SCHEDULE)
        for attempt in range(len(delays) + 1):
            code, body = get_fn(url, headers)
            blocked = ("has_been_cr_blocked" in body or "/client-verification/blocked" in body
                       or (code in (404, 410) and body.lstrip().lower().startswith(("<!doctype", "<html"))))
            if not blocked or attempt == len(delays):
                return code, body
            delay = delays[attempt]
            print(f"[transport] Blocked response; retry {attempt + 1}/{len(delays)} after {delay}s",
                  flush=True)
            wait(delay)

    return get


def make_client(transport):
    from curl_cffi import requests
    from curl_cffi.const import CurlOpt
    proxy = None
    if transport == "proxy":
        import backfill
        proxy = os.environ.get("CATALOG_PROXY_URL") or backfill.BACKFILL_PROXY
        backfill._validate_proxy_url(proxy or "")
    # Each retry gets a fresh connection; rotating residential sessions must not
    # reuse a stalled socket. No requests/urllib or direct fallback is permitted.
    def get(url, headers=None):
        with requests.Session(trust_env=False, curl_options={
            CurlOpt.LOW_SPEED_LIMIT: 100, CurlOpt.LOW_SPEED_TIME: 2,
        }) as session:
            response = session.get(url, headers=headers or config.HEADERS,
                                   impersonate=config.IMPERSONATE, timeout=(5, 10), proxy=proxy or "")
            return response.status_code, response.text
    return retry_transient_blocks(get)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=int(os.environ.get("CATALOG_REFRESH_LIMIT", "100")))
    parser.add_argument("--query", default=os.environ.get("CATALOG_QUERY", config.SEARCH_Q))
    parser.add_argument("--ids-file", type=Path, help="JSON array of fixed sample IDs")
    parser.add_argument("--checkpoint", type=Path, default=Path(__file__).with_name("catalog_refresh_checkpoint.json"))
    parser.add_argument("--new-cycle", action="store_true", help="Explicitly abandon unfinished sample")
    parser.add_argument("--maintain-size", action="store_true",
                        help="Refresh a stable sample and replace unavailable cars; at most 20 spare candidates")
    parser.add_argument("--transport", choices=("proxy", "direct"), default="proxy")
    parser.add_argument("--check-source", action="store_true", help="Read-only list/detail connectivity check; no database or checkpoint writes")
    args = parser.parse_args()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        get_fn = make_client(args.transport)
        if args.check_source:
            check_source(get_fn, args.query)
            return 0
        ids = json.loads(args.ids_file.read_text()) if args.ids_file else None
        with args.checkpoint.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = run_cycle(get_fn, checkpoint=args.checkpoint, query=args.query,
                               limit=args.limit, ids=ids, new_cycle=args.new_cycle, stop=stop,
                               maintain_size=args.maintain_size)
        return 0 if result["status"] == "ok" else 1
    except Exception as exc:
        print(f"[refresh] startup failed: {type(exc).__name__}; no direct fallback", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
