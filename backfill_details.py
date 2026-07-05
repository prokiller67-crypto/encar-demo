#!/usr/bin/env python3
"""Re-parse новых полей (make/description/photo_urls) для УЖЕ сохранённых машин
через здоровый detail-эндпоинт (200). НЕ трогает list (сейчас 500). Идемпотентно
по id (UPSERT сохраняет first_seen). Используется как проверка Фазы A без list.

Запуск:  python3 backfill_details.py [limit]
"""
import json
import sys

import config
import scraper
import storage


def main(limit=1000):
    storage.init()
    ids = [c["id"] for c in storage.recent_cars(limit)]
    name, get = scraper._make_client()
    print(f"[backfill] reparse {len(ids)} ids via {name}, backend={storage.backend_name()}")
    state = {"last_code": None}
    ts = scraper.now_iso()
    ok = 0
    for i, cid in enumerate(ids, 1):
        url = config.DETAIL_URL.format(id=cid)
        try:
            text = scraper.fetch(get, url, state)
            d = json.loads(text)
        except Exception as e:  # noqa: BLE001
            print(f"  [{i}/{len(ids)}] {cid} SKIP {e}")
            continue
        parsed = scraper.parse_detail(d)
        storage.upsert_cars([scraper.build_row(cid, text, parsed, ts)])
        ok += 1
        print(f"  [{i}/{len(ids)}] {cid} {parsed['make']} {parsed['model']} "
              f"photos={parsed['_photo_count']} desc={'Y' if parsed['description'] else 'N'}")
    print(f"[backfill] reparsed_ok={ok}/{len(ids)} last_http={state['last_code']}")
    return ok


if __name__ == "__main__":
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    main(lim)
