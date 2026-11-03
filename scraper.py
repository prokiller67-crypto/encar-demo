#!/usr/bin/env python3
"""ОДИН прогон скрейпера Encar (внутренний JSON-API, без HTML).

Шаги:
  1) тянем ~TARGET_RECORDS объявлений с выдачи (1-2 страницы);
  2) по каждому numeric Id тянем деталь /v1/readside/vehicle/{id};
  3) идемпотентный UPSERT через storage.py (повторный запуск не плодит дубли);
  4) пишем строку в runs; статус решает чистая gating.decide_run_status().

Весь доступ к БД — через storage.py (sqlite3 напрямую здесь НЕ импортируется).
HTTP-клиент: curl_cffi (impersonate=chrome) основной; requests/urllib — фолбэк.
"""
import json
import random
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote

import config
import gating
import storage

# ───────────────────────── HTTP-клиент с фолбэками ──────────────────────────
def _make_client():
    """Возвращает (name, get_fn). get_fn(url) -> (status_code:int, text:str)."""
    proxies = {"http": config.PROXY_URL, "https": config.PROXY_URL} if config.PROXY_URL else None

    try:
        from curl_cffi import requests as cffi

        def get(url, headers=None):
            r = cffi.get(url, headers=headers or config.HEADERS, impersonate=config.IMPERSONATE,
                         timeout=config.REQUEST_TIMEOUT, proxies=proxies)
            return r.status_code, r.text

        return "curl_cffi", get
    except Exception:
        pass

    try:
        import requests

        sess = requests.Session()
        sess.headers.update(config.HEADERS)
        if proxies:
            sess.proxies.update(proxies)

        def get(url, headers=None):
            r = sess.get(url, headers=headers, timeout=config.REQUEST_TIMEOUT)
            return r.status_code, r.text

        return "requests", get
    except Exception:
        pass

    import urllib.error
    import urllib.request

    def get(url, headers=None):
        req = urllib.request.Request(url, headers=headers or config.HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=config.REQUEST_TIMEOUT) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    return "urllib", get


def now_iso():
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def sleep_jitter():
    time.sleep(random.uniform(config.SLEEP_MIN, config.SLEEP_MAX))


class HttpFail(Exception):
    """Сетевой/HTTP-провал после всех ретраев."""


class SourceBlocked(HttpFail):
    """The CDN can disguise a blocked client as a 404 HTML response."""


def fetch(get_fn, url, state, headers=None, retry_network=False):
    """GET с джиттером перед запросом и экспоненциальным backoff на 429/403/503."""
    attempt = 0
    while True:
        sleep_jitter()
        try:
            code, text = get_fn(url, headers)
        except Exception as e:  # noqa: BLE001
            code, text = -1, str(e)
        if ("has_been_cr_blocked" in text or "/client-verification/blocked" in text
                or (code in (404, 410) and text.lstrip().lower().startswith(("<!doctype", "<html")))):
            state["last_code"] = 403
            raise SourceBlocked("Encar blocked this network route; no cars were marked deleted")
        state["last_code"] = code

        if code == 200:
            return text
        retryable = code in config.RETRY_CODES or (retry_network and code in {-1, 408, 500, 502, 504})
        if retryable and attempt < config.MAX_RETRIES:
            wait = config.BACKOFF_SCHEDULE[attempt]
            attempt += 1
            print(f"  ↳ HTTP {code} on {url[:70]}… backoff {wait}s (retry {attempt}/{config.MAX_RETRIES})")
            time.sleep(wait)
            continue
        raise HttpFail(f"HTTP {code} for {url}")


# ───────────────────────────── парсинг полей ────────────────────────────────
def _to_int(v):
    try:
        return int(v) if v is not None else None
    except (ValueError, TypeError):
        return None


def _s(v):
    return (v or "").strip() or None if isinstance(v, str) else v


def parse_detail(d):
    """Полный набор полей Евгения из detail (1:1 с ответом Encar).

    Цена в JSON — в 만원 (десятки тысяч вон), храним уже ×10 000 = KRW.
    photo_urls — ТОЛЬКО URL-ы (файлы не качаем). Enum'ы (color/fuel/transmission/
    address) хранятся как ОРИГИНАЛ (KR); канон RU/EN — таблицами в i18n_ru.py.
    Защищённый блок (страховая/инспекция) в detail ОТСУТСТВУЕТ — см. RECON_ACCIDENT.md.
    """
    cat = d.get("category", {}) or {}
    spec = d.get("spec", {}) or {}
    adv = d.get("advertisement", {}) or {}
    man = d.get("manage", {}) or {}
    con = d.get("contact", {}) or {}

    year = None
    ym = cat.get("yearMonth")
    if ym:
        try:
            year = int(str(int(ym))[:4])
        except (ValueError, TypeError):
            year = None
    if year is None and cat.get("formYear"):
        year = _to_int(cat.get("formYear"))

    price_manwon = adv.get("price")
    try:
        price = int(round(float(price_manwon) * 10000)) if price_manwon is not None else None
    except (ValueError, TypeError):
        price = None

    contents = d.get("contents", {}) or {}
    description = (contents.get("text") or "").strip() or None

    photos = d.get("photos", []) or []
    photo_urls = [config.IMG_BASE + p["path"] for p in photos if (p or {}).get("path")]

    return {
        "make": _s(cat.get("manufacturerName")),
        "manufacturer_en": _s(cat.get("manufacturerEnglishName")),
        "model": _s(cat.get("modelName")),
        "model_group": _s(cat.get("modelGroupName")),
        "model_group_en": _s(cat.get("modelGroupEnglishName")),
        "grade": _s(cat.get("gradeName")),
        "grade_en": _s(cat.get("gradeEnglishName")),
        "year": year,
        "year_month": str(cat.get("yearMonth")) if cat.get("yearMonth") else None,
        "price": price,
        "mileage": _to_int(spec.get("mileage")),
        "color": _s(spec.get("colorName")),
        "fuel": _s(spec.get("fuelName")),
        "displacement": _to_int(spec.get("displacement")),
        "seat_count": _to_int(spec.get("seatCount")),
        "transmission": _s(spec.get("transmissionName")),
        "trust": json.dumps(adv.get("trust") or [], ensure_ascii=False),
        "vehicle_no": _s(d.get("vehicleNo")),
        "car_type": "domestic" if cat.get("domestic") else "import",
        "address": _s(con.get("address")),
        "view_count": _to_int(man.get("viewCount")),
        "first_advertised": man.get("firstAdvertisedDateTime"),
        "regist_dt": man.get("registDateTime"),
        "modify_dt": man.get("modifyDateTime"),
        "description": description,
        "photo_urls": json.dumps(photo_urls, ensure_ascii=False),
        "_photo_count": len(photo_urls),
        # vehicleId — КЛЮЧ для record/inspection (НЕ carid). Транзиентное поле (не в схеме).
        "_vehicle_id": _to_int(d.get("vehicleId")),
    }


# ───────────────────── страховая/ДТП-история (record/open) ──────────────────
# Компактный блок прочих полей ДТП → accident_json (для раскрытия строки).
_ACCIDENT_EXTRA = (
    "ownerChangeCnt", "ownerChanges", "robberCnt", "totalLossCnt", "totalLossDate",
    "floodTotalLossCnt", "floodPartLossCnt", "floodDate", "government", "business",
    "loan", "carNoChangeCnt", "use", "carInfoUse1s", "carInfoUse2s", "notJoinDate1",
    "accidentCnt", "accidents", "carInfoChanges",
)


def parse_accident(rec):
    """Из record/open → числа ДТП + accident_json. Стоимости — в СЫРЫХ вонах
    (НЕ манвоны): myAccidentCost=2445008 = 2 445 008 ₩ (сверено по странице)."""
    if not isinstance(rec, dict):
        return None
    compact = {k: rec.get(k) for k in _ACCIDENT_EXTRA if rec.get(k) not in (None, [], "")}
    return {
        "my_accident_cnt": _to_int(rec.get("myAccidentCnt")),
        "my_accident_cost": _to_int(rec.get("myAccidentCost")),
        "other_accident_cnt": _to_int(rec.get("otherAccidentCnt")),
        "other_accident_cost": _to_int(rec.get("otherAccidentCost")),
        "accident_json": json.dumps(compact, ensure_ascii=False) if compact else None,
    }


def fetch_accident(get_fn, vehicle_id, vehicle_no, state):
    """record/open ключуется по vehicleId (+ vehicleNo url-encoded). +1 запрос на машину.
    Грейсфул: нет vehicleId/vehicleNo / не-200 / пусто → None. Пэйсинг/backoff — общий fetch()."""
    if not vehicle_id or not vehicle_no:
        return None
    url = config.RECORD_URL.format(id=vehicle_id, vno=quote(vehicle_no))
    try:
        text = fetch(get_fn, url, state, headers=config.RECORD_HEADERS)
        rec = json.loads(text)
    except SourceBlocked:
        raise
    except (HttpFail, json.JSONDecodeError):
        return None
    return parse_accident(rec)


def parse_inspection(insp):
    """Из inspection/vehicle/{id} → сводка + проблемные внешние панели (outers).
    Коды статусов панелей: X=교환(замена), W=판금(рихтовка/покраска), C=부식(коррозия),
    A=흠집(царапина) и т.п. — заголовки берём как есть (RU-маппинг в i18n_ru)."""
    if not isinstance(insp, dict):
        return None
    master = insp.get("master") or {}
    detail = master.get("detail") or {}
    outers = []
    for o in insp.get("outers") or []:
        title = (o.get("type") or {}).get("title")
        statuses = [(s or {}).get("title") for s in (o.get("statusTypes") or []) if s]
        codes = [(s or {}).get("code") for s in (o.get("statusTypes") or []) if s]
        outers.append({"panel": title, "status": [s for s in statuses if s],
                       "codes": [c for c in codes if c]})
    inner_bad = []
    for grp in insp.get("inners") or []:
        for ch in grp.get("children") or []:
            if ((ch.get("statusType") or {}).get("code")) not in (None, "1"):  # 1=양호(ок)
                t = (ch.get("type") or {}).get("title")
                if t:
                    inner_bad.append(t)
    summary = {
        "reportNo": master.get("supplyNum") or detail.get("recordNo"),
        "accident": master.get("accdient"),          # (так в API — опечатка accident)
        "simpleRepair": master.get("simpleRepair"),
        "boardState": (detail.get("boardStateType") or {}).get("title"),
        "usageChange": [(u or {}).get("title") for u in (detail.get("usageChangeTypes") or []) if u],
        "serious": [(s or {}).get("title") for s in (detail.get("seriousTypes") or []) if s],
        "tuning": detail.get("tuning"),
    }
    return {"inspection_json": json.dumps(
        {"summary": summary, "outers": outers, "innerBad": inner_bad}, ensure_ascii=False)}


def fetch_inspection(get_fn, vehicle_id, state):
    """inspection ключуется по vehicleId (БЕЗ vehicleNo). +1 запрос/машину. Грейсфул не-200 → None."""
    if not vehicle_id:
        return None
    url = config.INSPECTION_URL.format(id=vehicle_id)
    try:
        text = fetch(get_fn, url, state, headers=config.RECORD_HEADERS)
        insp = json.loads(text)
    except SourceBlocked:
        raise
    except (HttpFail, json.JSONDecodeError):
        return None
    return parse_inspection(insp)


# ───────────────────────────── шаги прогона ─────────────────────────────────
def fetch_list_ids(get_fn, state):
    ids = []
    offset = 0
    while len(ids) < config.TARGET_RECORDS:
        sr = f"|{config.SORT_KEY}|{offset}|{config.PAGE_SIZE}"
        url = (f"{config.LIST_URL}?count=true&q={quote(config.SEARCH_Q)}&sr={quote(sr)}")
        text = fetch(get_fn, url, state)
        data = json.loads(text)
        chunk = data.get("SearchResults") or []
        if not chunk:
            break
        for row in chunk:
            try:
                ids.append(int(row["Id"]))
            except (KeyError, ValueError, TypeError):
                continue
        offset += config.PAGE_SIZE
    return ids[: config.TARGET_RECORDS]


def build_row(car_id, raw_text, parsed, ts):
    """Полная строка cars по канону storage.CARS_COLUMNS (idempotent upsert по id)."""
    row = {c: parsed.get(c) for c in storage.CARS_COLUMNS}
    row["id"] = car_id
    row["raw_json"] = raw_text
    row["url"] = f"https://fem.encar.com/cars/detail/{car_id}"
    row["first_seen"] = ts
    row["last_seen"] = ts
    return row


def main():
    storage.init()
    client_name, get_fn = _make_client()
    print(f"[scraper] backend={storage.backend_name()} client={client_name} "
          f"proxy={'ON (hidden)' if config.PROXY_URL else 'OFF'}")

    ts_start = now_iso()
    state = {"last_code": None}
    collected = 0
    any_parsed = False
    error_msg = None

    try:
        ids = fetch_list_ids(get_fn, state)
        print(f"[scraper] выдача: {len(ids)} id")
        for i, car_id in enumerate(ids, 1):
            url = config.DETAIL_URL.format(id=car_id)
            try:
                text = fetch(get_fn, url, state)
                detail = json.loads(text)
            except (HttpFail, json.JSONDecodeError) as e:
                print(f"  [{i}/{len(ids)}] id={car_id} SKIP: {e}")
                continue
            parsed = parse_detail(detail)
            if parsed["model"] and parsed["price"]:
                any_parsed = True
            # ДТП (record/open) и инспекция (inspection) — ПУБЛИЧНЫ, анонимны, ключ = vehicleId
            # (НЕ carid — это и был баг ложного «0%»). Покрытие ~96–100% по vehicleId (замер на
            # 30 пиннутых + 50 свежих, см. RECON_ACCIDENT.md), диагностического раскола нет —
            # гейт по diagnosisCar/recordView убран. +2 запроса на машину (detail+record+insp).
            # Грейсфул: нет vehicleId/данных → поля null (редкий промах = продана/без vehicleId).
            vid = parsed.get("_vehicle_id")
            if vid and parsed.get("vehicle_no"):
                acc = fetch_accident(get_fn, vid, parsed["vehicle_no"], state)
                if acc:
                    parsed.update(acc)
            if vid:
                ins = fetch_inspection(get_fn, vid, state)
                if ins:
                    parsed.update(ins)
            storage.upsert_cars([build_row(car_id, text, parsed, ts_start)])
            collected += 1
            print(f"  [{i}/{len(ids)}] id={car_id} {parsed['make']} {parsed['model']} "
                  f"{parsed['price']}₩ {parsed['year']} {parsed['mileage']}km "
                  f"photos={parsed['_photo_count']} "
                  f"ДТП={parsed.get('my_accident_cnt')}/{parsed.get('my_accident_cost')}")
    except HttpFail as e:
        error_msg = f"list/http fail: {e}"
        print(f"[scraper] FAIL: {error_msg}")
    except Exception as e:  # noqa: BLE001
        error_msg = f"{type(e).__name__}: {e}"
        print(f"[scraper] FAIL: {error_msg}")

    # ── ГЕЙТ СТАТУСА: чистая функция, поведение неизменно ──────────────────
    status = gating.decide_run_status(collected, config.SUCCESS_FLOOR, any_parsed, error_msg)
    if status == "degraded" and not error_msg:
        error_msg = (f"ниже порога: collected={collected} < SUCCESS_FLOOR="
                     f"{config.SUCCESS_FLOOR} или ни одной валидной детали")
    elif status == "fail" and not error_msg:
        error_msg = "0 записей"

    storage.write_run(ts_start, now_iso(), status, collected, state["last_code"], error_msg)
    print(f"[scraper] DONE status={status} collected={collected} last_http={state['last_code']}")
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
