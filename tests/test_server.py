"""Offline checks for server isolation, backup safety and acceptance evidence."""
import json
import io
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import storage
from deploy.server import catalog, manage


class ServerConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="encar-server-unit-")
        self.directory = Path(self.tmp.name)
        self.env = self.directory / ".env"
        manage.initialize(self.env, "encar.example.test", 18081, "test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_private_independent_secrets_and_no_overwrite(self):
        values = manage.read_env(self.env)
        self.assertNotEqual(values["APP_SECRET"], values["POSTGRES_PASSWORD"])
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        before = self.env.read_bytes()
        with self.assertRaises(FileExistsError):
            manage.initialize(self.env, "encar.example.test", 18081, "test")
        self.assertEqual(self.env.read_bytes(), before)

    def test_exported_credentials_and_profiles_cannot_override_release(self):
        with patch.dict(os.environ, APP_SECRET="wrong", POSTGRES_PASSWORD="wrong",
                        APP_PORT="9999", COMPOSE_PROFILES="tools", COMPOSE_FILE="wrong",
                        CATALOG_PROXY_URL="wrong", BACKFILL_PROXY_URL="wrong"):
            command, env, values = manage.compose(self.env, "encar-test")
        for key in ("APP_SECRET", "POSTGRES_PASSWORD", "APP_PORT", "COMPOSE_PROFILES",
                    "COMPOSE_FILE", "CATALOG_PROXY_URL", "BACKFILL_PROXY_URL"):
            self.assertNotIn(key, env)
        self.assertIn(str(self.env), command)
        self.assertEqual(env["ENCAR_PROXY_ENV_FILE"], str(self.directory / "proxy.env"))
        self.assertEqual(values["APP_PORT"], "18081")

    def test_reject_public_secret_files(self):
        self.env.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            manage.read_env(self.env)
        self.env.chmod(0o600)
        proxy = self.directory / "proxy.env"
        proxy.write_text("CATALOG_PROXY_URL=fake\n")
        proxy.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            manage.compose(self.env, "encar-test")

    def test_translation_key_is_runner_only_and_private(self):
        with patch.dict(os.environ, GOOGLE_TRANSLATE_API_KEY="ambient-secret", MT_MAX_CHARS_31D="9999999",
                        ENCAR_TRANSLATION_ENV_FILE="wrong"):
            _, env, _ = manage.compose(self.env, "encar-test")
        self.assertNotIn("GOOGLE_TRANSLATE_API_KEY", env)
        self.assertNotIn("MT_MAX_CHARS_31D", env)
        self.assertEqual(env["ENCAR_TRANSLATION_ENV_FILE"], str(self.directory / "translation.env"))
        (self.directory / "translation.env").write_text("GOOGLE_TRANSLATE_API_KEY=fake\n")
        (self.directory / "translation.env").chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            manage.compose(self.env, "encar-test")

    def test_daily_refresh_translates_only_after_success(self):
        translation_env = self.directory / "translation.env"
        translation_env.write_text("GOOGLE_TRANSLATE_API_KEY=fake\n")
        translation_env.chmod(0o600)
        argv = ["manage.py", "--env-file", str(self.env), "refresh-daily"]
        with patch("sys.argv", argv), patch.object(manage, "execute") as execute:
            manage.main()
        self.assertEqual(execute.call_count, 2)
        self.assertIn("--maintain-size", execute.call_args_list[0].args)
        self.assertIn("/app/translate.py", execute.call_args_list[1].args)
        self.assertIn("--apply", execute.call_args_list[1].args)
        with patch("sys.argv", argv), patch.object(manage, "execute", side_effect=subprocess.CalledProcessError(1, "refresh")) as execute:
            with self.assertRaises(subprocess.CalledProcessError):
                manage.main()
        self.assertEqual(execute.call_count, 1)

    def test_free_provider_configuration_is_private_without_google_fallback(self):
        argv = ["manage.py", "--env-file", str(self.env), "set-translation-free", "--email-stdin"]
        with patch("sys.argv", argv), patch("sys.stdin", io.StringIO("test@example.com\n")):
            manage.main()
        path = self.directory / "translation.env"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.read_text(), "MT_PROVIDER=mymemory\nMYMEMORY_EMAIL=test@example.com\nMT_MAX_CHARS_24H=45000\n")
        with patch.dict(os.environ, MYMEMORY_EMAIL="ambient@example.com", MT_PROVIDER="google"):
            _, env, _ = manage.compose(self.env, "encar-test")
        self.assertNotIn("MYMEMORY_EMAIL", env)
        self.assertNotIn("MT_PROVIDER", env)
        with patch("sys.argv", argv), patch("sys.stdin", io.StringIO("test@example.com\nMT_PROVIDER=google")):
            with self.assertRaises(ValueError):
                manage.main()

    def test_translation_status_does_not_collide_with_active_worker(self):
        with patch.object(manage, "execute") as execute:
            manage.translate_descriptions([], {}, "encar", apply=True)
            manage.translate_descriptions([], {}, "encar", apply=False)
        self.assertIn("encar-translation-job", execute.call_args_list[0].args)
        self.assertIn("encar-translation-status", execute.call_args_list[1].args)
        self.assertNotIn("--apply", execute.call_args_list[1].args)

    def test_bounded_host_and_hostname_validation(self):
        for value in ("https://example.test", "example.test/path", "example.test:443", "a;bad.test"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                manage.domain_name(value)
        self.env.write_text(self.env.read_text().replace("CATALOG_REFRESH_LIMIT=100", "CATALOG_REFRESH_LIMIT=101"))
        with self.assertRaisesRegex(ValueError, "100"):
            manage.read_env(self.env)

    def test_restore_refuses_populated_database(self):
        values = manage.read_env(self.env)
        with patch.object(manage, "execute", return_value=subprocess.CompletedProcess([], 0, "8\n")) as call:
            with self.assertRaisesRegex(ValueError, "empty database"):
                manage.restore([], {}, values, self.directory / "missing.dump")
        self.assertEqual(call.call_count, 1)
        self.assertNotIn("pg_restore", call.call_args.args)

    def test_failed_backup_never_looks_complete(self):
        target = self.directory / "backup.dump"
        def fail(*args, **kwargs):
            kwargs["stdout"].write(b"partial data")
            raise subprocess.CalledProcessError(1, "pg_dump")
        with patch.object(manage, "execute", side_effect=fail):
            with self.assertRaises(subprocess.CalledProcessError):
                manage.backup([], {}, manage.read_env(self.env), target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".dump.partial").exists())

    def test_retention_keeps_manual_backups(self):
        for day in range(1, 10):
            (self.directory / f"202610{day:02}T044000Z.dump").write_bytes(b"data")
        manual = self.directory / "before-upgrade.dump"
        manual.write_bytes(b"data")
        manage.retain_backups(self.directory, 7)
        self.assertEqual(len(list(self.directory.glob("*.dump"))), 8)
        self.assertTrue(manual.exists())
        self.assertFalse((self.directory / "20261001T044000Z.dump").exists())


class AcceptanceEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="encar-acceptance-unit-")
        self.directory = Path(self.tmp.name)
        self.patches = [patch.object(config, "DB_BACKEND", "sqlite"),
                        patch.object(config, "DB_PATH", str(self.directory / "cars.db"))]
        for item in self.patches:
            item.start()
        storage.init()
        self.save("2026-10-17T10:00:00+00:00", 100)
        self.cycle("refresh.json")

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def save(self, seen, price):
        storage.upsert_cars([{"id": cid, "model": "Test", "price": price,
                             "first_seen": "2026-10-17T09:00:00+00:00", "last_seen": seen}
                            for cid in (10, 20)])
        storage.write_run(seen, seen, "ok", 2, 200, None)

    def cycle(self, name, **changes):
        value = {"started": "2026-10-17T10:00:00+00:00", "ids": [10, 20],
                 "done": [10, 20], "gone": [], "errors": {}, "complete": True, **changes}
        (self.directory / name).write_text(json.dumps(value))

    def freeze(self):
        with catalog.connection() as conn:
            return catalog.freeze(conn, self.directory)

    def verify(self):
        with catalog.connection() as conn:
            return catalog.verify(conn, self.directory)

    def test_refresh_evidence_preserves_first_seen_and_counts_changes(self):
        self.assertEqual(self.freeze()["sample_frozen"], 2)
        baseline = (self.directory / "acceptance-before.json").read_bytes()
        self.save("2026-10-17T11:00:00+00:00", 200)
        self.freeze()
        self.assertEqual((self.directory / "acceptance-before.json").read_bytes(), baseline)
        self.cycle("acceptance-refresh.json")
        result = self.verify()
        self.assertEqual((result["database_refresh"], result["refetched"], result["price_changes"]), ("PASS", 2, 2))
        self.assertEqual(result["inventory"]["cars"], 2)

    def test_unmodified_prices_are_valid_when_refetched(self):
        self.freeze()
        self.save("2026-10-17T11:00:00+00:00", 100)
        self.cycle("acceptance-refresh.json")
        self.assertEqual(self.verify()["price_changes"], 0)

    def test_reject_stale_or_different_sample(self):
        self.freeze()
        self.cycle("acceptance-refresh.json")
        with self.assertRaisesRegex(ValueError, "fetched again"):
            self.verify()
        self.cycle("acceptance-refresh.json", ids=[10], done=[10])
        with self.assertRaisesRegex(ValueError, "exact frozen IDs"):
            self.verify()

    def test_reject_failed_cycle_and_missing_listings(self):
        self.freeze()
        self.save("2026-10-17T11:00:00+00:00", 200)
        self.cycle("acceptance-refresh.json")
        storage.write_run("later", "later", "fail", 0, 403, "blocked")
        with self.assertRaisesRegex(ValueError, "unsuccessful"):
            self.verify()
        self.cycle("acceptance-refresh.json", gone=[20])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.verify()

    def test_baseline_is_not_silently_replaced(self):
        self.freeze()
        self.cycle("refresh.json", started="2026-10-18T10:00:00+00:00")
        with self.assertRaisesRegex(ValueError, "another cycle"):
            self.freeze()

    def test_unavailable_before_baseline_is_reported_and_not_refetched(self):
        self.cycle("refresh.json", ids=[10, 20, 30], gone=[30])
        result = self.freeze()
        self.assertEqual((result["sample_frozen"], result["source_sample_size"]), (2, 3))
        self.assertEqual(result["unavailable_before_baseline"], [30])
        self.assertEqual(json.loads((self.directory / "acceptance-ids.json").read_text()), [10, 20])
        self.save("2026-10-17T11:00:00+00:00", 100)
        self.cycle("acceptance-refresh.json")
        result = self.verify()
        self.assertEqual((result["database_refresh"], result["refetched"], result["source_sample_size"]),
                         ("PASS", 2, 3))
        self.assertEqual(result["unavailable_before_baseline"], [30])
        self.cycle("acceptance-refresh.json", done=[10], gone=[20])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.verify()

    def test_initial_freeze_rejects_incomplete_or_conflicting_terminal_ids(self):
        cases = ({"done": [10], "gone": []}, {"done": [10, 20], "gone": [20]},
                 {"done": [10], "gone": [30]}, {"done": [10, 10], "gone": [20]},
                 {"done": [], "gone": [10, 20]}, {"done": [10], "gone": [20], "errors": {"20": "HttpFail"}})
        for changes in cases:
            with self.subTest(changes=changes):
                self.cycle("refresh.json", **changes)
                with self.assertRaises(ValueError):
                    self.freeze()
                self.assertFalse((self.directory / "acceptance-before.json").exists())

    def test_readonly_connection_and_invalid_checkpoint(self):
        with catalog.connection() as conn, self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM cars")
        for ids in ([10, 10], [True], [0], ["10"], [{"id": 10}], None):
            with self.subTest(ids=ids):
                self.cycle("refresh.json", ids=ids)
                with self.assertRaisesRegex(ValueError, "unique bounded"):
                    self.freeze()


if __name__ == "__main__":
    unittest.main()
