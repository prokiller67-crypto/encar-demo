#!/usr/bin/env python3
"""READ-ONLY вьюер: читает БД ЧЕРЕЗ storage.py и генерит ОДИН статический
самодостаточный report.html (снимок на момент запуска). Двойной клик — открыл.

ГРАНИЦА (жёстко): никаких процессов/портов/Flask/refresh. Это НЕ дашборд.
Ограничения: read-only; НЕ импортируется из scraper; НЕ в launchd; НЕ пишет в БД;
успех НЕ вычисляет (факт-гейт — в скрейпере; три корзины — общий liveness.py).
sqlite3 напрямую НЕ импортируется — только через storage.py. Только stdlib.

Запуск:  python3 view.py && open report.html
"""
import html
from datetime import datetime

import config
import liveness
import storage

OUT = "report.html"

STATE_COLOR = {"ok": "#2ea043", "broken": "#d1242f", "none": "#8b949e"}
STATE_LABEL = {"ok": "ok", "broken": "сломалось", "none": "не исполнялось"}


# ───────────────────────── детект аномалий ──────────────────────────────────
def car_anomaly(car):
    """Список причин-аномалий (пусто = ок). Детект автоматический, не на глаз."""
    bad = []
    if not car.get("model") or not str(car["model"]).strip():
        bad.append("model пусто")
    price = car.get("price")
    if price is None or price == 0:
        bad.append("price=0/нет")
    mileage = car.get("mileage")
    if mileage is None:
        bad.append("mileage нет")
    elif mileage < 0 or mileage > 2_000_000:
        bad.append("mileage абсурд")
    year = car.get("year")
    if year is None or year < 1980 or year > 2030:
        bad.append("year кривой")
    if not car.get("photo_urls"):
        bad.append("нет фото")
    if not car.get("description") or not str(car["description"]).strip():
        bad.append("пустое описание")
    return bad


def krw(price):
    if price is None:
        return "—"
    return f"{price:,}".replace(",", " ") + " ₩"


def trunc(text, n=110):
    if not text:
        return ""
    t = " ".join(str(text).split())
    return t[:n] + ("…" if len(t) > n else "")


# ─────────────────────────── демо-фолбэк ────────────────────────────────────
def demo_runs():
    return [
        {"ts_start": "2026-05-30 10:00:01", "status": "ok", "records_collected": 50,
         "last_http_code": 200, "error_msg": ""},
        {"ts_start": "2026-05-29 10:00:03", "status": "degraded", "records_collected": 12,
         "last_http_code": 200, "error_msg": "ниже порога: collected=12 < 40"},
        {"ts_start": "2026-05-28 10:00:02", "status": "fail", "records_collected": 0,
         "last_http_code": 500, "error_msg": "list/http fail: HTTP 500"},
    ]


def demo_cars():
    return [
        {"id": 40000001, "make": "현대", "model": "그랜저", "price": 32_500_000,
         "year": 2021, "mileage": 41000, "description": "원바디 무사고, 정비이력 완비.",
         "photo_urls": ["https://ci.encar.com/carpicture/demo_001.jpg"]},
        {"id": 40000002, "make": "기아", "model": "K5", "price": 21_900_000,
         "year": 2020, "mileage": 63000, "description": "1인 신조, 흡연 무.",
         "photo_urls": ["https://ci.encar.com/carpicture/demo_002.jpg",
                        "https://ci.encar.com/carpicture/demo_003.jpg"]},
        {"id": 40000003, "make": "", "model": "", "price": 0, "year": None,
         "mileage": None, "description": "", "photo_urls": []},  # аномалия — для подсветки
    ]


def esc(x):
    return html.escape("" if x is None else str(x))


def render():
    res = liveness.compute(config.DB_PATH, window_days=config.WINDOW_DAYS)
    try:
        runs = storage.recent_runs(30)
        cars = storage.recent_cars(60)
    except Exception:  # noqa: BLE001
        runs, cars = [], []

    demo = not runs and not cars
    if demo:
        runs, cars = demo_runs(), demo_cars()

    generated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    c = res["counts"]

    cells = ""
    for d in res["days"]:
        col = STATE_COLOR[d["state"]]
        title = f"{d['date']}: {STATE_LABEL[d['state']]} ({d['runs']} прогон(ов))"
        cells += f'<span class="cell" style="background:{col}" title="{esc(title)}"></span>'

    run_rows = ""
    for r in runs:
        st = r["status"]
        cls = {"ok": "s-ok", "degraded": "s-bad", "fail": "s-bad"}.get(st, "")
        run_rows += (
            f"<tr><td>{esc(r['ts_start'])}</td>"
            f'<td class="{cls}">{esc(st)}</td>'
            f"<td class='num'>{esc(r['records_collected'])}</td>"
            f"<td class='num'>{esc(r['last_http_code'])}</td>"
            f"<td>{esc(r['error_msg'])}</td></tr>"
        )

    enriched = [(car_anomaly(car), car) for car in cars]
    enriched.sort(key=lambda t: (len(t[0]) == 0, t[1].get("id") or 0))  # аномалии наверх
    anomaly_count = sum(1 for bad, _ in enriched if bad)

    car_cards = ""
    for bad, car in enriched:
        cls = "card bad" if bad else "card"
        title = (f"{esc(car.get('make') or '')} {esc(car.get('model') or '')}").strip() or "<i>(пусто)</i>"
        photos = car.get("photo_urls") or []
        nph = len(photos)
        first = esc(photos[0]) if photos else ""
        photo_line = (f'<div class="photos">📷 {nph} фото · <span class="url">{first}</span></div>'
                      if nph else '<div class="photos none">📷 нет фото</div>')
        desc = trunc(car.get("description"))
        desc_line = (f'<div class="desc">{esc(desc)}</div>' if desc
                     else '<div class="desc none">(описание пусто)</div>')
        mileage = car.get("mileage")
        mileage_s = "—" if mileage is None else f"{mileage:,} km".replace(",", " ")
        badge = f'<div class="flags">⚠ {esc(", ".join(bad))}</div>' if bad else ""
        car_cards += (
            f'<div class="{cls}">'
            f'<div class="model">{title}</div>'
            f'<div class="price">{esc(krw(car.get("price")))}</div>'
            f'<div class="meta">{esc(car.get("year")) if car.get("year") else "—"} · {esc(mileage_s)}</div>'
            f"{desc_line}{photo_line}"
            f'<div class="cid">id {esc(car.get("id"))}</div>'
            f"{badge}</div>"
        )

    demo_banner = (
        '<div class="demo">⚠ ДЕМО-ДАННЫЕ, настоящих ещё нет — это форма отчёта. '
        'Запусти <code>python3 scraper.py</code>, и демо исчезнет само.</div>'
        if demo else ""
    )

    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<title>Encar scraper — отчёт живучести</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: -apple-system, Segoe UI, Roboto, sans-serif; margin: 0;
         background:#0d1117; color:#e6edf3; padding:28px; }}
  h1 {{ font-size:20px; margin:0 0 4px; }}
  h2 {{ font-size:15px; margin:28px 0 10px; color:#9da7b3;
        border-bottom:1px solid #21262d; padding-bottom:6px; }}
  .sub {{ color:#8b949e; font-size:12px; margin-bottom:18px; }}
  .demo {{ background:#3d2c00; border:1px solid #9e7700; color:#ffd866;
          padding:10px 14px; border-radius:8px; margin-bottom:18px; font-size:13px; }}
  .demo code {{ color:#fff; }}
  .headline {{ font-size:30px; font-weight:700; }}
  .buckets {{ display:flex; gap:14px; flex-wrap:wrap; margin:12px 0; }}
  .b {{ padding:10px 16px; border-radius:8px; font-size:13px; min-width:150px;
        border:1px solid #21262d; }}
  .b .n {{ font-size:24px; font-weight:700; display:block; }}
  .b.ok    {{ background:#0f2417; }} .b.ok .n    {{ color:#2ea043; }}
  .b.bad   {{ background:#2a1416; }} .b.bad .n   {{ color:#f85149; }}
  .b.none  {{ background:#1a1d22; }} .b.none .n  {{ color:#8b949e; }}
  .bar {{ display:flex; gap:3px; margin:14px 0 6px; }}
  .cell {{ width:22px; height:34px; border-radius:3px; }}
  .legend {{ font-size:12px; color:#8b949e; }}
  .note {{ font-size:12px; color:#8b949e; margin-top:8px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th,td {{ text-align:left; padding:6px 9px; border-bottom:1px solid #21262d;
           vertical-align:top; }}
  th {{ color:#8b949e; font-weight:600; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .s-ok {{ color:#2ea043; font-weight:600; }}
  .s-bad {{ color:#f85149; font-weight:600; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(240px,1fr));
           gap:10px; }}
  .card {{ background:#161b22; border:1px solid #21262d; border-radius:8px;
           padding:10px 12px; }}
  .card.bad {{ border-color:#f85149; background:#2a1416; }}
  .card .model {{ font-weight:600; font-size:13px; margin-bottom:3px; }}
  .card .price {{ color:#58a6ff; font-size:15px; font-weight:700; }}
  .card .meta {{ color:#9da7b3; font-size:12px; margin-top:2px; }}
  .card .desc {{ color:#c9d1d9; font-size:11.5px; margin-top:6px; line-height:1.35; }}
  .card .desc.none, .card .photos.none {{ color:#f0883e; }}
  .card .photos {{ color:#7d8590; font-size:11px; margin-top:5px; }}
  .card .photos .url {{ color:#6e7681; word-break:break-all; }}
  .card .cid {{ color:#6e7681; font-size:11px; margin-top:4px; }}
  .card .flags {{ color:#ffb4ab; font-size:11px; margin-top:6px; font-weight:600; }}
</style></head>
<body>
  <h1>Encar scraper — отчёт живучести</h1>
  <div class="sub">Снимок на {esc(generated)} · окно {res['window_days']} дн.
       · backend={esc(storage.backend_name())} · read-only static report (не дашборд)</div>
  {demo_banner}

  <h2>1 · Живучесть за {res['window_days']} дней — три раздельные корзины</h2>
  <div class="headline">Чистые дни: {res['headline']}
       <span style="font-size:16px;color:#8b949e">({res['headline_ratio']*100:.0f}%)</span></div>
  <div class="buckets">
    <div class="b ok"><span class="n">{c['ok']}</span>(a) чистые дни (ok)</div>
    <div class="b bad"><span class="n">{c['broken']}</span>(b) сломалось (fail/degraded)</div>
    <div class="b none"><span class="n">{c['none']}</span>(c) не исполнялось (нет строки)</div>
  </div>
  <div class="bar">{cells}</div>
  <div class="legend">{esc(res['days'][0]['date'])} … {esc(res['days'][-1]['date'])}
     &nbsp;|&nbsp; <span style="color:#2ea043">█</span> ok
     <span style="color:#d1242f">█</span> сломалось
     <span style="color:#8b949e">█</span> не исполнялось</div>
  <div class="note">Серый = строки за день НЕТ (ноут спал/выключен) — «не исполнялось», НЕ бан.</div>

  <h2>2 · Последние прогоны (runs)</h2>
  <table>
    <tr><th>ts_start</th><th>status</th><th>records</th><th>http</th><th>error_msg</th></tr>
    {run_rows or '<tr><td colspan="5">нет прогонов</td></tr>'}
  </table>

  <h2>3 · Последние машины (cars) — аномалии красным, наверху ({anomaly_count} шт.)</h2>
  <div class="note" style="margin-bottom:10px">Глазная проверка против «тихо пустых»
     прогонов: price=0 / model пусто / mileage кривой / нет фото / пустое описание.
     Детект автоматический, подсветка — чтобы не зависеть от внимательности.</div>
  <div class="grid">{car_cards or '<div>нет машин</div>'}</div>
</body></html>"""


def main():
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(render())
    print(f"[view] записан {OUT} (read-only снимок, backend={storage.backend_name()})")


if __name__ == "__main__":
    main()
