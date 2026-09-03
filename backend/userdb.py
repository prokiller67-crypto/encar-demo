"""Пользовательские данные продукта: аккаунты, избранное, заметки, сохранённые подборки (=фильтры,
основа уведомлений). Отдельно от инвентаря (таблица cars только читается) — здесь свои таблицы в
той же БД. Портируемо sqlite/postgres (переиспользуем соединение и плейсхолдер из carsdb).
"""
import json
from datetime import datetime, timezone

import carsdb  # соединение/плейсхолдер/движок (тот же, что у каталога)

PH = carsdb.PH
_PG = carsdb._is_pg()
# автоинкрементный PK: portable ветка под движок
_PK = "SERIAL PRIMARY KEY" if _PG else "INTEGER PRIMARY KEY AUTOINCREMENT"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _exec(sql, params=(), *, commit=True, fetch=None, returning=False):
    """Выполнить запрос. fetch: None|'one'|'all'|'dicts'. returning=True → вернуть lastrowid/RETURNING id."""
    con = carsdb._connect()
    try:
        cur = con.cursor()
        cur.execute(sql, list(params))
        out = None
        if fetch == "one":
            out = cur.fetchone()
        elif fetch == "all":
            out = cur.fetchall()
        elif fetch == "dicts":
            out = carsdb._rows_as_dicts(cur)
        elif returning:
            out = cur.fetchone()[0] if _PG else cur.lastrowid
        if commit:
            con.commit()
        return out
    finally:
        con.close()


def init():
    """Идемпотентно создаёт таблицы пользовательских данных."""
    _exec(f"""CREATE TABLE IF NOT EXISTS users (
        id {_PK}, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, created_at TEXT)""")
    _exec("""CREATE TABLE IF NOT EXISTS favorites (
        user_id INTEGER NOT NULL, car_id INTEGER NOT NULL, created_at TEXT,
        PRIMARY KEY (user_id, car_id))""")
    _exec("""CREATE TABLE IF NOT EXISTS notes (
        user_id INTEGER NOT NULL, car_id INTEGER NOT NULL, text TEXT, updated_at TEXT,
        PRIMARY KEY (user_id, car_id))""")
    _exec(f"""CREATE TABLE IF NOT EXISTS collections (
        id {_PK}, user_id INTEGER NOT NULL, name TEXT NOT NULL, filter_json TEXT,
        notify INTEGER DEFAULT 0, seen_max_id INTEGER DEFAULT 0, created_at TEXT)""")
    _exec("CREATE INDEX IF NOT EXISTS idx_favorites_user_created "
          "ON favorites (user_id, created_at)")
    _exec("CREATE INDEX IF NOT EXISTS idx_notes_user ON notes (user_id)")
    _exec("CREATE INDEX IF NOT EXISTS idx_collections_user_created "
          "ON collections (user_id, created_at)")


# ── аккаунты ──────────────────────────────────────────────────────────────────
def _ins(sql):
    """INSERT с получением id: для pg нужен RETURNING id, для sqlite — lastrowid (без RETURNING)."""
    return sql + " RETURNING id" if _PG else sql


def create_user(email, password_hash):
    """Создаёт пользователя, возвращает id. None — если email уже занят."""
    if get_user_by_email(email):
        return None
    return _exec(
        _ins(f"INSERT INTO users (email, password_hash, created_at) VALUES ({PH},{PH},{PH})"),
        (email.lower().strip(), password_hash, _now()), returning=True)


def get_user_by_email(email):
    r = _exec(f"SELECT * FROM users WHERE email = {PH}", (email.lower().strip(),), fetch="dicts")
    return r[0] if r else None


def get_user(uid):
    r = _exec(f"SELECT id, email, created_at FROM users WHERE id = {PH}", (uid,), fetch="dicts")
    return r[0] if r else None


# ── избранное ─────────────────────────────────────────────────────────────────
def add_favorite(uid, car_id):
    _exec(f"INSERT INTO favorites (user_id, car_id, created_at) VALUES ({PH},{PH},{PH}) "
          f"ON CONFLICT (user_id, car_id) DO NOTHING", (uid, car_id, _now()))


def remove_favorite(uid, car_id):
    _exec(f"DELETE FROM favorites WHERE user_id = {PH} AND car_id = {PH}", (uid, car_id))


def list_favorite_ids(uid):
    rows = _exec(f"SELECT car_id FROM favorites WHERE user_id = {PH} ORDER BY created_at DESC",
                 (uid,), fetch="all")
    return [r[0] for r in rows]


# ── заметки ───────────────────────────────────────────────────────────────────
def set_note(uid, car_id, text):
    if not (text or "").strip():
        _exec(f"DELETE FROM notes WHERE user_id = {PH} AND car_id = {PH}", (uid, car_id))
        return
    _exec(f"INSERT INTO notes (user_id, car_id, text, updated_at) VALUES ({PH},{PH},{PH},{PH}) "
          f"ON CONFLICT (user_id, car_id) DO UPDATE SET text = excluded.text, "
          f"updated_at = excluded.updated_at", (uid, car_id, text.strip(), _now()))


def get_note(uid, car_id):
    r = _exec(f"SELECT text FROM notes WHERE user_id = {PH} AND car_id = {PH}",
              (uid, car_id), fetch="one")
    return r[0] if r else None


# ── подборки (сохранённые фильтры = основа уведомлений) ───────────────────────
def add_collection(uid, name, filters, notify=False, seen_max_id=0):
    return _exec(
        _ins(f"INSERT INTO collections (user_id, name, filter_json, notify, seen_max_id, created_at) "
             f"VALUES ({PH},{PH},{PH},{PH},{PH},{PH})"),
        (uid, name, json.dumps(filters or {}), 1 if notify else 0, seen_max_id, _now()),
        returning=True)


def list_collections(uid):
    rows = _exec(f"SELECT id, name, filter_json, notify, seen_max_id, created_at "
                 f"FROM collections WHERE user_id = {PH} ORDER BY created_at DESC", (uid,), fetch="dicts")
    for r in rows:
        r["filters"] = json.loads(r.pop("filter_json") or "{}")
        r["notify"] = bool(r["notify"])
    return rows


def get_collection(uid, cid):
    for c in list_collections(uid):
        if c["id"] == cid:
            return c
    return None


def delete_collection(uid, cid):
    _exec(f"DELETE FROM collections WHERE user_id = {PH} AND id = {PH}", (uid, cid))


def mark_collection_seen(uid, cid, seen_max_id):
    _exec(f"UPDATE collections SET seen_max_id = {PH} WHERE user_id = {PH} AND id = {PH}",
          (seen_max_id, uid, cid))
