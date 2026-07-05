"""ЕДИНЫЙ хелпер живучести (только stdlib).

Одна функция считает ТРИ корзины за окно дат из таблицы runs. Импортируется И
report.py, И view.py — чтобы CLI и HTML НИКОГДА не разошлись. Логика живёт здесь
и только здесь; дублировать в двух местах запрещено.

Корзины (по КАЖДОЙ дате окна):
  (a) есть строка со status='ok'         → «чистый день»     (зелёный)
  (b) есть строки, но ни одной 'ok'      → «сломалось»       (красный)  fail/degraded
  (c) строки за дату НЕТ                  → «не исполнялось»  (серый)    сон/выкл ≠ бан

ВАЖНО: серый (нет строки) — это «ноут спал/выключен», а НЕ бан. Поэтому три
корзины разнесены, и headline = чистые дни / окно, а не «1 - сломалось».
"""
from datetime import date, timedelta

import storage


def compute(db_path, window_days=14, today=None):
    """Возвращает структуру по окну в [today-window_days+1 .. today].

    {
      'window_days': int,
      'today': 'YYYY-MM-DD',
      'days': [ {'date': 'YYYY-MM-DD', 'state': 'ok'|'broken'|'none',
                 'runs': int, 'statuses': [..]} , ... ],   # по возрастанию даты
      'clean_days':   [dates],   # (a)
      'broken_days':  [dates],   # (b)
      'missing_days': [dates],   # (c)
      'counts': {'ok': n, 'broken': n, 'none': n},
      'headline': 'X / window',
      'headline_ratio': float,
    }
    """
    if today is None:
        today = date.today()
    elif isinstance(today, str):
        today = date.fromisoformat(today)

    start = today - timedelta(days=window_days - 1)

    # date(ts_start) -> список статусов (через шов storage, бэкенд-агностично)
    by_date = {}
    try:
        for d, status in storage.runs_in_window(start.isoformat(), today.isoformat()):
            by_date.setdefault(d, []).append((status or "").lower())
    except Exception:  # noqa: BLE001 — БД нет/недоступна → всё «не исполнялось»
        by_date = {}

    days = []
    clean, broken, missing = [], [], []
    for i in range(window_days):
        d = (start + timedelta(days=i)).isoformat()
        statuses = by_date.get(d, [])
        if not statuses:
            state = "none"
            missing.append(d)
        elif any(s == "ok" for s in statuses):
            state = "ok"
            clean.append(d)
        else:
            state = "broken"
            broken.append(d)
        days.append({"date": d, "state": state, "runs": len(statuses), "statuses": statuses})

    counts = {"ok": len(clean), "broken": len(broken), "none": len(missing)}
    return {
        "window_days": window_days,
        "today": today.isoformat(),
        "days": days,
        "clean_days": clean,
        "broken_days": broken,
        "missing_days": missing,
        "counts": counts,
        "headline": f"{counts['ok']} / {window_days}",
        "headline_ratio": counts["ok"] / window_days if window_days else 0.0,
    }
