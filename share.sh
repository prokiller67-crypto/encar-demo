#!/bin/bash
# Публичная ссылка на каталог (для показа). Запускать В СВОЁМ Терминале (нужна реальная сеть):
#   bash ~/Projects/encar-demo/share.sh
# Поднимает бэкенд (FastAPI отдаёт собранный React + API на :8010) и туннель cloudflared,
# печатает публичный https-URL. Ссылка живёт, пока это окно открыто.
set -e
cd "$(dirname "$0")"
ROOT="$(pwd)"
PORT=8010

echo "▸ Собираю фронт (если нужно)…"
if [ ! -f frontend/dist/index.html ]; then
  ( cd frontend && npm run build )
fi

echo "▸ Поднимаю бэкенд на :$PORT (React + API)…"
if ! curl -s -o /dev/null "http://127.0.0.1:$PORT/api/health" 2>/dev/null; then
  ( cd backend && DB_BACKEND=sqlite "$ROOT/.venv/bin/python3" -m uvicorn main:app \
      --host 127.0.0.1 --port $PORT --log-level warning ) &
  BACK_PID=$!
  trap 'kill $BACK_PID 2>/dev/null' EXIT
  for i in $(seq 1 15); do
    curl -s -o /dev/null "http://127.0.0.1:$PORT/api/health" 2>/dev/null && break
    sleep 1
  done
fi
echo "  бэкенд готов: $(curl -s http://127.0.0.1:$PORT/api/health)"

# Обход сломанного DNS: cloudflared (статический Go-бинарник) читает /etc/resolv.conf, там нет
# nameserver → он падает на дефолтный [::1]:53. Системный getaddrinfo при этом работает, поэтому
# резолвим edge-адреса Cloudflare сами и передаём напрямую через --edge (пропускаем SRV-дискавери).
echo "▸ Резолвлю edge-адреса Cloudflare (обход SRV-DNS)…"
EDGE_LIST=$("$ROOT/.venv/bin/python3" - <<'PY'
import socket
ips = []
for h in ("region1.v2.argotunnel.com", "region2.v2.argotunnel.com"):
    try:
        for r in socket.getaddrinfo(h, 7844, socket.AF_INET, socket.SOCK_STREAM):
            ip = r[4][0]
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
print(" ".join(f"{ip}:7844" for ip in ips[:8]))   # cloudflared хочет ПОВТОРНЫЕ --edge, не список
PY
)
if [ -z "$EDGE_LIST" ]; then echo "  ✗ не удалось получить edge-IP (DNS?). Открой обычный Терминал и запусти скрипт там."; exit 1; fi
EDGE_ARGS=()
for a in $EDGE_LIST; do EDGE_ARGS+=(--edge "$a"); done
echo "  edge: $(echo $EDGE_LIST | wc -w | tr -d ' ') адресов (повторные --edge)"
echo
echo "▸ Публичная ссылка (скопируй https://...trycloudflare.com для демонстрации):"
echo "  (Ctrl-C чтобы остановить показ)"
echo
cloudflared tunnel --url "http://localhost:$PORT" "${EDGE_ARGS[@]}" --no-autoupdate
