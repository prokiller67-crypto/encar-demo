#!/usr/bin/env python3
"""CLI-анализ живучести за 14-дневное окно. Три РАЗДЕЛЬНЫЕ корзины через
liveness.py (тот же, что у view.py — логика не дублируется).

  (a) чистые дни (ok)            — headline-метрика
  (b) сломалось (fail/degraded)
  (c) не исполнялось (нет строки — сон/выкл, НЕ бан)

Запуск:  python3 report.py
"""
import config
import liveness
import storage

GREEN, RED, GREY, BOLD, RESET = "\033[92m", "\033[91m", "\033[90m", "\033[1m", "\033[0m"
GLYPH = {"ok": (GREEN, "█"), "broken": (RED, "█"), "none": (GREY, "░")}


def main():
    res = liveness.compute(config.DB_PATH, window_days=config.WINDOW_DAYS)
    c = res["counts"]

    print(f"\n{BOLD}=== Encar scraper — живучесть за {res['window_days']} дней "
          f"(по {res['today']}) ==={RESET}\n")

    # Полоска по дням
    bar = "".join(f"{GLYPH[d['state']][0]}{GLYPH[d['state']][1]}{RESET}" for d in res["days"])
    print("  " + bar)
    print(f"  {res['days'][0]['date']}  …  {res['days'][-1]['date']}\n")

    # HEADLINE
    print(f"{BOLD}HEADLINE: чистые дни {res['headline']}  "
          f"({res['headline_ratio']*100:.0f}%){RESET}\n")

    # Три раздельные корзины
    print(f"{GREEN}(a) ЧИСТЫЕ ДНИ (ok):        {c['ok']:>2}{RESET}  {', '.join(res['clean_days']) or '—'}")
    print(f"{RED}(b) СЛОМАЛОСЬ (fail/degr):  {c['broken']:>2}{RESET}  {', '.join(res['broken_days']) or '—'}")
    print(f"{GREY}(c) НЕ ИСПОЛНЯЛОСЬ (нет стр):{c['none']:>2}{RESET}  {', '.join(res['missing_days']) or '—'}")
    print(f"\n  {GREY}Серый ≠ бан: ноут спал/выключен в момент триггера → строки за этот день нет.{RESET}")
    print(f"  {GREY}Это «не исполнялось», а не «скрейпер умер».{RESET}\n")

    # Последние прогоны (через шов storage)
    try:
        rows = storage.recent_runs(10)
    except Exception:  # noqa: BLE001
        rows = []

    if rows:
        print(f"{BOLD}Последние прогоны:{RESET}")
        print(f"  {'ts_start':<20} {'status':<9} {'rec':>4} {'http':>5}  error")
        for r in rows:
            st = r["status"]
            rec, http, err = r["records_collected"], r["last_http_code"], r["error_msg"]
            col = {"ok": GREEN, "degraded": RED, "fail": RED}.get(st, "")
            print(f"  {r['ts_start']:<20} {col}{st:<9}{RESET} {rec if rec is not None else '-':>4} "
                  f"{http if http is not None else '-':>5}  {(err or '')[:50]}")
    else:
        print(f"{GREY}Прогонов ещё нет — запусти: python3 scraper.py{RESET}")
    print()


if __name__ == "__main__":
    main()
