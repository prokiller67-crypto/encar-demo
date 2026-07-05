#!/bin/bash
# Обёртка для launchd: СКРЕЙП (как есть) → перегенерация таблицы → авто-деплой на Vercel.
#
# КРИТИЧНО для теста выживания: шаг 1 (scraper.py) запускается ровно как раньше и сам
# пишет cars/runs/гейт — его поведение НЕ меняется. Шаги 2–3 — НЕ-ФАТАЛЬНЫЕ пост-шаги:
# любая их ошибка НЕ влияет на скрейп/runs и НЕ меняет код выхода (он = код скрейпера).
set -u

DIR="/Users/nikitanizhevyasov/Projects/encar-demo"
PY="$DIR/.venv/bin/python3"
# launchd даёт минимальный PATH — добавляем node/npx (для vercel) и системные пути.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

cd "$DIR" || exit 1

# 1) СКРЕЙП — без изменений. Пишет cars/runs, решает гейт. Код выхода = его.
"$PY" "$DIR/scraper.py"
SCRAPE_RC=$?
echo "[wrapper] scraper.py exit=$SCRAPE_RC"

# 2) ПЕРЕВОД ОПИСАНИЙ (кэш description_ru, ko→ru) — НЕ-ФАТАЛЬНО. Пишет ТОЛЬКО свою колонку
#    точечным UPDATE; скрейп/runs её не касаются. Нет ключа/ошибка → пропуск, не валит прогон.
if "$PY" "$DIR/translate.py"; then
  echo "[wrapper] translate.py ok"
else
  echo "[wrapper] translate.py FAILED (non-fatal) — продолжаю"
fi

# 3) ПЕРЕГЕНЕРАЦИЯ ТАБЛИЦЫ (вид B) — НЕ-ФАТАЛЬНО.
if "$PY" "$DIR/sample.py"; then
  echo "[wrapper] sample.py ok"
else
  echo "[wrapper] sample.py FAILED (non-fatal) — продолжаю"
fi

# 4) ДЕПЛОЙ на Vercel (существующий проект, web/.vercel слинкован) — НЕ-ФАТАЛЬНО.
#    Токен из .env; нет токена → пропустить. Токен НЕ печатаем.
TOKEN="$(grep '^VERCEL_TOKEN=' "$DIR/.env" 2>/dev/null | cut -d= -f2- | tr -d '\r\n')"
if [ -z "$TOKEN" ]; then
  echo "[wrapper] no token, skip deploy"
else
  if ( cd "$DIR/web" && npx --yes vercel --prod --token "$TOKEN" --yes >/tmp/encar_deploy.log 2>&1 ); then
    echo "[wrapper] deploy ok: $(grep -oE 'https://[a-z0-9.-]+\.vercel\.app' /tmp/encar_deploy.log | tail -1)"
  else
    echo "[wrapper] deploy FAILED (non-fatal) — см. /tmp/encar_deploy.log"
  fi
fi

# Код выхода = код СКРЕЙПЕРА (как при прямом запуске scraper.py из launchd).
exit "$SCRAPE_RC"
