"""Доступ к инвентарю (таблица cars) для продуктового API.

READ-ONLY поверх той же БД, что наполняет слой сбора (scraper/backfill). Бэкенд/движок
берётся из корневого config.py (DB_BACKEND=postgres на бою, sqlite для локальной разработки —
локальная encar.db). Слой сбора НЕ трогаем: только читаем.

Возвращаем строки как dict; плейсхолдеры параметров подставляем под движок (sqlite '?',
pg8000 '%s'), чтобы один и тот же код фильтрации работал на обоих.
"""
import os
import sys

# корень проекта в path → config (грузит .env) / i18n_ru (перевод энумов);
# backend/ в path → соседний eligibility (SQL-предикат проходимости)
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402  — DB_BACKEND / POSTGRES_URL / DB_PATH (+ _load_env при импорте)
import eligibility  # noqa: E402  — SQL-предикат проходимости (тот же порог, что на карточке)
import postgres_connection  # noqa: E402  — единая настройка pg8000/SSL
import search  # noqa: E402


def _is_pg():
    return config.DB_BACKEND == "postgres"


# плейсхолдер параметра под движок: pg8000.dbapi — paramstyle 'format' (%s), sqlite3 — qmark (?)
PH = "%s" if _is_pg() else "?"


def _connect():
    if _is_pg():
        return postgres_connection.connect(config.POSTGRES_URL)
    import sqlite3
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def _rows_as_dicts(cur):
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# поля, которые отдаём в списке каталога (лёгкие — без raw_json/описаний)
LIST_FIELDS = (
    "id, make, manufacturer_en, model, model_group, model_group_en, year, price, mileage, "
    "fuel, transmission, color, car_type, address, photo_urls, modify_dt"
)

# сортировки: ключ API → SQL (белый список, чтобы не пускать произвольный SQL в ORDER BY)
SORT_SQL = {
    "price_asc": "price ASC NULLS LAST" if _is_pg() else "price IS NULL, price ASC",
    "price_desc": "price DESC NULLS LAST" if _is_pg() else "price DESC",
    "year_desc": "year DESC NULLS LAST" if _is_pg() else "year DESC",
    "year_asc": "year ASC NULLS LAST" if _is_pg() else "year IS NULL, year ASC",
    "mileage_asc": "mileage ASC NULLS LAST" if _is_pg() else "mileage IS NULL, mileage ASC",
    "mileage_desc": "mileage DESC NULLS LAST" if _is_pg() else "mileage DESC",
    "fresh": "modify_dt DESC NULLS LAST" if _is_pg() else "modify_dt DESC",
}
DEFAULT_SORT = "fresh"


def _build_where(f):
    """Собирает WHERE + параметры из dict фильтров. Возвращает (sql_where, params)."""
    clauses, params = [], []

    def add(cond, *vals):
        clauses.append(cond)
        params.extend(vals)

    # Each search word may match a Russian alias or an English/Korean name.
    if f.get("q"):
        terms = search.search_terms(f['q'])
        if not terms:
            add('1 = 0')
        for variants in terms:
            op = 'ILIKE' if _is_pg() else 'LIKE'
            columns = ('make', 'manufacturer_en', 'model', 'model_group', 'model_group_en')
            patterns = []
            word_params = []
            for value in variants:
                like = '%' + value.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
                for column in columns:
                    patterns.append(f"{column} {op} {PH} ESCAPE '!'")
                    word_params.append(like)
            add('(' + ' OR '.join(patterns) + ')', *word_params)
    if f.get("make"):
        add(f"make = {PH}", f["make"])
    if f.get("model"):
        add(f"model = {PH}", f["model"])
    if f.get("fuel"):
        add(f"fuel = {PH}", f["fuel"])
    if f.get("transmission"):
        add(f"transmission = {PH}", f["transmission"])
    if f.get("car_type"):
        add(f"car_type = {PH}", f["car_type"])
    if f.get("year_min") is not None:
        add(f"year >= {PH}", f["year_min"])
    if f.get("year_max") is not None:
        add(f"year <= {PH}", f["year_max"])
    if f.get("price_min") is not None:       # цена в вонах (как в БД)
        add(f"price >= {PH}", f["price_min"])
    if f.get("price_max") is not None:
        add(f"price <= {PH}", f["price_max"])
    if f.get("mileage_max") is not None:
        add(f"mileage <= {PH}", f["mileage_max"])
    # регион — по подстроке адреса (адрес = сырой KR; фронт шлёт KR-токен региона)
    if f.get("region"):
        op = "ILIKE" if _is_pg() else "LIKE"
        add(f"address {op} {PH}", f"%{f['region']}%")
    # проходимость в РФ — ЖЁСТКИЙ эко-гейт на уровне SQL (чтобы count/пагинация были корректны
    # по всему инвентарю, а не только по текущей странице). Предикат — из eligibility (одно место).
    if f.get("eligible_only"):
        clause, ps = eligibility.eligible_sql(PH)
        add(clause, *ps)

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def validate_filters(filters):
    """Normalize the same filter contract for searches and saved collections."""
    out = {}
    for key in ("q", "make", "model", "fuel", "transmission", "car_type", "region"):
        value = filters.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError("Некорректное значение фильтра")
        if value.strip():
            out[key] = value.strip()
    for key in ("year_min", "year_max", "price_min", "price_max", "mileage_max"):
        value = filters.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, bool) or not str(value).isdigit():
            raise ValueError("Год, цена и пробег должны быть целыми неотрицательными числами")
        out[key] = int(value)
        if out[key] > 9_000_000_000_000:
            raise ValueError("Число в фильтре слишком велико")
    for key, label in (("year", "года"), ("price", "цены")):
        lo, hi = out.get(key + "_min"), out.get(key + "_max")
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(f"Исправьте диапазон {label}: нижняя граница больше верхней")
    eligible = filters.get("eligible_only", False)
    if eligible not in (True, False, "", None):
        raise ValueError("Некорректное значение фильтра ввоза")
    if eligible:
        out["eligible_only"] = True
    return out


def query_cars(filters, sort=DEFAULT_SORT, page=1, page_size=24, unseen_collection=None):
    """Список машин под фильтры/сортировку/пагинацию. Возвращает (total, rows[dict])."""
    where, params = _build_where(filters or {})
    if unseen_collection is not None:
        where += (" AND " if where else "WHERE ") + (
            "NOT EXISTS (SELECT 1 FROM collection_seen s "
            f"WHERE s.collection_id = {PH} AND s.car_id = cars.id)")
        params.append(unseen_collection)
    order = SORT_SQL.get(sort, SORT_SQL[DEFAULT_SORT]) + ", id DESC"
    page = max(1, int(page))
    page_size = max(1, min(100, int(page_size)))
    offset = (page - 1) * page_size

    con = _connect()
    try:
        cur = con.cursor()
        cur.execute(f"SELECT COUNT(*) FROM cars {where}", params)
        total = cur.fetchone()[0]
        cur.execute(
            f"SELECT {LIST_FIELDS} FROM cars {where} ORDER BY {order} "
            f"LIMIT {PH} OFFSET {PH}", params + [page_size, offset])
        rows = _rows_as_dicts(cur)
        return total, rows
    finally:
        con.close()


def max_id(filters):
    """Наибольший id инвентаря под фильтр (watermark новизны для уведомлений). 0, если пусто."""
    where, params = _build_where(filters or {})
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute(f"SELECT MAX(id) FROM cars {where}", params)
        r = cur.fetchone()
        return (r[0] or 0) if r else 0
    finally:
        con.close()


def get_car(car_id):
    """Полная карточка одной машины (все поля, включая описание/перевод/фото). None если нет."""
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute(f"SELECT * FROM cars WHERE id = {PH}", [car_id])
        rows = _rows_as_dicts(cur)
        return rows[0] if rows else None
    finally:
        con.close()


def distinct_values(column):
    """Уникальные непустые значения колонки (для выпадашек фильтров). column — из белого списка."""
    allowed = {"make", "fuel", "transmission", "car_type", "model"}
    if column not in allowed:
        return []
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute(f"SELECT DISTINCT {column} FROM cars "
                    f"WHERE {column} IS NOT NULL AND {column} <> '' ORDER BY {column}")
        return [r[0] for r in cur.fetchall()]
    finally:
        con.close()


def make_options():
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT make, MAX(manufacturer_en) FROM cars WHERE make IS NOT NULL AND make <> '' GROUP BY make ORDER BY make")
        return cur.fetchall()
    finally:
        con.close()


def price_year_bounds():
    """Мин/макс цены и года по всему инвентарю — для дефолтных границ слайдеров фильтра."""
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT MIN(price), MAX(price), MIN(year), MAX(year), COUNT(*) FROM cars")
        pmin, pmax, ymin, ymax, n = cur.fetchone()
        return {"price_min": pmin, "price_max": pmax, "year_min": ymin, "year_max": ymax, "total": n}
    finally:
        con.close()


def health_status():
    """Check the real database connection and return a safe readiness summary."""
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT COUNT(*) FROM cars")
        return {"inventory_count": cur.fetchone()[0]}
    finally:
        con.close()


def refresh_status():
    """A failed attempt must never advance the last successful refresh."""
    con = _connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT ts_end FROM runs WHERE status = 'ok' ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        successful = row[0] if row else None
        cur.execute("SELECT ts_start, status, records_collected FROM runs ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        return {"last_success": successful, "last_attempt": row[0] if row else None,
                "status": row[1] if row else "never", "records": row[2] if row else 0}
    finally:
        con.close()
