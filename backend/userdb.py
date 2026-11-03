"""Пользовательские данные продукта: аккаунты, избранное, заметки, сохранённые подборки (=фильтры,
основа уведомлений). Отдельно от инвентаря (таблица cars только читается) — здесь свои таблицы в
той же БД. Портируемо sqlite/postgres (переиспользуем соединение и плейсхолдер из carsdb).
"""
import json
import hashlib
import time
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
            if _PG:
                row = cur.fetchone()
                out = row[0] if row else None
            else:
                out = cur.lastrowid if cur.rowcount else None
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
    con = carsdb._connect()
    try:
        cur = con.cursor()
        if _PG:
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_version INTEGER NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE collections ADD COLUMN IF NOT EXISTS seen_snapshot_ready INTEGER DEFAULT 0")
        else:
            cur.execute("PRAGMA table_info(users)")
            if "auth_version" not in {r[1] for r in cur.fetchall()}:
                cur.execute("ALTER TABLE users ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 0")
            cur.execute("PRAGMA table_info(collections)")
            if "seen_snapshot_ready" not in {r[1] for r in cur.fetchall()}:
                cur.execute("ALTER TABLE collections ADD COLUMN seen_snapshot_ready INTEGER DEFAULT 0")
        cur.execute("CREATE TABLE IF NOT EXISTS collection_seen ("
                    "collection_id INTEGER NOT NULL, car_id BIGINT NOT NULL, "
                    "PRIMARY KEY (collection_id, car_id))")
        # Preserve the legacy unread boundary on upgrade. New snapshots use actual
        # membership, so late lower IDs and concurrent imports cannot disappear.
        cur.execute("INSERT INTO collection_seen (collection_id, car_id) "
                    "SELECT c.id, a.id FROM collections c JOIN cars a ON a.id <= c.seen_max_id "
                    "WHERE c.seen_snapshot_ready = 0 ON CONFLICT DO NOTHING")
        cur.execute("UPDATE collections SET seen_snapshot_ready = 1 WHERE seen_snapshot_ready = 0")
        cur.execute("CREATE TABLE IF NOT EXISTS passkey_credentials ("
                    "credential_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), "
                    "public_key TEXT NOT NULL, user_handle TEXT NOT NULL, sign_count BIGINT NOT NULL, "
                    "created_at TEXT NOT NULL, last_used_at TEXT)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_passkey_user ON passkey_credentials(user_id)")
        cur.execute("CREATE TABLE IF NOT EXISTS passkey_nonce_used (nonce_hash TEXT PRIMARY KEY, expires_at BIGINT NOT NULL)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_passkey_expiry ON passkey_nonce_used(expires_at)")
        cur.execute("CREATE TABLE IF NOT EXISTS google_identities ("
                    "subject TEXT PRIMARY KEY, user_id INTEGER UNIQUE NOT NULL REFERENCES users(id), "
                    "email TEXT NOT NULL, created_at TEXT NOT NULL, last_used_at TEXT)")
        cur.execute("CREATE TABLE IF NOT EXISTS google_nonce_used (nonce_hash TEXT PRIMARY KEY, expires_at BIGINT NOT NULL)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_google_expiry ON google_nonce_used(expires_at)")
        con.commit()
    finally:
        con.close()


# ── аккаунты ──────────────────────────────────────────────────────────────────
def _ins(sql):
    """INSERT с получением id: для pg нужен RETURNING id, для sqlite — lastrowid (без RETURNING)."""
    return sql + " RETURNING id" if _PG else sql


def create_user(email, password_hash):
    """Создаёт пользователя, возвращает id. None — если email уже занят."""
    return _exec(
        _ins(f"INSERT INTO users (email, password_hash, created_at) VALUES ({PH},{PH},{PH}) "
             "ON CONFLICT (email) DO NOTHING"),
        (email.lower().strip(), password_hash, _now()), returning=True)


def get_user_by_email(email):
    r = _exec(f"SELECT * FROM users WHERE email = {PH}", (email.lower().strip(),), fetch="dicts")
    return r[0] if r else None


def get_user(uid):
    r = _exec(f"SELECT id, email, created_at, password_hash FROM users WHERE id = {PH}", (uid,), fetch="dicts")
    if not r:
        return None
    r[0]["passkey_count"] = _exec(f"SELECT COUNT(*) FROM passkey_credentials WHERE user_id={PH}", [uid], fetch="one")[0]
    r[0]["has_password"] = "$" in r[0].pop("password_hash")
    identity = _exec(f"SELECT email FROM google_identities WHERE user_id={PH}", [uid], fetch="one")
    r[0]["google_connected"] = identity is not None
    r[0]["google_email"] = identity[0] if identity else None
    return r[0]


def session_is_current(uid, version):
    return _exec(f"SELECT id FROM users WHERE id = {PH} AND auth_version = {PH}",
                 (uid, version), fetch="one") is not None


def reset_password(user, password_hash):
    """Atomically replace an operator-verified user's password and revoke sessions."""
    con = carsdb._connect()
    try:
        cur = con.cursor()
        cur.execute(f"UPDATE users SET password_hash = {PH}, auth_version = auth_version + 1 "
                    f"WHERE id = {PH} AND password_hash = {PH} AND auth_version = {PH}",
                    [password_hash, user["id"], user["password_hash"], user["auth_version"]])
        changed = cur.rowcount == 1
        if changed:
            # Recovery must also revoke keys from a lost or compromised device.
            cur.execute(f"DELETE FROM passkey_credentials WHERE user_id={PH}", [user["id"]])
            cur.execute(f"DELETE FROM google_identities WHERE user_id={PH}", [user["id"]])
        con.commit()
        return changed
    finally:
        con.close()


class InvalidPasskey(Exception):
    pass


class InvalidGoogle(Exception):
    pass


class GoogleEmailConflict(InvalidGoogle):
    pass


def complete_google(proof, subject, email, password_hash=None):
    """Consume the challenge and sign in/create/link atomically, never email-merge."""
    con = carsdb._connect()
    try:
        cur = con.cursor()
        if not _PG:
            cur.execute("BEGIN IMMEDIATE")
        if proof["exp"] <= time.time():
            raise InvalidGoogle("Expired")
        cur.execute(f"DELETE FROM google_nonce_used WHERE expires_at < {PH}", [int(time.time())])
        cur.execute(f"INSERT INTO google_nonce_used VALUES({PH},{PH}) ON CONFLICT DO NOTHING",
                    [hashlib.sha256(proof["nonce"].encode()).hexdigest(), proof["exp"]])
        if cur.rowcount != 1:
            raise InvalidGoogle("Replay")
        if _PG:
            # Serialize creation for one Google subject across processes.
            cur.execute(f"SELECT pg_advisory_xact_lock(hashtextextended({PH}, 0))", ["google:" + subject])
        cur.execute(f"SELECT user_id FROM google_identities WHERE subject={PH}", [subject])
        identity = cur.fetchone()
        if proof["purpose"] == "login":
            if identity:
                uid = identity[0]
                cur.execute(f"UPDATE users SET auth_version=auth_version WHERE id={PH}", [uid])
                cur.execute(f"SELECT user_id FROM google_identities WHERE subject={PH}", [subject])
                if cur.fetchone() != identity:
                    raise InvalidGoogle("Identity revoked")
            else:
                cur.execute(_ins(f"INSERT INTO users(email,password_hash,created_at) VALUES({PH},{PH},{PH}) "
                                 "ON CONFLICT(email) DO NOTHING"), [email, "!google-only", _now()])
                row = cur.fetchone() if _PG else None
                uid = (row[0] if row else None) if _PG else (cur.lastrowid if cur.rowcount else None)
                if not uid:
                    raise GoogleEmailConflict("Existing password account requires explicit linking")
                cur.execute(f"INSERT INTO google_identities(subject,user_id,email,created_at) VALUES({PH},{PH},{PH},{PH})",
                            [subject, uid, email, _now()])
        else:
            uid = proof["uid"]
            cur.execute(f"UPDATE users SET auth_version=auth_version WHERE id={PH} AND auth_version={PH}", [uid, proof["ver"]])
            if cur.rowcount != 1:
                raise InvalidGoogle("Session revoked")
            if proof["purpose"] == "link":
                if identity:
                    raise InvalidGoogle("Identity already linked")
                cur.execute(f"INSERT INTO google_identities(subject,user_id,email,created_at) VALUES({PH},{PH},{PH},{PH}) "
                            "ON CONFLICT DO NOTHING", [subject, uid, email, _now()])
                if cur.rowcount != 1:
                    raise InvalidGoogle("Identity conflict")
            elif proof["purpose"] == "password":
                cur.execute(f"SELECT user_id FROM google_identities WHERE subject={PH}", [subject])
                linked = cur.fetchone()
                if not linked or linked[0] != uid or not password_hash:
                    raise InvalidGoogle("Wrong Google account")
                cur.execute(f"UPDATE users SET password_hash={PH},auth_version=auth_version+1 "
                            f"WHERE id={PH} AND password_hash={PH}", [password_hash, uid, "!google-only"])
                if cur.rowcount != 1:
                    raise InvalidGoogle("Password already set")
            else:
                raise InvalidGoogle("Unknown purpose")
        cur.execute(f"UPDATE google_identities SET email={PH},last_used_at={PH} WHERE subject={PH}", [email, _now(), subject])
        cur.execute(f"SELECT auth_version FROM users WHERE id={PH}", [uid])
        version = cur.fetchone()[0]
        con.commit()
        return uid, version
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def disconnect_google(uid, version):
    con = carsdb._connect()
    try:
        cur = con.cursor()
        if not _PG:
            cur.execute("BEGIN IMMEDIATE")
        cur.execute(f"UPDATE users SET auth_version=auth_version+1 WHERE id={PH} AND auth_version={PH} "
                    f"AND password_hash <> {PH}", [uid, version, "!google-only"])
        if cur.rowcount != 1:
            raise InvalidGoogle("Password fallback required")
        cur.execute(f"DELETE FROM google_identities WHERE user_id={PH}", [uid])
        if cur.rowcount != 1:
            raise InvalidGoogle("Identity missing")
        con.commit()
        return version + 1
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def list_passkeys(uid):
    return _exec(f"SELECT credential_id,created_at,last_used_at FROM passkey_credentials "
                 f"WHERE user_id={PH} ORDER BY created_at", [uid], fetch="dicts")


def get_passkey(credential_id):
    rows = _exec(f"SELECT * FROM passkey_credentials WHERE credential_id={PH}", [credential_id], fetch="dicts")
    return rows[0] if rows else None


def _passkey_begin(con, proof=None):
    cur = con.cursor()
    if not _PG:
        cur.execute("BEGIN IMMEDIATE")
    if proof:
        if proof["exp"] <= time.time():
            raise InvalidPasskey("Expired")
        cur.execute(f"DELETE FROM passkey_nonce_used WHERE expires_at < {PH}", [int(time.time())])
        cur.execute(f"INSERT INTO passkey_nonce_used VALUES({PH},{PH}) ON CONFLICT DO NOTHING",
                    [hashlib.sha256(proof["nonce"].encode()).hexdigest(), proof["exp"]])
        if cur.rowcount != 1:
            raise InvalidPasskey("Replay")
    return cur


def register_passkey(proof, credential_id, public_key, sign_count):
    con = carsdb._connect()
    try:
        cur = _passkey_begin(con, proof)
        cur.execute(f"UPDATE users SET auth_version=auth_version WHERE id={PH} AND auth_version={PH}", [proof["uid"], proof["ver"]])
        if cur.rowcount != 1:
            raise InvalidPasskey("Session revoked")
        cur.execute(f"SELECT COUNT(*) FROM passkey_credentials WHERE user_id={PH}", [proof["uid"]])
        if cur.fetchone()[0] >= 10:
            raise InvalidPasskey("Key limit")
        cur.execute(f"INSERT INTO passkey_credentials(credential_id,user_id,public_key,user_handle,sign_count,created_at) "
                    f"VALUES({PH},{PH},{PH},{PH},{PH},{PH}) ON CONFLICT DO NOTHING",
                    [credential_id, proof["uid"], public_key, proof["handle"], sign_count, _now()])
        if cur.rowcount != 1:
            raise InvalidPasskey("Credential already registered")
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def authenticate_passkey(proof, record, new_count):
    con = carsdb._connect()
    try:
        cur = _passkey_begin(con, proof)
        cur.execute(f"UPDATE users SET auth_version=auth_version WHERE id={PH}", [record["user_id"]])
        if cur.rowcount != 1:
            raise InvalidPasskey("Account missing")
        cur.execute(f"UPDATE passkey_credentials SET sign_count={PH},last_used_at={PH} "
                    f"WHERE credential_id={PH} AND user_id={PH} AND sign_count={PH}",
                    [new_count, _now(), record["credential_id"], record["user_id"], record["sign_count"]])
        if cur.rowcount != 1:
            raise InvalidPasskey("Credential changed")
        cur.execute(f"SELECT auth_version FROM users WHERE id={PH}", [record["user_id"]])
        version = cur.fetchone()[0]
        con.commit()
        return record["user_id"], version
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def remove_passkey(uid, version, credential_id):
    con = carsdb._connect()
    try:
        cur = _passkey_begin(con)
        cur.execute(f"UPDATE users SET auth_version=auth_version+1 WHERE id={PH} AND auth_version={PH}", [uid, version])
        if cur.rowcount != 1:
            raise InvalidPasskey("Session revoked")
        cur.execute(f"DELETE FROM passkey_credentials WHERE user_id={PH} AND credential_id={PH}", [uid, credential_id])
        if cur.rowcount != 1:
            raise InvalidPasskey("Credential missing")
        con.commit()
        return version + 1
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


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
    con = carsdb._connect()
    try:
        cur = con.cursor()
        cur.execute(_ins(f"INSERT INTO collections (user_id, name, filter_json, notify, created_at, seen_snapshot_ready) "
                         f"VALUES ({PH},{PH},{PH},{PH},{PH},1)"),
                    (uid, name, json.dumps(filters or {}), int(notify), _now()))
        cid = cur.fetchone()[0] if _PG else cur.lastrowid
        cur.execute(f"INSERT INTO collection_seen (collection_id, car_id) SELECT {PH}, id FROM cars", (cid,))
        con.commit()
        return cid
    finally:
        con.close()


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
    con = carsdb._connect()
    try:
        cur = con.cursor()
        cur.execute(f"DELETE FROM collection_seen WHERE collection_id IN "
                    f"(SELECT id FROM collections WHERE user_id = {PH} AND id = {PH})", (uid, cid))
        cur.execute(f"DELETE FROM collections WHERE user_id = {PH} AND id = {PH}", (uid, cid))
        con.commit()
    finally:
        con.close()


def mark_collection_seen(uid, cid):
    con = carsdb._connect()
    try:
        cur = con.cursor()
        # Serialize simultaneous acknowledgements without losing concurrent arrivals.
        cur.execute(f"UPDATE collections SET seen_snapshot_ready = 1 WHERE user_id = {PH} AND id = {PH}", (uid, cid))
        if not cur.rowcount:
            return
        cur.execute(f"DELETE FROM collection_seen WHERE collection_id = {PH}", (cid,))
        cur.execute(f"INSERT INTO collection_seen (collection_id, car_id) SELECT {PH}, id FROM cars", (cid,))
        con.commit()
    finally:
        con.close()
