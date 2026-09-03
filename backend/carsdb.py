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


def _is_pg():
    return config.DB_BACKEND == "postgres"


# плейсхолдер параметра под движок: pg8000.dbapi — paramstyle 'format' (%s), sqlite3 — qmark (?)
PH = "%s" if _is_pg() else "?"


def _connect():
    if _is_pg():
        import pg8000.dbapi
        from urllib.parse import urlparse
        u = urlparse(config.POSTGRES_URL)
        return pg8000.dbapi.connect(
            user=u.username, password=u.password,
            host=u.hostname, port=u.port or 5432,
            database=(u.path or "/").lstrip("/"))
    import sqlite3
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def _rows_as_dicts(cur):
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# поля, которые отдаём в списке каталога (лёгкие — без raw_json/описаний)
LIST_FIELDS = (
    "id, make, manufacturer_en, model, model_group, year, price, mileage, "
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

    # текстовый поиск по марке/модели (KR + English) — ILIKE на pg, LIKE+lower на sqlite
    if f.get("q"):
        like = f"%{f['q'].strip()}%"
        if _is_pg():
            add(f"(make ILIKE {PH} OR manufacturer_en ILIKE {PH} OR model ILIKE {PH} "
                f"OR model_group ILIKE {PH} OR model_group_en ILIKE {PH})", like, like, like, like, like)
        else:
            add(f"(make LIKE {PH} OR manufacturer_en LIKE {PH} OR model LIKE {PH} "
                f"OR model_group LIKE {PH} OR model_group_en LIKE {PH})", like, like, like, like, like)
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


def query_cars(filters, sort=DEFAULT_SORT, page=1, page_size=24):
    """Список машин под фильтры/сортировку/пагинацию. Возвращает (total, rows[dict])."""
    where, params = _build_where(filters or {})
    order = SORT_SQL.get(sort, SORT_SQL[DEFAULT_SORT])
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
