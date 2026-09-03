"""Production entry point that honors the hosting platform's PORT variable."""
import os

import uvicorn


def _port():
    value = os.environ.get("PORT", "8000")
    try:
        port = int(value)
    except ValueError as exc:
        raise RuntimeError("PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("PORT must be between 1 and 65535")
    return port


def main():
    uvicorn.run(
        "backend.main:app",
        host="0.0.0.0",
        port=_port(),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
