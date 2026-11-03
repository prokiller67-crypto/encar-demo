"""Postgres-бэкенд шва storage.py (драйвер pg8000, чистый Python).

Схема cars управляется канонической storage.CARS_COLUMNS. Аддитивная миграция
через ADD COLUMN IF NOT EXISTS — доводит существующую таблицу до полного набора.
"""
import json

import config
import postgres_connection
import storage


def _pgtype(col):
    if col == "id":
        return "bigint PRIMARY KEY"
    if col in ("price", "mileage", "my_accident_cost", "other_accident_cost"):
        return "bigint"
    if col in storage.CARS_INT_COLS:
        return "integer"
    return "text"


def _conn():
    return postgres_connection.connect(config.POSTGRES_URL)


def init():
    conn = _conn()
    try:
        cur = conn.cursor()
        cols_ddl = ", ".join(f"{c} {_pgtype(c)}" for c in storage.CARS_COLUMNS)
        cur.execute(f"CREATE TABLE IF NOT EXISTS cars ({cols_ddl})")
        cur.execute(
            """CREATE TABLE IF NOT EXISTS runs (
                id bigserial PRIMARY KEY, ts_start text, ts_end text, status text,
                records_collected integer, last_http_code integer, error_msg text)"""
        )
        # additive migration (idempotent)
        for c in storage.CARS_COLUMNS:
            if c == "id":
                continue
            cur.execute(f"ALTER TABLE cars ADD COLUMN IF NOT EXISTS {c} {_pgtype(c)}")
        # description_ru — ВНЕ CARS_COLUMNS (кэш перевода, скрейпер не трогает)
        cur.execute("ALTER TABLE cars ADD COLUMN IF NOT EXISTS description_ru text")
        for name, column in (
            ("idx_cars_modify_dt", "modify_dt"),
            ("idx_cars_make", "make"),
            ("idx_cars_price", "price"),
            ("idx_cars_year", "year"),
            ("idx_cars_mileage", "mileage"),
            ("idx_cars_fuel", "fuel"),
            ("idx_cars_transmission", "transmission"),
            ("idx_cars_car_type", "car_type"),
        ):
            cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON cars ({column})")
        conn.commit()
    finally:
        conn.close()


def upsert_cars(rows):
    cols = storage.CARS_COLUMNS
    collist = ", ".join(cols)
    placeholders = ", ".join(["%s"] * len(cols))
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("id", "first_seen"))
    updates += ", description_ru=CASE WHEN cars.description IS DISTINCT FROM excluded.description THEN NULL ELSE cars.description_ru END"
    sql = (f"INSERT INTO cars ({collist}) VALUES ({placeholders}) "
           f"ON CONFLICT (id) DO UPDATE SET {updates}")
    conn = _conn()
    try:
        cur = conn.cursor()
        for r in rows:
            cur.execute(sql, tuple(r.get(c) for c in cols))
        conn.commit()
    finally:
        conn.close()


def write_run(ts_start, ts_end, status, records_collected, last_http_code, error_msg):
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO runs (ts_start, ts_end, status, records_collected,
                                 last_http_code, error_msg) VALUES (%s,%s,%s,%s,%s,%s)""",
            (ts_start, ts_end, status, records_collected, last_http_code, error_msg),
        )
        conn.commit()
    finally:
        conn.close()


def _photos(raw):
    if not raw:
        return []
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


_VIEW_COLS = [c for c in storage.CARS_COLUMNS if c != "raw_json"]
_READ_COLS = _VIEW_COLS + ["description_ru"]


def update_description_ru(car_id, text):
    """Точечный UPDATE кэша перевода (вне upsert скрейпера). Идемпотентно по id."""
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE cars SET description_ru=%s WHERE id=%s", (text, car_id))
        conn.commit()
    finally:
        conn.close()


def description_rows():
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SELECT id,description,description_ru FROM cars ORDER BY id")
        return [dict(zip(("id", "description", "description_ru"), row)) for row in cur.fetchall()]
    finally:
        conn.close()


def save_description_translation(car_id, original, translated):
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE cars SET description_ru=%s WHERE id=%s AND description=%s "
                    "AND coalesce(btrim(description_ru),'')=''", (translated, car_id, original))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def recent_cars(limit=60):
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT {', '.join(_READ_COLS)} FROM cars ORDER BY last_seen DESC LIMIT %s",
            (limit,),
        )
        rows = cur.fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        d = dict(zip(_READ_COLS, row))
        d["photo_urls"] = _photos(d.get("photo_urls"))
        try:
            d["trust"] = json.loads(d["trust"]) if d.get("trust") else []
        except (ValueError, TypeError):
            d["trust"] = []
        out.append(d)
    return out


def recent_runs(limit=30):
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT ts_start, status, records_collected, last_http_code, error_msg "
            "FROM runs ORDER BY id DESC LIMIT %s", (limit,)
        )
        rows = cur.fetchall()
    finally:
        conn.close()
    keys = ["ts_start", "status", "records_collected", "last_http_code", "error_msg"]
    return [dict(zip(keys, r)) for r in rows]


def runs_in_window(start_date, end_date):
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT substr(ts_start,1,10) AS d, status FROM runs "
            "WHERE substr(ts_start,1,10) >= %s AND substr(ts_start,1,10) <= %s",
            (start_date, end_date),
        )
        rows = cur.fetchall()
    finally:
        conn.close()
    return [(r[0], r[1]) for r in rows]
