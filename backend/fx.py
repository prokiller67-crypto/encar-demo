"""Курс KRW→RUB для пересчёта цены (карточка/каталог показывают ₩ и ₽).

Живой курс тянем с open.er-api.com (тот же источник, что зафиксирован в i18n_ru), кэшируем в
памяти на TTL. Фолбэк — зашитое значение i18n_ru.FX_KRW_RUB, чтобы продукт не зависел от внешнего
сервиса (риск №1 заявки: не зависеть от сбора/сети в реальном времени). Сеть не обязательна.
"""
import json
import os
import sys
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import i18n_ru  # noqa: E402 — FX_KRW_RUB (фолбэк-курс), FX_DATE, FX_SOURCE

TTL_SEC = 6 * 3600
_URL = "https://open.er-api.com/v6/latest/KRW"
_cache = {"rate": None, "ts": 0.0, "source": None, "date": None}


def _fetch_live():
    """KRW→RUB с open.er-api.com. Ошибка/сеть недоступна → None (уходим на фолбэк)."""
    try:
        req = urllib.request.Request(_URL, headers={"User-Agent": "encar-catalog/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        rate = (data.get("rates") or {}).get("RUB")
        if rate and rate > 0:
            return float(rate), data.get("time_last_update_utc") or "live"
    except Exception:  # noqa: BLE001 — любой сбой → фолбэк на зашитый курс
        pass
    return None, None


def get_rate():
    """Текущий KRW→RUB (кэш TTL). Возвращает dict: rate, source, date."""
    now = time.time()
    if _cache["rate"] is not None and (now - _cache["ts"]) < TTL_SEC:
        return {"rate": _cache["rate"], "source": _cache["source"], "date": _cache["date"]}
    rate, when = _fetch_live()
    if rate is None:
        rate = float(i18n_ru.FX_KRW_RUB)
        source, date = i18n_ru.FX_SOURCE + " (фолбэк)", i18n_ru.FX_DATE
    else:
        source, date = _URL, when
    _cache.update(rate=rate, ts=now, source=source, date=date)
    return {"rate": rate, "source": source, "date": date}


def krw_to_rub(price_krw):
    """Цена в вонах → рубли (целое) по текущему курсу. None → None."""
    if price_krw is None:
        return None
    return int(round(float(price_krw) * get_rate()["rate"]))
