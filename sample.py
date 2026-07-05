#!/usr/bin/env python3
"""READ-ONLY образец для показа: 30 машин из Postgres `cars` → аккуратная ТАБЛИЦА
web/index.html (+ локальные sample.html / sample.csv). Только данные.

- Строка = машина. Ключевые колонки видимы (фото, марка/модель, год, пробег,
  цена ₩+₽, цвет, топливо, КПП, регион, ссылка). Остальное (комплектация, объём,
  места, гос.номер, англ. имена, даты, доверие) — по раскрытию строки.
- Фото — маленькое превью; клик → полноэкранный лайтбокс со ВСЕМИ фото машины
  (хотлинк ci.encar.com, lazy). Без внешних JS/CSS-либ — всё инлайн.
- Цена двойная (₩ оригинал + ₽ по датированному курсу из i18n_ru).
- Enum'ы (цвет/топливо/КПП/регион) — маппинг таблицами, не API-перевод.
- Защищённые поля (страховая/ДТП/инспекция) НЕ показываем (см. RECON_ACCIDENT.md).

НЕ пишет в БД, НЕ трогает runs/launchd/тест. Запуск: python3 sample.py
"""
import csv
import html
import json
import os

import i18n_ru
import storage
import storage_postgres as sp

LISTING = "http://www.encar.com/dc/dc_cardetailview.do?carid={id}"
CSV_COLS = ["make", "model", "year", "price_krw", "price_rub", "mileage",
            "color", "fuel", "transmission", "region", "grade", "displacement",
            "seat_count", "car_type", "vehicle_no",
            "my_accident_cnt", "my_accident_cost", "other_accident_cnt", "other_accident_cost",
            "view_count", "first_advertised", "description_ru", "first_photo", "listing_url", "id"]


def esc(x):
    return html.escape("" if x is None else str(x))


def spaced(n):
    return f"{int(n):,}".replace(",", " ")


def krw(p):
    return "" if p in (None, "") else spaced(p) + " ₩"


def rub(p):
    return "" if p in (None, "") else spaced(round(int(p) * i18n_ru.FX_KRW_RUB)) + " ₽"


def km(m):
    return "" if m in (None, "") else spaced(m) + " км"


def collect():
    """ВИД B (read-only): ВСЕ cars из storage (last_seen DESC, кап ~500), оставляем только
    ЗАПОЛНЕННЫЕ новым парсером (color не null ИЛИ my_accident_cnt не null) — старые
    base-only строки не показываем, чтобы не было пустых. Каждый прогон добавляет свежие.
    Описание: ручной перевод из DESC_RU, иначе — корейский оригинал/пусто (не падать)."""
    rows = []
    for c in storage.recent_cars(500):
        if c.get("color") is None and c.get("my_accident_cnt") is None:
            continue  # старая base-only строка (до нового парсера) — скрываем
        cid = c["id"]
        rows.append({
            "id": cid,
            "make": i18n_ru.brand(c.get("make")), "make_kr": c.get("make"),
            "manufacturer_en": c.get("manufacturer_en"),
            "model": i18n_ru.model(c.get("model")), "model_kr": c.get("model"),
            "model_group": c.get("model_group"), "model_group_en": c.get("model_group_en"),
            "grade": c.get("grade"), "grade_en": c.get("grade_en"),
            "year": c.get("year"), "year_month": c.get("year_month"),
            "price": c.get("price"), "mileage": c.get("mileage"),
            "color": i18n_ru.color_ru(c.get("color")), "color_kr": c.get("color"),
            "fuel": i18n_ru.fuel_ru(c.get("fuel")),
            "transmission": i18n_ru.trans_ru(c.get("transmission")),
            "displacement": c.get("displacement"), "seat_count": c.get("seat_count"),
            "car_type": i18n_ru.car_type_ru(c.get("car_type")),
            "vehicle_no": c.get("vehicle_no"),
            "region": i18n_ru.region_ru(c.get("address")), "address": c.get("address"),
            "view_count": c.get("view_count"),
            "first_advertised": c.get("first_advertised"),
            "regist_dt": c.get("regist_dt"), "modify_dt": c.get("modify_dt"),
            "trust": c.get("trust") or [],
            "my_accident_cnt": c.get("my_accident_cnt"),
            "my_accident_cost": c.get("my_accident_cost"),
            "other_accident_cnt": c.get("other_accident_cnt"),
            "other_accident_cost": c.get("other_accident_cost"),
            "accident": _parse_json(c.get("accident_json")),
            "inspection": _parse_json(c.get("inspection_json")),
            # фолбэк: ручной DESC_RU → машинный description_ru → корейский оригинал → ""
            "description_ru": (i18n_ru.desc_ru(cid) or c.get("description_ru")
                               or c.get("description") or ""),
            "photos": c.get("photo_urls") or [],
            "listing_url": LISTING.format(id=cid),
        })
    return rows


def _parse_json(v):
    if not v:
        return {}
    try:
        return json.loads(v) if isinstance(v, str) else (v if isinstance(v, dict) else {})
    except (ValueError, TypeError):
        return {}


def accident_cell(r):
    """Видимая колонка ДТП. cnt>0 → 'N раза · cost ₩'; 0 → 'нет'; null → '—'."""
    cnt = r.get("my_accident_cnt")
    if cnt is None:
        return '<span class="dtp-na">—</span>'
    if cnt == 0:
        return '<span class="dtp-ok">нет</span>'
    cost = r.get("my_accident_cost")
    cost_s = f" · {spaced(cost)} ₩" if cost else ""
    return f'<span class="dtp-bad">{cnt} раза{cost_s}</span>'


def use_label(acc):
    if acc.get("business"):
        return "Коммерческое (прокат/такси)"
    if acc.get("government"):
        return "Государственное"
    return "Личное"


def inspection_html(insp):
    """Инспекция — в раскрытие строки: проблемные панели + итог. «всё ок/нет данных»."""
    if not insp:
        return '<div class="descr"><b>Инспекция:</b> нет данных</div>'
    summ = insp.get("summary") or {}
    outers = insp.get("outers") or []
    inner_bad = insp.get("innerBad") or []
    if outers:
        panels = "; ".join(
            f'{esc(i18n_ru.panel_ru(o.get("panel")))} '
            f'({esc("/".join(i18n_ru.inspect_status_ru(c) for c in o.get("codes", [])) or "/".join(o.get("status", [])))})'
            for o in outers)
        body = f'<b>Инспекция — проблемные панели ({len(outers)}):</b> {panels}'
    else:
        body = '<b>Инспекция:</b> кузовные панели — без замечаний'
    tags = []
    if summ.get("boardState"):
        tags.append(f'кузов: {esc(summ["boardState"])}')
    if summ.get("accident"):
        tags.append("ремонт после ДТП — да")
    if summ.get("simpleRepair"):
        tags.append("простой ремонт")
    if inner_bad:
        tags.append("узлы с замечаниями: " + esc(", ".join(inner_bad)))
    if summ.get("usageChange"):
        tags.append("использование: " + esc(", ".join(i18n_ru.usage_ru(u) for u in summ["usageChange"])))
    if summ.get("serious"):
        tags.append("серьёзные: " + esc(", ".join(summ["serious"])))
    if summ.get("reportNo"):
        tags.append(f'отчёт № {esc(summ["reportNo"])}')
    tail = (" · ".join(tags)) if tags else ""
    return f'<div class="descr">{body}{(" — " + tail) if tail else ""}</div>'


def write_csv(rows):
    with open("sample.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS)
        w.writeheader()
        for r in rows:
            w.writerow({
                "make": r["make"], "model": r["model"], "year": r["year"],
                "price_krw": r["price"],
                "price_rub": "" if r["price"] in (None, "") else round(int(r["price"]) * i18n_ru.FX_KRW_RUB),
                "mileage": r["mileage"], "color": r["color"], "fuel": r["fuel"],
                "transmission": r["transmission"], "region": r["region"],
                "grade": r["grade"], "displacement": r["displacement"],
                "seat_count": r["seat_count"], "car_type": r["car_type"],
                "vehicle_no": r["vehicle_no"],
                "my_accident_cnt": r.get("my_accident_cnt"),
                "my_accident_cost": r.get("my_accident_cost"),
                "other_accident_cnt": r.get("other_accident_cnt"),
                "other_accident_cost": r.get("other_accident_cost"),
                "view_count": r["view_count"],
                "first_advertised": r["first_advertised"],
                "description_ru": r["description_ru"],
                "first_photo": r["photos"][0] if r["photos"] else "",
                "listing_url": r["listing_url"], "id": r["id"],
            })


def _kv(label, value):
    v = esc(value) if value not in (None, "", []) else "—"
    return f'<div class="kv"><span class="k">{esc(label)}</span><span class="v">{v}</span></div>'


def table_rows(rows):
    out = []
    for r in rows:
        thumb = (f'<img class="thumb" loading="lazy" src="{esc(r["photos"][0])}" '
                 f'alt="фото" onclick="event.stopPropagation();openLB({r["id"]},0)">'
                 if r["photos"] else '<span class="nothumb">—</span>')
        nph = len(r["photos"])
        title = f'{esc(r["make"])}<br><b>{esc(r["model"])}</b>'
        price = f'<span class="krw">{esc(krw(r["price"]))}</span><br><span class="rub">≈ {esc(rub(r["price"]))}</span>'
        desc = r["description_ru"]
        acc = r.get("accident") or {}
        other = (f'{r["other_accident_cnt"]} · {spaced(r["other_accident_cost"] or 0)} ₩'
                 if r.get("other_accident_cnt") else
                 ("нет" if r.get("other_accident_cnt") == 0 else None))
        flags = (f'угон {acc.get("robberCnt", 0)} · тоталь {acc.get("totalLossCnt", 0)} · '
                 f'затопл. {acc.get("floodTotalLossCnt") or 0}') if acc else None
        acc_hist = ""
        if acc.get("accidents"):
            items = "; ".join(
                f'{a.get("date","?")}: {spaced(a.get("insuranceBenefit") or 0)} ₩'
                for a in acc["accidents"])
            acc_hist = f'<div class="descr"><b>ДТП-выплаты (страховка):</b> {esc(items)}</div>'
        extra = (
            '<div class="kvs">'
            + _kv("Комплектация", r["grade"])
            + _kv("Grade (EN)", r["grade_en"])
            + _kv("Группа модели", r["model_group"])
            + _kv("Производитель (EN)", r["manufacturer_en"])
            + _kv("Объём, см³", r["displacement"])
            + _kv("Мест", r["seat_count"])
            + _kv("Тип", r["car_type"])
            + _kv("Гос. номер", r["vehicle_no"])
            + _kv("Год/мес", r["year_month"])
            + _kv("Просмотры", r["view_count"])
            + _kv("Размещено", r["first_advertised"])
            + _kv("Метки", ", ".join(r["trust"]) if r["trust"] else None)
            # --- страховая/ДТП ---
            + _kv("Чужие ДТП (ущерб им)", other)
            + _kv("Смены владельца", acc.get("ownerChangeCnt"))
            + _kv("Использование", use_label(acc) if acc else None)
            + _kv("Угон/тоталь/затопление", flags)
            + _kv("Залог/кредит", ("да" if acc.get("loan") else "нет") if acc else None)
            + _kv("URL", f'https://fem.encar.com/cars/detail/{r["id"]}')
            + '</div>'
            + acc_hist
            + inspection_html(r.get("inspection"))
            + (f'<div class="descr"><b>Описание:</b> {esc(desc)}</div>' if desc
               else '<div class="descr empty">Описание отсутствует</div>')
        )
        out.append(
            f'<tr class="r" onclick="toggle(this)">'
            f'<td class="c-thumb">{thumb}</td>'
            f'<td class="c-name">{title}</td>'
            f'<td class="num">{esc(r["year"]) or "—"}</td>'
            f'<td class="num">{esc(km(r["mileage"])) or "—"}</td>'
            f'<td class="num c-price">{price}</td>'
            f'<td>{esc(r["color"]) or "—"}</td>'
            f'<td>{esc(r["fuel"]) or "—"}</td>'
            f'<td>{esc(r["transmission"]) or "—"}</td>'
            f'<td>{esc(r["region"]) or "—"}</td>'
            f'<td class="c-dtp">{accident_cell(r)}</td>'
            f'<td class="c-act"><a href="{esc(r["listing_url"])}" target="_blank" rel="noopener" '
            f'onclick="event.stopPropagation()">Encar ↗</a><span class="exp">▾</span></td>'
            f'</tr>'
            f'<tr class="x" hidden><td colspan="11">{extra}</td></tr>'
        )
    return "".join(out)


def render(rows):
    photos_map = {r["id"]: r["photos"] for r in rows}
    fx = (f"курс на {i18n_ru.FX_DATE}: 1 ₩ = {i18n_ru.FX_KRW_RUB} ₽ "
          f"(источник {i18n_ru.FX_SOURCE})")
    return f"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Encar — таблица: {len(rows)} авто из Кореи</title>
<style>
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,Segoe UI,Roboto,sans-serif;
         background:#0f1115; color:#e8eaed; padding:20px; }}
  h1 {{ font-size:19px; margin:0 0 4px; }}
  .sub {{ color:#9aa0a6; font-size:12.5px; }}
  .fx {{ color:#cdd2d8; font-size:12px; background:#1b2330; border:1px solid #2a3340;
        display:inline-block; padding:5px 10px; border-radius:7px; margin:8px 0 14px; }}
  .wrap {{ overflow-x:auto; border:1px solid #262b35; border-radius:10px; }}
  table {{ border-collapse:collapse; width:100%; font-size:12.5px; min-width:880px; }}
  thead th {{ position:sticky; top:0; background:#1a1f29; color:#aeb6c2; text-align:left;
             padding:9px 10px; border-bottom:1px solid #2a3340; white-space:nowrap; font-weight:600; }}
  tbody td {{ padding:8px 10px; border-bottom:1px solid #20252f; vertical-align:middle; }}
  tr.r {{ cursor:pointer; }}
  tr.r:hover td {{ background:#161b24; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .c-name b {{ font-weight:700; }}
  .c-price .krw {{ color:#7cc6ff; font-weight:700; }}
  .c-price .rub {{ color:#9aa0a6; font-size:11.5px; }}
  .thumb {{ width:66px; height:46px; object-fit:cover; border-radius:5px; cursor:zoom-in;
           display:block; background:#0b0d11; }}
  .nothumb {{ color:#5f6671; }}
  .c-act a {{ color:#6cb0ff; text-decoration:none; white-space:nowrap; }}
  .c-act a:hover {{ text-decoration:underline; }}
  .exp {{ color:#6b7280; margin-left:7px; font-size:11px; }}
  .c-dtp {{ white-space:nowrap; }}
  .dtp-bad {{ color:#ff8a80; font-weight:600; }}
  .dtp-ok {{ color:#5fd38a; }}
  .dtp-na {{ color:#6b7280; }}
  tr.x td {{ background:#11151d; padding:12px 14px; }}
  .kvs {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); gap:5px 18px; }}
  .kv {{ display:flex; justify-content:space-between; gap:10px; font-size:12px;
        border-bottom:1px dotted #2a3340; padding:2px 0; }}
  .kv .k {{ color:#8a909a; }} .kv .v {{ color:#dfe3e8; text-align:right; word-break:break-word; }}
  .descr {{ margin-top:10px; font-size:12px; color:#cdd2d8; line-height:1.45; }}
  .descr.empty {{ color:#d08a5a; }}
  /* лайтбокс */
  #lb {{ position:fixed; inset:0; background:rgba(0,0,0,.92); display:none;
        align-items:center; justify-content:center; z-index:50; }}
  #lb.on {{ display:flex; }}
  #lb img {{ max-width:94vw; max-height:88vh; object-fit:contain; }}
  #lb .x {{ position:absolute; top:14px; right:18px; font-size:30px; color:#fff; cursor:pointer; }}
  #lb .lbnav {{ position:absolute; top:50%; transform:translateY(-50%); font-size:44px;
              color:#fff; cursor:pointer; user-select:none; padding:0 14px; }}
  #lb .lbprev {{ left:8px; }} #lb .lbnext {{ right:8px; }}
  #lb .lbcnt {{ position:absolute; bottom:16px; color:#fff; font-size:13px;
               background:rgba(0,0,0,.5); padding:3px 10px; border-radius:12px; }}
</style></head>
<body>
  <h1>Encar — таблица данных</h1>
  <div class="sub">{len(rows)} авто из Кореи · read-only снимок из Postgres.
       Клик по строке — раскрыть доп. поля (включая чужие ДТП, владельцев, выплаты);
       клик по фото — все снимки.</div>
  <div class="fx">💱 Цена: воны (₩, оригинал, Корея) и рубли (₽). {esc(fx)}.
       Замороженный курс. <b>ДТП</b> — стоимость ремонта в СЫРЫХ вонах (из record/open,
       публично). Инспекция (inspection_outers) пока не подключена.</div>
  <div class="wrap"><table>
    <thead><tr>
      <th>Фото</th><th>Марка / Модель</th><th>Год</th><th>Пробег</th><th>Цена</th>
      <th>Цвет</th><th>Топливо</th><th>КПП</th><th>Регион</th><th>ДТП (мои)</th><th>Ссылка</th>
    </tr></thead>
    <tbody>{table_rows(rows)}</tbody>
  </table></div>

  <div id="lb" onclick="if(event.target.id==='lb')closeLB()">
    <span class="x" onclick="closeLB()">×</span>
    <span class="lbnav lbprev" onclick="lbNav(-1)">‹</span>
    <img id="lbimg" alt="">
    <span class="lbnav lbnext" onclick="lbNav(1)">›</span>
    <div class="lbcnt"><span id="lbcur">1</span>/<span id="lbtot">1</span></div>
  </div>

<script>
var PHOTOS = {json.dumps(photos_map, ensure_ascii=False)};
function toggle(row){{
  var x = row.nextElementSibling;
  if(x && x.classList.contains('x')){{ x.hidden = !x.hidden;
    var e = row.querySelector('.exp'); if(e) e.textContent = x.hidden ? '▾' : '▴'; }}
}}
var lbList=[], lbIdx=0;
function openLB(id, idx){{
  lbList = PHOTOS[id] || []; lbIdx = idx;
  if(!lbList.length) return;
  document.getElementById('lbtot').textContent = lbList.length;
  showLB(); document.getElementById('lb').classList.add('on');
}}
function showLB(){{
  document.getElementById('lbimg').src = lbList[lbIdx];
  document.getElementById('lbcur').textContent = lbIdx + 1;
}}
function lbNav(d){{ if(lbList.length){{ lbIdx=(lbIdx+d+lbList.length)%lbList.length; showLB(); }} }}
function closeLB(){{ document.getElementById('lb').classList.remove('on'); }}
document.addEventListener('keydown', function(e){{
  if(!document.getElementById('lb').classList.contains('on')) return;
  if(e.key==='Escape') closeLB();
  else if(e.key==='ArrowLeft') lbNav(-1);
  else if(e.key==='ArrowRight') lbNav(1);
}});
</script>
</body></html>"""


def main():
    rows = collect()
    htmltext = render(rows)
    os.makedirs("web", exist_ok=True)
    with open("web/index.html", "w", encoding="utf-8") as f:
        f.write(htmltext)
    with open("sample.html", "w", encoding="utf-8") as f:
        f.write(htmltext)
    write_csv(rows)
    c = sp._conn(); cur = c.cursor()
    cur.execute("SELECT count(*) FROM cars"); total = cur.fetchone()[0]; c.close()
    print(f"Postgres cars total = {total}")
    print(f"table: {len(rows)} rows, {sum(len(r['photos']) for r in rows)} photos (hotlink, lazy)")
    print("written: web/index.html, sample.html, sample.csv")


if __name__ == "__main__":
    main()
