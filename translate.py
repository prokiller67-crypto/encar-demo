#!/usr/bin/env python3
"""Машинный перевод описаний (ko→ru) — кэширующий, идемпотентный, провайдеро-независимый.

Пишет ТОЛЬКО колонку description_ru точечным UPDATE по id (storage.update_description_ru) —
она ВНЕ CARS_COLUMNS, поэтому upsert скрейпера её НЕ перетирает. Переводит лишь те машины,
что показывает вид B (заполненные, last_seen DESC, кап 500), у кого description непустой,
description_ru пуст и id НЕ в ручном i18n_ru.DESC_RU. Повторный запуск переводит 0.

Провайдер/ключ из .env: MT_PROVIDER (default google), GOOGLE_TRANSLATE_API_KEY.
Нет ключа → "no MT key, skip", exit 0 (НЕ падать). Ошибки/лимиты (403/429/сеть) → лог +
мягкая остановка (уже переведённое сохранено в БД по батчам).

Запуск: python3 translate.py
"""
import json
import os
import sys

import config  # noqa: F401 — грузит .env (MT_PROVIDER, GOOGLE_TRANSLATE_API_KEY)
import i18n_ru
import storage

PROVIDER = os.environ.get("MT_PROVIDER", "google")
CAP = 500
MAX_BATCH = 50          # текстов за запрос
MAX_CHARS = 30000       # символов за запрос


class MTError(Exception):
    """Ошибка провайдера перевода (HTTP/лимит/формат)."""


# ───────────── провайдеро-независимый шов (deepl/microsoft добавить здесь) ─────────────
def translate_batch(texts, provider, key):
    """texts: list[str] (ko) -> list[str] (ru), порядок сохраняется."""
    if provider == "google":
        return _google_v2(texts, key)
    raise MTError(f"MT provider не реализован: {provider}")


def _google_v2(texts, key):
    from curl_cffi import requests as cffi
    r = cffi.post(
        "https://translation.googleapis.com/language/translate/v2",
        headers={"X-goog-api-key": key, "Content-Type": "application/json"},
        data=json.dumps({"q": texts, "source": "ko", "target": "ru", "format": "text"}),
        timeout=60,
    )
    if r.status_code != 200:
        raise MTError(f"HTTP {r.status_code}: {r.text[:200]}")
    trans = (r.json().get("data") or {}).get("translations") or []
    if len(trans) != len(texts):
        raise MTError(f"длина ответа {len(trans)} != запрошено {len(texts)}")
    return [t.get("translatedText", "") for t in trans]


# ──────────────────────────────── отбор и батчи ────────────────────────────────
def candidates():
    out = []
    for c in storage.recent_cars(CAP):
        if c.get("color") is None and c.get("my_accident_cnt") is None:
            continue  # незаполненная (старый парсер) — вид B её не показывает
        desc = (c.get("description") or "").strip()
        if not desc:
            continue
        if (c.get("description_ru") or "").strip():
            continue  # уже переведено → пропуск (идемпотентность)
        if c["id"] in i18n_ru.DESC_RU:
            continue  # ручной перевод — не трогаем
        out.append((c["id"], desc[:5000]))
    return out


def batches(items):
    cur, cur_chars = [], 0
    for cid, txt in items:
        if cur and (len(cur) >= MAX_BATCH or cur_chars + len(txt) > MAX_CHARS):
            yield cur
            cur, cur_chars = [], 0
        cur.append((cid, txt))
        cur_chars += len(txt)
    if cur:
        yield cur


def main():
    key = (os.environ.get("GOOGLE_TRANSLATE_API_KEY") or "").strip()
    if not key:
        print("[translate] no MT key, skip")
        return 0
    storage.init()
    cands = candidates()
    print(f"[translate] provider={PROVIDER} candidates={len(cands)}")
    if not cands:
        print("[translate] nothing to translate (идемпотентно, translated=0 chars=0)")
        return 0
    done = chars = 0
    try:
        for batch in batches(cands):
            ids = [c for c, _ in batch]
            texts = [t for _, t in batch]
            res = translate_batch(texts, PROVIDER, key)
            for cid, ru, src in zip(ids, res, texts):
                storage.update_description_ru(cid, ru)  # точечный UPDATE, сохраняем сразу
                done += 1
                chars += len(src)
            print(f"[translate] batch {len(batch)} ok (итого {done})")
    except Exception as e:  # noqa: BLE001 — мягкая остановка, exit 0; что успели — в БД
        print(f"[translate] мягкая остановка: {type(e).__name__}: {str(e)[:160]}")
    print(f"[translate] translated={done} chars={chars}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
