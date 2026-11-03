#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
printf 'Preparing local filming session...\n'
PYTHON="$PWD/.venv/bin/python3"
if [ ! -x "$PYTHON" ]; then
  printf 'Missing .venv/bin/python3. Install the project dependencies first.\n'
  exit 1
fi
"$PYTHON" - <<'PY'
import socket
for port in (8121,8122,8123):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        try:
            sock.bind(('127.0.0.1',port))
        except OSError:
            raise SystemExit(f'Port {port} is already in use. Keep using that filming session or close its terminal first.')
PY
npm --prefix frontend run build
SESSION="$PWD/output/filming/session-$(date +%Y%m%d-%H%M%S)-$$"
"$PYTHON" tools/filming.py new --session "$SESSION"
PIDS=()
cleanup() { for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM
for pair in synthetic:8121 live:8122 pipeline:8123; do
  mode="${pair%:*}"
  port="${pair#*:}"
  "$PYTHON" tools/filming.py serve --session "$SESSION" --mode "$mode" --port "$port" &
  PIDS+=("$!")
done
"$PYTHON" - "$SESSION" <<'PY'
import json, sys, time, urllib.request
from pathlib import Path
for port in (8121,8122,8123):
    for attempt in range(50):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/__filming/status',timeout=1) as response:
                if response.status == 200 and json.load(response)['session'] == Path(sys.argv[1]).name:
                    break
        except Exception:
            time.sleep(.2)
    else:
        raise SystemExit(f'Filming service on port {port} did not start. Check the log above.')
PY
if [ "${ENCAR_FILMING_OPEN_BROWSER:-1}" = 1 ]; then
  open 'http://127.0.0.1:8121/__filming'
fi
printf 'Ready. Keep this terminal open. Ctrl-C stops the local servers.\nSession: %s\n' "$SESSION"
wait
