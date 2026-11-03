#!/usr/bin/env python3
"""Translate missing descriptions with a durable cache and rolling budget.

Default: read-only MyMemory estimate; --apply saves complete descriptions.
Google is an explicit opt-in provider. Failed attempts count toward the local
budget; provider quotas and usage outside this worker are not measured.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import unicodedata

import config  # Loads the existing private environment without printing it.
import storage

WINDOW = 31 * 86400
CHUNK_SIZE = 4000
DEFAULT_BUDGET = 450000
CACHE_VERSION = "google:nmt:ko:ru:text:v1:"
DAILY_WINDOW = 86400
HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


class MTError(Exception):
    pass


class BudgetExceeded(Exception):
    pass


class ProviderQuota(MTError):
    pass


class RejectedTranslation(MTError):
    """A content-specific failure must not block unrelated descriptions."""


def source_bounds(text):
    """Keep Unicode ornaments outside the translated phrase, without losing them."""
    def border(char):
        return char.isspace() or unicodedata.category(char) in {"Pd", "Pc", "So", "Sm"} or char in "*#!"
    start, end = 0, len(text)
    while start < end and border(text[start]):
        start += 1
    while end > start and border(text[end - 1]):
        end -= 1
    return start, end


def chunks(text, provider="google"):
    """Keep every source character, preferring a paragraph boundary."""
    if provider == "mymemory":
        # MyMemory accepts at most 500 UTF-8 bytes, not 500 code points.
        # Preserve layout locally and avoid sending decorative/telephone lines.
        for line in text.splitlines(keepends=True):
            while len(line.encode("utf-8")) > 480:
                size = len(line.encode("utf-8")[:480].decode("utf-8", errors="ignore"))
                boundary = max(line.rfind(" ", 0, size), line.rfind("\t", 0, size))
                if boundary >= size // 2:
                    size = boundary + 1
                yield line[:size]
                line = line[size:]
            if line:
                yield line
        return
    while len(text) > CHUNK_SIZE:
        boundary = text.rfind("\n", 0, CHUNK_SIZE)
        size = boundary + 1 if boundary >= CHUNK_SIZE // 2 else CHUNK_SIZE
        yield text[:size]
        text = text[size:]
    if text:
        yield text


def cache_key(text, provider="google"):
    version = CACHE_VERSION if provider == "google" else "mymemory:ko:ru:exact:v1:"
    return hashlib.sha256((version + text).encode()).hexdigest()


def english_sentence(text):
    """Allow Latin model names; catch complete English prose returned as Russian."""
    return not re.search(r"[\u0400-\u04ff]", text) and len(re.findall(r"[A-Za-z]{2,}", text)) >= 4


def mymemory_translation(text, email, source_language="ko"):
    """Read-only GET API; never contribute text or use a paid fallback."""
    from curl_cffi import requests
    start, end = source_bounds(text)
    source = text[start:end]
    if not source:
        return text
    def normalized(value):
        return " ".join(unicodedata.normalize("NFC", html.unescape(value)).split())
    parameters = {"q": source, "langpair": f"{source_language}|ru", "mt": "1"}
    if email:
        parameters["de"] = email
    try:
        response = requests.get("https://api.mymemory.translated.net/get",
                                params=parameters, timeout=40)
        payload = response.json()
    except Exception:
        raise MTError("provider_network_or_json_error") from None
    if not isinstance(payload, dict):
        raise MTError("provider_invalid_response")
    status = payload.get("responseStatus")
    if payload.get("quotaFinished") is True or response.status_code == 429 or str(status) == "429":
        raise ProviderQuota("provider_daily_quota")
    if response.status_code != 200 or str(status) != "200":
        raise MTError(f"provider_http_{response.status_code}_rejected")
    # Fuzzy translation-memory hits may describe a completely different car.
    # Require an exact source segment, including for neural MT candidates.
    candidates = [item for item in payload.get("matches", []) if isinstance(item, dict)
                  and normalized(str(item.get("segment", ""))) == normalized(source)
                  and str(item.get("target", "")).lower().split("-")[0] == "ru"
                  and isinstance(item.get("translation"), str) and item["translation"].strip()]
    if not candidates:
        raise RejectedTranslation("provider_no_exact_source_match")
    preferred = (payload.get("responseData") or {}).get("translatedText")
    value = next((item["translation"] for item in candidates if item["translation"] == preferred),
                 candidates[0]["translation"])
    if HANGUL.search(source) and value.strip() == source:
        raise RejectedTranslation("provider_untranslated_source")
    if source_language == "en" and english_sentence(value):
        raise RejectedTranslation("provider_wrong_output_language")
    return text[:start] + html.unescape(value).strip() + text[end:]


def translate_batch(texts, provider, key):
    if provider in {"mymemory", "mymemory-en"}:
        # The third argument is a contact email, never a Google key.
        return [mymemory_translation(text, key, "en" if provider == "mymemory-en" else "ko") for text in texts]
    if provider != "google":
        raise MTError("unsupported_provider")
    from curl_cffi import requests
    try:
        response = requests.post(
            "https://translation.googleapis.com/language/translate/v2",
            headers={"X-goog-api-key": key, "Content-Type": "application/json"},
            data=json.dumps({"q": texts, "source": "ko", "target": "ru",
                             "format": "text", "model": "nmt"}, ensure_ascii=False).encode(),
            timeout=45,
        )
    except Exception:
        raise MTError("provider_network_error") from None
    try:
        payload = response.json()
    except (ValueError, TypeError):
        raise MTError(f"provider_invalid_json_http_{response.status_code}") from None
    if response.status_code != 200:
        reasons = (payload.get("error") or {}).get("errors") or []
        reason = next((item.get("reason", "") for item in reasons if isinstance(item, dict)), "")
        reason = reason if isinstance(reason, str) and re.fullmatch(r"[A-Za-z_]{1,60}", reason) else "rejected"
        raise MTError(f"provider_http_{response.status_code}_{reason}")
    result = (payload.get("data") or {}).get("translations")
    if not isinstance(result, list) or len(result) != len(texts):
        raise MTError("provider_response_count_mismatch")
    translated = []
    for row in result:
        value = row.get("translatedText") if isinstance(row, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise MTError("provider_empty_translation")
        translated.append(html.unescape(value))
    return translated


def pending(rows):
    return [row for row in rows if (row.get("description") or "").strip()
            and not (row.get("description_ru") or "").strip()]


def read_state(directory, now, window=WINDOW):
    path = Path(directory) / "translation-cache.sqlite3"
    if not path.exists():
        return set(), 0
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        keys = {row[0] for row in conn.execute("SELECT key FROM cache")}
        used = conn.execute("SELECT coalesce(sum(chars),0) FROM usage WHERE ts >= ?", (now - window,)).fetchone()[0]
        return keys, used
    finally:
        conn.close()


def provider_state(directory, provider):
    return Path(directory) / "mymemory" if provider == "mymemory" else Path(directory)


def needs_provider(text, provider):
    return provider != "mymemory" or bool(HANGUL.search(text))


def estimate(rows, directory, budget=DEFAULT_BUDGET, now=None, provider="google"):
    now = time.time() if now is None else now
    keys, used = read_state(provider_state(directory, provider), now,
                            DAILY_WINDOW if provider == "mymemory" else WINDOW)
    candidates = pending(rows)
    unique = {cache_key(part, provider): part for row in candidates
              for part in chunks(row["description"], provider) if needs_provider(part, provider)}
    api_chars = sum(len(part) for key, part in unique.items() if key not in keys)
    total = sum(len(row["description"]) for row in candidates)
    result = {
        "provider": provider,
        "cars": len(rows), "with_description": sum(bool((r.get("description") or "").strip()) for r in rows),
        "translated": sum(bool((r.get("description_ru") or "").strip()) for r in rows),
        "pending": len(candidates), "pending_source_characters": total,
        "uncached_api_characters": api_chars, "reserved_last_31_days": used,
        "budget_31_days": budget, "remaining_budget": max(0, budget - used),
        "fits_worker_budget": used + api_chars <= budget,
        "google_free_characters_month": 500000,
        "initial_percent_of_free_allowance": round(api_chars / 5000, 2),
        "all_descriptions_change_daily_30_days_characters": total * 30,
        "google_usage_outside_this_worker": "not_measured",
    }
    if provider == "mymemory":
        for name in ("reserved_last_31_days", "budget_31_days", "google_free_characters_month",
                     "initial_percent_of_free_allowance", "google_usage_outside_this_worker"):
            result.pop(name)
        result.update(reserved_last_24_hours=used, budget_24_hours=budget,
                      estimated_daily_runs_for_backlog=math.ceil(api_chars / budget) if budget else None,
                      provider_usage_outside_this_worker="not_measured", paid_fallback=False)
    return result


class State:
    def __init__(self, directory):
        path = Path(directory) / "translation-cache.sqlite3"
        self.conn = sqlite3.connect(path, timeout=15)
        path.chmod(0o600)
        self.conn.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, translation TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, ts REAL NOT NULL, chars INTEGER NOT NULL)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts)")
        self.conn.commit()

    def get(self, key):
        row = self.conn.execute("SELECT translation FROM cache WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key, translation):
        self.conn.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)", (key, translation))
        self.conn.commit()

    def reserve(self, chars, budget, now, window=WINDOW):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            used = self.conn.execute("SELECT coalesce(sum(chars),0) FROM usage WHERE ts>=?", (now - window,)).fetchone()[0]
            if used + chars > budget:
                raise BudgetExceeded()
            self.conn.execute("INSERT INTO usage(ts,chars) VALUES (?,?)", (now, chars))
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def close(self):
        self.conn.close()


@contextmanager
def worker_lock(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "translation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def apply(directory, *, key="", budget=DEFAULT_BUDGET, client=None, now=None, progress=None,
          provider="google", email="", max_seconds=900, pause=0):
    result = {"status": "complete", "saved": 0, "stale_skipped": 0,
              "api_requests": 0, "characters_reserved_this_run": 0, "cache_hits": 0,
              "deferred": 0, "deferred_examples": []}
    if provider not in {"google", "mymemory"}:
        raise ValueError("Unsupported provider")
    if provider == "google" and not key:
        return {**result, "status": "missing_key"}
    cap = (45000 if email else 4500) if provider == "mymemory" else 500000
    if not 0 <= budget <= cap:
        raise ValueError(f"Budget must be between 0 and {cap} characters")
    client = client or translate_batch
    clock = time.time if now is None else lambda: now
    started = time.monotonic()
    path = provider_state(directory, provider)
    with worker_lock(directory):
        path.mkdir(parents=True, exist_ok=True)
        cooldown = path / "quota-until.json"
        state = State(path)
        try:
            if provider == "mymemory" and cooldown.exists() and json.loads(cooldown.read_text()) > clock():
                raise ProviderQuota("provider_daily_quota_cooldown")
            for row in pending(storage.description_rows()):
                try:
                    parts = []
                    for part in chunks(row["description"], provider):
                        if provider == "mymemory" and time.monotonic() - started >= max_seconds:
                            raise TimeoutError()
                        if not needs_provider(part, provider):
                            parts.append(part)
                            continue
                        digest = cache_key(part, provider)
                        value = state.get(digest)
                        if value is None:
                            state.reserve(len(part), budget, clock(), DAILY_WINDOW if provider == "mymemory" else WINDOW)
                            result["characters_reserved_this_run"] += len(part)
                            result["api_requests"] += 1
                            values = client([part], provider, email if provider == "mymemory" else key)
                            if (not isinstance(values, list) or len(values) != 1
                                    or not isinstance(values[0], str) or not values[0].strip()):
                                raise MTError("provider_empty_translation")
                            value = values[0]
                            state.put(digest, value)
                            if pause:
                                time.sleep(pause)
                        else:
                            result["cache_hits"] += 1
                        if provider == "mymemory" and english_sentence(value):
                            # Some neural responses claim ru-RU but contain English.
                            # Retain the first result for resumability; separately
                            # budget/cache the English-to-Russian repair.
                            repaired = []
                            for english in chunks(value, "mymemory"):
                                if time.monotonic() - started >= max_seconds:
                                    raise TimeoutError()
                                repair_key = hashlib.sha256(("mymemory:en:ru:exact:v1:" + english).encode()).hexdigest()
                                russian = state.get(repair_key)
                                if russian is None:
                                    state.reserve(len(english), budget, clock(), DAILY_WINDOW)
                                    result["characters_reserved_this_run"] += len(english)
                                    result["api_requests"] += 1
                                    values = client([english], "mymemory-en", email)
                                    if (not isinstance(values, list) or len(values) != 1 or
                                            not isinstance(values[0], str) or not values[0].strip() or english_sentence(values[0])):
                                        raise RejectedTranslation("provider_wrong_output_language")
                                    russian = values[0]
                                    state.put(repair_key, russian)
                                    if pause:
                                        time.sleep(pause)
                                else:
                                    result["cache_hits"] += 1
                                repaired.append(russian)
                            value = "".join(repaired)
                            state.put(digest, value)
                        parts.append(value)
                    saved = storage.save_description_translation(row["id"], row["description"],
                                                                ("" if provider == "mymemory" else "\n").join(parts))
                    result["saved" if saved else "stale_skipped"] += 1
                except RejectedTranslation as exc:
                    result["deferred"] += 1
                    if len(result["deferred_examples"]) < 20:
                        result["deferred_examples"].append({"car_id": row["id"], "error": str(exc)})
                if progress:
                    progress(dict(result))
        except BudgetExceeded:
            result["status"] = "budget_limited"
        except TimeoutError:
            result["status"] = "time_limited"
        except ProviderQuota as exc:
            result.update(status="quota_limited", error=str(exc))
            # Do not extend an existing cooldown every time a scheduled run checks it.
            if not cooldown.exists() or json.loads(cooldown.read_text()) <= clock():
                cooldown.write_text(json.dumps(clock() + DAILY_WINDOW))
        except MTError as exc:
            result.update(status="provider_error", error=str(exc))
        finally:
            state.close()
        result["remaining"] = estimate(storage.description_rows(), directory, budget, clock(), provider)
        if result["status"] == "complete" and result["remaining"]["pending"]:
            result["status"] = "partial_error" if result["deferred"] else "pending_source_changes"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Call provider and save translations")
    parser.add_argument("--state-dir", type=Path, default=Path(os.environ.get("MT_STATE_DIR", "output/translation")))
    parser.add_argument("--provider", choices=("mymemory", "google"), default=os.environ.get("MT_PROVIDER", "mymemory"))
    parser.add_argument("--budget", type=int)
    parser.add_argument("--max-seconds", type=int, default=900)
    args = parser.parse_args()
    email = os.environ.get("MYMEMORY_EMAIL", "").strip()
    if email and not re.fullmatch(r"[^\s@=]+@[^\s@=]+\.[^\s@=]+", email):
        parser.error("invalid contact email")
    if args.budget is None:
        args.budget = int(os.environ.get("MT_MAX_CHARS_24H", 45000 if email else 4500)) if args.provider == "mymemory" else int(os.environ.get("MT_MAX_CHARS_31D", DEFAULT_BUDGET))
    cap = (45000 if email else 4500) if args.provider == "mymemory" else 500000
    if not 0 <= args.budget <= cap or not 1 <= args.max_seconds <= 900:
        parser.error("invalid budget or execution time limit")
    key = os.environ.get("GOOGLE_TRANSLATE_API_KEY", "").strip()
    if args.apply:
        def progress(value):
            print(json.dumps({"progress": value}), flush=True)
        result = apply(args.state_dir, key=key, budget=args.budget, progress=progress,
                       provider=args.provider, email=email, max_seconds=args.max_seconds,
                       pause=0.5 if args.provider == "mymemory" else 0)
    else:
        result = {"status": "estimate_only",
                  **estimate(storage.description_rows(), args.state_dir, args.budget, provider=args.provider)}
    result["provider"] = args.provider
    result["contact_configured" if args.provider == "mymemory" else "key_configured"] = bool(email if args.provider == "mymemory" else key)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    expected = {"complete", "estimate_only"}
    if args.provider == "mymemory":
        expected.update({"budget_limited", "quota_limited", "time_limited"})
    return 0 if result["status"] in expected else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"status": "error", "error_type": type(exc).__name__}), flush=True)
        raise SystemExit(1) from None
