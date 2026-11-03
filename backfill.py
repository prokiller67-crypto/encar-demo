#!/usr/bin/env python3
"""ОДНОРАЗОВЫЙ backfill ВСЕГО инвентаря Encar (~222k машин) через KR-residential-прокси.

Не путать с демкой: это отдельный тул, который тянет ПОЛНЫЙ каталог. Плановый
survival-тест (scraper.py / run.sh / launchd) остаётся байт-в-байт и идёт DIRECT.

ИЗОЛЯЦИЯ (жёстко):
  • НЕ меняем scraper.py / config.py / run.sh / com.encar.scraper.plist / launchd.
  • Хелперы скрейпера переиспользуем ИМПОРТОМ (фабрика клиента, parse_detail,
    fetch_accident, fetch_inspection, build_row, upsert). Другое поведение
    (ретрай на сетевую -1, жёсткий двухслойный таймаут) реализовано ЛОКАЛЬНО здесь —
    обёрткой над клиентом и in-process override config.REQUEST_TIMEOUT, а НЕ правкой scraper.py.
  • Прокси — BACKFILL_PROXY_URL → PILOT_PROXY_URL → PROXY_URL. config.PROXY_URL
    переопределяется ТОЛЬКО в памяти этого процесса (плановый джоб видит свой None → DIRECT).
  • Upsert идёт через storage.upsert_cars → пишет CARS_COLUMNS, БЕЗ description_ru
    (кэш перевода не затирается — то же правило, что у скрейпера). В runs НЕ пишем.
  • user:pass@ вычищается из ВСЕХ логов и текста ошибок (_redact). Артефакты — в .gitignore.

ЧТО ДЕЛАЕТ:
  1) на старте эмпирически щупает потолок offset у списка и COVERAGE-DRIVEN нарезает запрос
     на срезы (range-бисекция Price→Year→ModifiedDate): лист принимается, ТОЛЬКО если
     пагинация реально отдала ≈Count уникальных; иначе (плато из-за дублей sort=ModifiedDate)
     срез до-бисектится дальше. Потолок offset — лишь предохранитель пагинации, НЕ порог
     листа. id со всех листьев объединяются и дедупаются (логика — чистая, юнит-тестируемая);
  2) per-car: detail + record(ДТП) + inspection, ключ vehicleId — как в проде;
  3) ретраи сетевых -1/таймаутов с backoff+jitter; страницы списка тоже ретраятся;
     исчерпавшие попытки id/срезы — в «добрать позже», не молча теряются;
  4) ЖЁСТКИЙ двухслойный таймаут на КАЖДЫЙ запрос (транспортный connect+total tuple И python-сторож
     wall-clock в make_net_get) — запрос НИКОГДА не висит вечно; stall-watchdog живости нарезки (нет
     НИ одного прогресса — завершённого запроса/нового id — за BACKFILL_STALL_TIMEOUT → громкий
     StallError с диагностикой); воркеры с авто-сбросом параллельности при росте бан-рейта;
  5) чекпоинт/возобновление (SQLite) — прерванный прогон продолжается, не с нуля;
  6) живые логи (готово/упало/бан-рейт/throughput/байты) + финальный backfill_results.json.

ЗАПУСК (со своей рабочей сети, V2Box off):
  .venv/bin/python3 backfill.py                       # полный прогон (резюмируемый)
  BACKFILL_VALIDATE_CARS=100 .venv/bin/python3 backfill.py # быстрый proxy/per-car тест без полной universe
  BACKFILL_MAX_CARS=3000 .venv/bin/python3 backfill.py # валидация на ~3k (реально в Postgres)
  BACKFILL_PRICE_MIN=1000 BACKFILL_PRICE_MAX=1500 \\
      BACKFILL_MAX_CARS=5000 .venv/bin/python3 backfill.py # один ценовой срез

ИЗВЕСТНЫЕ ОГРАНИЧЕНИЯ (осознанные):
  • record(ДТП)/inspection — грейсфул, как в проде: если суб-запрос не добрался даже после
    ретраев обёртки, поля остаются NULL, а машина считается done (на резюме не перезапрашивается).
    detail-уровень при этом полностью ретраится. Компромисс «как у боевого скрейпера».
  • BACKFILL_MAX_CARS на резюме берёт СЛЕДУЮЩУЮ партию новейших id (уже-done исключены), т.е.
    валидационный лимит шагает по инвентарю. Для повторяемой валидации одного среза используй
    BACKFILL_PRICE_MIN/MAX (или чистый чекпоинт). Он применяется ПОСЛЕ полной discovery;
    для быстрого bounded теста используй BACKFILL_VALIDATE_CARS.
"""
import hashlib
import json
import os
import queue
import random
import re
import signal
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import config      # импорт триггерит config._load_env() → .env в os.environ
import scraper     # фабрика клиента / parse_detail / fetch_accident / fetch_inspection / build_row / now_iso
import storage     # upsert_cars (Postgres, без description_ru) / init


# ───────────────────────────── конфиг-ручки ─────────────────────────────────
def _envint(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _envfloat(name, default):
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


BACKFILL_PROXY = (os.environ.get("BACKFILL_PROXY_URL")
                  or os.environ.get("PILOT_PROXY_URL")
                  or os.environ.get("PROXY_URL"))

WORKERS = _envint("BACKFILL_WORKERS", 8)            # стартовая параллельность (консервативно)
TIMEOUT = _envint("BACKFILL_TIMEOUT", 9)            # сек на запрос (короче продовых 25)
NET_RETRIES = _envint("BACKFILL_NET_RETRIES", 5)    # попыток на сетевую -1/таймаут
LIST_LIMIT = _envint("BACKFILL_LIST_LIMIT", 50)     # размер страницы выдачи
PROBE_PAGES = _envint("BACKFILL_PROBE_PAGES", 3)    # сколько страниц щупать ЗА потолком (детект «срез > потолка»)
LEAF_SLACK_PAGES = _envint("BACKFILL_LEAF_SLACK_PAGES", 1)  # extra pages beyond rounded Count
OFFSET_CEILING = _envint("BACKFILL_OFFSET_CEILING", 0)   # 0 = щупать вживую
OFFSET_PROBE_CAP = _envint("BACKFILL_OFFSET_PROBE_CAP", 20000)
MAX_CARS = _envint("BACKFILL_MAX_CARS", 0)          # 0 = весь инвентарь; иначе ограниченный прогон
VALIDATE_CARS = _envint("BACKFILL_VALIDATE_CARS", 0)  # быстрый bounded sample без полной universe
PREBISECT_COUNT = _envint("BACKFILL_PREBISECT_COUNT", 1000)  # split large slices before pagination
PRICE_MIN = _envint("BACKFILL_PRICE_MIN", 0)        # 만원; ограничить нарезку одним ценовым окном
PRICE_MAX = _envint("BACKFILL_PRICE_MAX", 0)        # 0 = верхняя граница по умолчанию
# потолок цены для бисекции (만원). 2_000_000 만원 = 20 млрд ₩ — выше любого авто на Encar;
# пустые диапазоны выше реального максимума отсекаются мгновенно (count=0). НЕ занижать —
# иначе дорогие машины посчитаются в Count, но не попадут ни в один срез (дыра покрытия).
PRICE_CAP = _envint("BACKFILL_PRICE_CAP", 2000000)
COVERAGE_TOL = _envfloat("BACKFILL_COVERAGE_TOL", 0.02)  # ГЛОБАЛЬНЫЙ порог полноты вселенной:
# нарезка идёт часами → допускаем недобор на churn (drift рынка за время обхода списка).
LEAF_COVERAGE_TOL = _envfloat("BACKFILL_LEAF_COVERAGE_TOL", 0.005)  # порог ПЕРЕЧИСЛИМОСТИ листа:
# один лист собирается за секунды → churn внутри него ничтожен, поэтому строго — иначе плато
# чуть ниже Count проскочит per-leaf, накопится по дизъюнктным листьям и обманет глобальный guard.
BAN_HIGH = _envfloat("BACKFILL_BAN_HIGH", 0.05)     # бан-рейт, выше которого режем параллельность
BAN_LOW = _envfloat("BACKFILL_BAN_LOW", 0.005)      # бан-рейт, ниже которого аккуратно поднимаем
BAN_WINDOW = _envint("BACKFILL_BAN_WINDOW", 200)    # последних запросов для оценки бан-рейта
# Троттл ТАКЖЕ по стойл-рейту (доля сетевых -1: таймаут/low-speed/коннект) — ловит ФЛАК ПУЛА прокси,
# который бан-рейт (только 403/429) пропускает. Диагностика показала: дохлые KR-узлы виснут как -1,
# бан=0%, а старый governor держал conc высоким → connect-timeout-шторм. Теперь режем и по обрывам.
STALL_RATE_HIGH = _envfloat("BACKFILL_STALL_RATE_HIGH", 0.30)  # доля -1 в окне, выше которой режем conc
STALL_RATE_LOW = _envfloat("BACKFILL_STALL_RATE_LOW", 0.05)    # ниже которой (и бан низкий) поднимаем conc
MONITOR_SEC = _envfloat("BACKFILL_MONITOR_SEC", 10.0)
RETRY_PASSES = _envint("BACKFILL_RETRY_PASSES", 1)  # доп. проходов по упавшим id
MAX_SLICES = _envint("BACKFILL_MAX_SLICES", 200000)  # предохранитель от взрыва рекурсии
RESLICE = os.environ.get("BACKFILL_RESLICE", "").strip().lower() in ("1", "true", "yes", "on")
# ДИАГНОСТИКА нарезки (BACKFILL_DEBUG_URLS=1): печатать ПОЛНЫЙ encar-URL каждого list-запроса +
# статус/байты/время/тело[:200] (HTTP-уровень) и Count/SearchResults/сколько id извлечено (парсинг),
# чтобы глазами сравнить запрос backfill с рабочим ручным. Прод-поведение НЕ меняется — только доп.
# строки лога под флагом (с флагом off — байт-в-байт прежняя логика).
DEBUG_URLS = os.environ.get("BACKFILL_DEBUG_URLS", "").strip().lower() in ("1", "true", "yes", "on")

# ── Таймауты HTTP (жёсткие — запрос НИКОГДА не висит вечно) ───────────────────
# КОРЕНЬ «вечного висяка»: для нестримового запроса curl_cffi ставит из скаляра только
# CURLOPT_TIMEOUT_MS (total), но НЕ CONNECTTIMEOUT_MS; а на флакающем residential-прокси даже
# total-таймаут libcurl иногда не срабатывает (фаза резолва/коннекта под NOSIGNAL, сборка без
# c-ares). Поэтому таймаут в ДВА слоя, оба — на стороне backfill, без правки scraper.py:
#   1) транспорт: config.REQUEST_TIMEOUT = (connect, read)-tuple. Для curl_cffi (дефолтный клиент)
#      это ЖЁСТКИЙ libcurl-total: CONNECTTIMEOUT_MS=connect, TIMEOUT_MS=connect+read. Для requests-
#      фолбэка tuple — это (connect, read) urllib3, где read = таймаут МЕЖДУ порциями (сбрасывается
#      на каждый принятый байт), НЕ жёсткий total; для urllib скаляр — per-socket-op. Т.е. жёсткий
#      total на транспортном слое гарантирован только для curl_cffi.
#   2) python-сторож (_call_with_deadline в make_net_get): wall-clock дедлайн, ГАРАНТИРУЮЩИЙ возврат
#      управления для ЛЮБОГО клиента, даже если транспорт/libcurl завис. Дедлайн строится так, чтобы
#      слой-1 (где он жёсткий) срабатывал ПЕРВЫМ, а сторож был backstop (см. _libcurl_total).
HTTP_TIMEOUT = _envfloat("BACKFILL_HTTP_TIMEOUT", float(TIMEOUT))        # total wall-clock на ОДИН запрос
CONNECT_TIMEOUT = _envfloat("BACKFILL_CONNECT_TIMEOUT", min(5.0, float(TIMEOUT)))  # cap фазы коннекта
WATCHDOG_GRACE = _envfloat("BACKFILL_WATCHDOG_GRACE", 5.0)               # запас python-сторожа сверх total
STALL_TIMEOUT = _envfloat("BACKFILL_STALL_TIMEOUT", 120.0)              # сек без ЗАВЕРШЕНИЯ запроса → loud-fail
PROGRESS_SEC = _envfloat("BACKFILL_PROGRESS_SEC", 15.0)                 # период живых логов нарезки
# сколько брошенных (зависших после дедлайна) HTTP-потоков допускаем ОДНОВРЕМЕННО до громкого фейла.
# libcurl без c-ares виснет в getaddrinfo и может не отдать управление минутами → брошенные потоки
# копятся; превышение = прокси/сеть мертвы → HungProxyError (не молчаливая утечка потоков/сокетов).
MAX_HUNG_THREADS = _envint("BACKFILL_MAX_HUNG_THREADS", 24)
# во сколько раз сверх STALL_TIMEOUT держим стоп до ПРИНУДИТЕЛЬНОГО выхода, если кооперативный
# StallError не размотал главный поток (главный поток реально завис мимо дедлайна). Армится в main().
STALL_HARD_FACTOR = _envfloat("BACKFILL_STALL_HARD_FACTOR", 2.0)

# ── Low-speed abort: БЫСТРЫЙ обрыв ЗАВИСШЕГО тела ВНУТРИ HTTP_TIMEOUT (не замена total) ────────────
# КОРЕНЬ оставшегося висяка (доказан эмпирически): даже с жёстким total-таймаутом флакающий
# residential-прокси отдаёт ЧАСТЬ тела (напр. 3805 байт), а потом замолкает — соединение «застряло»
# (stalled), и запрос ждёт ВЕСЬ HTTP_TIMEOUT, хотя прогресса давно нет. libcurl умеет рвать такое сам:
# CURLOPT_LOW_SPEED_LIMIT + CURLOPT_LOW_SPEED_TIME — если скорость передачи ниже LIMIT байт/с дольше
# TIME секунд, transfer обрывается с CURLE_OPERATION_TIMEDOUT(28) — ТЕМ ЖЕ кодом, что и обычный
# total-таймаут → уходит в ТУ ЖЕ ограниченную ретрай-логику обёртки (make_net_get), а РЕТРАЙ берёт
# СВЕЖУЮ Session (модульный cffi.get) = новый коннект/выходной узел residential (см. make_curl_get).
# Это ДОПОЛНИТЕЛЬНЫЙ обрыв ВНУТРИ HTTP_TIMEOUT, не замена: транспортный total остаётся верхней границей.
#
# ТАЙМИНГ (замерено на локальном «зависающем» сервере, curl_cffi 0.15.0): libcurl усредняет скорость
# по окну ≈6с поверх НАЧАЛЬНОГО всплеска тела, поэтому реальный обрыв ≈ 6с + LOW_SPEED_TIME для
# «частичное-тело-затем-тишина» (3805B → ~8с при TIME=2); для «тишина сразу после хедеров» (0B) ≈
# LOW_SPEED_TIME (~1с при TIME=1). Дефолт TIME=2 → обрыв ~8с, СТРОГО внутри дефолтного HTTP_TIMEOUT=9с.
# ВАЖНО: при TIME≥3 обрыв частичного тела ≥9с и total сработал бы ПЕРВЫМ — low-speed не был бы виден;
# поэтому дефолт держим маленьким. Поднимаешь HTTP_TIMEOUT (как в 30с-пробе) — можно поднять и TIME.
# LIMIT=100 байт/с заведомо ниже здоровых ~2000–5800 байт/с (8789B за 1.5–4с, эмпирика) → медленный-но-
# живой ответ НЕ рвётся ложно. Любой из LIMIT/TIME ≤ 0 ⇒ детектор выключен (фолбэк на чистый total).
LOW_SPEED_LIMIT = _envint("BACKFILL_LOW_SPEED_LIMIT", 100)   # байт/с: ниже на LOW_SPEED_TIME → обрыв
LOW_SPEED_TIME = _envint("BACKFILL_LOW_SPEED_TIME", 2)       # сек ниже LIMIT → обрыв (внутри HTTP_TIMEOUT)


def _read_budget():
    """read-бюджет = остаток total после connect (мин. 0.5с — чтобы не выродиться в ноль при
    CONNECT_TIMEOUT≈HTTP_TIMEOUT)."""
    return max(0.5, HTTP_TIMEOUT - CONNECT_TIMEOUT)


def _libcurl_total():
    """Жёсткий total-таймаут, который curl_cffi выставит из (connect, read)-tuple
    (utils.py: TIMEOUT_MS=(connect+read)*1000). Python-дедлайн строится СВЕРХУ этого, чтобы
    транспортный таймаут срабатывал первым, а сторож оставался backstop."""
    return CONNECT_TIMEOUT + _read_budget()


def _curl_timeout(client_name):
    """Значение для config.REQUEST_TIMEOUT под выбранный клиент. curl_cffi/requests понимают
    (connect, read)-tuple (для curl_cffi это жёсткий libcurl-total; для requests — urllib3 read
    между порциями). urllib понимает только скаляр — ему отдаём суммарный total."""
    if client_name == "urllib":
        return _libcurl_total()
    return (CONNECT_TIMEOUT, _read_budget())


_HERE = os.path.dirname(os.path.abspath(__file__))
CHECKPOINT_PATH = os.environ.get("BACKFILL_CHECKPOINT") or os.path.join(_HERE, "backfill_checkpoint.db")
RESULTS_PATH = os.environ.get("BACKFILL_RESULTS") or os.path.join(_HERE, "backfill_results.json")
SQLITE_PATH = os.environ.get("BACKFILL_SQLITE_PATH")
# эндпоинт выдачи. По умолчанию — как у прода/пилота (premium). RECON: у general Count «почти
# тот же»; если general перечисляет больше (premium = рекламно-приоритетная), переключись на него
# для ПОЛНОГО парка: BACKFILL_LIST_URL=https://api.encar.com/search/car/list/general. Старт сверяет Count.
LIST_ENDPOINT = os.environ.get("BACKFILL_LIST_URL") or config.LIST_URL
# Bump whenever query construction, slicing dimensions, or leaf acceptance semantics change.
UNIVERSE_ALGORITHM_VERSION = 3


# ───────────────────────────── логирование ──────────────────────────────────
# userinfo до ПОСЛЕДНЕГО '@' перед хостом — чтобы пароль с литералом '@' маскировался целиком
_SECRET_RE = re.compile(r"//[^/\s]*@")
# второе правило — на случай userinfo БЕЗ схемы '//' (так печатают requests/urllib3)
_SECRET_RE2 = re.compile(r"[\w.\-%+]+:[^\s/@]+@")
_log_lock = threading.Lock()


class ProxyClientRequired(RuntimeError):
    """The backfill must never fall back to a direct-capable HTTP client."""


def _validate_proxy_url(proxy_url):
    """Accept only an authenticated HTTP(S) proxy URL without ever logging its value."""
    try:
        parsed = urlparse(proxy_url or "")
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise ProxyClientRequired("proxy URL некорректен; прямое соединение запрещено") from exc
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or not port
            or parsed.username is None or parsed.password is None):
        raise ProxyClientRequired(
            "нужен полный authenticated http(s) proxy URL; прямое соединение запрещено")


def _make_fail_closed_client(factory=None):
    """Return only the curl_cffi proxy client; reject every fallback before storage/network work."""
    client_name, base_get = (factory or scraper._make_client)()
    if client_name != "curl_cffi":
        raise ProxyClientRequired(
            f"curl_cffi обязателен для proxy-only режима (получен {client_name!r}); "
            "requests/urllib fallback запрещён")
    return client_name, base_get


def _configure_sqlite_path():
    """Apply the runner-only SQLite path while leaving the demo's default DB path untouched."""
    if storage.backend_name() != "sqlite" or not SQLITE_PATH:
        return
    if not os.path.isabs(SQLITE_PATH):
        raise ValueError("BACKFILL_SQLITE_PATH должен быть абсолютным")
    config.DB_PATH = SQLITE_PATH


def _proxy_secrets():
    """Литеральные user/pass из прокси — для гарантированной маскировки в любом тексте."""
    try:
        u = urlparse(BACKFILL_PROXY or "")
        return [v for v in (u.username, u.password) if v]
    except (ValueError, TypeError):
        return []


_PROXY_SECRETS = _proxy_secrets()


def _redact(s):
    """Вырезаем userinfo (user:pass@) из логов/ошибок — чтобы кред прокси не утёк.
    Три уровня: схемная форма //user:pass@, бессхемная user:pass@, и точная замена
    литеральных user/pass прокси (на случай любой нестандартной обёртки текста).
    Покрывает и postgresql://user:pass@host (config.POSTGRES_URL) через схемное правило."""
    s = _SECRET_RE.sub("//***:***@", str(s))
    s = _SECRET_RE2.sub("***:***@", s)
    for sec in _PROXY_SECRETS:
        if sec:
            s = s.replace(sec, "***")
    return s


def _redact_url(s):
    """ЛЁГКАЯ маскировка для debug-печати encar-URL/тела: ТОЛЬКО userinfo-паттерн (//user:pass@ и
    user:pass@), БЕЗ замены литеральных кред-подстрок. Полный _redact (через log()) заменяет литералы
    user/pass ВЕЗДЕ — короткий юзернейм/пароль или случайно совпавшая подстрока изуродовали бы сам
    encar-URL/JSON (а его требуется видеть ЦЕЛИКОМ). encar-URL/тело прокси-кред НЕ содержат (encar их
    не знает), поэтому паттерн-маскировки достаточно и для безопасности, и для читаемости."""
    s = _SECRET_RE.sub("//***:***@", str(s))
    s = _SECRET_RE2.sub("***:***@", s)
    return s


def log(msg):
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {_redact(msg)}"
    with _log_lock:
        print(line, flush=True)


def _dbg(msg):
    """Debug-печать list-запросов (только при BACKFILL_DEBUG_URLS=1). Идёт МИМО полного _redact из log()
    (он бы изуродовал URL литеральной заменой кред) — применяем лишь _redact_url (userinfo-паттерн), так
    encar-URL/тело видны ЦЕЛИКОМ. Кто кладёт в msg текст ОШИБКИ (там могут быть креды) — заранее
    прогоняет его через полный _redact(); _redact_url на уже-замаскированном — no-op."""
    if not DEBUG_URLS:
        return
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {_redact_url(msg)}"
    with _log_lock:
        print(line, flush=True)


# ───────────────────────── учёт запросов (thread-safe) ──────────────────────
class Stats:
    """Счётчик статусов/байтов на КАЖДЫЙ HTTP-запрос (вкл. ретраи). Потокобезопасен.
    Держит скользящее окно последних кодов для живой оценки бан-рейта."""

    def __init__(self, window=BAN_WINDOW):
        self._lock = threading.Lock()
        self.codes = {}
        self.requests = 0
        self.bytes = 0
        self._recent = []          # кольцевой буфер последних кодов
        self._cap = max(1, window)

    def record(self, code, nbytes):
        with self._lock:
            self.requests += 1
            self.codes[code] = self.codes.get(code, 0) + 1
            self.bytes += int(nbytes or 0)
            self._recent.append(code)
            if len(self._recent) > self._cap:
                del self._recent[: len(self._recent) - self._cap]

    def recent_ban_rate(self):
        """Доля 403/429 среди ЗАВЕРШЁННЫХ запросов окна (сетевые -1 в знаменатель не идут —
        иначе флак прокси (9–44% -1) размывал бы сигнал и троттл недо-срабатывал бы)."""
        with self._lock:
            done = [c for c in self._recent if c != -1]
            if not done:
                return 0.0
            bans = sum(1 for c in done if c in (403, 429))
            return bans / len(done)

    def recent_stall_rate(self):
        """Доля сетевых обрывов (-1: таймаут/low-speed/коннект) среди ВСЕХ запросов окна. В отличие
        от recent_ban_rate (только 403/429 среди завершённых), ловит флак ПУЛА прокси — дохлые выходные
        узлы виснут как -1, бан-рейт при этом 0%. Сигнал для троттла: пул виснет → режем параллельность
        (иначе на дохлом пуле держали бы conc высоким и плодили connect-timeout-шторм)."""
        with self._lock:
            if not self._recent:
                return 0.0
            stalls = sum(1 for c in self._recent if c == -1)
            return stalls / len(self._recent)

    def snapshot(self):
        with self._lock:
            return dict(self.codes), self.requests, self.bytes


# ─────────────────── HTTP-клиент с ретраем сетевых -1 ────────────────────────
def _backoff(attempt, base=1.0, cap=20.0):
    """Экспонента с полным джиттером: random(0, min(cap, base*2^(attempt-1)))."""
    ceil = min(cap, base * (2 ** max(0, attempt - 1)))
    return random.uniform(0.0, ceil)


class _CallTimeout(Exception):
    """Python-сторож: base_get не вернулся за wall-clock дедлайн (libcurl не уважил свой таймаут).
    Подкласс Exception → попадает в ту же ветку ретрая, что и сетевая -1 (см. wrapped)."""


class HungProxyError(Exception):
    """Накопилось > BACKFILL_MAX_HUNG_THREADS брошенных HTTP-потоков (libcurl не отдаёт управление
    даже после дедлайна — типично getaddrinfo без c-ares). Прокси/сеть мертвы → ТЕРМИНАЛЬНО: не
    ретраим, прерываем ГРОМКО (иначе потоки/сокеты текли бы неограниченно на 222k-прогоне)."""


# Глобальный учёт БРОШЕННЫХ (живых после дедлайна) HTTP-потоков. Брошенный поток инкрементит счётчик
# в момент отказа от ожидания и декрементит, когда libcurl наконец вернёт управление и поток отживёт.
_hung_lock = threading.Lock()
_hung_count = 0

# СТИКИ-флаг «прокси/сеть мертвы»: взводится, когда брошенных потоков стало > MAX_HUNG_THREADS.
# КРИТИЧНО: HungProxyError из _call_with_deadline проглатывается scraper.fetch (его `except Exception`
# → HttpFail), поэтому одного raise НЕДОСТАТОЧНО для терминального стопа. Этот флаг проверяется в
# БЕЗОПАСНЫХ точках ВНЕ scraper.fetch (make_list_io count/collect, run_pool worker) и поднимает
# HungProxyError там, где её уже никто не глушит → детерминированный громкий стоп + ограниченная утечка.
_PROXY_DEAD = threading.Event()


def _hung_adjust(delta):
    global _hung_count
    with _hung_lock:
        _hung_count = max(0, _hung_count + delta)
        return _hung_count


def hung_thread_count():
    with _hung_lock:
        return _hung_count


def proxy_dead():
    return _PROXY_DEAD.is_set()


def _assert_proxy_alive():
    """Громкий терминальный бросок, если взведён стики-флаг «прокси мёртв». Зовётся в точках ВНЕ
    scraper.fetch (которая иначе проглотила бы HungProxyError в HttpFail)."""
    if _PROXY_DEAD.is_set():
        raise HungProxyError(
            f"прокси/сеть мертвы (>{MAX_HUNG_THREADS} зависших HTTP-потоков) — прерываю ГРОМКО")


def _call_with_deadline(fn, args, deadline):
    """Гонит fn(*args) в daemon-потоке и ГАРАНТИРОВАННО возвращает управление за ≤deadline+epsilon —
    независимо от состояния fn/libcurl. Механизм: join СТРОГО с конечным таймаутом; если поток после
    join всё ещё жив (libcurl завис в DNS/recv) — НЕ ждём дальше, а немедленно бросаем _CallTimeout и
    возвращаем управление. Зависший поток — daemon: бросаем его (отживёт, когда libcurl наконец отдаст,
    или умрёт с процессом), он НЕ держит главный поток и НЕ держит выход процесса.

    Вернулся вовремя → результат / проброс ЕГО исключения (тип сохранён). Не вошёл в дедлайн →
    _CallTimeout; брошенные потоки считаются, и при превышении MAX_HUNG_THREADS → HungProxyError
    (терминально, громко) — чтобы зависшие потоки/сокеты не текли бесконечно."""
    box = {}
    box_lock = threading.Lock()

    def run():
        try:
            box["ok"] = fn(*args)
        except BaseException as e:  # noqa: BLE001 — донесём ЛЮБОЕ (вкл. сетевые) в вызывающий поток
            box["err"] = e
        finally:
            with box_lock:
                box["exited"] = True
                abandoned = box.get("abandoned", False)
            if abandoned:
                _hung_adjust(-1)    # брошенный поток наконец отжил → освобождаем слот

    th = threading.Thread(target=run, name="http-call", daemon=True)
    th.start()
    th.join(deadline)               # ОБЯЗАТЕЛЬНО конечный таймаут — не бесконечный join
    with box_lock:
        if not box.get("exited") and th.is_alive():
            box["abandoned"] = True          # поток реально завис → бросаем, не ждём
            hung = _hung_adjust(+1)
            timed_out = True
        else:
            timed_out = False                # успел завершиться (в т.ч. гонка на самой границе) → отдаём результат
            hung = 0
    if timed_out:
        if hung > MAX_HUNG_THREADS:
            _PROXY_DEAD.set()    # стики: _assert_proxy_alive поднимет это ВНЕ scraper.fetch (терминально)
            raise HungProxyError(
                f"брошено {hung} зависших HTTP-потоков (>{MAX_HUNG_THREADS}) — libcurl/прокси не "
                f"отдаёт управление даже после дедлайна; прерываю ГРОМКО")
        raise _CallTimeout(f"HTTP-запрос не вернулся за {deadline:.1f}s (жёсткий wall-clock дедлайн)")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


class RequestMonitor:
    """Потокобезопасный учёт ЗАВЕРШЕНИЙ запросов и in-flight — источник истины для НЕЗАВИСИМОГО
    (от heartbeat страниц) критерия StallWatchdog «ни один запрос не ЗАВЕРШИЛСЯ за timeout».

    ЗАВЕРШЕНИЕ = base_get вернул управление (значением ИЛИ реальным исключением — сеть отозвалась).
    ТАЙМАУТ (брошенный зависший поток) завершением НЕ считается — именно состояние «ушёл в запрос и
    не вернулся» ловит сторож. Здоровый большой лист завершает запросы регулярно (<deadline каждый),
    поэтому критерий его НЕ ложно-фейлит; зависший прокси не завершает НИ одного → сторож взводится.
    monotonic инъектируется (тесты — фейковые часы)."""

    def __init__(self, monotonic=time.monotonic):
        self._mono = monotonic
        self._lock = threading.Lock()
        self._last_completion = monotonic()
        self._inflight = {}        # token -> (start_mono, label) — для диагностики «сколько висит запрос»
        self._seq = 0
        self.completions = 0
        self.timeouts = 0

    def start(self, label=""):
        with self._lock:
            self._seq += 1
            tok = self._seq
            self._inflight[tok] = (self._mono(), label)
            return tok

    def finish(self, tok, timed_out):
        with self._lock:
            self._inflight.pop(tok, None)
            if timed_out:
                self.timeouts += 1
            else:
                self._last_completion = self._mono()
                self.completions += 1

    def seconds_since_completion(self):
        with self._lock:
            return self._mono() - self._last_completion

    def oldest_inflight(self):
        """(возраст_сек, label) самого старого незавершённого запроса или None (для диагностики)."""
        with self._lock:
            if not self._inflight:
                return None
            tok = min(self._inflight, key=lambda k: self._inflight[k][0])
            start, label = self._inflight[tok]
            return (self._mono() - start, label)


# ── агрегатный счётчик low-speed-обрывов (для прогресс-лога нарезки и финального отчёта) ──────────
# чтобы на прогоне БЫЛО ВИДНО количественно, что детектор зависшего тела реально срабатывает и режет
# время (а не просто настроен). Инкрементится в make_net_get при обрыве вида low-speed-abort.
_lowspeed_lock = threading.Lock()
_lowspeed_aborts = 0


def _note_lowspeed():
    global _lowspeed_aborts
    with _lowspeed_lock:
        _lowspeed_aborts += 1


def lowspeed_aborts():
    with _lowspeed_lock:
        return _lowspeed_aborts


def _describe_neterr(e):
    """Для ЛОГА: (вид_обрыва, сколько_байт_успело_прийти|None). Вид ∈ low-speed-abort / timeout /
    connect-fail / dns-fail / сетевая. Низкоуровневое знание curl_cffi (e.code, e.response.download_size)
    изолировано ЗДЕСЬ; не-curl исключения мягко деградируют в «сетевая» с nbytes=None. КЛЮЧ: low-speed-
    обрыв и обычный total-таймаут оба = CURLE_OPERATION_TIMEDOUT(28) → различаем по тексту libcurl
    («too slow» только у low-speed). Только для лога — не управляет потоком, поэтому substring безопасен."""
    msg = str(e)
    low = msg.lower()
    code = getattr(e, "code", None)
    resp = getattr(e, "response", None)
    nbytes = getattr(resp, "download_size", None)
    if nbytes is None:
        body = getattr(resp, "content", None)
        nbytes = len(body) if body else None
    if "too slow" in low:
        kind = "low-speed-abort"
    elif code == 28 or "timed out" in low or "timeout" in low:
        kind = "timeout"
    elif "resolve" in low:
        kind = "dns-fail"
    elif "connect" in low:
        kind = "connect-fail"
    else:
        kind = "сетевая"
    return kind, nbytes


def _low_speed_opts():
    """curl_options-словарь {LOW_SPEED_LIMIT, LOW_SPEED_TIME} для libcurl. Пусто, если выключено env
    (любой из LIMIT/TIME ≤ 0) или curl_cffi недоступен (фолбэк requests/urllib — опции неприменимы)."""
    if LOW_SPEED_LIMIT <= 0 or LOW_SPEED_TIME <= 0:
        return {}
    try:
        from curl_cffi.const import CurlOpt
    except Exception:  # noqa: BLE001 — нет curl_cffi → без low-speed-опций (бьёт python-сторож)
        return {}
    return {CurlOpt.LOW_SPEED_LIMIT: LOW_SPEED_LIMIT, CurlOpt.LOW_SPEED_TIME: LOW_SPEED_TIME}


def make_curl_get(proxies, opts=None):
    """curl_cffi get(url, headers) -> (status_code, text) с LOW_SPEED-обрывом ЗАВИСШЕГО тела.

    Зеркалит curl_cffi-ветку scraper._make_client() (тот же impersonate/HEADERS/timeout/proxies), но
    добавляет curl_options с LOW_SPEED_LIMIT/TIME. Два инварианта, на которых держится фикс:
      • МОДУЛЬНЫЙ cffi.get → СВЕЖАЯ Session (новый libcurl-хэндл/коннект) на КАЖДЫЙ вызов, в т.ч. на
        РЕТРАЙ: для residential критично, чтобы ретрай НЕ залипал на мёртвом коннекте, а попадал на
        другой выходной узел (здоровый узел отдаёт за 1.5–4с — эмпирика). НЕ держим Session между вызовами.
      • тело — из ДЕФОЛТНОГО буфера (r.text), content_callback НЕ используем: он заменил бы WRITEFUNCTION
        и обнулил r.text (критичный JSON-путь). Байты для лога берём из e.response.download_size при обрыве.
    timeout читается из config.REQUEST_TIMEOUT в момент запроса (слой-1 total остаётся верхней границей)."""
    from curl_cffi import requests as cffi
    _opts = _low_speed_opts() if opts is None else opts

    def get(url, headers=None):
        kw = dict(headers=headers or config.HEADERS, impersonate=config.IMPERSONATE,
                  timeout=config.REQUEST_TIMEOUT, proxies=proxies)
        if _opts:
            kw["curl_options"] = _opts
        r = cffi.get(url, **kw)
        return r.status_code, r.text
    return get


def _build_base_get(client_name, fallback_get):
    """base_get с low-speed-обрывом зависшего тела для curl_cffi; для requests/urllib — fallback_get
    как есть (CURLOPT_LOW_SPEED_* — опции libcurl, к ним неприменимы; их зависания бьёт python-сторож
    make_net_get). Если low-speed выключен env или curl_cffi внезапно недоступен — деградируем на fallback."""
    if client_name != "curl_cffi" or not _low_speed_opts():
        return fallback_get
    proxies = ({"http": config.PROXY_URL, "https": config.PROXY_URL}
               if config.PROXY_URL else None)
    try:
        return make_curl_get(proxies)
    except Exception as e:  # noqa: BLE001 — curl_cffi внезапно недоступен → fallback (сторож активен)
        log(f"low-speed недоступен ({_redact(e)}) — base_get без low-speed (python-сторож активен)")
        return fallback_get


def make_net_get(base_get, stats, max_attempts=NET_RETRIES, sleeper=time.sleep, call_timeout=None,
                 monitor=None):
    """Обёртка над get_fn скрейпера: считает каждый запрос И РЕТРАИТ сетевые ошибки/таймауты.

    КАЖДЫЙ вызов base_get идёт через _call_with_deadline с wall-clock дедлайном — это второй слой
    таймаута поверх транспортного: даже если libcurl/сокет завис на флакающем прокси, обёртка
    ГАРАНТИРОВАННО вернёт управление и уйдёт в ретрай. Дедлайн = _libcurl_total() + max(WATCHDOG_GRACE,
    1.0): СТРОГО больше транспортного total при любом конфиге, чтобы libcurl срабатывал первым
    (чистая ошибка → быстрый ретрай), а сторож был backstop (без преждевременного брошенного потока).

    Каждый таймаут/сетевой провал ЛОГируется видимой строкой (вид обрыва — low-speed-abort/timeout/
    connect-fail/dns-fail/сетевая, redacted URL, попытка, сколько байт успело прийти, сколько ждали) —
    флак прокси виден количественно, а не молча; low-speed-обрывы ещё и считаются агрегатно
    (lowspeed_aborts). monitor (опц.) получает start/finish каждого вызова: завершения питают
    НЕЗАВИСИМЫЙ stall-критерий «запрос не вернулся за timeout». low-speed-обрыв base_get'а — обычное
    исключение (CURLE_OPERATION_TIMEDOUT), поэтому идёт В ТУ ЖЕ ветку ретрая, что и сетевая -1.

    Коды 403/429/503 НЕ ретраим тут — это делает scraper.fetch (его backoff), а мы лишь фиксируем
    код. На сетевое исключение/таймаут — backoff+jitter и повтор; после max_attempts пробрасываем
    (scraper.fetch превратит в last_code=-1 → HttpFail; молчаливой потери id нет). HungProxyError —
    терминально, НЕ ретраим (прокси мёртв)."""
    deadline = call_timeout if call_timeout is not None else (_libcurl_total() + max(WATCHDOG_GRACE, 1.0))

    def wrapped(url, headers=None):
        attempt = 0
        while True:
            tok = monitor.start(url) if monitor else None
            t0 = time.monotonic()
            try:
                code, text = _call_with_deadline(base_get, (url, headers), deadline)
            except HungProxyError:
                if monitor:
                    monitor.finish(tok, timed_out=True)
                raise                               # терминально: прокси/сеть мертвы, не ретраим
            except _CallTimeout:
                if monitor:
                    monitor.finish(tok, timed_out=True)   # брошенный поток ≠ завершение (питает stall)
                stats.record(-1, 0)
                attempt += 1
                el = time.monotonic() - t0
                log(f"  ↳ таймаут {_redact(url)[:90]} попытка {attempt}/{max_attempts} "
                    f"ждали {el:.1f}s (брошен зависший запрос)")
                _dbg(f"  [HTTP-FAIL] таймаут(брошен поток) {url} попытка {attempt}/{max_attempts} ждали {el:.1f}s")
                if attempt >= max_attempts:
                    raise
                sleeper(_backoff(attempt))
                continue
            except Exception as e:  # noqa: BLE001 — реальная сетевая ошибка/обрыв base_get (вернул управление)
                if monitor:
                    monitor.finish(tok, timed_out=False)  # вернулся (ошибкой) = завершение
                stats.record(-1, 0)
                attempt += 1
                kind, nbytes = _describe_neterr(e)        # low-speed-abort / timeout / connect-fail / …
                if kind == "low-speed-abort":
                    _note_lowspeed()                      # агрегат для прогресс-лога/отчёта (флак виден)
                got = f" получено {nbytes}B" if nbytes else ""
                el = time.monotonic() - t0
                log(f"  ↳ {kind} {_redact(str(e))[:90]} попытка {attempt}/{max_attempts}{got} за {el:.1f}s")
                _dbg(f"  [HTTP-FAIL] {kind} {url}{got} попытка {attempt}/{max_attempts} за {el:.1f}s "
                     f"ошибка={_redact(str(e))[:200]}")
                if attempt >= max_attempts:
                    raise
                sleeper(_backoff(attempt))
                continue
            if monitor:
                monitor.finish(tok, timed_out=False)
            nbytes = len(text.encode("utf-8")) if isinstance(text, str) else 0
            stats.record(code, nbytes)
            _dbg(f"  [HTTP] {url} → {code} {nbytes}B за {time.monotonic() - t0:.2f}s "
                 f"тело[:200]={(text or '')[:200]!r}")
            return code, text
    return wrapped


# ───────────────────────── SmartSearch DSL (срезы) ──────────────────────────
# filters: {field: ("range", lo, hi)} — числовые окна для нарезки. Базовые предикаты
# (Hidden.N / CarType.A) — всегда. ФОРМАТ range-предиката проверяется/донастраивается
# на ПЕРВОМ реальном прогоне (RECON подтвердил только равенство; диапазон — наиболее
# вероятная форма Encar). Логика обхода от формата не зависит и покрыта юнит-тестами (test_backfill.py).
def build_q(filters):
    preds = ["Hidden.N", "CarType.A"]
    for field, spec in sorted((filters or {}).items()):
        if spec and spec[0] == "range":
            preds.append(f"{field}.range({spec[1]}..{spec[2]})")
        elif spec and spec[0] == "eq":
            preds.append(f"{field}.{spec[1]}")
    return "(And." + "._.".join(preds) + ".)"


def _list_url_q(q, offset, limit, endpoint=None):
    sr = f"|{config.SORT_KEY}|{offset}|{limit}"
    return f"{endpoint or LIST_ENDPOINT}?count=true&q={quote(q)}&sr={quote(sr)}"


def _list_url(filters, offset, limit):
    return _list_url_q(build_q(filters), offset, limit)


# ───────────────────────── обход инвентаря (ЧИСТАЯ логика) ───────────────────
class SliceError(Exception):
    """Фасет, похоже, игнорируется API (нарезка не уменьшает Count) — нужно поправить build_q."""


class NeedMoreDimensions(Exception):
    """Лист не добирает Count (плато пагинации), а измерения для дальнейшей нарезки кончились."""


class StopSlicing(Exception):
    """Запрошена мягкая остановка (сигнал) во время нарезки — сохранить частичное и выйти."""


class GoneError(Exception):
    """Объявление удалено (404/410) — терминально, ретраить бессмысленно."""


class StallError(Exception):
    """Нарезка зависла (НИ одного завершённого запроса/нового id за BACKFILL_STALL_TIMEOUT) — фейлим
    ГРОМКО (висяк виден за секунды, а не за 30 минут). НЕ глушится в build_universe."""


class StallWatchdog:
    """Сторож ЖИВОСТИ нарезки с ДВУМЯ независимыми критериями (взводится по ИЛИ):

      A) heartbeat/прогресс: нет успешной страницы (touch()) или нового id (update(grew=True)) за
         `timeout` — ловит «прокси отвечает, но прогресса нет» (баны/пустые ответы);
      B) completion (НЕЗАВИСИМЫЙ от A): нет НИ ОДНОГО ЗАВЕРШЁННОГО запроса за `timeout`
         (completion_source — RequestMonitor.seconds_since_completion). Ловит ИМЕННО «поток ушёл в
         запрос и не вернулся» — тот висяк, что heartbeat пропускал бы (главный поток стоит в join,
         новых страниц нет, но это не «медленный лист»). КЛЮЧ: здоровый большой лист завершает
         запросы регулярно (<deadline каждый) → B не ложно-фейлит; зависший прокси не завершает
         ни одного → B взводится.

    КООПЕРАТИВНЫЙ raise: discover_universe/make_list_io зовут raise_if_tripped() в безопасных точках
    (вход bisect/descend/после try_leaf И на каждой странице через check) → StallError улетает наружу
    = громкий стоп. Демон-поток следит и громко логирует. Если задан `panic` (армится в main()) и
    кооперативный raise не размотал главный поток за hard_factor×timeout (главный реально завис мимо
    дедлайна) — демон вызывает panic() = ПРИНУДИТЕЛЬНЫЙ выход (последний backstop). Без panic (тесты)
    демон только логирует и не трогает процесс. monotonic инъектируется (тесты — фейковые часы)."""

    def __init__(self, timeout, monotonic=time.monotonic, completion_source=None,
                 inflight_source=None, panic=None, hard_factor=STALL_HARD_FACTOR):
        self._timeout = float(timeout)
        self._mono = monotonic
        self._completion_source = completion_source   # () -> сек с последнего ЗАВЕРШЕНИЯ запроса
        self._inflight_source = inflight_source       # () -> (возраст, label) | None (диагностика)
        self._panic = panic                           # (diag) -> ничего; ПРИНУДИТЕЛЬНЫЙ выход (только main)
        self._hard_factor = max(1.0, float(hard_factor))
        self._lock = threading.Lock()
        self._last = monotonic()
        self._state = {}          # последняя известная позиция нарезки (для диагностики)
        self._tripped = False
        self._tripped_at = None
        self._diag = None
        self._stop = threading.Event()
        self._thread = None

    def touch(self):
        """Сброс heartbeat-таймера (критерий A) на успешном count/page. Зовётся из make_list_io."""
        with self._lock:
            self._last = self._mono()

    def update(self, state, grew):
        """state — снапшот среза (диагностика); grew=True ⇒ новые id ⇒ сбрасываем heartbeat (A)."""
        with self._lock:
            self._state = state or {}
            if grew:
                self._last = self._mono()

    def _stall_seconds_locked(self):
        """Макс. из «сек без heartbeat» (A) и «сек без завершения запроса» (B). Держим под self._lock."""
        a = self._mono() - self._last
        b = self._completion_source() if self._completion_source else 0.0
        return max(a, b), a, b

    def _format(self):
        s = self._state or {}
        q = build_q(s.get("filters") or {})
        infl = self._inflight_source() if self._inflight_source else None
        infl_txt = f" висит_запрос={infl[0]:.0f}s" if infl else ""
        return (f"нарезка зависла: НИ одного завершённого запроса/нового id за {self._timeout:.0f}s.{infl_txt} "
                f"срез={q} поле={s.get('field')} диапазон=[{s.get('lo')}..{s.get('hi')}] "
                f"глубина_бисекции={s.get('di')} cnt={s.get('cnt')} "
                f"собрано_id={s.get('n_ids')} листьев={s.get('n_slices')}")

    def evaluate(self):
        """Один тик проверки (демон И тест с фейковыми часами). True ⇒ взвёлся (по A или B)."""
        fire = False
        with self._lock:
            if not self._tripped:
                stall, _a, _b = self._stall_seconds_locked()
                if stall >= self._timeout:
                    self._tripped = True
                    self._tripped_at = self._mono()
                    self._diag = self._format()
                    fire = True
        if fire:
            log(f"  ⚠⚠ {self._diag} — ГРОМКИЙ СТОП нарезки (StallError)")
        return self._tripped

    def raise_if_tripped(self):
        if self._tripped:
            raise StallError(self._diag or self._format())

    def _run(self):
        poll = min(1.0, max(0.01, self._timeout / 4.0))
        while not self._stop.wait(poll):
            if self.evaluate():
                if self._panic is None:
                    return
                # кооперативный raise должен размотать главный поток. Если за hard_factor×timeout
                # с момента trip стоп так и не случился (главный реально завис мимо дедлайна) —
                # ПРИНУДИТЕЛЬНЫЙ выход как последний backstop.
                while not self._stop.wait(poll):
                    with self._lock:
                        since = self._mono() - (self._tripped_at or self._mono())
                    if since >= self._timeout * (self._hard_factor - 1.0) + 1e-9:
                        self._panic(self._diag or "watchdog hard-stop")
                        return
                return

    def start(self):
        with self._lock:
            self._last = self._mono()   # базовая точка живости = старт наблюдения (а не конструкции)
        self._thread = threading.Thread(target=self._run, name="stall-watchdog", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()


def probe_offset_ceiling(page_fn, limit, hard_cap=OFFSET_PROBE_CAP):
    """Эмпирически ищем максимальный offset, на котором выдача ещё отдаёт НОВЫЕ id.

    page_fn(offset, limit) -> list[int] (пусто/повтор = выдача кончилась). Геометрический
    рост → бинарный поиск границы. Возвращает консервативное число достижимых записей.
    Чистая функция: page_fn инъектируется (в тестах — мок)."""
    seen_first = set()

    def page_has_new(offset):
        ids = page_fn(offset, limit)
        if not ids:
            return False
        # повтор первого id ⇒ выдача зациклилась/уперлась
        key = ids[0]
        if key in seen_first:
            return False
        seen_first.add(key)
        return True

    if not page_has_new(0):
        return 0
    good = 0
    step = limit
    bad = None
    while good + step <= hard_cap:
        nxt = good + step
        if page_has_new(nxt):
            good = nxt
            step *= 2
        else:
            bad = nxt
            break
    if bad is None:
        return min(good + limit, hard_cap)
    # бинарный поиск границы между good и bad
    lo, hi = good, bad
    while hi - lo > limit:
        mid = (lo + hi) // 2
        if page_has_new(mid):
            lo = mid
        else:
            hi = mid
    return lo + limit


def discover_universe(count_fn, collect_fn, ceiling, dims, base_filters=None,
                      max_slices=MAX_SLICES, progress=None, on_leaf=None, should_stop=None,
                      coverage_tol=LEAF_COVERAGE_TOL, progress_guard=None,
                      prebisect_count=None):
    """Возвращает множество всех id инвентаря, нарезая запрос так, чтобы КАЖДЫЙ
    собранный лист был РЕАЛЬНО перечислим (пагинация отдала ≈Count уникальных id).
    ЧИСТАЯ логика (count_fn/collect_fn инъектируются).

    count_fn(filters) -> int (Count по фильтру).
    collect_fn(filters, cnt) -> set[int] (уникальные id среза постранично).
    dims: список (field, lo, hi) — порядок измерений для range-бисекции.
    on_leaf(got_ids) -> опц. колбэк после каждого собранного листа (инкрементальная персистентность).
    should_stop() -> опц.; True ⇒ raise StopSlicing (мягкая остановка с сохранением частичного).
    progress_guard(state, grew) -> опц. кооперативная точка для StallWatchdog: вызывается на каждом
        шаге (bisect/descend/после try_leaf), может бросить StallError (нет новых id за timeout).
        state = снапшот среза для диагностики; grew=True ⇒ на этом шаге появились НОВЫЕ id.

    prebisect_count: optional performance-only threshold. Slices with a larger Count are split
    before pagination; this never accepts a leaf and therefore cannot weaken coverage correctness.

    КОВЕРИДЖ-DRIVEN, не ceiling-driven (это и был баг): лист ПРИНИМАЕТСЯ, только если
    collect_fn вернул ≈Count уникальных (covered). Если пагинация вышла на ПЛАТО ниже
    Count (дубли sort=ModifiedDate) — срез слишком большой → бисектим его дальше по dims,
    пока каждый лист не наберёт свой Count. Потолок offset (ceiling) — ЛИШЬ хинт «возможно
    перечислимо» + предохранитель пагинации, НЕ порог листа. Измерения кончились (min-окно
    исчерпано), а лист всё ещё не добирает Count → NeedMoreDimensions: падаем ГРОМКО, неполную
    вселенную не выдаём (общий coverage-guard в build_universe обязан пройти ≈100%)."""
    ids = set()
    slices = [0]  # счётчик попыток собрать лист (через список — для замыкания)
    attempt_limit = ceiling
    if prebisect_count is not None and prebisect_count > 0:
        attempt_limit = min(ceiling, int(prebisect_count))

    def _guard(filters, di, field=None, lo=None, hi=None, cnt=None, grew=False):
        # Кооперативная точка StallWatchdog: обновляем диагностику текущего среза и, если сторож
        # взвёлся (нет НОВЫХ id за STALL_TIMEOUT), он бросит StallError ОТСЮДА. Запросы теперь сами
        # таймаутятся, поэтому эта точка достижима за секунды, а не за 30 минут.
        if progress_guard:
            progress_guard({"filters": filters, "field": field, "lo": lo, "hi": hi, "di": di,
                            "cnt": cnt, "n_ids": len(ids), "n_slices": slices[0]}, grew)

    def try_leaf(filters, cnt):
        """Собирает срез и вливает id. True ⇒ лист перечислён (пагинация дошла до ЧИСТОГО конца
        И collected ≈ Count); False ⇒ срез надо до-бисектить (плато collected<Count ИЛИ упёрлись
        в потолок, а за ним ещё есть id — truncated).

        collect_fn возвращает set[int] ИЛИ (set[int], truncated:bool). truncated=True ⇒ сбор
        прервал ПОТОЛОК offset, а не чистый конец ([]/короткая страница), и за потолком есть
        непрочитанные id (срез реально больше потолка: плато дублей ИЛИ churn-рост) → НЕ принимаем
        лист по coverage (cnt мог устареть), а бисектим. (Простые мок-collect_fn без флага — чистые.)"""
        slices[0] += 1
        if slices[0] > max_slices:
            raise SliceError(f"превышен предел срезов ({max_slices}) — фасет игнорируется ИЛИ "
                             f"плато не лечится бисекцией (проверь dims/формат range), ИЛИ "
                             f"потолок схлопнулся; задай BACKFILL_OFFSET_CEILING вручную")
        res = collect_fn(filters, cnt)
        got, truncated = res if isinstance(res, tuple) else (res, False)
        before = len(ids)
        ids.update(got)
        grew = len(ids) > before  # появились ли НОВЫЕ уникальные id (для сброса stall-таймера)
        if on_leaf and got:
            on_leaf(got)        # инкрементальный чекпоинт: лист не теряется при краше/Ctrl-C
        if progress:
            progress(len(ids), slices[0], filters, cnt)
        _guard(filters, None, cnt=cnt, grew=grew)
        return (not truncated) and _coverage_ok(len(got), cnt, coverage_tol)

    def bisect(filters, di, field, lo, hi, cnt):
        if should_stop and should_stop():
            raise StopSlicing()
        _guard(filters, di, field, lo, hi, cnt)
        if cnt == 0:
            return
        sub = {**filters, field: ("range", lo, hi)}
        # Large slices are split before pagination. This is only an optimization: every attempted
        # leaf still has to pass the same clean-end + coverage check in try_leaf().
        if cnt <= attempt_limit and try_leaf(sub, cnt):
            return
        if lo >= hi:
            # одиночное значение поля (min-окно измерения) не перечислимо → следующее измерение
            descend(sub, di + 1, cnt)
            return
        mid = (lo + hi) // 2
        c_lo = count_fn({**filters, field: ("range", lo, mid)})
        c_hi = count_fn({**filters, field: ("range", mid + 1, hi)})
        # половины дизъюнктны ⇒ c_lo + c_hi должно == cnt. Если ОБЕ >= cnt — фасет
        # игнорируется API (нарезка не уменьшает Count) → громко падаем. Проверка на
        # КАЖДОМ split (не только первом) — ловит и вырожденные под-диапазоны.
        if c_lo >= cnt and c_hi >= cnt:
            raise SliceError(
                f"фасет {field}: нарезка [{lo}..{mid}]/[{mid + 1}..{hi}] не уменьшила Count={cnt} "
                f"— проверь формат range-предиката в build_q()")
        bisect(filters, di, field, lo, mid, c_lo)
        bisect(filters, di, field, mid + 1, hi, c_hi)

    def descend(filters, di, cnt):
        if should_stop and should_stop():
            raise StopSlicing()
        _guard(filters, di, cnt=cnt)
        if cnt == 0:
            return
        if di >= len(dims):
            # Dimensions are exhausted. A slice above the attempt threshold has not been paginated
            # yet, so give the indivisible atom one final coverage-checked attempt.
            if cnt > attempt_limit and try_leaf(filters, cnt):
                return
            # лист не добирает Count даже в min-окне измерений → вселенная НЕ полна → громко
            raise NeedMoreDimensions(
                f"лист cnt={cnt} не перечислим даже при исчерпании измерений (плато ниже Count): "
                f"{build_q(filters)} — добавь измерение в _default_dims() / проверь формат range")
        field, lo, hi = dims[di]
        bisect(filters, di, field, lo, hi, cnt)

    root = dict(base_filters or {})
    descend(root, 0, count_fn(root))
    return ids


# ────────────────────── HTTP-привязки списка (с ретраями) ────────────────────
class ListFetchError(Exception):
    pass


def _require_count(data):
    """Return a valid non-negative list Count; never turn a malformed response into an empty set."""
    if not isinstance(data, dict) or "Count" not in data:
        raise ValueError("list response is missing required Count")
    raw = data["Count"]
    if isinstance(raw, bool):
        raise ValueError(f"list response has invalid Count={raw!r}")
    if isinstance(raw, int):
        count = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        count = int(raw.strip())
    else:
        raise ValueError(f"list response has invalid Count={raw!r}")
    if count < 0:
        raise ValueError(f"list response has negative Count={count}")
    return count


def make_list_io(net_get, ceiling_ref, incomplete, heartbeat=None, check=None):
    """Строит count_fn / collect_fn / fetch_page поверх net_get (с ретраями скрейпера+обёртки).

    incomplete — общий список {q, offset} страниц, что не добрались после ретраев.
    heartbeat() — опц. колбэк прогресса (StallWatchdog.touch): зовётся на КАЖДЫЙ завершённый запрос
    (успешный count/page), чтобы медленная пагинация большого листа не считалась висяком.
    check() — опц. кооперативная точка (StallWatchdog.raise_if_tripped): зовётся ПЕРЕД каждым запросом
    (count и каждая страница), чтобы взведённый сторож размотал главный поток за ≤один запрос, даже
    внутри длинного многостраничного collect_fn (а не только между листьями)."""
    _beat = heartbeat or (lambda: None)
    _check = check or (lambda: None)

    def fetch_text(url, state=None):
        # state (опц.) — чтобы вызывающий прочитал last_code для debug-лога; поведение неизменно.
        return scraper.fetch(net_get, url, state if state is not None else {"last_code": None})

    def count_fn(filters):
        # count критичен для решений нарезки → терпим флак прокси дольше (поверх ретраев scraper+обёртки)
        url = _list_url(filters, 0, 1)
        attempts = max(5, NET_RETRIES)
        for attempt in range(1, attempts + 1):
            _assert_proxy_alive()       # прокси мёртв → HungProxyError ВНЕ scraper.fetch (терминально)
            _check()                    # взведённый сторож → StallError наружу (не глушится здесь)
            state = {"last_code": None}
            t0 = time.monotonic()
            try:
                text = fetch_text(url, state)
                data = json.loads(text)
                cnt = _require_count(data)
                _beat()                 # успешный count = прогресс нарезки → сброс stall-таймера
                _dbg(f"  [COUNT] {url}\n          code={state.get('last_code')} "
                     f"bytes={len(text.encode('utf-8'))} за {time.monotonic() - t0:.2f}s → Count={cnt} "
                     f"тело[:200]={text[:200]!r}")
                return cnt
            except (scraper.HttpFail, json.JSONDecodeError, ValueError, TypeError) as e:
                _dbg(f"  [COUNT] {url}\n          code={state.get('last_code')} "
                     f"за {time.monotonic() - t0:.2f}s FAIL: {_redact(str(e))[:200]}")
                if attempt == attempts:
                    raise ListFetchError(f"count не получен для {build_q(filters)}: {_redact(e)}")
                time.sleep(_backoff(attempt))
        raise ListFetchError(f"count не получен для {build_q(filters)} (исчерпаны попытки)")  # defensive

    def fetch_page(q, offset, limit):
        """Страница выдачи по готовому q-строке. Различаем три исхода:
          list[int] — успех; [] — РЕАЛЬНО пустая выдача (конец среза);
          None — провал фетча после ретраев (флак прокси) → вызывающий фиксирует дыру."""
        url = _list_url_q(q, offset, limit)
        state = {"last_code": None}
        t0 = time.monotonic()
        try:
            text = fetch_text(url, state)
        except scraper.HttpFail as e:
            _dbg(f"  [PAGE] {url}\n         code={state.get('last_code')} "
                 f"за {time.monotonic() - t0:.2f}s FETCH-FAIL: {_redact(str(e))[:200]}")
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            _dbg(f"  [PAGE] {url}\n         code={state.get('last_code')} bytes={len(text.encode('utf-8'))} "
                 f"за {time.monotonic() - t0:.2f}s JSON-FAIL: {_redact(str(e))[:120]} тело[:200]={text[:200]!r}")
            return None
        _beat()                         # успешная страница = прогресс → сброс stall-таймера (медленный лист ≠ висяк)
        out = []
        for row in data.get("SearchResults") or []:
            try:
                out.append(int(row["Id"]))
            except (KeyError, ValueError, TypeError):
                continue
        if DEBUG_URLS:
            sr = data.get("SearchResults")
            keys = list(sr[0].keys()) if sr and isinstance(sr[0], dict) else []
            _dbg(f"  [PAGE] {url}\n         code={state.get('last_code')} bytes={len(text.encode('utf-8'))} "
                 f"за {time.monotonic() - t0:.2f}s Count={data.get('Count')} "
                 f"SearchResults={len(sr or [])} → id_извлечено={len(out)} row_keys={keys[:15]} "
                 f"тело[:200]={text[:200]!r}")
        return out

    def collect_fn(filters, cnt):
        """Постранично собираем УНИКАЛЬНЫЕ id среза. Возвращает (got:set[int], truncated:bool).
        Сбор идёт до ЧИСТОГО конца (пустая [] ИЛИ короткая страница < limit — rows кончились) или
        потолка offset. КРИТИЧНО:
          • провал страницы (None) — ТРАНЗИЕНТНАЯ дыра (флак прокси): НЕ обрывает срез, фиксируем
            в incomplete (добор позже), идём дальше; collect_fn затем сам продолжает пагинацию,
            так что дыра — ровно ОДНА страница (recover_incomplete её и добирает);
          • Count is a SOFT per-leaf budget, rounded to pages plus LEAF_SLACK_PAGES. A stale Count
            can still grow into the slack/probe pages; a clean []/short page accepts that growth.
          • the empirical offset ceiling remains a hard upper bound, not a leaf-acceptance rule.
            Reaching the bounded budget without a clean end probes PROBE_PAGES more pages. New IDs
            are retained; if the probe window still has no clean end, truncated=True forces further
            bisection. Pure duplicates keep truncated=False and coverage decides the leaf. This
            bounds duplicate plateaus without weakening the coverage acceptance invariant."""
        q = build_q(filters)
        got = set()
        offset = 0
        limit = LIST_LIMIT
        count_pages = max(1, (max(0, cnt) + limit - 1) // limit)
        count_budget = (count_pages + max(0, LEAF_SLACK_PAGES)) * limit
        cap = min(ceiling_ref[0], count_budget) if ceiling_ref[0] else count_budget
        cap = max(limit, cap)
        while offset < cap:
            _assert_proxy_alive()       # прокси мёртв → HungProxyError ВНЕ scraper.fetch (терминально)
            _check()                    # сторож взведён внутри длинного листа → StallError наружу
            page = fetch_page(q, offset, limit)
            if page is None:
                incomplete.append({"q": q, "offset": offset})  # транзиентная дыра, не теряем хвост
                offset += limit
                continue
            if not page:
                return got, False  # пустая выдача = чистый конец среза (перечислили целиком)
            got.update(page)
            offset += limit
            if len(page) < limit:
                return got, False  # короткая страница (rows кончились) = чистый конец (хвоста нет)
        # вышли по потолку (полными страницами, не по []/короткой). Щупаем НЕСКОЛЬКО страниц за
        # потолком: churn может переупорядочить выдачу так, что ровно на потолке окажутся дубли, а
        # новые id — чуть дальше (одна проба это пропустила бы). Любая невиденная id ИЛИ провал пробы
        # ⇒ срез реально больше потолка ⇒ truncated (discover_universe до-бисектит). Только дубли/[]
        # на всех пробах ⇒ хвоста за потолком нет (плато с got<Count добисектит coverage).
        saw_new = False
        for _ in range(max(1, PROBE_PAGES)):
            probe = fetch_page(q, offset, limit)
            if probe is None:
                return got, True   # не смогли проверить хвост → консервативно (бисекция пере-соберёт)
            if not probe:
                return got, False  # [] за budget = чистый конец, включая stale-Count growth
            new_ids = set(probe) - got
            if new_ids:
                saw_new = True
                got.update(new_ids)
            offset += limit
            if len(probe) < limit:
                return got, False  # short probe = clean end
        return got, saw_new

    return count_fn, collect_fn, fetch_page


def _coverage_ok(collected, total, tol=COVERAGE_TOL):
    """Собрали ли мы ≈весь Count (с поправкой на churn). total<=0 ⇒ считаем ок."""
    return total <= 0 or collected >= total * (1 - tol)


def _count_for(net_get, endpoint, base):
    """Разовый Count по фильтру через КОНКРЕТНЫЙ эндпоинт (для сверки premium vs general)."""
    url = _list_url_q(build_q(base), 0, 1, endpoint=endpoint)
    try:
        data = json.loads(scraper.fetch(net_get, url, {"last_code": None}))
        return _require_count(data)
    except (scraper.HttpFail, json.JSONDecodeError, ValueError, TypeError):
        return None


def recover_incomplete(items, fetch_page, ids, rounds=2):
    """Добор недобранных ранее страниц списка. Успешные id вливаем в ids, добранные
    страницы убираем. Возвращает остаток (что так и не добрали)."""
    pending = list(items)
    for r in range(rounds):
        if not pending:
            break
        still, recovered = [], 0
        for it in pending:
            page = fetch_page(it["q"], it["offset"], LIST_LIMIT)
            if page is None:
                still.append(it)
            else:
                ids.update(page)
                recovered += 1
        log(f"  добор страниц: раунд {r + 1}/{rounds} — добрано {recovered}, осталось {len(still)}")
        pending = still
    return pending


# ──────────────────────────── per-car обработка ──────────────────────────────
def process_car(car_id, net_get):
    """detail + record(ДТП) + inspection как в проде, БЕЗ записи в runs; upsert в Postgres.

    Бросает GoneError если объявление удалено (404/410) — терминально, не ретраим
    (на 222k churn гарантирует такие между нарезкой и фетчем). Бросает scraper.HttpFail/
    JSONDecodeError если detail не добрался после ретраев (воркер пометит id «упавшим»).
    record/inspection — грейсфул (None при промахе)."""
    state = {"last_code": None}
    try:
        text = scraper.fetch(net_get, config.DETAIL_URL.format(id=car_id), state)
    except scraper.HttpFail:
        if state.get("last_code") in (404, 410):
            raise GoneError(f"id={car_id} удалён (HTTP {state['last_code']})")
        raise
    detail = json.loads(text)
    parsed = scraper.parse_detail(detail)
    vid = parsed.get("_vehicle_id")
    vno = parsed.get("vehicle_no")
    if vid and vno:
        acc = scraper.fetch_accident(net_get, vid, vno, state)
        if acc:
            parsed.update(acc)
    if vid:
        ins = scraper.fetch_inspection(net_get, vid, state)
        if ins:
            parsed.update(ins)
    row = scraper.build_row(car_id, text, parsed, scraper.now_iso())
    storage.upsert_cars([row])      # CARS_COLUMNS, без description_ru
    return len(text.encode("utf-8"))


# ──────────────────────────── чекпоинт (SQLite) ──────────────────────────────
class Checkpoint:
    """Резюмируемость: вселенная id + статус каждого (done/failed). Отдельный SQLite-файл,
    к боевому Postgres отношения не имеет. Все записи — под одним локом (потокобезопасно)."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("CREATE TABLE IF NOT EXISTS universe (id INTEGER PRIMARY KEY)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS progress "
            "(id INTEGER PRIMARY KEY, status TEXT, attempts INTEGER, ts TEXT, err TEXT)")
        self._conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS incomplete (q TEXT, off INTEGER, PRIMARY KEY(q, off))")
        self._conn.commit()
        self._pending = 0

    def has_universe(self):
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM universe").fetchone()[0] > 0

    def save_universe(self, ids, meta=None):
        with self._lock:
            self._conn.execute("DELETE FROM universe")
            self._conn.executemany("INSERT OR IGNORE INTO universe(id) VALUES (?)",
                                   [(int(i),) for i in ids])
            for k, v in (meta or {}).items():
                self._conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES (?,?)", (k, str(v)))
            self._conn.commit()

    def add_universe(self, ids):
        """Дополнить вселенную (после добора), не трогая прогресс done/failed."""
        with self._lock:
            self._conn.executemany("INSERT OR IGNORE INTO universe(id) VALUES (?)",
                                   [(int(i),) for i in ids])
            self._conn.commit()

    def set_meta(self, k, v):
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES (?,?)", (k, str(v)))
            self._conn.commit()

    def begin_universe_rebuild(self, fingerprint, clear_universe=False):
        """Atomically mark the universe incomplete before discovery can fail.

        Progress rows are intentionally preserved: already fetched per-car data remains valid even
        when the list filters or slicing algorithm change.
        """
        with self._lock:
            if clear_universe:
                self._conn.execute("DELETE FROM universe")
            self._conn.execute("DELETE FROM incomplete")
            self._conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES ('complete','0')")
            self._conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES ('fingerprint',?)",
                               (str(fingerprint),))
            self._conn.commit()

    def get_meta(self, k, default=None):
        with self._lock:
            row = self._conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return row[0] if row else default

    def save_incomplete(self, items):
        with self._lock:
            self._conn.execute("DELETE FROM incomplete")
            self._conn.executemany("INSERT OR IGNORE INTO incomplete(q, off) VALUES (?, ?)",
                                   [(it["q"], int(it["offset"])) for it in items])
            self._conn.commit()

    def load_incomplete(self):
        with self._lock:
            return [{"q": r[0], "offset": r[1]}
                    for r in self._conn.execute("SELECT q, off FROM incomplete").fetchall()]

    def load_universe(self):
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT id FROM universe").fetchall()]

    def done_ids(self):
        with self._lock:
            return {r[0] for r in self._conn.execute(
                "SELECT id FROM progress WHERE status='done'").fetchall()}

    def failed_ids(self):
        with self._lock:
            return [r[0] for r in self._conn.execute(
                "SELECT id FROM progress WHERE status='failed'").fetchall()]

    def gone_ids(self):
        with self._lock:
            return {r[0] for r in self._conn.execute(
                "SELECT id FROM progress WHERE status='gone'").fetchall()}

    def mark(self, car_id, status, err=None):
        ts = datetime.now(timezone.utc).isoformat()
        with self._lock:
            row = self._conn.execute("SELECT attempts FROM progress WHERE id=?", (car_id,)).fetchone()
            attempts = (row[0] if row else 0) + 1
            self._conn.execute(
                "INSERT INTO progress(id,status,attempts,ts,err) VALUES (?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, attempts=excluded.attempts, "
                "ts=excluded.ts, err=excluded.err",
                (car_id, status, attempts, ts, _redact(err) if err else None))
            self._pending += 1
            if self._pending >= 50:
                self._conn.commit()
                self._pending = 0

    def flush(self):
        with self._lock:
            self._conn.commit()
            self._pending = 0

    def close(self):
        self.flush()
        with self._lock:
            self._conn.close()


# ─────────────────────── динамическая параллельность ─────────────────────────
class ConcurrencyGate:
    """Пропускает не более `limit` воркеров одновременно. limit можно менять на ходу
    (монитор бан-рейта режет/поднимает). Лишние воркеры ждут на condition."""

    def __init__(self, limit):
        self._cv = threading.Condition()
        self._limit = max(1, limit)
        self._active = 0

    def set_limit(self, n):
        with self._cv:
            self._limit = max(1, n)
            self._cv.notify_all()

    @property
    def limit(self):
        with self._cv:
            return self._limit

    def __enter__(self):
        with self._cv:
            while self._active >= self._limit:
                self._cv.wait()
            self._active += 1

    def __exit__(self, *exc):
        with self._cv:
            self._active -= 1
            self._cv.notify()


# ──────────────────────────── оркестрация прогона ────────────────────────────
def _fmt_dur(sec):
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return (f"{h}ч {m}м {s}с" if h else (f"{m}м {s}с" if m else f"{s}с"))


def _throttle_target(cur, ban, stall, workers):
    """Целевая параллельность по ДАВЛЕНИЮ пула. Режем вдвое при высоком бан-рейте (403/429) ИЛИ
    высоком стойл-рейте (-1: дохлые узлы виснут, бан=0% — тот случай, что старый governor пропускал);
    аккуратно поднимаем на +1, только когда ОБА низкие. Чистая функция → юнит-тестируемо."""
    if (ban >= BAN_HIGH or stall >= STALL_RATE_HIGH) and cur > 1:
        return max(1, cur // 2)
    if ban <= BAN_LOW and stall <= STALL_RATE_LOW and cur < workers:
        return cur + 1
    return cur


def run_pool(car_ids, net_get, stats, checkpoint, stop_event, label="pass"):
    """Гоняет car_ids через пул воркеров с динамической параллельностью и монитором.
    Возвращает (done_count, failed_count)."""
    q = queue.Queue()
    for cid in car_ids:
        q.put(cid)
    total = q.qsize()
    gate = ConcurrencyGate(WORKERS)
    counters = {"done": 0, "failed": 0, "gone": 0, "bytes": 0}
    clock = {"t0": time.monotonic()}
    clock_lock = threading.Lock()
    pool_done = threading.Event()   # локальный стоп этого пула (очередь опустела)

    def worker():
        while not stop_event.is_set():
            if proxy_dead():
                stop_event.set()        # прокси мёртв → терминальный громкий стоп пула (не грайнд)
                return
            try:
                cid = q.get(timeout=0.3)
            except queue.Empty:
                if stop_event.is_set() or pool_done.is_set():
                    return
                continue
            try:
                with gate:
                    if stop_event.is_set():
                        return
                    nbytes = process_car(cid, net_get)
                checkpoint.mark(cid, "done")
                with clock_lock:
                    counters["done"] += 1
                    counters["bytes"] += nbytes
            except scraper.SourceBlocked as e:
                checkpoint.mark(cid, "failed", err=e)
                with clock_lock:
                    counters["failed"] += 1
                stop_event.set()
                log("Encar blocked the route; stopping without marking listings gone")
            except GoneError:
                checkpoint.mark(cid, "gone")   # терминально: 404/410, в ретраи/цель не идёт
                with clock_lock:
                    counters["gone"] += 1
            except (scraper.HttpFail, json.JSONDecodeError) as e:
                checkpoint.mark(cid, "failed", err=e)
                with clock_lock:
                    counters["failed"] += 1
            except Exception as e:  # noqa: BLE001 — неожиданное: не теряем id
                checkpoint.mark(cid, "failed", err=e)
                with clock_lock:
                    counters["failed"] += 1
                log(f"  ! id={cid} неожиданная ошибка: {type(e).__name__}: {_redact(e)}")
            finally:
                q.task_done()

    def monitor():
        while not stop_event.is_set() and not pool_done.is_set():
            if pool_done.wait(MONITOR_SEC) or stop_event.is_set():
                break
            ban = stats.recent_ban_rate()
            stall = stats.recent_stall_rate()   # флак ПУЛА (-1): дохлые узлы, бан=0% их не ловит
            cur = gate.limit
            new = _throttle_target(cur, ban, stall, WORKERS)
            if new != cur:
                gate.set_limit(new)
                arrow = "⚠↓" if new < cur else "↑"
                log(f"  {arrow} давление бан={ban * 100:.0f}% обрывы={stall * 100:.0f}% → "
                    f"параллельность {cur}→{new}")
            with clock_lock:
                done, failed, gone, by = (counters["done"], counters["failed"],
                                          counters["gone"], counters["bytes"])
            elapsed = max(1e-9, time.monotonic() - clock["t0"])
            rate = done / (elapsed / 60.0)
            log(f"  [{label}] готово={done}/{total} упало={failed} удалено={gone} осталось={q.qsize()} "
                f"бан={ban * 100:.1f}% обрывы={stall * 100:.0f}% conc={gate.limit} "
                f"{rate:.1f} маш/мин {by / 1e6:.1f}MB")

    if total == 0:
        return 0, 0
    threads = [threading.Thread(target=worker, name=f"w{i}", daemon=True) for i in range(WORKERS)]
    mon = threading.Thread(target=monitor, name="monitor", daemon=True)
    for t in threads:
        t.start()
    mon.start()
    # ждём опустошения очереди или внешнего стопа
    while not stop_event.is_set():
        with clock_lock:
            finished = counters["done"] + counters["failed"] + counters["gone"]
        if finished >= total:
            break
        time.sleep(0.3)
    pool_done.set()  # сигналим воркерам/монитору этого пула завершиться
    for t in threads:
        t.join(timeout=TIMEOUT * (NET_RETRIES + 2))
    mon.join(timeout=MONITOR_SEC + 1)
    checkpoint.flush()
    return counters["done"], counters["failed"]


def _default_dims():
    """Измерения для range-бисекции, в порядке применения: Price → Year → ModifiedDate.
    ModifiedDate (YYYYMMDD) — ЗАПАСНОЕ измерение: режем узкими окнами времени, когда Price
    и Year исчерпаны (одиночные значения), а лист всё ещё на плато ниже Count. Range-формат
    ModifiedDate наименее проверен, но безопасен: неверный формат не уменьшит Count и словит
    SliceError на первом же split (а не молча недоберёт). Достигается только в крайнем случае —
    в норме хватает Price (узкие ценовые окна < плато перечислимы целиком)."""
    pmin = PRICE_MIN
    pmax = PRICE_MAX or PRICE_CAP
    return [
        ("Price", pmin, pmax),                  # 만원
        ("Year", 190001, 209912),               # YYYYMM
        ("ModifiedDate", 19900101, 20991231),   # YYYYMMDD — запасное (узкие окна времени)
    ]


def _universe_fingerprint(base_filters):
    """Hash every input that can change which IDs form a complete universe."""
    payload = {
        "algorithm_version": UNIVERSE_ALGORITHM_VERSION,
        "endpoint": LIST_ENDPOINT,
        "sort_key": config.SORT_KEY,
        "base_query": build_q(base_filters),
        "dimensions": _default_dims(),
        "list_limit": LIST_LIMIT,
        "probe_pages": PROBE_PAGES,
        "leaf_slack_pages": LEAF_SLACK_PAGES,
        "offset_ceiling": OFFSET_CEILING,
        "offset_probe_cap": OFFSET_PROBE_CAP,
        "coverage_tol": COVERAGE_TOL,
        "leaf_coverage_tol": LEAF_COVERAGE_TOL,
        "prebisect_count": PREBISECT_COUNT,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_validation_sample(net_get, checkpoint, stop_event, sample_n):
    """Fetch a bounded set of pending IDs without building or claiming a complete universe.

    This mode validates the per-car proxy path quickly. It deliberately does not validate full
    inventory coverage; a later normal run will rebuild the universe because complete remains 0.
    """
    sample_n = max(0, int(sample_n))
    if not sample_n:
        return [], None, []

    base = {}
    if PRICE_MIN or PRICE_MAX:
        base["Price"] = ("range", PRICE_MIN, PRICE_MAX or PRICE_CAP)
    fingerprint = _universe_fingerprint(base)
    has_universe = checkpoint.has_universe()
    stored_fingerprint = checkpoint.get_meta("fingerprint")
    full_resume = (has_universe and checkpoint.get_meta("complete", "0") == "1"
                   and stored_fingerprint == fingerprint and not RESLICE)
    terminal = checkpoint.done_ids() | checkpoint.gone_ids()

    if full_resume:
        pending = sorted((i for i in checkpoint.load_universe() if i not in terminal), reverse=True)
        selected = pending[:sample_n]
        log(f"БЫСТРАЯ ВАЛИДАЦИЯ: беру {len(selected)}/{sample_n} pending id из готовой universe")
        return selected, None, []

    fingerprint_changed = stored_fingerprint != fingerprint
    checkpoint.begin_universe_rebuild(
        fingerprint, clear_universe=(RESLICE or fingerprint_changed))
    if fingerprint_changed and has_universe:
        old = stored_fingerprint[:12] if stored_fingerprint else "отсутствует"
        log(f"fingerprint чекпоинта изменился ({old} → {fingerprint[:12]}) — "
            "старую universe не использую для validation sample")

    count_fn, _collect_fn, fetch_page = make_list_io(net_get, [OFFSET_CEILING], [])
    total = count_fn(base)
    checkpoint.set_meta("count", total)
    q = build_q(base)
    selected = []
    seen = set()
    offset = 0
    max_offset = ((total + LIST_LIMIT - 1) // LIST_LIMIT) * LIST_LIMIT
    while len(selected) < sample_n and offset < max_offset and not stop_event.is_set():
        page = fetch_page(q, offset, LIST_LIMIT)
        offset += LIST_LIMIT
        if page is None:
            log(f"  validation: страница offset={offset - LIST_LIMIT} не получена — пропускаю")
            continue
        if not page:
            break
        checkpoint.add_universe(page)
        for car_id in page:
            if car_id in seen:
                continue
            seen.add(car_id)
            if car_id not in terminal:
                selected.append(car_id)
                if len(selected) >= sample_n:
                    break
        if len(page) < LIST_LIMIT:
            break

    checkpoint.set_meta("ts", datetime.now(timezone.utc).isoformat())
    log(f"БЫСТРАЯ ВАЛИДАЦИЯ: выбрано {len(selected)}/{sample_n} pending id "
        f"за {offset // LIST_LIMIT} list-страниц; Count={total}; полная universe НЕ строилась")
    return selected, None, []


def build_universe(net_get, stats, checkpoint, stop_event, monitor=None, panic=None):
    """Находит/загружает вселенную id. Возвращает (ids_list, ceiling, incomplete_remaining).

    Дыры в выдаче (недобранные страницы из-за флака прокси) НЕ запекаются навсегда:
    их добираем сразу, остаток персистим, на резюме добираем снова; вселенная помечается
    complete только когда недобранных страниц нет.

    monitor (RequestMonitor) питает НЕЗАВИСИМЫЙ stall-критерий «запрос не завершился за timeout»;
    panic (опц., из main) — ПРИНУДИТЕЛЬНЫЙ выход, если кооперативный стоп не размотал главный поток."""
    incomplete = []
    base = {}
    if PRICE_MIN or PRICE_MAX:
        base["Price"] = ("range", PRICE_MIN, PRICE_MAX or PRICE_CAP)
    fingerprint = _universe_fingerprint(base)

    has_universe = checkpoint.has_universe()
    sliced_complete = checkpoint.get_meta("complete", "0") == "1"
    stored_fingerprint = checkpoint.get_meta("fingerprint")
    resume_ok = (has_universe and not RESLICE and sliced_complete
                 and stored_fingerprint == fingerprint)

    if not resume_ok:
        fingerprint_changed = stored_fingerprint != fingerprint
        clear_universe = RESLICE or fingerprint_changed
        checkpoint.begin_universe_rebuild(fingerprint, clear_universe=clear_universe)
        if RESLICE:
            log("BACKFILL_RESLICE=1: старый complete/universe сброшен до начала новой нарезки")
        elif has_universe and fingerprint_changed:
            old = stored_fingerprint[:12] if stored_fingerprint else "отсутствует"
            log(f"fingerprint чекпоинта изменился ({old} → {fingerprint[:12]}) — "
                "старую universe не переиспользую, нарезаю заново")

    ceiling_ref = [OFFSET_CEILING]
    if DEBUG_URLS:
        # одноразовый снимок РЕЦЕПТА list-запроса — сравнить с рабочим ручным (#3: форма/заголовки/куки).
        log(f"  [DEBUG] endpoint={LIST_ENDPOINT} limit={LIST_LIMIT} sort={config.SORT_KEY} "
            f"timeout={config.REQUEST_TIMEOUT}")
        log(f"  [DEBUG] заголовки list-запроса (headers=None→config.HEADERS): {config.HEADERS}")
        log("  [DEBUG] кук/доп.параметров НЕТ; URL = endpoint?count=true&q=<quoted>&sr=<quoted>; "
            "тело каждого запроса — ниже строками [COUNT]/[PAGE]/[HTTP]")
    # stall-watchdog живости нарезки (два критерия): heartbeat (touch на успешной странице) +
    # completion (monitor: ни один запрос не ЗАВЕРШИЛСЯ за STALL_TIMEOUT — ловит «ушёл в join и не
    # вернулся»). check=raise_if_tripped на каждой странице → стоп размотает длинный лист. Здоровый
    # большой лист завершает запросы регулярно → НЕ ложно-фейлит.
    watchdog = StallWatchdog(
        STALL_TIMEOUT,
        completion_source=(monitor.seconds_since_completion if monitor else None),
        inflight_source=(monitor.oldest_inflight if monitor else None),
        panic=panic)
    count_fn, collect_fn, fetch_page = make_list_io(net_get, ceiling_ref, incomplete,
                                                    heartbeat=watchdog.touch,
                                                    check=watchdog.raise_if_tripped)

    # ── РЕЗЮМ: reuse only a complete universe produced by exactly the same discovery recipe. ──
    if resume_ok:
        ids = set(checkpoint.load_universe())
        prev = checkpoint.load_incomplete()
        log(f"вселенная из чекпоинта: {len(ids)} id (complete, fingerprint={fingerprint[:12]}), "
            f"недобрано страниц={len(prev)}")
        if prev and not stop_event.is_set():
            log("резюм: добираю недобранные ранее страницы списка…")
            remaining = recover_incomplete(prev, fetch_page, ids)
            checkpoint.add_universe(ids)
            checkpoint.save_incomplete(remaining)
            checkpoint.set_meta("complete", "1" if not remaining else "0")
            if remaining:
                log(f"  ⚠ всё ещё недобрано страниц: {len(remaining)} (повтори прогон/BACKFILL_RESLICE=1)")
            return list(ids), None, remaining
        return list(ids), None, prev
    if has_universe and not RESLICE and not sliced_complete and stored_fingerprint == fingerprint:
        log("предыдущая нарезка НЕ завершилась (complete=0) — пере-нарезаю "
            "(собранные ранее id сохранены, done не теряется)")

    total = count_fn(base)
    log(f"эндпоинт {LIST_ENDPOINT.rsplit('/', 1)[-1]}: Count={total}")

    # сверка полноты: premium может НЕ перечислять весь парк (RECON: у general Count «почти тот же»)
    other = (LIST_ENDPOINT.replace("/premium", "/general") if "/premium" in LIST_ENDPOINT
             else LIST_ENDPOINT.replace("/general", "/premium"))
    if other != LIST_ENDPOINT:
        oc = _count_for(net_get, other, base)
        if oc and oc > total * (1 + COVERAGE_TOL):
            log(f"  ⚠ {other.rsplit('/', 1)[-1]} Count={oc} > текущего {total}: текущий эндпоинт "
                f"может НЕ перечислять весь парк → BACKFILL_LIST_URL={other} для полноты")
        elif oc:
            log(f"  эндпоинты сверены: текущий={total}, {other.rsplit('/', 1)[-1]}={oc}")

    if not ceiling_ref[0]:
        log("щупаю потолок offset выдачи…")

        def _probe_page(off, lim):
            for _ in range(5):  # флак на пробе ⇒ ретраим, чтобы не недо-оценить потолок
                p = fetch_page(build_q(base), off, lim)
                if p is not None:
                    return p
                time.sleep(_backoff(1))
            return []           # стойкий провал → трактуем как конец (консервативно)

        ceiling_ref[0] = probe_offset_ceiling(_probe_page, LIST_LIMIT)
        log(f"потолок offset ≈ {ceiling_ref[0]} записей/срез")
        # коллапс потолка из-за флака на пробе ⇒ тысячи микро-срезов и риск MAX_SLICES
        if total > 2000 and ceiling_ref[0] < 4 * LIST_LIMIT:
            log(f"  ⚠ потолок подозрительно мал ({ceiling_ref[0]}) при Count={total} — возможно, "
                f"флак на пробе. Перепроверь или задай BACKFILL_OFFSET_CEILING вручную")
    ceiling = max(LIST_LIMIT, ceiling_ref[0])
    ceiling_ref[0] = ceiling  # cap пагинации в collect_fn (предохранитель); порог листа — coverage

    log(f"нарезаю до перечислимых листьев (cap пагинации≈{ceiling}, "
        f"pre-bisect >{PREBISECT_COUNT}, "
        f"порог листа — coverage ≥{(1 - COVERAGE_TOL) * 100:.0f}% от Count)…")

    # живые логи нарезки: каждые PROGRESS_SEC сек ИЛИ на каждый 25-й лист — текущий срез,
    # collected/Count, число обработанных листьев. Оператор не сидит вслепую.
    _last_prog = [time.monotonic()]

    def progress(nids, nslices, filters, cnt):
        now = time.monotonic()
        if nslices % 25 == 0 or (now - _last_prog[0]) >= PROGRESS_SEC:
            _last_prog[0] = now
            pct = (100.0 * nids / total) if total else 100.0
            codes, nreq, _ = stats.snapshot()
            flak = codes.get(-1, 0)               # все обрывы (low-speed + timeout + connect + брошенные)
            frate = (100.0 * flak / nreq) if nreq else 0.0
            log(f"  нарезка: срез={build_q(filters)} cnt={cnt} "
                f"собрано id={nids}/{total} ({pct:.1f}%) листьев={nslices} "
                f"запросов={nreq} оборвано={flak} ({frate:.0f}%, low-speed={lowspeed_aborts()})")

    # watchdog уже создан выше (с heartbeat в make_list_io); тут — кооперативная точка raise +
    # обновление диагностики/сброс таймера на новых id.
    def progress_guard(state, grew):
        watchdog.update(state, grew)
        watchdog.raise_if_tripped()

    # инкрементальная персистентность + мягкая остановка: краш/Ctrl-D/-C во время
    # многочасовой нарезки не теряют собранное (листья пишутся сразу, complete=0).
    sliced_ok = True
    watchdog.start()
    try:
        ids = discover_universe(count_fn, collect_fn, ceiling, _default_dims(),
                                base_filters=base, progress=progress,
                                on_leaf=checkpoint.add_universe, should_stop=stop_event.is_set,
                                progress_guard=progress_guard,
                                prebisect_count=PREBISECT_COUNT)
    except StopSlicing:
        sliced_ok = False
        ids = set(checkpoint.load_universe())
        log("нарезка прервана сигналом — частичная вселенная сохранена (резюм пере-нарежет)")
    except ListFetchError as e:
        sliced_ok = False
        ids = set(checkpoint.load_universe())
        log(f"нарезка оборвана (флак прокси): {_redact(e)} — частичная вселенная сохранена")
    except HungProxyError as e:
        sliced_ok = False
        ids = set(checkpoint.load_universe())
        log(f"нарезка оборвана: {_redact(e)} — прокси/сеть мертвы; частичная вселенная сохранена (резюм добьёт)")
    finally:
        watchdog.stop()
    # SliceError / NeedMoreDimensions / StallError НЕ глушим: ошибки DSL/измерений/висяка — громко.

    if sliced_ok:
        log(f"нарезка готова: уникальных id={len(ids)} (Count был {total})")
        if incomplete:
            log(f"  ⚠ недобранных страниц при нарезке: {len(incomplete)} — добираю…")
            incomplete = recover_incomplete(incomplete, fetch_page, ids)
        # КОВЕРИДЖ: собрали ли ≈весь Count. Ловит дыры ЛЮБОЙ природы (цена выше потолка,
        # пропущенное измерение, частично-игнор-фасет), а не только недобранные страницы.
        pct = (100.0 * len(ids) / total) if total else 100.0
        log(f"  покрытие: собрано {len(ids)} из Count={total} ({pct:.2f}%)")
        cov_ok = _coverage_ok(len(ids), total)
        if not cov_ok:
            log(f"  ⚠ НЕДОБОР: не хватает ~{total - len(ids)} id (>{COVERAGE_TOL * 100:.0f}% от Count) "
                f"— вселенная НЕПОЛНАЯ; проверь PRICE_CAP/измерения/формат range в build_q()")
        if incomplete:
            log(f"  ⚠ остаётся недобрано страниц: {len(incomplete)} (добор на резюме; "
                f"BACKFILL_RESLICE=1 чтобы пересобрать)")
        complete = (not incomplete) and cov_ok
        checkpoint.save_universe(ids, meta={"ceiling": ceiling, "count": total,
                                            "collected": len(ids),
                                            "fingerprint": fingerprint,
                                            "complete": "1" if complete else "0",
                                            "ts": datetime.now(timezone.utc).isoformat()})
        checkpoint.save_incomplete(incomplete)
    else:
        # частичная нарезка: резюм пере-нарежет с нуля (complete=0) и пересоберёт incomplete,
        # поэтому накопленный список тут — мёртвые данные; чистим, чтобы не путал.
        checkpoint.set_meta("complete", "0")
        checkpoint.save_incomplete([])
    return list(ids), ceiling, incomplete


def write_results(stats, checkpoint, universe_n, done, failed, incomplete, wall, started_iso,
                  target_n=None, gone=0, complete=None, run_done=None,
                  discovery_sec=None, per_car_sec=None):
    codes, total_req, total_bytes = stats.snapshot()

    def c(k):
        return codes.get(k, 0)
    enc_blocked = c(403) + c(429)
    ban_rate = round(100.0 * enc_blocked / total_req, 2) if total_req else 0.0
    run_count = run_done if run_done is not None else done
    per_car_wall = per_car_sec if per_car_sec is not None else wall
    rep = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "started_utc": started_iso,
        "wall_clock_sec": round(wall, 1),
        "wall_clock_human": _fmt_dur(wall),
        "discovery_sec": round(discovery_sec, 1) if discovery_sec is not None else None,
        "discovery_human": _fmt_dur(discovery_sec) if discovery_sec is not None else None,
        "per_car_sec": round(per_car_sec, 1) if per_car_sec is not None else None,
        "per_car_human": _fmt_dur(per_car_sec) if per_car_sec is not None else None,
        "validation_mode": bool(VALIDATE_CARS),
        "validation_requested": VALIDATE_CARS or None,
        "universe_ids": universe_n,
        "universe_complete": (complete if complete is not None else not incomplete),
        "list_count_at_slice": int(checkpoint.get_meta("count") or 0),
        "target_cars": target_n if target_n is not None else universe_n,
        "cars_done": done,
        "cars_gone": gone,        # 404/410 (удалены за время прогона) — терминально, не «провал»
        "cars_failed": failed,    # цель минус собранные/удалённые = реально не добрано
        "still_pending": failed,
        "requests_total": total_req,
        "status_breakdown": {
            "200": c(200), "403": c(403), "429": c(429),
            "5xx": sum(v for k, v in codes.items() if 500 <= k < 600),
            "network_errors_timeouts": c(-1),
            "low_speed_aborts": lowspeed_aborts(),   # из -1: обрывы зависшего тела (детектор сработал)
            "raw_codes": {str(k): v for k, v in sorted(codes.items())},
        },
        "ban_rate_pct": ban_rate,
        "ban_rate_formula": "(#403 + #429) / requests_total * 100",
        "bytes_total": total_bytes,
        "bytes_total_mb": round(total_bytes / 1e6, 2),
        # Per-car throughput excludes discovery; overall throughput keeps the old wall-clock view.
        "throughput_cars_per_min": (round(run_count / (per_car_wall / 60.0), 2)
                                    if per_car_wall > 0 and run_count else 0.0),
        "overall_throughput_cars_per_min": (round(run_count / (wall / 60.0), 2)
                                            if wall > 0 and run_count else 0.0),
        "cars_done_this_run": run_count,
        "incomplete_list_pages": incomplete[:200],   # {q, offset} остаток недобранных страниц
        "incomplete_list_pages_count": len(incomplete),
        "config": {
            "workers": WORKERS, "timeout": TIMEOUT, "net_retries": NET_RETRIES,
            "list_limit": LIST_LIMIT, "max_cars": MAX_CARS,
            "validate_cars": VALIDATE_CARS, "prebisect_count": PREBISECT_COUNT,
            "leaf_slack_pages": LEAF_SLACK_PAGES,
            "price_min": PRICE_MIN, "price_max": PRICE_MAX,
        },
    }
    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    return rep


def _safe_flush(checkpoint):
    """Best-effort flush чекпоинта (для panic-выхода). Любая ошибка/блокировка глушится — вызывающий
    поток джойнится с тайм-аутом, так что panic не зависнет, даже если Checkpoint._lock держит
    зависший главный поток."""
    try:
        checkpoint.flush()
    except Exception:  # noqa: BLE001 — выходим в любом случае
        pass


def _install_redacting_excepthook():
    """Даже неперехваченный traceback в stderr (главный ИЛИ воркер-поток) не должен
    вынести user:pass@ — оба хука прогоняем через _redact."""
    import traceback

    def hook(et, ev, tb):
        sys.stderr.write(_redact("".join(traceback.format_exception(et, ev, tb))))
    sys.excepthook = hook
    threading.excepthook = lambda a: sys.stderr.write(
        _redact("".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))))


def main():
    if not BACKFILL_PROXY:
        sys.exit("[backfill] ПРЕРВАНО: не задан BACKFILL_PROXY_URL/PILOT_PROXY_URL/PROXY_URL в .env.")
    try:
        _validate_proxy_url(BACKFILL_PROXY)
    except ProxyClientRequired as e:
        sys.exit(f"[backfill] ПРЕРВАНО: {e}")
    if WORKERS <= 0:
        sys.exit("[backfill] ПРЕРВАНО: BACKFILL_WORKERS должен быть >= 1.")
    if VALIDATE_CARS and MAX_CARS:
        sys.exit("[backfill] ПРЕРВАНО: выбери только один режим: "
                 "BACKFILL_VALIDATE_CARS или BACKFILL_MAX_CARS.")

    _install_redacting_excepthook()
    # in-process override прокси (нужен фабрике клиента). Файлы/плановый джоб не трогаются.
    config.PROXY_URL = BACKFILL_PROXY

    # Fail closed ДО storage.init() и любых HTTP-запросов: общий scraper factory умеет
    # откатываться на direct urllib, но backfill такой клиент никогда не принимает.
    try:
        client_name, base_get = _make_fail_closed_client()
    except ProxyClientRequired as e:
        sys.exit(f"[backfill] ПРЕРВАНО: {e}")

    try:
        _configure_sqlite_path()
    except ValueError as e:
        sys.exit(f"[backfill] ПРЕРВАНО: {e}")
    storage.init()  # idempotent DDL (CREATE/ADD COLUMN IF NOT EXISTS); description_ru не трогает
    # Таймаут — ПОСЛЕ выбора клиента: curl_cffi/requests понимают (connect, read)-tuple (отдельный
    # connect-cap + жёсткий total), urllib — только скаляр. scraper.get читает config.REQUEST_TIMEOUT
    # в момент запроса, так что присвоение применяется ко ВСЕМ запросам (слой 1 таймаута).
    config.REQUEST_TIMEOUT = _curl_timeout(client_name)
    # base_get с low-speed-обрывом зависшего тела (curl_cffi) — ДОПОЛНИТЕЛЬНЫЙ быстрый обрыв ВНУТРИ
    # HTTP_TIMEOUT, поверх транспортного total и python-сторожа. Для requests/urllib — без изменений.
    base_get = _build_base_get(client_name, base_get)
    stats = Stats()
    monitor = RequestMonitor()       # учёт завершений → независимый stall-критерий «запрос не вернулся»
    net_get = make_net_get(base_get, stats, monitor=monitor)  # слой 2: wall-clock дедлайн
    _ls = _low_speed_opts()
    _ls_txt = (f"low_speed={LOW_SPEED_LIMIT}B/s·{LOW_SPEED_TIME}s" if (_ls and client_name == "curl_cffi")
               else "low_speed=off")
    log(f"backend={storage.backend_name()} client={client_name} proxy=ON (скрыт) "
        f"workers={WORKERS} http_timeout={HTTP_TIMEOUT}s connect_timeout={CONNECT_TIMEOUT}s "
        f"net_retries={NET_RETRIES} stall_timeout={STALL_TIMEOUT}s max_hung={MAX_HUNG_THREADS} {_ls_txt}")

    stop_event = threading.Event()
    _sigcount = [0]

    def _sig(_signum, _frame):
        # 1-й сигнал — мягкая остановка (запросы теперь таймаутятся → Ctrl-C доедет за ≤дедлайн).
        # 2-й сигнал — ПРИНУДИТЕЛЬНЫЙ выход, на случай если что-то всё же залипло мимо сторожей.
        _sigcount[0] += 1
        if _sigcount[0] >= 2:
            log("второй сигнал — ПРИНУДИТЕЛЬНЫЙ выход (форс)")
            os._exit(130)
        log("получен сигнал — мягкая остановка, чекпоинт сохранится… (ещё раз Ctrl-C — форс-выход)")
        stop_event.set()
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    checkpoint = Checkpoint(CHECKPOINT_PATH)

    def _panic(diag):
        # последний backstop: кооперативный StallError не размотал главный поток (реально завис мимо
        # дедлайна) → флашим чекпоинт (листья уже персистились) и ПРИНУДИТЕЛЬНО выходим, а не висим.
        log(f"  ⛔ {_redact(diag)} — кооперативный стоп не сработал; ПРИНУДИТЕЛЬНЫЙ выход (чекпоинт сохранён)")
        # флаш в отдельном потоке с тайм-аутом: если главный поток завис ВНУТРИ sqlite-commit и держит
        # Checkpoint._lock, прямой flush() заблокировал бы и panic → НЕ выходим. Best-effort + форс-выход.
        flusher = threading.Thread(target=lambda: _safe_flush(checkpoint), daemon=True)
        flusher.start()
        flusher.join(2.0)
        os._exit(2)

    started_iso = datetime.now(timezone.utc).isoformat()
    t0 = time.monotonic()
    try:
        discovery_t0 = time.monotonic()
        if VALIDATE_CARS:
            universe, _ceiling, incomplete = build_validation_sample(
                net_get, checkpoint, stop_event, VALIDATE_CARS)
        else:
            universe, _ceiling, incomplete = build_universe(
                net_get, stats, checkpoint, stop_event, monitor=monitor, panic=_panic)
        discovery_sec = time.monotonic() - discovery_t0
        universe_n = len(universe)
        terminal = checkpoint.done_ids() | checkpoint.gone_ids()  # done + удалённые (404/410)
        pending = [i for i in universe if i not in terminal]
        if MAX_CARS:
            # эвристика: numeric Id растёт со временем → reverse=True берёт «новее» вперёд
            pending.sort(reverse=True)
            pending = pending[:MAX_CARS]
            log(f"ОГРАНИЧЕННЫЙ прогон: BACKFILL_MAX_CARS={MAX_CARS} → беру {len(pending)} id")
        validation_shortfall = bool(VALIDATE_CARS and len(pending) < VALIDATE_CARS)
        if validation_shortfall:
            log(f"  ⚠ validation sample короче цели: {len(pending)}/{VALIDATE_CARS} pending id")
        target = set(pending)  # что реально собираемся обработать в этом прогоне
        scope = "validation_sample" if VALIDATE_CARS else "вселенная"
        log(f"{scope}={universe_n} терминально(готово+удалено)={len(terminal)} "
            f"к обработке={len(pending)}")

        per_car_t0 = time.monotonic()
        run_done = 0  # собрано ИМЕННО в этом процессе (для честного throughput на резюме)
        if proxy_dead():
            # прокси умер ещё на нарезке → НЕ грайндим per-car (иначе тысячи failed + утечка потоков).
            log("прокси/сеть мертвы (cap зависших потоков) — пропускаю per-car фазу, прерываю ГРОМКО")
            stop_event.set()
        if pending and not stop_event.is_set():
            d, _f = run_pool(pending, net_get, stats, checkpoint, stop_event, label="main")
            run_done += d

        # доп. проходы по упавшим целевым id (сетевые промахи флакающего прокси).
        # gone (404/410) — терминально, в добор НЕ берём.
        for p in range(RETRY_PASSES):
            if stop_event.is_set():
                break
            term_now = checkpoint.done_ids() | checkpoint.gone_ids()
            retry = [i for i in checkpoint.failed_ids() if i not in term_now and i in target]
            if not retry:
                break
            log(f"добор упавших, проход {p + 1}/{RETRY_PASSES}: {len(retry)} id")
            d, _f = run_pool(retry, net_get, stats, checkpoint, stop_event, label=f"retry{p + 1}")
            run_done += d
        per_car_sec = time.monotonic() - per_car_t0

        wall = time.monotonic() - t0
        done_set = checkpoint.done_ids()
        gone_set = checkpoint.gone_ids()
        total_done = len(done_set)
        total_gone = len(gone_set & target)
        target_remaining = [i for i in target if i not in (done_set | gone_set)]
        universe_complete = checkpoint.get_meta("complete", "0") == "1"
        rep = write_results(stats, checkpoint, universe_n, total_done, len(target_remaining),
                            incomplete, wall, started_iso, target_n=len(target), gone=total_gone,
                            complete=universe_complete, run_done=run_done,
                            discovery_sec=discovery_sec, per_car_sec=per_car_sec)
        log("=" * 60)
        log(f"ИТОГ: готово {total_done} (цель {len(target)}, вселенная {universe_n}, "
            f"полная={universe_complete}), удалено(404/410) {total_gone}, "
            f"не добрано {len(target_remaining)}, недобрано страниц списка {len(incomplete)}, "
            f"бан-рейт {rep['ban_rate_pct']}%, {rep['bytes_total_mb']}MB, "
            f"per-car {rep['throughput_cars_per_min']} маш/мин, "
            f"discovery={rep['discovery_human']} per-car={rep['per_car_human']} "
            f"всего={rep['wall_clock_human']}")
        log(f"результат → {RESULTS_PATH}; чекпоинт → {CHECKPOINT_PATH} (резюмируемо)")
        log("=" * 60)
        # Validation intentionally leaves complete=0; its success gate is the requested bounded sample.
        scope_ok = ((not VALIDATE_CARS and universe_complete)
                    or (VALIDATE_CARS and not validation_shortfall))
        return 0 if (not target_remaining and scope_ok and not stop_event.is_set()) else 1
    finally:
        checkpoint.close()


if __name__ == "__main__":
    sys.exit(main())
