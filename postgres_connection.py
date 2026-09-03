"""Shared pg8000 connection setup for local PostgreSQL and hosted databases."""
import ssl
from urllib.parse import parse_qs, unquote, urlparse

import pg8000.dbapi


def connection_kwargs(url):
    """Convert a PostgreSQL URL into validated pg8000 keyword arguments."""
    parsed = urlparse(url)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("POSTGRES_URL must use the postgres or postgresql scheme")

    user = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    host = parsed.hostname or ""
    database = unquote((parsed.path or "").lstrip("/"))
    if not all((user, password, host, database)):
        raise ValueError("POSTGRES_URL must include user, password, host, and database")

    query = parse_qs(parsed.query)
    sslmode = query.get("sslmode", [""])[-1].lower()
    if sslmode in {"require", "verify-ca", "verify-full"}:
        ssl_context = ssl.create_default_context()
    elif sslmode == "disable":
        ssl_context = False
    elif sslmode in {"", "allow", "prefer"}:
        # pg8000's default negotiates TLS when the server supports it and falls
        # back to plaintext for the local Compose PostgreSQL instance.
        ssl_context = None
    else:
        raise ValueError(f"Unsupported sslmode in POSTGRES_URL: {sslmode}")

    return {
        "user": user,
        "password": password,
        "host": host,
        "port": parsed.port or 5432,
        "database": database,
        "ssl_context": ssl_context,
        "timeout": 10,
        "application_name": "encar-web",
    }


def connect(url):
    return pg8000.dbapi.connect(**connection_kwargs(url))
