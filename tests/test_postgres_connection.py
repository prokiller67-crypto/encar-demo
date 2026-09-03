"""Offline tests for hosted PostgreSQL URL parsing and production port setup."""
import os
import ssl
import unittest
from unittest.mock import patch

import postgres_connection
from backend import run


class PostgresConnectionTest(unittest.TestCase):
    def test_hosted_url_uses_verified_tls_and_decodes_credentials(self):
        kwargs = postgres_connection.connection_kwargs(
            "postgresql://demo:p%40ss@db.example.test:6543/encar%20demo"
            "?sslmode=require&channel_binding=require"
        )
        self.assertEqual(kwargs["user"], "demo")
        self.assertEqual(kwargs["password"], "p@ss")
        self.assertEqual(kwargs["host"], "db.example.test")
        self.assertEqual(kwargs["port"], 6543)
        self.assertEqual(kwargs["database"], "encar demo")
        self.assertIsInstance(kwargs["ssl_context"], ssl.SSLContext)
        self.assertEqual(kwargs["ssl_context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(kwargs["ssl_context"].check_hostname)

    def test_local_url_keeps_opportunistic_pg8000_default(self):
        kwargs = postgres_connection.connection_kwargs(
            "postgresql://encar:secret@postgres:5432/encar"
        )
        self.assertIsNone(kwargs["ssl_context"])

    def test_invalid_url_fails_before_network_access(self):
        with self.assertRaises(ValueError):
            postgres_connection.connection_kwargs("sqlite:///tmp/encar.db")
        with self.assertRaises(ValueError):
            postgres_connection.connection_kwargs("postgresql://missing.example.test/encar")

    def test_host_port_is_read_from_environment(self):
        with patch.dict(os.environ, {"PORT": "10000"}):
            self.assertEqual(run._port(), 10000)
        with patch.dict(os.environ, {"PORT": "invalid"}):
            with self.assertRaises(RuntimeError):
                run._port()


if __name__ == "__main__":
    unittest.main()
