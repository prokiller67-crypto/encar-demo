"""Единая конфигурация демки. Всё — параметрами, никаких магических чисел в коде.

Антибан, темп, гейт успеха, эндпоинты — здесь. И scraper.py, и report.py, и
view.py читают отсюда (а liveness-параметры — WINDOW_DAYS — тоже отсюда).
"""
import os

# ── Минимальный stdlib-загрузчик .env (без python-dotenv) ───────────────────
def _load_env():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_env()

# Runtime mode for the product API. Production enables fail-closed checks in
# modules that handle secrets. Local scripts keep working without extra setup.
APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()


def _csv_env(name, default=""):
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# The React bundle is served by FastAPI on the same origin in production, so
# CORS is normally unnecessary there. Local Vite origins are allowed by default.
CORS_ORIGINS = _csv_env(
    "CORS_ORIGINS",
    "http://127.0.0.1:5173,http://localhost:5173",
)

# ── База данных (одна на всех: скрейпер, report, view) ──────────────────────
# Бэкенд выбирается одним флагом. SQLite — дефолт; 'postgres' включается в Фазе B
# сменой этого значения (+ POSTGRES_URL в .env). Весь доступ — через storage.py.
DB_BACKEND = os.environ.get("DB_BACKEND", "postgres")
DB_PATH = os.path.abspath(os.path.expanduser(os.environ.get(
    "DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "encar.db")
)))
# Строка подключения Postgres — ТОЛЬКО из .env (секрет). Дефолт — локальный compose.
POSTGRES_URL = os.environ.get(
    "POSTGRES_URL", "postgresql://encar:encar@localhost:5432/encar"
)

# Базовый хост картинок Encar. Храним ТОЛЬКО URL-ы, файлы не качаем.
IMG_BASE = "https://ci.encar.com"

# ── Эндпоинты (РЕАЛЬНЫЕ, снятые в RECON.md — не выдуманные) ──────────────────
LIST_URL = "https://api.encar.com/search/car/list/premium"
DETAIL_URL = "https://api.encar.com/v1/readside/vehicle/{id}"

# Страховая/ДТП-история (ПУБЛИЧНО, анонимно — см. RECON_ACCIDENT.md).
# {vno} = url-encoded vehicleNo (корейские символы → %XX). Стоимости в СЫРЫХ вонах.
RECORD_URL = "https://api.encar.com/v1/readside/record/vehicle/{id}/open?vehicleNo={vno}"
# Инспекция (성능점검, ПУБЛИЧНО, анонимно — fem-заголовки, БЕЗ vehicleNo). RECON_ACCIDENT.md.
INSPECTION_URL = "https://api.encar.com/v1/readside/inspection/vehicle/{id}"
# fem-заголовки для record/open и inspection (origin/referer fem.encar.com, accept-language en-US).
RECORD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US",
    "Origin": "https://fem.encar.com",
    "Referer": "https://fem.encar.com/",
}

# SmartSearch DSL: не скрытые объявления, любой тип кузова.
SEARCH_Q = "(And.Hidden.N._.CarType.A.)"
# Ключ сортировки для sr=|KEY|offset|limit
SORT_KEY = "ModifiedDate"

# ── Сколько тянем за прогон ──────────────────────────────────────────────────
TARGET_RECORDS = 50      # цель: ~50 объявлений за прогон
PAGE_SIZE = 25           # объявлений на страницу выдачи (2 страницы → 50)

# ── Гейт успеха (живёт ТОЛЬКО в скрейпере при записи в runs) ─────────────────
# status='ok' только если собрано >= SUCCESS_FLOOR И хотя бы одна деталь
# распарсилась. Иначе degraded/fail. Смысл: «тихо пустой» прогон не должен
# выглядеть успешным.
SUCCESS_FLOOR = 40

# ── Окно живучести ───────────────────────────────────────────────────────────
WINDOW_DAYS = 14

# ── Заголовки (см. RECON.md §2) ──────────────────────────────────────────────
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
    "Referer": "http://www.encar.com/",
    "Origin": "http://www.encar.com",
    "Accept": "application/json, text/plain, */*",
}

# ── Темп / джиттер (анти-бан) ────────────────────────────────────────────────
SLEEP_MIN = 1.0          # пауза между КАЖДЫМ запросом, нижняя граница, сек
SLEEP_MAX = 3.0          # верхняя граница
REQUEST_TIMEOUT = 25     # сек на запрос

# ── Backoff на 429/403 ───────────────────────────────────────────────────────
BACKOFF_SCHEDULE = [5, 15, 45]   # сек: 1-й/2-й/3-й ретрай (экспоненциально)
MAX_RETRIES = len(BACKOFF_SCHEDULE)
RETRY_CODES = {429, 403, 503}

# ── Прокси: по умолчанию ВЫКЛЮЧЕН. Первый запуск — со своего IP. ─────────────
# Включается только через env PROXY_URL (хранить в .env, не в репо).
PROXY_URL = os.environ.get("PROXY_URL") or None

# ── curl_cffi impersonate target (см. README: почему не голый requests) ──────
IMPERSONATE = "chrome"
