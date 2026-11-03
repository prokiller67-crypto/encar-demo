"""Offline behavioral coverage of translation persistence, races and spend caps."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import config
import i18n_ru
import storage
import translate


class TranslationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="encar-translation-test-")
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.patches = [patch.object(config, "DB_BACKEND", "sqlite"),
                        patch.object(config, "DB_PATH", str(self.root / "cars.db"))]
        for item in self.patches:
            item.start()
        storage.init()
        self.calls = []

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def save(self, cid, text, price=10):
        storage.upsert_cars([{"id": cid, "description": text, "price": price,
                             "first_seen": "first", "last_seen": "last"}])

    def client(self, texts, provider, key):
        self.calls.extend(texts)
        return ["translated:" + text for text in texts]

    def run_worker(self, **kwargs):
        return translate.apply(self.state, key="fake-key", client=self.client, **kwargs)

    def rows(self):
        return {row["id"]: row for row in storage.description_rows()}

    def test_estimate_counts_codepoints_and_deduplicates_without_writes(self):
        self.save(1, "\ud55c\uae00\U0001f697")
        self.save(2, "\ud55c\uae00\U0001f697")
        self.save(3, "   ")
        result = translate.estimate(storage.description_rows(), self.state)
        self.assertEqual((result["cars"], result["pending"], result["pending_source_characters"],
                          result["uncached_api_characters"]), (3, 2, 6, 3))
        self.assertFalse(self.state.exists())
        self.assertTrue(all(row["description_ru"] is None for row in self.rows().values()))

    def test_persistence_skips_same_description_and_price_only_update(self):
        self.save(1, "original")
        self.assertEqual(self.run_worker()["saved"], 1)
        self.save(1, "original", price=999)
        result = self.run_worker()
        self.assertEqual((result["saved"], result["api_requests"]), (0, 0))
        self.assertEqual(self.calls, ["original"])
        self.assertEqual(self.rows()[1]["description_ru"], "translated:original")
        self.save(1, "changed")
        self.assertIsNone(self.rows()[1]["description_ru"])
        self.assertEqual(self.run_worker()["saved"], 1)
        self.assertEqual(self.calls, ["original", "changed"])

    def test_cache_reused_across_cars_and_when_source_returns(self):
        self.save(1, "same")
        self.save(2, "same")
        result = self.run_worker()
        self.assertEqual((result["saved"], result["api_requests"], result["cache_hits"]), (2, 1, 1))
        self.save(1, "different")
        self.run_worker()
        self.save(1, "same")
        self.assertEqual(self.run_worker()["api_requests"], 0)
        self.assertEqual(self.calls, ["same", "different"])

    def test_manual_map_ids_and_sparse_rows_are_not_skipped(self):
        cid = next(iter(i18n_ru.DESC_RU))
        self.save(cid, "fresh text for historical manual ID")
        self.assertEqual(self.run_worker()["saved"], 1)
        self.assertTrue(self.rows()[cid]["description_ru"])

    def test_long_description_keeps_tail_and_all_characters(self):
        source = "\ud55c" * 3000 + "\n" + "\uae00" * 5200 + "END"
        self.save(1, source)
        result = self.run_worker()
        self.assertEqual("".join(self.calls), source)
        self.assertTrue(all(len(part) <= 4000 for part in self.calls))
        self.assertEqual(result["characters_reserved_this_run"], len(source))
        self.assertTrue(self.rows()[1]["description_ru"].endswith("END"))

    def test_source_change_during_request_does_not_save_stale_translation(self):
        self.save(1, "before")
        def race(texts, provider, key):
            self.save(1, "after")
            return ["obsolete"]
        result = translate.apply(self.state, key="fake-key", client=race)
        self.assertEqual((result["status"], result["saved"], result["stale_skipped"]),
                         ("pending_source_changes", 0, 1))
        self.assertIsNone(self.rows()[1]["description_ru"])
        self.assertEqual(self.run_worker()["saved"], 1)
        self.assertEqual(self.calls, ["after"])

    def test_does_not_overwrite_concurrently_saved_translation(self):
        self.save(1, "same")
        def race(texts, provider, key):
            storage.update_description_ru(1, "other-worker")
            return ["ours"]
        translate.apply(self.state, key="fake-key", client=race)
        self.assertEqual(self.rows()[1]["description_ru"], "other-worker")

    def test_budget_blocks_before_request_and_survives_restart(self):
        self.save(1, "1234")
        self.save(2, "5678")
        first = self.run_worker(budget=5, now=10000000)
        self.assertEqual((first["status"], first["saved"], first["characters_reserved_this_run"]),
                         ("budget_limited", 1, 4))
        second = self.run_worker(budget=5, now=10000001)
        self.assertEqual(second["api_requests"], 0)
        self.assertEqual(self.calls, ["1234"])
        later = self.run_worker(budget=5, now=10000000 + translate.WINDOW + 1)
        self.assertEqual((later["status"], later["saved"]), ("complete", 1))

    def test_failed_request_reservation_is_not_refunded(self):
        self.save(1, "1234")
        def fail(*args):
            raise translate.MTError("provider_network_error")
        first = translate.apply(self.state, key="fake-key", budget=5, client=fail)
        self.assertEqual(first["status"], "provider_error")
        self.assertIsNone(self.rows()[1]["description_ru"])
        self.assertEqual(self.run_worker(budget=5)["api_requests"], 0)

    def test_resume_after_mid_description_failure_uses_saved_chunks(self):
        self.save(1, "a" * 4000 + "b" * 2000)
        count = 0
        def fail_second(texts, provider, key):
            nonlocal count
            count += 1
            if count == 2:
                raise translate.MTError("provider_http_503_rejected")
            return ["first-part"]
        result = translate.apply(self.state, key="fake-key", client=fail_second)
        self.assertEqual(result["status"], "provider_error")
        self.assertIsNone(self.rows()[1]["description_ru"])
        resumed = self.run_worker()
        self.assertEqual((resumed["saved"], resumed["api_requests"], resumed["cache_hits"]), (1, 1, 1))
        self.assertEqual(self.calls, ["b" * 2000])

    def test_empty_translation_is_not_cached(self):
        self.save(1, "source")
        result = translate.apply(self.state, key="fake-key", client=lambda *a: [""])
        self.assertEqual(result["status"], "provider_error")
        self.assertIsNone(self.rows()[1]["description_ru"])
        self.assertEqual(self.run_worker()["api_requests"], 1)

    def test_missing_key_and_zero_budget_make_no_requests(self):
        self.save(1, "source")
        result = translate.apply(self.state, key="", client=self.client)
        self.assertEqual(result["status"], "missing_key")
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_worker(budget=0)["api_requests"], 0)
        self.assertEqual(self.calls, [])

    def test_simultaneous_worker_is_rejected(self):
        self.save(1, "source")
        with translate.worker_lock(self.state), self.assertRaises(BlockingIOError):
            self.run_worker()
        self.assertEqual(self.calls, [])

    def test_free_provider_keeps_utf8_tail_layout_and_phone_without_google_key(self):
        source = "\ud55c\uae00 " * 300 + "\n\n010-1234-5678\n\ub05d\n"
        self.save(1, source)
        parts = list(translate.chunks(source, "mymemory"))
        self.assertEqual("".join(parts), source)
        self.assertTrue(all(len(part.encode()) <= 480 for part in parts))
        calls = []
        def client(texts, provider, contact):
            self.assertEqual((provider, contact), ("mymemory", "test@example.com"))
            calls.extend(texts)
            return [text.replace("\ud55c\uae00", "\u0442\u0435\u043a\u0441\u0442").replace("\ub05d", "END") for text in texts]
        first = translate.apply(self.state, provider="mymemory", email="test@example.com", budget=4000, client=client)
        self.assertEqual(first["status"], "complete")
        value = self.rows()[1]["description_ru"]
        self.assertEqual(value, source.replace("\ud55c\uae00", "\u0442\u0435\u043a\u0441\u0442").replace("\ub05d", "END"))
        self.assertNotIn("010-1234-5678\n", calls)
        rerun = translate.apply(self.state, provider="mymemory", budget=4000, client=Mock(side_effect=AssertionError))
        self.assertEqual(rerun["api_requests"], 0)

    def test_free_daily_limit_resumes_after_24h_and_does_not_share_google_ledger(self):
        self.save(1, "\ud558\ub098\n\ub458\n")
        first = translate.apply(self.state, provider="mymemory", budget=3, now=1000000, client=self.client)
        self.assertEqual((first["status"], first["saved"], first["api_requests"]), ("budget_limited", 0, 1))
        self.assertIsNone(self.rows()[1]["description_ru"])
        self.assertEqual(translate.read_state(self.state, 1000000), (set(), 0))
        same_day = translate.apply(self.state, provider="mymemory", budget=3, now=1001000, client=self.client)
        self.assertEqual(same_day["api_requests"], 0)
        next_day = translate.apply(self.state, provider="mymemory", budget=3, now=1086401, client=self.client)
        self.assertEqual((next_day["saved"], next_day["cache_hits"], next_day["api_requests"]), (1, 1, 1))
        self.assertNotIn("google_free_characters_month", next_day["remaining"])

    def test_provider_quota_uses_cooldown_without_saving_error_as_description(self):
        self.save(1, "\uc6d0\ubcf8")
        def quota(*args):
            raise translate.ProviderQuota("provider_daily_quota")
        result = translate.apply(self.state, provider="mymemory", budget=4500, now=1000000, client=quota)
        self.assertEqual(result["status"], "quota_limited")
        self.assertIsNone(self.rows()[1]["description_ru"])
        result = translate.apply(self.state, provider="mymemory", budget=4500, now=1086399,
                                 client=Mock(side_effect=AssertionError))
        self.assertEqual((result["status"], result["api_requests"]), ("quota_limited", 0))
        result = translate.apply(self.state, provider="mymemory", budget=4500, now=1086401, client=self.client)
        self.assertEqual((result["status"], result["saved"]), ("complete", 1))

    def test_free_provider_enforces_anonymous_cap_and_does_not_use_google_cache(self):
        self.save(1, "\uc6d0\ubcf8")
        with self.assertRaises(ValueError):
            translate.apply(self.state, provider="mymemory", budget=4501, client=self.client)
        self.run_worker()
        storage.update_description_ru(1, None)
        result = translate.apply(self.state, provider="mymemory", budget=4500, client=self.client)
        self.assertEqual((result["api_requests"], result["cache_hits"]), (1, 0))

    def test_free_time_bound_preserves_original_for_next_run(self):
        self.save(1, "\uc6d0\ubcf8")
        result = translate.apply(self.state, provider="mymemory", budget=4500, max_seconds=0,
                                 client=Mock(side_effect=AssertionError))
        self.assertEqual(result["status"], "time_limited")
        self.assertIsNone(self.rows()[1]["description_ru"])

    def test_wrong_language_repair_is_budgeted_and_resumes_without_repeating_korean_request(self):
        self.save(1, "\uc6d0\ubcf8")
        calls = []
        def client(texts, provider, email):
            calls.append(provider)
            return ["We never sell fake vehicles" if provider == "mymemory" else "\u041c\u044b \u043d\u0435 \u043f\u0443\u0431\u043b\u0438\u043a\u0443\u0435\u043c \u0444\u0438\u043a\u0442\u0438\u0432\u043d\u044b\u0435 \u043e\u0431\u044a\u044f\u0432\u043b\u0435\u043d\u0438\u044f"]
        first = translate.apply(self.state, provider="mymemory", budget=2, now=1000000, client=client)
        self.assertEqual((first["status"], first["api_requests"]), ("budget_limited", 1))
        self.assertIsNone(self.rows()[1]["description_ru"])
        second = translate.apply(self.state, provider="mymemory", budget=100, now=1086401, client=client)
        self.assertEqual((second["status"], second["api_requests"], second["saved"]), ("complete", 1, 1))
        self.assertEqual(calls, ["mymemory", "mymemory-en"])
        self.assertTrue(self.rows()[1]["description_ru"].startswith("\u041c\u044b"))
        self.assertEqual(second["characters_reserved_this_run"], len("We never sell fake vehicles"))

    def test_rejected_description_does_not_block_later_cars_and_resumes_from_cache(self):
        self.save(1, "\uc6d0\ubcf8\n\ubb38\uc81c\n")
        self.save(2, "\ub2e4\uc74c\n")
        calls = []
        def client(texts, provider, contact):
            calls.extend(texts)
            if texts == ["\ubb38\uc81c\n"]:
                raise translate.RejectedTranslation("provider_no_exact_source_match")
            return ["\u043f\u0435\u0440\u0435\u0432\u043e\u0434\n"]
        result = translate.apply(self.state, provider="mymemory", budget=100, client=client)
        self.assertEqual((result["status"], result["saved"], result["deferred"]), ("partial_error", 1, 1))
        self.assertEqual(result["deferred_examples"], [{"car_id": 1, "error": "provider_no_exact_source_match"}])
        self.assertIsNone(self.rows()[1]["description_ru"])
        self.assertEqual(self.rows()[2]["description_ru"], "\u043f\u0435\u0440\u0435\u0432\u043e\u0434\n")
        self.assertEqual(result["characters_reserved_this_run"], sum(map(len, calls)))
        resumed = translate.apply(self.state, provider="mymemory", budget=100, client=self.client)
        self.assertEqual((resumed["status"], resumed["saved"], resumed["api_requests"], resumed["cache_hits"]),
                         ("complete", 1, 1, 1))
        self.assertEqual(self.calls, ["\ubb38\uc81c\n"])

    def test_free_network_failure_stops_queue_instead_of_repeating_failed_calls(self):
        self.save(1, "\uc6d0\ubcf8")
        self.save(2, "\ub2e4\uc74c")
        client = Mock(side_effect=translate.MTError("provider_network_or_json_error"))
        result = translate.apply(self.state, provider="mymemory", budget=100, client=client)
        self.assertEqual((result["status"], result["api_requests"], result["deferred"]), ("provider_error", 1, 0))
        self.assertEqual(client.call_count, 1)


class MyMemoryProtocolTest(unittest.TestCase):
    def response(self, **changes):
        result = {"responseStatus": 200, "quotaFinished": False,
                  "responseData": {"translatedText": "A &amp; B"},
                  "matches": [{"segment": "\uc6d0\ubcf8", "translation": "A &amp; B", "target": "ru-RU"}]}
        result.update(changes)
        return result

    @patch("curl_cffi.requests.get")
    def test_free_exact_match_preserves_whitespace_and_contact_only_in_request(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = self.response()
        self.assertEqual(translate.translate_batch(["  \uc6d0\ubcf8\n"], "mymemory", "test@example.com"), ["  A & B\n"])
        parameters = get.call_args.kwargs["params"]
        self.assertEqual(parameters, {"q": "\uc6d0\ubcf8", "langpair": "ko|ru", "mt": "1", "de": "test@example.com"})

    @patch("curl_cffi.requests.get")
    def test_decorative_heading_borders_are_restored_without_accepting_other_source(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = self.response()
        self.assertEqual(translate.mymemory_translation("---\uc6d0\ubcf8---\n", ""), "---A & B---\n")
        self.assertEqual(get.call_args.kwargs["params"]["q"], "\uc6d0\ubcf8")
        self.assertEqual(translate.mymemory_translation("\u25c8 \uc6d0\ubcf8\n", ""), "\u25c8 A & B\n")
        self.assertEqual(get.call_args.kwargs["params"]["q"], "\uc6d0\ubcf8")
        self.assertEqual(translate.source_bounds("\uc6d0\ubcf8.\n"), (0, 3))

    @patch("curl_cffi.requests.get")
    def test_fuzzy_memory_match_and_error_payload_are_never_saved(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = self.response(matches=[{
            "segment": "different car", "translation": "wrong", "target": "ru-RU"}])
        with self.assertRaisesRegex(translate.MTError, "no_exact_source"):
            translate.mymemory_translation("\uc6d0\ubcf8", "")
        get.return_value.json.return_value = self.response(quotaFinished=True,
                                                          responseData={"translatedText": "QUOTA EXCEEDED"})
        with self.assertRaises(translate.ProviderQuota):
            translate.mymemory_translation("\uc6d0\ubcf8", "")
        get.side_effect = RuntimeError("private-email query-text")
        with self.assertRaises(translate.MTError) as caught:
            translate.mymemory_translation("\uc6d0\ubcf8", "private-email")
        self.assertEqual(str(caught.exception), "provider_network_or_json_error")


class GoogleProtocolTest(unittest.TestCase):
    @patch("curl_cffi.requests.post")
    def test_explicit_nmt_plaintext_and_html_entities(self, post):
        post.return_value = Mock(status_code=200)
        post.return_value.json.return_value = {"data": {"translations": [{"translatedText": "A &amp; B"}]}}
        self.assertEqual(translate.translate_batch(["source"], "google", "fake-key"), ["A & B"])
        payload = json.loads(post.call_args.kwargs["data"])
        self.assertEqual((payload["source"], payload["target"], payload["model"], payload["format"]),
                         ("ko", "ru", "nmt", "text"))

    @patch("curl_cffi.requests.post")
    def test_provider_failure_does_not_leak_key_or_text(self, post):
        post.side_effect = RuntimeError("fake-secret source text")
        with self.assertRaises(translate.MTError) as caught:
            translate.translate_batch(["source text"], "google", "fake-secret")
        self.assertEqual(str(caught.exception), "provider_network_error")
        post.side_effect = None
        post.return_value = Mock(status_code=403)
        post.return_value.json.return_value = {"error": {"message": "fake-secret", "errors": [{"reason": "dailyLimitExceeded"}]}}
        with self.assertRaisesRegex(translate.MTError, "provider_http_403_dailyLimitExceeded"):
            translate.translate_batch(["source text"], "google", "fake-secret")


if __name__ == "__main__":
    unittest.main()
