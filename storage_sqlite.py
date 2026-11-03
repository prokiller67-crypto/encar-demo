"""SQLite-бэкенд шва storage.py. Единственное место (вместе с db.py) с import sqlite3.

Схема cars управляется канонической storage.CARS_COLUMNS (31 поле, набор Евгения).
Аддитивная миграция доводит существующую БД до полного набора без потери данных.
"""
import json
import sqlite3
from pathlib import Path

import config
import storage


def _coltype(col):
    if col == "id":
        return "INTEGER PRIMARY KEY"
    return "INTEGER" if col in storage.CARS_INT_COLS else "TEXT"


def _conn():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init():
    conn = _conn()
    try:
        cols_ddl = ", ".join(f"{c} {_coltype(c)}" for c in storage.CARS_COLUMNS)
        conn.execute(f"CREATE TABLE IF NOT EXISTS cars ({cols_ddl})")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts_start TEXT, ts_end TEXT,
                status TEXT, records_collected INTEGER, last_http_code INTEGER, error_msg TEXT)"""
        )
        # additive migration для уже существующей cars
        have = {r[1] for r in conn.execute("PRAGMA table_info(cars)").fetchall()}
        for c in storage.CARS_COLUMNS:
            if c not in have:
                conn.execute(f"ALTER TABLE cars ADD COLUMN {c} {_coltype(c).replace(' PRIMARY KEY','')}")
        # description_ru — ВНЕ CARS_COLUMNS (кэш перевода, скрейпер не трогает)
        if "description_ru" not in have:
            conn.execute("ALTER TABLE cars ADD COLUMN description_ru TEXT")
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
            conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON cars ({column})")
        conn.commit()
    finally:
        conn.close()


def upsert_cars(rows):
    cols = storage.CARS_COLUMNS
    collist = ", ".join(cols)
    placeholders = ", ".join(f":{c}" for c in cols)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("id", "first_seen"))
    updates += ", description_ru=CASE WHEN cars.description IS NOT excluded.description THEN NULL ELSE cars.description_ru END"
    sql = (f"INSERT INTO cars ({collist}) VALUES ({placeholders}) "
           f"ON CONFLICT(id) DO UPDATE SET {updates}")
    conn = _conn()
    try:
        for r in rows:
            conn.execute(sql, {c: r.get(c) for c in cols})
        conn.commit()
    finally:
        conn.close()


def write_run(ts_start, ts_end, status, records_collected, last_http_code, error_msg):
    conn = _conn()
    try:
        conn.execute(
            """INSERT INTO runs (ts_start, ts_end, status, records_collected,
                                 last_http_code, error_msg) VALUES (?, ?, ?, ?, ?, ?)""",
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


# поля, отдаваемые во вьюер (всё, кроме сырого raw_json) + кэш перевода description_ru
_VIEW_COLS = [c for c in storage.CARS_COLUMNS if c != "raw_json"]
_READ_COLS = _VIEW_COLS + ["description_ru"]


def update_description_ru(car_id, text):
    """Точечный UPDATE кэша перевода (вне upsert скрейпера). Идемпотентно по id."""
    conn = _conn()
    try:
        conn.execute("UPDATE cars SET description_ru=? WHERE id=?", (text, car_id))
        conn.commit()
    finally:
        conn.close()


def description_rows():
    conn = sqlite3.connect(Path(config.DB_PATH).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute("SELECT id,description,description_ru FROM cars ORDER BY id").fetchall()
        return [dict(zip(("id", "description", "description_ru"), row)) for row in rows]
    finally:
        conn.close()


def save_description_translation(car_id, original, translated):
    conn = _conn()
    try:
        cur = conn.execute("UPDATE cars SET description_ru=? WHERE id=? AND description=? "
                           "AND coalesce(trim(description_ru),'')=''", (translated, car_id, original))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def recent_cars(limit=60):
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT {', '.join(_READ_COLS)} FROM cars ORDER BY last_seen DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = {c: r[c] for c in _READ_COLS}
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
        rows = conn.execute(
            "SELECT ts_start, status, records_collected, last_http_code, error_msg "
            "FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def runs_in_window(start_date, end_date):
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT substr(ts_start,1,10) AS d, status FROM runs "
            "WHERE substr(ts_start,1,10) >= ? AND substr(ts_start,1,10) <= ?",
            (start_date, end_date),
        ).fetchall()
    finally:
        conn.close()
    return [(r["d"], r["status"]) for r in rows]
