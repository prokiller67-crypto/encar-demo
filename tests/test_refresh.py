"""Refresh acceptance with a fake Encar transport and a real temporary database."""
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import refresh
import scraper
import storage


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="encar-refresh-test-")
        self.path = Path(self.tmp.name)
        self.patches = [patch.object(config, "DB_BACKEND", "sqlite"),
                        patch.object(config, "DB_PATH", str(self.path / "cars.db")),
                        patch.object(config, "BACKOFF_SCHEDULE", [0, 0, 0]),
                        patch.object(scraper, "sleep_jitter", lambda: None)]
        for p in self.patches:
            p.start()
        self.price = 1800
        self.description = "original description"
        self.calls = []

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def get(self, url, headers=None):
        self.calls.append(url)
        if "/search/" in url:
            return 200, json.dumps({"Count": 2, "SearchResults": [{"Id": 20}, {"Id": 10}]})
        return 200, json.dumps({"category": {"modelName": "Test", "manufacturerName": "Test", "yearMonth": 202101},
                                "spec": {"mileage": 42000}, "advertisement": {"price": self.price},
                                "contents": {"text": self.description}})

    def run_cycle(self, get=None, **kwargs):
        return refresh.run_cycle(get or self.get, checkpoint=self.path / "checkpoint.json", limit=2, **kwargs)

    def rows(self, query):
        with sqlite3.connect(self.path / "cars.db") as con:
            return con.execute(query).fetchall()

    def test_load_refresh_no_duplicate_and_translation_invalidation(self):
        self.assertEqual(self.run_cycle()["status"], "ok")
        original_seen = self.rows("SELECT first_seen FROM cars ORDER BY id")
        storage.update_description_ru(10, "translated")
        self.price = 1900
        self.assertEqual(self.run_cycle()["saved_this_run"], 2)
        self.assertEqual(self.rows("SELECT id, price FROM cars ORDER BY id"), [(10, 19000000), (20, 19000000)])
        self.assertEqual(self.rows("SELECT first_seen FROM cars ORDER BY id"), original_seen)
        self.assertEqual(self.rows("SELECT description_ru FROM cars WHERE id=10"), [("translated",)])
        self.description = "changed description"
        self.run_cycle()
        self.assertEqual(self.rows("SELECT description_ru FROM cars WHERE id=10"), [(None,)])

    def test_source_check_does_not_open_database_or_write_checkpoint(self):
        with patch.object(storage, "init", side_effect=AssertionError("Must not initialize storage")):
            self.assertEqual(refresh.check_source(self.get, config.SEARCH_Q)["source_check"], "ok")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(list(self.path.iterdir()), [])

    def test_failed_save_is_retried_without_reloading_completed_car(self):
        original = storage.upsert_cars
        def fail_one(rows):
            if rows[0]["id"] == 10:
                raise OSError("disk full")
            original(rows)
        with patch.object(storage, "upsert_cars", fail_one):
            result = self.run_cycle()
        self.assertEqual((result["status"], result["done"]), ("degraded", 1))
        self.assertEqual(self.rows("SELECT id FROM cars"), [(20,)])
        self.calls.clear()
        self.assertEqual(self.run_cycle()["status"], "ok")
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0].endswith("/10"))

    def test_interruption_resumes_and_network_errors_retry(self):
        stop = threading.Event()
        def interrupt(url, headers=None):
            result = self.get(url, headers)
            if url.endswith("/20"):
                stop.set()
            return result
        self.assertEqual(self.run_cycle(interrupt, stop=stop)["done"], 1)
        calls = []
        def flaky(url, headers=None):
            calls.append(url)
            if len(calls) == 1:
                raise TimeoutError("simulated transport failure")
            return self.get(url, headers)
        self.assertEqual(self.run_cycle(flaky)["status"], "ok")
        self.assertEqual(len(calls), 2)

    def test_blocked_404_preserves_data_and_success_timestamp(self):
        self.run_cycle()
        before = self.rows("SELECT id,price,last_seen FROM cars ORDER BY id")
        timestamp = self.rows("SELECT ts_end FROM runs WHERE status='ok'")
        blocked = lambda *args: (404, '<html>has_been_cr_blocked_AWS.html</html>')
        result = self.run_cycle(blocked)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(self.rows("SELECT id,price,last_seen FROM cars ORDER BY id"), before)
        self.assertEqual(self.rows("SELECT ts_end FROM runs WHERE status='ok'"), timestamp)
        self.assertEqual(self.rows("SELECT last_http_code FROM runs ORDER BY id DESC LIMIT 1"), [(403,)])

    def test_blocked_detail_is_not_gone_or_complete(self):
        def get(url, headers=None):
            if "/search/" in url:
                return self.get(url, headers)
            return 404, "<!DOCTYPE html><html>blocked</html>"
        self.assertEqual(self.run_cycle(get)["status"], "fail")
        checkpoint = json.loads((self.path / "checkpoint.json").read_text())
        self.assertFalse(checkpoint["complete"])
        self.assertEqual(checkpoint["gone"], [])

    def test_empty_missing_count_and_duplicate_plateau_fail_loudly(self):
        for response in ({"SearchResults": []}, {"Count": 0, "SearchResults": []},
                         {"Count": 2, "SearchResults": [{"Id": 1}, {"Id": 1}]}):
            with self.subTest(response=response):
                result = self.run_cycle(lambda *args: (200, json.dumps(response)))
                self.assertEqual(result["status"], "fail")
                self.assertEqual(self.rows("SELECT COUNT(*) FROM cars"), [(0,)])

    def test_scope_change_does_not_discard_progress(self):
        stop = threading.Event()
        stop.set()
        self.run_cycle(stop=stop)
        before = (self.path / "checkpoint.json").read_bytes()
        self.assertEqual(self.run_cycle(query="different")["status"], "fail")
        self.assertEqual((self.path / "checkpoint.json").read_bytes(), before)

    def test_backfill_stops_on_disguised_block_without_marking_gone(self):
        import backfill
        checkpoint = backfill.Checkpoint(str(self.path / "backfill.db"))
        stop = threading.Event()
        try:
            with patch.object(backfill, "WORKERS", 1):
                done, failed = backfill.run_pool([20, 10], lambda *a: (404, '<html>has_been_cr_blocked_AWS.html</html>'),
                                                 backfill.Stats(), checkpoint, stop)
            self.assertTrue(stop.is_set())
            self.assertEqual((done, failed), (0, 1))
            self.assertEqual(checkpoint.gone_ids(), set())
            self.assertEqual(set(checkpoint.failed_ids()), {20})
        finally:
            checkpoint.close()

    def test_proxy_transport_fails_closed_without_credentials(self):
        import backfill
        with patch.dict('os.environ', {"CATALOG_PROXY_URL": ""}), patch.object(backfill, "BACKFILL_PROXY", ""):
            with self.assertRaises(backfill.ProxyClientRequired):
                refresh.make_client("proxy")

    def test_transient_block_retries_then_saves_the_same_sample(self):
        calls = []
        waits = []
        def flaky(url, headers=None):
            calls.append(url)
            if len(calls) == 1:
                return 404, '<html>has_been_cr_blocked_AWS.html</html>'
            return self.get(url, headers)
        result = self.run_cycle(refresh.retry_transient_blocks(flaky, wait=waits.append))
        self.assertEqual((result['status'], result['done'], result['gone']), ('ok', 2, 0))
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(len(waits), 1)

    def test_persistent_block_is_bounded_and_preserves_saved_rows(self):
        self.run_cycle()
        before = self.rows('SELECT id,price,last_seen FROM cars ORDER BY id')
        attempts, waits = [], []
        def blocked(url, headers=None):
            attempts.append(url)
            return 404, '<html>has_been_cr_blocked_AWS.html</html>'
        result = self.run_cycle(refresh.retry_transient_blocks(blocked, wait=waits.append))
        self.assertEqual(result['status'], 'fail')
        self.assertEqual(len(attempts), 4)
        self.assertEqual(len(waits), 3)
        self.assertEqual(self.rows('SELECT id,price,last_seen FROM cars ORDER BY id'), before)
        self.assertEqual(self.rows('SELECT last_http_code FROM runs ORDER BY id DESC LIMIT 1'), [(403,)])

    def test_plain_json_not_found_is_not_retried_as_a_block(self):
        calls, waits = [], []
        def unavailable(url, headers=None):
            calls.append(url)
            return 404, '{"error":"not found"}'
        client = refresh.retry_transient_blocks(unavailable, wait=waits.append)
        self.assertEqual(client('https://example.test/vehicle/10'), (404, '{"error":"not found"}'))
        self.assertEqual((len(calls), waits), (1, []))

    def test_malformed_details_do_not_overwrite_existing_car(self):
        self.run_cycle()
        self.assertEqual(self.run_cycle(lambda *a: (200, '{}'), ids=[10], new_cycle=True)["status"], "fail")
        self.assertEqual(self.rows("SELECT price FROM cars WHERE id=10"), [(18000000,)])

    def test_maintained_sample_replaces_missing_car_and_reuses_survivors(self):
        self.run_cycle()
        original = dict(self.rows("SELECT id,first_seen FROM cars"))
        legacy = (self.path / "checkpoint.json").read_bytes()
        daily = self.path / "daily-refresh.json"
        def source(url, headers=None):
            if "/search/" in url:
                return 200, json.dumps({"Count": 3, "SearchResults": [{"Id": cid} for cid in (20, 10, 30)]})
            if url.endswith("/20"):
                return 404, ""
            return self.get(url, headers)
        result = refresh.run_cycle(source, checkpoint=daily, limit=2, maintain_size=True)
        self.assertEqual((result["status"], result["done"], result["gone"]), ("ok", 2, 1))
        self.assertEqual(set(json.loads(daily.read_text())["done"]), {10, 30})
        self.assertEqual(dict(self.rows("SELECT id,first_seen FROM cars"))[10], original[10])
        # Historical rows and acceptance checkpoints are retained.
        self.assertEqual(len(self.rows("SELECT id FROM cars")), 3)
        self.assertEqual((self.path / "checkpoint.json").read_bytes(), legacy)
        self.calls.clear()
        def same_sample(url, headers=None):
            self.assertNotIn("/search/", url)
            self.assertFalse(url.endswith("/20"))
            return self.get(url, headers)
        result = refresh.run_cycle(same_sample, checkpoint=daily, limit=2, maintain_size=True)
        self.assertEqual((result["status"], len(self.calls)), ("ok", 2))
        self.assertEqual(len(list((self.path / "daily-history").glob("*.json"))), 1)

    def test_maintained_sample_bootstraps_empty_database(self):
        result = self.run_cycle(maintain_size=True)
        self.assertEqual((result["status"], result["done"]), ("ok", 2))
        self.assertEqual(len(self.rows("SELECT id FROM cars")), 2)

    def test_maintained_sample_resumes_without_refetching_saved_ids(self):
        stop = threading.Event()
        def interrupt(url, headers=None):
            result = self.get(url, headers)
            if url.endswith("/20"):
                stop.set()
            return result
        result = self.run_cycle(interrupt, maintain_size=True, stop=stop)
        self.assertEqual((result["status"], result["done"]), ("degraded", 1))
        self.calls.clear()
        result = self.run_cycle(maintain_size=True)
        self.assertEqual((result["status"], result["done"], len(self.calls)), ("ok", 2, 1))
        self.assertTrue(self.calls[0].endswith("/10"))

    def test_maintained_sample_never_replaces_network_or_malformed_failures(self):
        self.run_cycle()
        daily = self.path / "daily-refresh.json"
        def malformed(url, headers=None):
            self.assertNotIn("/search/", url)
            return (200, "{}") if url.endswith("/20") else self.get(url, headers)
        result = refresh.run_cycle(malformed, checkpoint=daily, limit=2, maintain_size=True)
        self.assertEqual((result["status"], result["done"], result["gone"]), ("degraded", 1, 0))
        self.assertFalse(json.loads(daily.read_text())["complete"])
        result = refresh.run_cycle(lambda *a: (404, "<html>has_been_cr_blocked_AWS.html</html>"),
                                   checkpoint=daily, limit=2, maintain_size=True)
        self.assertEqual((result["status"], result["gone"]), ("fail", 0))
        self.assertEqual(len(self.rows("SELECT id FROM cars")), 2)

    def test_maintained_sample_stops_at_bounded_candidate_budget(self):
        attempted = []
        def unavailable(url, headers=None):
            if "/search/" in url:
                return 200, json.dumps({"Count": 50, "SearchResults": [{"Id": cid} for cid in range(1, 51)]})
            attempted.append(url)
            return 410, ""
        result = self.run_cycle(unavailable, maintain_size=True)
        self.assertEqual((result["status"], result["done"], result["gone"]), ("fail", 0, 22))
        self.assertEqual(len(attempted), 22)
        self.assertFalse(json.loads((self.path / "checkpoint.json").read_text())["complete"])
        self.assertIn("below target", result["error"])
        recovered = self.run_cycle(maintain_size=True)
        self.assertEqual((recovered["status"], recovered["done"]), ("ok", 2))
        history = list((self.path / "daily-history").glob("*.json"))
        self.assertEqual(len(history), 1)
        failed = json.loads(history[0].read_text())
        self.assertFalse(failed["complete"])
        self.assertTrue(failed["replacement_exhausted"])


if __name__ == "__main__":
    unittest.main()
