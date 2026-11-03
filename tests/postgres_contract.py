"""Opt-in storage contract for an EMPTY, disposable local PostgreSQL database."""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]


def main():
    url = os.environ.get("ENCAR_TEST_POSTGRES_URL", "")
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.port == 5432:
        raise RuntimeError("Supply ENCAR_TEST_POSTGRES_URL for a disposable local cluster on a test port")
    os.environ.update(DB_BACKEND="postgres", POSTGRES_URL=url)
    import storage
    import carsdb
    import userdb
    con = carsdb._connect()
    try:
        cur = con.cursor()
        cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='public'")
        assert cur.fetchone()[0] == 0, "Refusing to test a nonempty database"
    finally:
        con.close()

    storage.init()
    userdb.init()
    def row(cid, **extra):
        return {"id": cid, "model": "Contract", "make": "Test", "price": 100,
                "first_seen": "2026-10-01", "last_seen": "2026-10-01", "description": "original", **extra}
    storage.upsert_cars([row(1000)])
    storage.update_description_ru(1000, "translation")
    storage.upsert_cars([row(1000, price=200, first_seen="changed")])
    assert carsdb.get_car(1000)["first_seen"] == "2026-10-01"
    assert carsdb.get_car(1000)["description_ru"] == "translation"
    storage.upsert_cars([row(1000, description="changed")])
    assert carsdb.get_car(1000)["description_ru"] is None
    assert not storage.save_description_translation(1000, "original", "stale")
    assert storage.save_description_translation(1000, "changed", "fresh")
    assert not storage.save_description_translation(1000, "changed", "overwrite")
    assert storage.description_rows() == [{"id": 1000, "description": "changed", "description_ru": "fresh"}]
    uid = userdb.create_user("contract@example.test", "test-hash")
    cid = userdb.add_collection(uid, "Contract", {"q": "Contract"})
    storage.upsert_cars([row(i) for i in range(1, 106)])
    count, items = carsdb.query_cars({"q": "Contract"}, unseen_collection=cid, page_size=100)
    assert count == 105 and len(items) == 100
    userdb.mark_collection_seen(uid, cid)
    assert carsdb.query_cars({}, unseen_collection=cid)[0] == 0
    storage.upsert_cars([row(500)])
    assert carsdb.query_cars({}, unseen_collection=cid)[0] == 1
    storage.upsert_cars([row(1, price=500)])
    assert carsdb.query_cars({}, unseen_collection=cid)[0] == 1
    userdb.set_note(uid, 1, "private")
    assert userdb.get_note(uid, 1) == "private" and userdb.get_note(uid + 1, 1) is None
    userdb.set_note(uid, 1, "")
    assert userdb.get_note(uid, 1) is None
    # Upgrade a legacy collection while preserving its old boundary, then make
    # sure repeated startup does not acknowledge any subsequent arrivals.
    con = carsdb._connect()
    try:
        cur = con.cursor()
        cur.execute("INSERT INTO collections (user_id,name,seen_max_id,seen_snapshot_ready) VALUES (%s,'legacy',100,0) RETURNING id", [uid])
        legacy = cur.fetchone()[0]
        con.commit()
    finally:
        con.close()
    userdb.init()
    legacy_count = carsdb.query_cars({}, unseen_collection=legacy)[0]
    assert legacy_count == 7
    storage.init()
    userdb.init()
    assert carsdb.query_cars({}, unseen_collection=legacy)[0] == legacy_count
    userdb.delete_collection(uid + 1, cid)
    assert userdb.get_collection(uid, cid)
    userdb.delete_collection(uid, cid)
    assert userdb.get_collection(uid, cid) is None
    storage.write_run("old", "success", "ok", 100, 200, None)
    storage.write_run("new", "failed", "fail", 0, 403, "blocked")
    assert carsdb.refresh_status()["last_success"] == "success"
    assert carsdb.refresh_status()["status"] == "fail"
    storage.upsert_cars([
        row(10001, make="기아", manufacturer_en="Kia", model="스포티지", model_group_en="Sportage", price=1700),
        row(10002, make="포르쉐", manufacturer_en="Porsche", model="카이엔", model_group_en="Cayenne", price=6500),
    ])
    for query, expected in [("КИА", 10001), ("Кия", 10001), ("Киа Спортейдж", 10001), ("Кайен", 10002), ("Порше Cayenne", 10002)]:
        count, items = carsdb.query_cars({"q": query})
        assert count == 1 and items[0]["id"] == expected, query
    assert carsdb.query_cars({"q": "Киа", "price_min": 2000})[0] == 0
    assert carsdb.query_cars({"q": "%_' OR 1=1 --"})[0] == 0
    before_user = userdb.get_user_by_email("contract@example.test")
    proof = {"uid": uid, "ver": 0, "nonce": "register-test", "exp": int(time.time()) + 300, "handle": "test-handle"}
    userdb.register_passkey(proof, "test-credential", "test-public-key", 0)
    record = userdb.get_passkey("test-credential")
    def attempt(n):
        try:
            return userdb.authenticate_passkey({"nonce": "same-nonce", "exp": int(time.time()) + 300}, record, 1)
        except userdb.InvalidPasskey:
            return None
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(attempt, range(3)))
    assert sum(r is not None for r in results) == 1
    assert userdb.get_user_by_email("contract@example.test") == before_user
    assert userdb.remove_passkey(uid, 0, "test-credential") == 1
    assert not userdb.session_is_current(uid, 0)
    proof.update(ver=1, nonce="register-after-delete")
    userdb.register_passkey(proof, "another-credential", "test-public-key", 0)
    user = userdb.get_user_by_email("contract@example.test")
    assert userdb.reset_password(user, "new-test-hash")
    assert userdb.list_passkeys(uid) == []
    userdb.init()
    assert userdb.session_is_current(uid, 2)
    def google_proof(nonce, purpose="login", **extra):
        return {"nonce": nonce, "purpose": purpose, "exp": int(time.time()) + 600, **extra}
    before_user = userdb.get_user_by_email("contract@example.test")
    userdb.complete_google(google_proof("google-link", "link", uid=uid, ver=2), "contract-google", "linked@example.test")
    assert userdb.get_user_by_email("contract@example.test") == before_user
    assert userdb.complete_google(google_proof("google-login"), "contract-google", "linked@example.test") == (uid, 2)
    def google_attempt(n):
        try:
            return userdb.complete_google(google_proof("google-replay"), "contract-google", "linked@example.test")
        except userdb.InvalidGoogle:
            return None
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(google_attempt, range(3)))
    assert sum(r is not None for r in results) == 1
    def google_signup(n):
        return userdb.complete_google(google_proof("google-create-" + str(n)), "new-google", "new-google@example.test")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(google_signup, range(3)))
    assert len({r[0] for r in results}) == 1
    new_uid = results[0][0]
    assert userdb.complete_google(google_proof("google-password", "password", uid=new_uid, ver=0),
                                  "new-google", "new-google@example.test", "test-backup-hash") == (new_uid, 1)
    assert userdb.disconnect_google(new_uid, 1) == 2
    assert not userdb.get_user(new_uid)["google_connected"]
    assert userdb.reset_password(before_user, "recovered-test-hash")
    assert not userdb.get_user(uid)["google_connected"]
    userdb.init()
    print("PostgreSQL contract: PASS (catalog/search/collections; passkey security; additive Google schema, explicit linking, replay race, concurrent signup, backup password, disconnect and recovery revocation)")


if __name__ == "__main__":
    main()
