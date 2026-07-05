#!/usr/bin/env python3
"""КОНТРОЛИРУЕМЫЙ ПИЛОТ оценки полного скрейпа Encar через KR-residential-прокси.

ТОЛЬКО ЗАМЕР. Цель — на МАЛОЙ выборке (PILOT_CARS) измерить три величины,
чтобы экстраполировать полный бэкафилл (~240k машин):
  1) ban-rate           — доля заблокированных запросов (403/429) на продакшен-паттерне;
  2) байт на машину     — объём detail + record/ДТП + inspection;
  3) churn              — новых объявлений в час (двухточечный снапшот top-K новейших id).

Изоляция (НИЧЕГО из боевого не трогаем):
  • scraper.py / run.sh / com.encar.scraper.plist / launchd-джоб — не меняются;
  • в БД НЕ пишем (никаких storage.upsert / write_run);
  • переиспользуем HTTP/парсинг-хелперы scraper.py — НЕ дублируем их;
  • прокси берём из PILOT_PROXY_URL (иначе PROXY_URL). Ключ в .env переименован в
    PILOT_PROXY_URL → config.PROXY_URL=None → плановый демо-джоб остаётся DIRECT.
  • пишем только локальные pilot_results*.json / pilot_churn_snapshot*.json (в .gitignore).

Запуск:
  .venv/bin/python3 pilot.py                          # боевой пилот (PILOT_CARS=500)
  PILOT_CARS=10 PILOT_CHURN_TOP_K=20 PILOT_DRY=1 \\
      .venv/bin/python3 pilot.py                       # сухой прогон через прокси

PILOT_DRY=1 НЕ мок и НЕ офлайн: он лишь отделяет артефакты (*.dry.json) от боевых,
чтобы не затирать реальный churn-снапшот. Дешевизна сухого прогона — от малого
PILOT_CARS (запросы всё равно идут на живой KR-прокси).

Метрика байт — это РАСПАКОВАННЫЙ JSON (len(text.utf-8)); сетевой трафик с gzip меньше.
Время/throughput — ОДНОПОТОЧНЫЙ замер с продовым джиттером (SLEEP_MIN..MAX) и backoff.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import quote

import config   # импорт триггерит config._load_env() → .env попадает в os.environ
import scraper  # переиспользуем: _make_client / fetch / parse_detail / fetch_accident / fetch_inspection

# ───────────────────────────── параметры пилота ─────────────────────────────
# Константы сверху файла; env-override нужен только для дешёвого сухого прогона.
PILOT_CARS = int(os.environ.get("PILOT_CARS", "500"))      # размер выборки (дефолт 500)
CHURN_TOP_K = int(os.environ.get("PILOT_CHURN_TOP_K", "2000"))  # top-K новейших id в снапшоте
FULL_FLEET = int(os.environ.get("PILOT_FULL_FLEET", "240000"))  # парк машин для экстраполяции
LIST_PAGE_SIZE = config.PAGE_SIZE                          # как в проде (25)
IPINFO_URL = "https://ipinfo.io/json"

DRY = os.environ.get("PILOT_DRY", "").strip().lower() in ("1", "true", "yes", "on")
_SUFFIX = ".dry.json" if DRY else ".json"
_HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_PATH = os.path.join(_HERE, "pilot_results" + _SUFFIX)
SNAPSHOT_PATH = os.path.join(_HERE, "pilot_churn_snapshot" + _SUFFIX)

# Прокси пилота: scraper.py его НЕ видит (он читает config.PROXY_URL, который теперь None).
PILOT_PROXY = os.environ.get("PILOT_PROXY_URL") or os.environ.get("PROXY_URL")


def _redact(s):
    """Вычищаем userinfo (user:pass@) из строки — чтобы кред прокси не утёк в stdout
    через текст исключения сетевого клиента."""
    return re.sub(r"//[^/\s]*@", "//***:***@", str(s))


# ───────────────────────── учёт запросов (ban-rate + байты) ─────────────────
class Stats:
    """Счётчик: статус-код и размер ответа на КАЖДЫЙ реальный HTTP-запрос (вкл. ретраи)."""

    def __init__(self):
        self.codes = {}     # код → count (-1 = сетевая ошибка/таймаут)
        self.requests = 0
        self.bytes = 0

    def record(self, code, nbytes):
        self.requests += 1
        self.codes[code] = self.codes.get(code, 0) + 1
        self.bytes += int(nbytes or 0)

    # удобные разрезы для отчёта
    def n(self, code):
        return self.codes.get(code, 0)

    @property
    def n_2xx(self):
        return sum(v for k, v in self.codes.items() if 200 <= k < 300)

    @property
    def n_4xx_other(self):
        return sum(v for k, v in self.codes.items() if 400 <= k < 500 and k not in (403, 429))

    @property
    def n_5xx(self):
        return sum(v for k, v in self.codes.items() if 500 <= k < 600)

    @property
    def n_net(self):
        return self.codes.get(-1, 0)

    def merge_from(self, other):
        for k, v in other.codes.items():
            self.codes[k] = self.codes.get(k, 0) + v
        self.requests += other.requests
        self.bytes += other.bytes


def counting_get(get_fn, stats):
    """Обёртка над scraper-get_fn: считает статус+байты каждого запроса и пропускает дальше.

    Сетевую ошибку фиксируем как код -1 и ПРОБРАСЫВАЕМ — чтобы scraper.fetch отработал её
    штатно (его except → last_code=-1, без ретрая). Так pacing/jitter/backoff = продовые.
    """
    def wrapped(url, headers=None):
        try:
            code, text = get_fn(url, headers)
        except Exception:           # noqa: BLE001 — сетевой/таймаут
            stats.record(-1, 0)
            raise
        nbytes = len(text.encode("utf-8")) if isinstance(text, str) else 0
        stats.record(code, nbytes)
        return code, text

    return wrapped


# ───────────────────────────── шаги пилота ──────────────────────────────────
def sanity_check(get_fn):
    """Подтверждаем, что экзит-IP прокси — корейский. Иначе ПРЕРЫВАЕМ (чтобы случайно
    не намерить DIRECT-прогон со своего IP)."""
    print(f"[pilot] sanity-check экзит-IP через прокси → {IPINFO_URL}")
    try:
        code, text = get_fn(IPINFO_URL)
    except Exception as e:          # noqa: BLE001
        sys.exit(f"[pilot] ПРЕРВАНО: прокси недоступен ({_redact(e)}). "
                 f"Проверь PILOT_PROXY_URL/PROXY_URL в .env.")
    if code != 200:
        sys.exit(f"[pilot] ПРЕРВАНО: ipinfo вернул HTTP {code} — не могу подтвердить экзит-страну.")
    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        sys.exit("[pilot] ПРЕРВАНО: не распарсил ответ ipinfo.")
    ip, country = info.get("ip"), info.get("country")
    city, org = info.get("city"), info.get("org")
    print(f"[pilot] exit IP={ip}  country={country}  city={city}  org={org}")
    if country != "KR":
        sys.exit(f"[pilot] ПРЕРВАНО: страна прокси = {country!r}, ожидалась 'KR'. "
                 f"Не мерю, чтобы не получить случайный DIRECT/не-KR замер.")
    bytes_ = len(text.encode("utf-8")) if isinstance(text, str) else 0
    return {"ip": ip, "country": country, "city": city, "org": org}, bytes_


def collect_newest(cget, n_target):
    """Тянем новейшие car id (sr=|ModifiedDate|offset|limit) пока не наберём n_target.

    Один проход обслуживает И выборку для per-car замера (первые PILOT_CARS), И снапшот
    churn (первые CHURN_TOP_K) — list-эндпоинт не дёргаем дважды. Возвращает
    (ids[:n_target], total_count, n_pages). Все запросы считаются в stats через cget.
    """
    ids, seen = [], set()
    total_count = None
    n_pages = 0
    offset = 0
    state = {"last_code": None}
    while len(ids) < n_target:
        sr = f"|{config.SORT_KEY}|{offset}|{LIST_PAGE_SIZE}"
        url = f"{config.LIST_URL}?count=true&q={quote(config.SEARCH_Q)}&sr={quote(sr)}"
        try:
            text = scraper.fetch(cget, url, state)   # продовый jitter+backoff
            data = json.loads(text)
        except (scraper.HttpFail, json.JSONDecodeError) as e:
            print(f"  [list] offset={offset} ОБРЫВ пагинации: {e}")
            break
        n_pages += 1
        if total_count is None:
            total_count = data.get("Count")
        chunk = data.get("SearchResults") or []
        if not chunk:
            break
        for row in chunk:
            try:
                cid = int(row["Id"])
            except (KeyError, ValueError, TypeError):
                continue
            if cid not in seen:
                seen.add(cid)
                ids.append(cid)
        offset += LIST_PAGE_SIZE
    return ids[:n_target], total_count, n_pages


def measure_cars(cget, ids):
    """Боевой per-car паттерн БЕЗ записи в БД: detail + record/ДТП + inspection.

    Возвращает (processed, skipped). Все запросы (вкл. ретраи и грейсфул-промахи
    record/inspection) считаются в stats через cget."""
    state = {"last_code": None}
    processed = skipped = 0
    n = len(ids)
    for i, car_id in enumerate(ids, 1):
        url = config.DETAIL_URL.format(id=car_id)
        try:
            text = scraper.fetch(cget, url, state)
            detail = json.loads(text)
        except (scraper.HttpFail, json.JSONDecodeError) as e:
            skipped += 1
            print(f"  [{i}/{n}] id={car_id} SKIP detail: {e}")
            continue
        parsed = scraper.parse_detail(detail)
        vid = parsed.get("_vehicle_id")
        vno = parsed.get("vehicle_no")
        # тот же набор, что в проде: +record (vehicleId+vehicleNo), +inspection (vehicleId).
        # Оба грейсфул (не-200/пусто → None) — но запрос всё равно посчитан в stats.
        if vid and vno:
            scraper.fetch_accident(cget, vid, vno, state)
        if vid:
            scraper.fetch_inspection(cget, vid, state)
        processed += 1
        if i % 25 == 0 or i == n:
            print(f"  [{i}/{n}] обработано={processed} пропущено={skipped} last_http={state['last_code']}")
    return processed, skipped


# ─────────────────────────────── churn ──────────────────────────────────────
def load_prev_snapshot():
    if not os.path.exists(SNAPSHOT_PATH):
        return None
    try:
        with open(SNAPSHOT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def compute_churn(prev, cur_ids, cur_count, cur_utc):
    """Сколько из текущих новейших id НЕ было в прошлом снапшоте → новых/час."""
    if not prev or not prev.get("top_ids"):
        return None
    prev_ids = set(prev["top_ids"])
    new_ids = [i for i in cur_ids if i not in prev_ids]
    try:
        prev_dt = datetime.fromisoformat(prev["utc"])
        cur_dt = datetime.fromisoformat(cur_utc)
        hours = (cur_dt - prev_dt).total_seconds() / 3600.0
    except (KeyError, ValueError):
        return None
    per_hour = round(len(new_ids) / hours, 1) if hours > 0 else None
    fully_rotated = len(new_ids) >= len(cur_ids) and len(cur_ids) > 0
    return {
        "new_since_prev": len(new_ids),
        "current_window_size": len(cur_ids),
        "hours_elapsed": round(hours, 3),
        "new_per_hour": per_hour,
        # если ВСЕ текущие id новые — окно полностью провернулось, per_hour = НИЖНЯЯ оценка
        "snapshot_fully_rotated_underestimate": fully_rotated,
        "prev_total_count": prev.get("count"),
        "cur_total_count": cur_count,
        "count_delta": (cur_count - prev["count"]) if isinstance(prev.get("count"), int)
        and isinstance(cur_count, int) else None,
    }


def save_snapshot(cur_ids, cur_count, cur_utc):
    snap = {
        "utc": cur_utc,
        "count": cur_count,
        "top_k": CHURN_TOP_K,
        "top_ids": cur_ids[:CHURN_TOP_K],
    }
    with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False)


# ─────────────────────────────── отчёт ──────────────────────────────────────
def _fmt_dur(sec):
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}ч {m}м {s}с"
    if m:
        return f"{m}м {s}с"
    return f"{s}с"


def build_report(sanity, total, s_list, s_cars, s_sanity_bytes, list_pages,
                 ids_collected, processed, skipped, t_list, t_cars, churn, cur_count):
    total_req = total.requests
    # ban-rate считаем по ЭНКАР-запросам (list + per-car), без sanity-пинга на ipinfo —
    # тот всегда 200 и к блокировкам Encar отношения не имеет.
    encar = Stats()
    encar.merge_from(s_list)
    encar.merge_from(s_cars)
    encar_req = encar.requests
    blocked = encar.n(403) + encar.n(429)
    ban_rate = round(100.0 * blocked / encar_req, 2) if encar_req else 0.0
    nonok_rate = round(100.0 * (encar_req - encar.n_2xx) / encar_req, 2) if encar_req else 0.0
    # «прочее» — добивка, чтобы именованные корзины суммировались до total (3xx/код вне диапазонов)
    other_codes = total_req - (total.n_2xx + total.n(403) + total.n(429)
                               + total.n_4xx_other + total.n_5xx + total.n_net)

    per_car_bytes = (s_cars.bytes / processed) if processed else 0
    per_car_reqs = (s_cars.requests / processed) if processed else 0
    list_bytes_per_id = (s_list.bytes / len(ids_collected)) if ids_collected else 0
    avg_car_sec = (t_cars / processed) if processed else 0
    avg_page_sec = (t_list / list_pages) if list_pages else 0
    avg_page_bytes = (s_list.bytes / list_pages) if list_pages else 0

    wall = t_list + t_cars
    throughput = round(processed / (wall / 60.0), 2) if wall > 0 and processed else 0.0

    # экстраполяция на полный парк: list-пагинация (1 страница / LIST_PAGE_SIZE машин) + per-car
    full_pages = -(-FULL_FLEET // LIST_PAGE_SIZE)  # ceil
    backfill_bytes = FULL_FLEET * per_car_bytes + full_pages * avg_page_bytes
    backfill_sec = FULL_FLEET * avg_car_sec + full_pages * avg_page_sec

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dry_run": DRY,
        "exit_ip": sanity.get("ip"),
        "exit_country": sanity.get("country"),
        "exit_city": sanity.get("city"),
        "exit_org": sanity.get("org"),
        "pilot_cars_requested": PILOT_CARS,
        "cars_processed": processed,
        "cars_skipped": skipped,
        "ids_collected": len(ids_collected),
        "list_total_count": cur_count,

        "requests_total": total_req,         # все HTTP, включая 1 sanity-пинг на ipinfo
        "encar_requests": encar_req,         # только Encar (list + per-car) — база для ban-rate
        "status_breakdown": {
            "200": total.n(200),
            "403": total.n(403),
            "429": total.n(429),
            "other_4xx": total.n_4xx_other,
            "5xx": total.n_5xx,
            "network_errors_timeouts": total.n_net,
            "other": other_codes,            # 3xx/прочее — чтобы корзины суммировались до total
            "raw_codes": {str(k): v for k, v in sorted(total.codes.items())},
        },
        "ban_rate_pct": ban_rate,            # (403+429)/encar_requests
        "non_2xx_rate_pct": nonok_rate,      # любой не-2xx / encar_requests
        "ban_rate_formula": "(#403 + #429) / encar_requests * 100 "
                            "(Encar list+detail+record+inspection; sanity-пинг исключён)",

        "bytes_total": total.bytes,
        "bytes_per_car": round(per_car_bytes),
        "requests_per_car": round(per_car_reqs, 2),
        "bytes_note": "РАСПАКОВАННЫЙ JSON (len(text.utf-8)); сетевой трафик с gzip заметно меньше",
        "phase_bytes": {
            "sanity": s_sanity_bytes,
            "list": s_list.bytes,
            "per_car": s_cars.bytes,
        },
        "phase_requests": {
            "sanity": 1,
            "list": s_list.requests,
            "per_car": s_cars.requests,
        },

        "wall_clock_sec": round(wall, 1),
        "wall_clock_human": _fmt_dur(wall),
        "throughput_cars_per_min": throughput,
        "timing_note": "однопоточный, продовый jitter SLEEP_MIN..MAX + backoff",

        "extrapolation_full_fleet": {
            "fleet_size": FULL_FLEET,
            "est_backfill_bytes": round(backfill_bytes),
            "est_backfill_gb": round(backfill_bytes / 1e9, 2),
            "est_time_sec": round(backfill_sec),
            "est_time_human": _fmt_dur(backfill_sec),
            "model": "FULL_FLEET*bytes_per_car + ceil(FULL_FLEET/PAGE_SIZE)*avg_list_page; "
                     "время по тем же фазам; ОДНОПОТОЧНО (параллелизм/доп.прокси сократят время)",
            "list_bytes_per_id": round(list_bytes_per_id),
            "avg_car_sec": round(avg_car_sec, 3),
            "avg_list_page_sec": round(avg_page_sec, 3),
        },

        "churn": churn,  # None на первом прогоне (снапшот только что засеян)
    }


def print_summary(rep):
    sb = rep["status_breakdown"]
    ex = rep["extrapolation_full_fleet"]
    print("\n" + "=" * 64)
    print(f"  PILOT {'(DRY RUN)' if rep['dry_run'] else ''} — сводка")
    print("=" * 64)
    print(f"  exit: {rep['exit_ip']} {rep['exit_country']} ({rep['exit_city']}, {rep['exit_org']})")
    print(f"  машин запрошено/обработано/пропущено: "
          f"{rep['pilot_cars_requested']}/{rep['cars_processed']}/{rep['cars_skipped']}")
    print(f"  list Count (всего по фильтру): {rep['list_total_count']}")
    print("-" * 64)
    print(f"  запросов всего: {rep['requests_total']}  (из них Encar: {rep['encar_requests']})")
    print(f"    200={sb['200']}  403={sb['403']}  429={sb['429']}  проч.4xx={sb['other_4xx']}  "
          f"5xx={sb['5xx']}  сеть/таймаут={sb['network_errors_timeouts']}  прочее={sb['other']}")
    print(f"  BAN-RATE: {rep['ban_rate_pct']}%  ({rep['ban_rate_formula']})")
    print(f"  не-2xx:   {rep['non_2xx_rate_pct']}%  (по Encar-запросам)")
    print("-" * 64)
    print(f"  байт всего: {rep['bytes_total']:,}  ({rep['bytes_total']/1e6:.2f} MB, распакованный JSON)")
    print(f"  байт/машину: {rep['bytes_per_car']:,}   запросов/машину: {rep['requests_per_car']}")
    print(f"  wall-clock: {rep['wall_clock_human']}   throughput: {rep['throughput_cars_per_min']} машин/мин")
    print("-" * 64)
    print(f"  ЭКСТРАПОЛЯЦИЯ на {ex['fleet_size']:,} машин:")
    print(f"    объём бэкафилла ≈ {ex['est_backfill_gb']} GB (распакованный JSON)")
    print(f"    время (однопоточно) ≈ {ex['est_time_human']}")
    print("-" * 64)
    if rep["churn"]:
        c = rep["churn"]
        flag = "  ⚠ окно полностью провернулось → НИЖНЯЯ оценка" if c.get(
            "snapshot_fully_rotated_underestimate") else ""
        print(f"  CHURN: {c['new_since_prev']} новых за {c['hours_elapsed']}ч → "
              f"{c['new_per_hour']} объявл./час{flag}")
        print(f"    Count: {c['prev_total_count']} → {c['cur_total_count']} (Δ={c['count_delta']})")
    else:
        print("  CHURN: n/a — снапшот засеян, повтори прогон через ≥1ч для второй точки")
    print("=" * 64 + "\n")


# ─────────────────────────────── main ───────────────────────────────────────
def main():
    if not PILOT_PROXY:
        sys.exit("[pilot] ПРЕРВАНО: не задан PILOT_PROXY_URL (или PROXY_URL) в .env — нет прокси.")

    # scraper._make_client() читает config.PROXY_URL → подсовываем прокси ТОЛЬКО в этом процессе.
    # Файл .env и плановый джоб не затрагиваются (тот видит config.PROXY_URL=None → DIRECT).
    config.PROXY_URL = PILOT_PROXY

    client_name, get_fn = scraper._make_client()
    print(f"[pilot] {'DRY RUN — ' if DRY else ''}client={client_name} proxy=ON (KR residential, скрыт) "
          f"PILOT_CARS={PILOT_CARS} CHURN_TOP_K={CHURN_TOP_K}")
    print(f"[pilot] вывод → {os.path.basename(RESULTS_PATH)}, {os.path.basename(SNAPSHOT_PATH)}")

    # 1) sanity-check экзит-страны (1 запрос, отдельно от per-car/list-статистики)
    sanity, sanity_bytes = sanity_check(get_fn)

    s_list, s_cars = Stats(), Stats()
    cget_list = counting_get(get_fn, s_list)
    cget_cars = counting_get(get_fn, s_cars)

    cur_utc = datetime.now(timezone.utc).isoformat()

    # 2) ОДНА пагинация: max(PILOT_CARS, CHURN_TOP_K) новейших id (для per-car и для churn)
    n_target = max(PILOT_CARS, CHURN_TOP_K)
    print(f"[pilot] тяну новейшие id из выдачи (нужно {n_target})…")
    t0 = time.monotonic()
    ids, cur_count, list_pages = collect_newest(cget_list, n_target)
    t_list = time.monotonic() - t0
    print(f"[pilot] собрано id={len(ids)} за {list_pages} стр. (Count={cur_count}) — {_fmt_dur(t_list)}")

    # 3) per-car замер на первых PILOT_CARS
    car_ids = ids[:PILOT_CARS]
    print(f"[pilot] per-car замер (detail+ДТП+inspection) на {len(car_ids)} машинах…")
    t0 = time.monotonic()
    processed, skipped = measure_cars(cget_cars, car_ids)
    t_cars = time.monotonic() - t0

    # 4) churn: сравнить с прошлым снапшотом, затем пересохранить текущий
    prev = load_prev_snapshot()
    churn = compute_churn(prev, ids[:CHURN_TOP_K], cur_count, cur_utc)
    save_snapshot(ids, cur_count, cur_utc)

    # 5) отчёт
    total = Stats()
    total.merge_from(s_list)
    total.merge_from(s_cars)
    total.record(200, sanity_bytes)  # sanity = 1 успешный запрос (200), учтём в total

    rep = build_report(sanity, total, s_list, s_cars, sanity_bytes, list_pages,
                       ids, processed, skipped, t_list, t_cars, churn, cur_count)
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print_summary(rep)
    print(f"[pilot] результат записан → {RESULTS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
