#!/usr/bin/env python3
"""Юнит-тесты backfill.py — БЕЗ сети и Postgres (всё мокается).

Запуск:  .venv/bin/python3 test_backfill.py
Покрывает: redact, build_q, нарезку (покрытие/дедуп/SliceError/эскалацию измерений),
устойчивость списка к флаку (collect не обрывает срез, добор дыр, []=конец),
инкрементальную нарезку + мягкую остановку, 404→gone, бан-рейт без -1, чекпоинт, run_pool.
"""
import json
import os
import re
import sys
import tempfile
import threading
from urllib.parse import unquote

# ПОЛНОСТЬЮ ФЕЙКОВЫЙ прокси (host .invalid, креды не настоящие) — проверяем маскировку,
# в т.ч. литерал '@' внутри пароля. НИКАКИХ реальных кредов в репозитории.
os.environ["BACKFILL_PROXY_URL"] = "http://FAKEUSER:FAKE@PWD_x@proxy.invalid:12321"
os.environ["BACKFILL_WORKERS"] = "4"
os.environ["BACKFILL_MONITOR_SEC"] = "1"
os.environ["BACKFILL_NET_RETRIES"] = "3"
os.environ["BACKFILL_LIST_LIMIT"] = "50"
# высокий потолок брошенных потоков, чтобы обычные timeout-тесты не задевали cap случайно
# (тест cap'а ставит свой малый предел локально через backfill.MAX_HUNG_THREADS).
os.environ["BACKFILL_MAX_HUNG_THREADS"] = "1000"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config      # noqa: E402,F401
import scraper     # noqa: E402
import storage     # noqa: E402
import backfill    # noqa: E402

scraper.sleep_jitter = lambda: None
PASS = []


def ok(n):
    PASS.append(n)
    print(f"  ✓ {n}")


def _off(url):
    m = re.search(r"\|ModifiedDate\|(\d+)\|(\d+)", unquote(url))
    return int(m.group(1)), int(m.group(2))


# ── _redact: //форма, бессхемная форма, точные литералы кредов ────────────────
assert backfill._redact("x //FAKEUSER:FAKE@PWD_x@proxy.invalid:12321/p y") == "x //***:***@proxy.invalid:12321/p y"
assert "FAKE@PWD" not in backfill._redact("HTTPSConnectionPool(host='FAKEUSER:FAKE@PWD_x@h', port=8080)")
assert backfill._redact("creds FAKEUSER and FAKE@PWD_x leaked") == "creds *** and *** leaked"
assert backfill._redact("clean http://api.encar.com/v1") == "clean http://api.encar.com/v1"
ok("_redact: //форма + бессхемная + точные литералы user/pass; чистый URL не тронут")

# ── build_q ───────────────────────────────────────────────────────────────────
assert backfill.build_q({"Price": ("range", 0, 999), "Year": ("range", 201001, 201512)}) == \
    "(And.Hidden.N._.CarType.A._.Price.range(0..999)._.Year.range(201001..201512).)"
ok("build_q собирает SmartSearch с range-предикатами")

# ── probe_offset_ceiling ──────────────────────────────────────────────────────
SIM = 1000
ceil = backfill.probe_offset_ceiling(
    lambda off, lim: (list(range(off, off + lim)) if off < SIM else []), 50, hard_cap=20000)
assert 900 <= ceil <= 1100, ceil
ok(f"probe_offset_ceiling ≈ {ceil} (симуляция {SIM})")

# ── discover_universe: покрытие + дедуп + on_leaf инкрементально ──────────────
N = 400
inv = {1000 + i: {"Price": (i * 37) % 5000, "Year": 201001 + (i % 120)} for i in range(N)}


def _m(it, f):
    return all(s[1] <= it[fl] <= s[2] for fl, s in f.items() if s[0] == "range")


leaf_ids = set()
got = backfill.discover_universe(
    lambda f: sum(_m(it, f) for it in inv.values()),
    lambda f, c: [i for i, it in inv.items() if _m(it, f)],
    ceiling=10, dims=[("Price", 0, 5000), ("Year", 201001, 202012)],
    on_leaf=lambda g: leaf_ids.update(g))
assert got == set(inv) and len(got) == N and leaf_ids == set(inv)
ok(f"discover_universe: полное покрытие {N} id + on_leaf инкрементально")

# ── дорогие машины (цена выше старого потолка 300k) ПОПАДАЮТ в нарезку при PRICE_CAP ──
inv_hi = {1: {"Price": 50, "Year": 201001}, 2: {"Price": 450000, "Year": 202005},
          3: {"Price": 1500000, "Year": 202301}}  # 4.5/15 млрд ₩ — supercars
got_hi = backfill.discover_universe(
    lambda f: sum(_m(it, f) for it in inv_hi.values()),
    lambda f, c: [i for i, it in inv_hi.items() if _m(it, f)],
    ceiling=2, dims=[("Price", 0, backfill.PRICE_CAP)])
assert got_hi == {1, 2, 3}, got_hi
ok("discover_universe: дорогие машины выше 300k 만원 покрыты (PRICE_CAP поднят)")

# ── Performance-only pre-bisect: do not paginate a known-large root slice ─────
pre_inv = {i: (0 if i <= 100 else 1) for i in range(1, 201)}
pre_collect_ranges = []


def pre_count(filters):
    spec = filters.get("Price", ("range", 0, 1))
    return sum(spec[1] <= price <= spec[2] for price in pre_inv.values())


def pre_collect(filters, cnt):
    spec = filters["Price"]
    pre_collect_ranges.append((spec[1], spec[2], cnt))
    return {car_id for car_id, price in pre_inv.items() if spec[1] <= price <= spec[2]}


pre_ids = backfill.discover_universe(
    pre_count, pre_collect, ceiling=1000, dims=[("Price", 0, 1)], prebisect_count=100)
assert pre_ids == set(pre_inv)
assert pre_collect_ranges == [(0, 0, 100), (1, 1, 100)], pre_collect_ranges
ok("discover_universe: pre-bisect делит Count>threshold до pagination, coverage листьев сохранён")

# ── _coverage_ok: недобор vs Count ловится (high-фикс: complete учитывает покрытие) ──
assert backfill._coverage_ok(100, 100) and backfill._coverage_ok(99, 100, tol=0.02)
assert not backfill._coverage_ok(50, 100, tol=0.02)   # дыра 50% → НЕ complete
assert backfill._coverage_ok(0, 0)                     # пустой инвентарь = ок
ok("_coverage_ok: недобор сверх допуска → НЕ complete (дыра не выдаётся за полную вселенную)")

# ── SliceError на игнор-фасете; NeedMoreDimensions при исчерпании измерений ────
try:
    backfill.discover_universe(lambda f: 100, lambda f, c: [], 10, [("Price", 0, 5000)])
    assert False
except backfill.SliceError:
    pass
# одно «значение» поля Price даёт >ceiling, измерений больше нет → NeedMoreDimensions
try:
    backfill.discover_universe(lambda f: 50, lambda f, c: [], 10, [("Price", 7, 7)])
    assert False
except backfill.NeedMoreDimensions:
    pass
ok("discover_universe: SliceError (игнор-фасет) и NeedMoreDimensions (измерения кончились)")

# ── should_stop → StopSlicing (мягкая остановка нарезки) ──────────────────────
try:
    backfill.discover_universe(lambda f: 5, lambda f, c: [1, 2], 10,
                               [("Price", 0, 10)], should_stop=lambda: True)
    assert False
except backfill.StopSlicing:
    pass
ok("discover_universe: should_stop → StopSlicing (для частичного сохранения)")

# ── ПЛАТО (КОРЕНЬ ФИКСА): collect_fn отдаёт < Count (дубли sort=ModifiedDate, плато ───────
# уникальных НИЖЕ потолка) → coverage-driven форсирует бисекцию, пока КАЖДЫЙ лист не наберёт
# свой Count → полное покрытие. Потолок ВЫШЕ Count (ceiling=10000) — старый ceiling-driven
# принял бы недобор молча; новый — нет. ─────────────────────────────────────────────────
PLAT = 50
pinv = {i: {"Price": i} for i in range(1, 301)}            # 300 машин, цена=id (спред 1..300)


def _pcount(f):
    return sum(_m(it, f) for it in pinv.values())


def _pcollect(f, c):
    m = sorted(i for i, it in pinv.items() if _m(it, f))
    return m[:PLAT]                                         # ПЛАТО: max PLAT уникальных, дальше дубли


pleaf = set()
pids = backfill.discover_universe(_pcount, _pcollect, ceiling=10000,
                                  dims=[("Price", 1, 300)], on_leaf=pleaf.update)
assert pids == set(pinv) and pleaf == set(pinv), (len(pids), len(pleaf))
ok(f"discover_universe: ПЛАТО (collect<Count при потолке ВЫШЕ Count) → бисекция → 100% покрытие {len(pids)}")

# ── ПЛАТО в min-окне (одиночное значение поля) + измерения кончились → NeedMoreDimensions ─
# (узкое окно стабильно недобирает Count → падаем ГРОМКО, неполную вселенную не выдаём) ───
try:
    backfill.discover_universe(lambda f: 80, lambda f, c: list(range(40)),
                               ceiling=10000, dims=[("Price", 5, 5)])
    assert False
except backfill.NeedMoreDimensions:
    pass
ok("discover_universe: плато не лечится (min-окно, измерения кончились) → NeedMoreDimensions (громко)")

# ── collect_fn НЕ обрывает срез на провале страницы + recover + []=конец ──────
SLICE_TOTAL = 200
fail_off = {100}


def list_base(url, headers=None):
    off, lim = _off(url)
    if "0|1" in unquote(url):
        return 200, json.dumps({"Count": SLICE_TOTAL, "SearchResults": []})
    if off in fail_off:
        raise ConnectionError("flaky")
    if off >= SLICE_TOTAL:
        return 200, json.dumps({"SearchResults": []})
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})


net = backfill.make_net_get(list_base, backfill.Stats(), max_attempts=3, sleeper=lambda s: None)
inc = []
_, collect_fn, fetch_page = backfill.make_list_io(net, [100000], inc)
ids, trunc = collect_fn({}, SLICE_TOTAL)
assert len(ids) == 150 and 100 not in ids and 150 in ids and 199 in ids and trunc is False
assert len(inc) == 1 and inc[0]["offset"] == 100   # транзиентная None-дыра — одна страница
fail_off.clear()
assert backfill.recover_incomplete(inc, fetch_page, ids) == [] and len(ids) == SLICE_TOTAL and 100 in ids
ok("collect_fn не теряет хвост при провале страницы; recover добирает дыру; []=конец (truncated=False)")


# ── collect_fn: срез ВЫРОС между count и сбором (cnt устарел) → []-терминатор берёт всё ──
def grow_base(url, headers=None):
    off, lim = _off(url)
    if off >= 200:                       # реальных строк 200, хотя cnt передан 80
        return 200, json.dumps({"SearchResults": []})
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})


gnet = backfill.make_net_get(grow_base, backfill.Stats(), 3, sleeper=lambda s: None)
ginc = []
_, gcollect, _ = backfill.make_list_io(gnet, [100000], ginc)
gids, gtrunc = gcollect({}, 80)          # устаревший cnt=80, реально 200
assert len(gids) == 200 and gtrunc is False and ginc == [], (len(gids), gtrunc, ginc)
ok("collect_fn: срез вырос (cnt устарел) → []-терминатор собирает весь хвост, не обрезает по cnt")

# ── Per-leaf Count budget prevents a global-ceiling duplicate scan ───────────
budget_offsets = []


def budget_base(url, headers=None):
    off, lim = _off(url)
    budget_offsets.append(off)
    if off < 1000:
        rows = range(off, off + lim)
    else:
        rows = range(lim)  # full duplicate pages forever after all 1000 unique IDs
    return 200, json.dumps({"SearchResults": [{"Id": i} for i in rows]})


budget_net = backfill.make_net_get(budget_base, backfill.Stats(), 3, sleeper=lambda s: None)
_, budget_collect, _ = backfill.make_list_io(budget_net, [12800], [])
budget_ids, budget_truncated = budget_collect({}, 1000)
assert budget_ids == set(range(1000)) and budget_truncated is False
assert budget_offsets == list(range(0, 1200, 50)), budget_offsets  # 20 Count + 1 slack + 3 probes
ok("collect_fn: leaf Count=1000 bounded до 24 pages при global ceiling=12800 (не 256)")


# ── collect_fn: упёрлись в потолок, а за ним ЕСТЬ новые id (проба за cap нашла невиденные) ──────
# ⇒ truncated=True ⇒ discover_universe НЕ примет лист по coverage (cnt устарел), а до-бисектит.
# incomplete тут НЕ пишется (хвост лечит бисекция, не recover). ─────────────────────────────────
def never_empty(url, headers=None):
    off, lim = _off(url)
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})  # всегда НОВЫЕ id


bnet = backfill.make_net_get(never_empty, backfill.Stats(), 3, sleeper=lambda s: None)
binc = []
_, bcollect, _ = backfill.make_list_io(bnet, [100], binc)   # потолок offset = 100
bids, btrunc = bcollect({}, 80)   # устаревший cnt=80, но срез дорос выше потолка
assert len(bids) == 250 and btrunc is True and binc == [], (len(bids), btrunc, binc)
ok("collect_fn: probe сохраняет новые id + truncated=True (до-бисектит), incomplete не пишет")


# ── collect_fn: потолок, но за ним только ДУБЛИ (плато sort=ModifiedDate) → truncated=False ──────
# (проба за cap не дала новых id); недобор (got<Count) ловит coverage-check в discover_universe. ──
REACH = 100   # уникальные id на offset'ах [0..REACH), дальше — дубли (кратно LIST_LIMIT=50)


def dup_plateau(url, headers=None):
    off, lim = _off(url)
    if off < REACH:
        return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})  # 0..REACH-1
    return 200, json.dumps({"SearchResults": [{"Id": j} for j in range(lim)]})  # дубли 0..lim-1 (уже собраны)


dnet = backfill.make_net_get(dup_plateau, backfill.Stats(), 3, sleeper=lambda s: None)
dinc = []
_, dcollect, _ = backfill.make_list_io(dnet, [200], dinc)    # потолок offset = 200 (выше REACH)
dids, dtrunc = dcollect({}, 1000)
assert len(dids) == REACH and dtrunc is False and dinc == [], (len(dids), dtrunc, dinc)  # дубли роста не дали
ok("collect_fn: потолок с дубль-плато (проба за cap = дубли) → truncated=False (недобор ловит coverage)")


# ── collect_fn: реальный конец РОВНО на потолке (полными страницами, [] ровно на cap) → проба ────
# за cap возвращает [] → truncated=False, лист принимается БЕЗ ложной бисекции/incomplete. ───────
def end_at_cap(url, headers=None):
    off, lim = _off(url)
    if off >= 100:                                           # ровно 100 строк (= потолок), дальше []
        return 200, json.dumps({"SearchResults": []})
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})


enet = backfill.make_net_get(end_at_cap, backfill.Stats(), 3, sleeper=lambda s: None)
einc = []
_, ecollect, _ = backfill.make_list_io(enet, [100], einc)   # потолок = 100 = число строк
egot, etrunc = ecollect({}, 100)
assert len(egot) == 100 and etrunc is False and einc == [], (len(egot), etrunc, einc)
ok("collect_fn: реальный конец РОВНО на потолке (проба за cap = []) → truncated=False (без ложной бисекции)")


# ── collect_fn: проба за потолком ПРОВАЛИЛАСЬ (None после ретраев) → консервативно truncated=True ─
# (не смогли проверить хвост → лучше до-бисектить, чем молча принять возможный недобор). ──────────
def cap_then_flaky(url, headers=None):
    off, lim = _off(url)
    if off >= 100:                                           # проба за потолком стабильно флакает
        raise ConnectionError("flaky probe")
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})


fnet = backfill.make_net_get(cap_then_flaky, backfill.Stats(), max_attempts=2, sleeper=lambda s: None)
finc = []
_, fcollect, _ = backfill.make_list_io(fnet, [100], finc)
fgot, ftrunc = fcollect({}, 100)
assert len(fgot) == 100 and ftrunc is True, (len(fgot), ftrunc)
ok("collect_fn: проба за потолком провалилась (None) → truncated=True (консервативно до-бисектит)")


# ── collect_fn: дубли РОВНО на потолке, а новые id — на странице ДАЛЬШЕ (churn переупорядочил) → ──
# многостраничная проба (PROBE_PAGES) ловит truncated=True; одностраничная проба пропустила бы. ──
def dup_then_new(url, headers=None):
    off, lim = _off(url)
    if off < 100:                                            # [0..100) — реальные
        return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})
    if off == 100:                                           # РОВНО на потолке — дубли (переупорядочение)
        return 200, json.dumps({"SearchResults": [{"Id": j} for j in range(lim)]})
    return 200, json.dumps({"SearchResults": [{"Id": 1000 + off + j} for j in range(lim)]})  # дальше — НОВЫЕ


gnnet = backfill.make_net_get(dup_then_new, backfill.Stats(), 3, sleeper=lambda s: None)
gninc = []
_, gncollect, _ = backfill.make_list_io(gnnet, [100], gninc)   # потолок = 100
gngot, gntrunc = gncollect({}, 80)
assert len(gngot) == 200 and gntrunc is True and gninc == [], (len(gngot), gntrunc, gninc)
ok("collect_fn: дубли на потолке + новые id дальше → probe сохраняет новые id и ставит truncated=True")


# ── ИНТЕГРАЦИЯ: реальные count_fn/collect_fn (make_list_io) + бэкенд-симулятор ПЛАТО ──────
# (sort=ModifiedDate отдаёт max PLATEAU уникальных, дальше крутит дубли до потолка) →
# discover_universe обязан до-бисектить срез по Price до 100% покрытия, без ложного incomplete.
PLATEAU = 100
PINV = {1000 + i: i for i in range(260)}                    # id -> цена 0..259 (спред)


def _qrange(url):
    m = re.search(r"Price\.range\((\d+)\.\.(\d+)\)", unquote(url))
    return (int(m.group(1)), int(m.group(2))) if m else (0, 10 ** 9)


def plateau_base(url, headers=None):
    off, lim = _off(url)
    lo, hi = _qrange(url)
    matching = sorted((i for i, p in PINV.items() if lo <= p <= hi), reverse=True)
    if (off, lim) == (0, 1):                                # count-проба (offset|limit = 0|1)
        return 200, json.dumps({"Count": len(matching), "SearchResults": []})
    reachable = matching[:PLATEAU]                          # уникальных не больше PLATEAU
    if off < len(reachable):
        window = reachable[off:off + lim]
    elif len(matching) > PLATEAU:
        window = reachable[:lim]                            # ПЛАТО: Count > достижимого → API крутит дубли
    else:
        window = []                                         # достижимо == Count → реальный конец среза ([])
    return 200, json.dumps({"SearchResults": [{"Id": i} for i in window]})


plnet = backfill.make_net_get(plateau_base, backfill.Stats(), 3, sleeper=lambda s: None)
plinc = []
pl_count, pl_collect, _ = backfill.make_list_io(plnet, [300], plinc)   # потолок/cap = 300
assert pl_count({}) == 260                                  # весь инвентарь
_pl_got0, _pl_tr0 = pl_collect({}, 260)
assert len(_pl_got0) == PLATEAU and _pl_tr0 is False        # одиночный срез на плато (за cap — дубли)
pl_leaf = set()
pl_ids = backfill.discover_universe(pl_count, pl_collect, ceiling=300,
                                    dims=[("Price", 0, 259)], on_leaf=pl_leaf.update)
assert pl_ids == set(PINV) and pl_leaf == set(PINV), (len(pl_ids), len(PINV))
assert plinc == []                                          # cap-hit/плато НЕ пишет incomplete
ok(f"интеграция: плато collect<Count → coverage-бисекция → 100% ({len(pl_ids)}), без ложного incomplete")


# ── ЛИСТОВОЙ допуск СТРОЖЕ глобального: мягкое плато ~1% (ВНУТРИ global 2%, ВНЕ leaf 0.5%) ─────
# ловится per-leaf и до-бисектится до 100% — иначе по дизъюнктным листьям недобор накопился бы
# и обманул бы глобальный guard (тот же tol на обоих уровнях = баг). ──────────────────────────
inv1k = {i: {"Price": i} for i in range(1000)}
CAP1 = 990                                                  # плато: max 990 уникальных (недобор 1%)


def _c1count(f):
    return sum(_m(it, f) for it in inv1k.values())


def _c1collect(f, c):
    return sorted(i for i, it in inv1k.items() if _m(it, f))[:CAP1]


ids_leaf = backfill.discover_universe(_c1count, _c1collect, ceiling=100000, dims=[("Price", 0, 999)])
assert ids_leaf == set(inv1k), len(ids_leaf)               # листовой 0.5% ловит 1%-плато → 100%
ids_glob = backfill.discover_universe(_c1count, _c1collect, ceiling=100000,
                                      dims=[("Price", 0, 999)], coverage_tol=0.02)
assert len(ids_glob) == CAP1, len(ids_glob)                # при щедром 2% то же плато проскользнуло бы молча
ok("discover_universe: листовой допуск строже глобального — 1%-плато ловится (0.5%), при 2% проскочило бы")

# ── try_leaf: truncated=True ПЕРЕКРЫВАЕТ coverage_ok — лист с полным got, но упёршийся в потолок ──
# (хвост за потолком есть, cnt мог устареть), НЕ принимается молча, а до-бисектится → 100%. Это и
# есть фикс churn-обрезки: даже когда got добрал бы порог, truncated форсирует бисекцию. ─────────
def _tcollect(f, c):
    s = f.get("Price")
    lo, hi = (s[1], s[2]) if s and s[0] == "range" else (0, 199)
    m = set(range(lo, hi + 1))
    return (m, len(m) > 100)               # широкий срез: отдаём всё, но СИГНАЛИМ truncated


tids = backfill.discover_universe(
    lambda f: (f["Price"][2] - f["Price"][1] + 1) if f.get("Price") else 200,
    _tcollect, ceiling=100000, dims=[("Price", 0, 199)])
assert tids == set(range(200)), len(tids)
ok("try_leaf: truncated=True перекрывает coverage (лист до-бисектится, не принимается молча) → 100%")

# ── Fix B: недооценённый потолок (cnt>ceiling, но атом РЕАЛЬНО перечислим целиком) → ──────────
# последний try_leaf в descend принимает лист, а не падает ложным NeedMoreDimensions ──────────
got_under = backfill.discover_universe(lambda f: 5, lambda f, c: [1, 2, 3, 4, 5],
                                       ceiling=2, dims=[("Price", 7, 7)])
assert got_under == {1, 2, 3, 4, 5}, got_under
ok("discover_universe: недооценённый потолок (cnt>ceiling, атом перечислим) → последний try_leaf принимает")

# ── Fix B НЕ маскирует настоящий недобор: атом cnt>ceiling и реально на плато → NeedMoreDimensions
try:
    backfill.discover_universe(lambda f: 80, lambda f, c: list(range(40)),
                               ceiling=10, dims=[("Price", 7, 7)])
    assert False
except backfill.NeedMoreDimensions:
    pass
ok("discover_universe: атом cnt>ceiling и реально на плато (collect<cnt) → NeedMoreDimensions (Fix B не маскирует)")


# ── MAX_SLICES: неизлечимое плато при широком диапазоне (count бисектит верно, collect стабильно ─
# недобирает) → счётчик срезов взрывается → предохранитель SliceError (а не молчаливый недобор) ──
def _ms_range(f):
    s = f.get("Price")
    return (s[1], s[2]) if s and s[0] == "range" else (0, 1023)


def _ms_count(f):
    lo, hi = _ms_range(f)
    return hi - lo + 1                                      # корректная бисекция (половины дизъюнктны)


try:
    backfill.discover_universe(_ms_count, lambda f, c: [0], ceiling=100000,
                               dims=[("Price", 0, 1023)], max_slices=5)
    assert False
except backfill.SliceError as e:
    assert "предел срезов" in str(e), str(e)
ok("discover_universe: неизлечимое плато → предохранитель MAX_SLICES → SliceError (не молчит)")


# ── SliceError на ВЛОЖЕННОМ split (не только первом): Price делится ВЕРНО (count убывает), а ────
# ModifiedDate (наименее проверенный range-формат) ИГНОРИРУЕТСЯ API → нарезка по нему не уменьшает
# Count → ловим громко на под-диапазоне, а не молча недобираем. collect=[] (всё на плато). ──────
def _ns_count(f):
    s = f.get("Price")
    lo, hi = (s[1], s[2]) if s and s[0] == "range" else (0, 63)
    return hi - lo + 1                                      # зависит ТОЛЬКО от Price; ModifiedDate игнор


try:
    backfill.discover_universe(_ns_count, lambda f, c: [], ceiling=10,
                               dims=[("Price", 0, 63), ("ModifiedDate", 19900101, 20991231)])
    assert False
except backfill.SliceError:
    pass
ok("discover_universe: игнор-фасет на ВЛОЖЕННОМ split (ModifiedDate) → SliceError (проверка на каждом split)")


# ── build_universe e2e: ОРКЕСТРАТОР целиком — probe потолка → coverage-нарезка (leaf-tol) → ─────
# recover → глобальный guard → complete='1'. Бэкенд-плато (как у Encar), полное покрытие достижимо.
BU = {5000 + i: i for i in range(240)}                      # 240 машин, цена 0..239 (спред)
BU_PLAT = 80                                                # API отдаёт max 80 уникальных/срез


def bu_base(url, headers=None):
    off, lim = _off(url)
    lo, hi = _qrange(url)
    matching = sorted((i for i, p in BU.items() if lo <= p <= hi), reverse=True)
    if (off, lim) == (0, 1):
        return 200, json.dumps({"Count": len(matching), "SearchResults": []})
    reachable = matching[:BU_PLAT]
    if off < len(reachable):
        window = reachable[off:off + lim]
    elif len(matching) > BU_PLAT:
        window = reachable[:lim]                            # плато: Count > достижимого → дубли
    else:
        window = []                                         # достижимо == Count → реальный конец ([])
    return 200, json.dumps({"SearchResults": [{"Id": i} for i in window]})


bust = backfill.Stats()
bunet = backfill.make_net_get(bu_base, bust, 3, sleeper=lambda s: None)
cpp5 = tempfile.mktemp(suffix=".db")
cp5 = backfill.Checkpoint(cpp5)
uids, _uceil, uinc = backfill.build_universe(bunet, bust, cp5, threading.Event())
assert set(uids) == set(BU) and uinc == [], (len(uids), len(uinc))
assert cp5.get_meta("complete") == "1"                      # вселенная помечена ПОЛНОЙ
assert backfill._coverage_ok(len(uids), len(BU))            # глобальный guard прошёл ≈100%
cp5.close()
ok(f"build_universe e2e: probe→coverage-нарезка→полное покрытие {len(uids)}/{len(BU)}, complete='1'")

# ── Missing Count must never become an empty complete universe ────────────────
cpp_count = tempfile.mktemp(suffix=".db")
cp_count = backfill.Checkpoint(cpp_count)
missing_count_calls = {"n": 0}


def missing_count_base(url, headers=None):
    missing_count_calls["n"] += 1
    return 200, json.dumps({"SearchResults": []})


missing_count_net = backfill.make_net_get(missing_count_base, backfill.Stats(),
                                           3, sleeper=lambda s: None)
_old_sleep = backfill.time.sleep
backfill.time.sleep = lambda s: None
try:
    try:
        backfill.build_universe(missing_count_net, backfill.Stats(), cp_count, threading.Event())
        assert False, "missing Count must fail loudly"
    except backfill.ListFetchError as e:
        assert "required Count" in str(e), str(e)
finally:
    backfill.time.sleep = _old_sleep
assert missing_count_calls["n"] == max(5, backfill.NET_RETRIES)
assert cp_count.get_meta("complete") == "0" and not cp_count.has_universe()
cp_count.close()
ok("build_universe: JSON без Count падает громко и не создаёт complete empty universe")

# ── Fingerprint covers filters, endpoint, and discovery algorithm version ────
_fp_default = backfill._universe_fingerprint({})
assert _fp_default != backfill._universe_fingerprint({"Price": ("range", 1000, 1200)})
_old_endpoint = backfill.LIST_ENDPOINT
_old_algorithm = backfill.UNIVERSE_ALGORITHM_VERSION
try:
    backfill.LIST_ENDPOINT = _old_endpoint + "-alternate"
    assert _fp_default != backfill._universe_fingerprint({})
    backfill.LIST_ENDPOINT = _old_endpoint
    backfill.UNIVERSE_ALGORITHM_VERSION = _old_algorithm + 1
    assert _fp_default != backfill._universe_fingerprint({})
finally:
    backfill.LIST_ENDPOINT = _old_endpoint
    backfill.UNIVERSE_ALGORITHM_VERSION = _old_algorithm
ok("checkpoint fingerprint меняется вместе с filters/endpoint/algorithm")

# ── A complete universe is reusable only when its fingerprint matches ────────
cpp_fp = tempfile.mktemp(suffix=".db")
cp_fp = backfill.Checkpoint(cpp_fp)
cp_fp.save_universe([777], meta={"complete": "1", "fingerprint": "stale-fingerprint"})
fp_calls = {"n": 0}


def one_item_base(url, headers=None):
    fp_calls["n"] += 1
    off, lim = _off(url)
    if lim == 1:
        return 200, json.dumps({"Count": 1, "SearchResults": []})
    rows = [{"Id": 888}] if off == 0 else []
    return 200, json.dumps({"SearchResults": rows})


fp_net = backfill.make_net_get(one_item_base, backfill.Stats(), 3, sleeper=lambda s: None)
fp_ids, _fp_ceiling, fp_incomplete = backfill.build_universe(
    fp_net, backfill.Stats(), cp_fp, threading.Event())
assert fp_ids == [888] and fp_incomplete == []
assert fp_calls["n"] > 0 and cp_fp.load_universe() == [888]
assert cp_fp.get_meta("fingerprint") == backfill._universe_fingerprint({})
fp_calls["n"] = 0
fp_ids2, _fp_ceiling2, fp_incomplete2 = backfill.build_universe(
    fp_net, backfill.Stats(), cp_fp, threading.Event())
assert fp_ids2 == [888] and fp_incomplete2 == [] and fp_calls["n"] == 0
cp_fp.close()
ok("checkpoint: stale fingerprint пересобирает universe; совпавший fingerprint резюмится без сети")

# ── RESLICE invalidates complete before an unhandled slicing failure ─────────
cpp_reslice = tempfile.mktemp(suffix=".db")
cp_reslice = backfill.Checkpoint(cpp_reslice)
_old_reslice = backfill.RESLICE
_old_offset_ceiling = backfill.OFFSET_CEILING
_old_discover = backfill.discover_universe
backfill.RESLICE = True
backfill.OFFSET_CEILING = 50
cp_reslice.save_universe([999], meta={
    "complete": "1", "fingerprint": backfill._universe_fingerprint({})})
cp_reslice.mark(42, "done")
cp_reslice.flush()
reslice_seen = {}


def fail_reslice(*args, **kwargs):
    reslice_seen["complete"] = cp_reslice.get_meta("complete")
    reslice_seen["universe"] = cp_reslice.load_universe()
    raise backfill.NeedMoreDimensions("forced regression failure")


backfill.discover_universe = fail_reslice
reslice_net = backfill.make_net_get(
    lambda u, h=None: (200, json.dumps({"Count": 1, "SearchResults": []})),
    backfill.Stats(), 3, sleeper=lambda s: None)
try:
    try:
        backfill.build_universe(reslice_net, backfill.Stats(), cp_reslice, threading.Event())
        assert False, "forced NeedMoreDimensions must escape"
    except backfill.NeedMoreDimensions:
        pass
finally:
    backfill.discover_universe = _old_discover
    backfill.RESLICE = _old_reslice
    backfill.OFFSET_CEILING = _old_offset_ceiling
assert reslice_seen == {"complete": "0", "universe": []}
assert cp_reslice.get_meta("complete") == "0" and cp_reslice.done_ids() == {42}
cp_reslice.close()
ok("RESLICE: complete/universe инвалидируются до нарезки; loud failure не оживляет старый checkpoint")

# ── True bounded validation: Count + two pages, no full discovery/probe ───────
cpp_validate = tempfile.mktemp(suffix=".db")
cp_validate = backfill.Checkpoint(cpp_validate)
validation_ids = list(range(9000, 8500, -1))
validation_calls = []


def validation_base(url, headers=None):
    off, lim = _off(url)
    validation_calls.append((off, lim))
    if lim == 1:
        return 200, json.dumps({"Count": len(validation_ids), "SearchResults": []})
    page = validation_ids[off:off + lim]
    return 200, json.dumps({"SearchResults": [{"Id": i} for i in page]})


validation_net = backfill.make_net_get(
    validation_base, backfill.Stats(), 3, sleeper=lambda s: None)
validation_sample, validation_ceiling, validation_incomplete = backfill.build_validation_sample(
    validation_net, cp_validate, threading.Event(), 100)
assert validation_sample == validation_ids[:100]
assert validation_calls == [(0, 1), (0, 50), (50, 50)], validation_calls
assert validation_ceiling is None and validation_incomplete == []
assert cp_validate.get_meta("complete") == "0" and cp_validate.get_meta("count") == "500"
assert set(cp_validate.load_universe()) == set(validation_ids[:100])
cp_validate.close()
ok("validation mode: 100 ID берутся за Count+2 pages без probe/full universe; complete остаётся 0")


# ── _count_for: Count по конкретному эндпоинту (сверка premium/general) ────────
cnet = backfill.make_net_get(lambda u, h=None: (200, json.dumps({"Count": 999})), backfill.Stats(),
                             3, sleeper=lambda s: None)
assert backfill._count_for(cnet, "https://api.encar.com/search/car/list/general", {}) == 999
ok("_count_for: Count по заданному эндпоинту (для сверки полноты premium/general)")

# ── make_net_get: ретрай -1 + учёт; исчерпание пробрасывает ───────────────────
st = backfill.Stats()
calls = {"n": 0}


def flaky(url, headers=None):
    calls["n"] += 1
    if calls["n"] <= 2:
        raise ConnectionError("t/o")
    return 200, "ok"


code, text = backfill.make_net_get(flaky, st, 5, sleeper=lambda s: None)("u")
assert code == 200 and st.codes.get(-1) == 2 and st.codes.get(200) == 1 and st.bytes == 2
ok("make_net_get: ретрай сетевой -1, учёт каждой попытки")

# ── recent_ban_rate игнорирует -1 в знаменателе ───────────────────────────────
sb = backfill.Stats(window=100)
for _ in range(44):
    sb.record(-1, 0)
for _ in range(5):
    sb.record(403, 0)
for _ in range(51):
    sb.record(200, 10)
assert abs(sb.recent_ban_rate() - 5 / 56) < 1e-9, sb.recent_ban_rate()
ok("recent_ban_rate: бан-рейт по завершённым запросам (сетевые -1 не размывают)")

# ── 404 → GoneError в process_car ─────────────────────────────────────────────
gone_net = backfill.make_net_get(lambda u, h=None: (404, "nf"), backfill.Stats(), 3, sleeper=lambda s: None)
try:
    backfill.process_car(123, gone_net)
    assert False
except backfill.GoneError:
    pass
ok("process_car: detail 404 → GoneError (терминально)")

# ── Checkpoint: gone/incomplete/complete/add_universe ─────────────────────────
cpp = tempfile.mktemp(suffix=".db")
cp = backfill.Checkpoint(cpp)
cp.save_universe([1, 2, 3], meta={"complete": "0"})
cp.save_incomplete([{"q": "(And.Hidden.N.)", "offset": 100}])
cp.mark(2, "gone")
assert cp.get_meta("complete") == "0" and cp.gone_ids() == {2}
assert cp.load_incomplete() == [{"q": "(And.Hidden.N.)", "offset": 100}]
cp.add_universe([3, 4, 5])
assert sorted(cp.load_universe()) == [1, 2, 3, 4, 5]
cp.close()
ok("Checkpoint: gone_ids, incomplete, complete-флаг, add_universe")

# ── Results separate discovery/per-car timing and throughput ─────────────────
cpp_report = tempfile.mktemp(suffix=".db")
cp_report = backfill.Checkpoint(cpp_report)
cp_report.set_meta("count", 1234)
report_stats = backfill.Stats()
for _ in range(10):
    report_stats.record(200, 100)
report_path = tempfile.mktemp(suffix=".json")
_old_results_path = backfill.RESULTS_PATH
backfill.RESULTS_PATH = report_path
try:
    phase_report = backfill.write_results(
        report_stats, cp_report, universe_n=100, done=999, failed=0, incomplete=[],
        wall=120.0, started_iso="2026-01-01T00:00:00+00:00", target_n=10,
        complete=True, run_done=10, discovery_sec=90.0, per_car_sec=30.0)
finally:
    backfill.RESULTS_PATH = _old_results_path
assert phase_report["discovery_sec"] == 90.0 and phase_report["per_car_sec"] == 30.0
assert phase_report["throughput_cars_per_min"] == 20.0
assert phase_report["overall_throughput_cars_per_min"] == 5.0
assert phase_report["cars_done"] == 999 and phase_report["cars_done_this_run"] == 10
cp_report.close()
try:
    os.remove(report_path)
except OSError:
    pass
ok("results: discovery/per-car timings разделены; throughput использует per-car, overall — весь wall")

# ── run_pool e2e: detail+ДТП+inspection, upsert=CARS_COLUMNS без description_ru ─
captured = []
storage.upsert_cars = lambda rows: captured.extend(rows)
DETAIL = json.dumps({"vehicleId": 9001, "vehicleNo": "12가3456",
                     "category": {"manufacturerName": "현대", "modelName": "아반떼", "yearMonth": 202203},
                     "spec": {"mileage": 45000}, "advertisement": {"price": 1500, "trust": []},
                     "manage": {}, "contact": {}, "photos": [], "contents": {}})


def car_base(url, headers=None):
    if "/v1/readside/vehicle/" in url:
        return 200, DETAIL
    if "/record/vehicle/" in url:
        return 200, json.dumps({"myAccidentCnt": 0})
    if "/inspection/vehicle/" in url:
        return 200, json.dumps({"master": {}, "outers": [], "inners": []})
    return 404, "nf"


pst = backfill.Stats()
pnet = backfill.make_net_get(car_base, pst)
cpp2 = tempfile.mktemp(suffix=".db")
cp2 = backfill.Checkpoint(cpp2)
d, f = backfill.run_pool([101, 102, 103], pnet, pst, cp2, threading.Event(), "test")
assert d == 3 and f == 0
assert all("description_ru" not in r for r in captured)
assert set(captured[0].keys()) == set(storage.CARS_COLUMNS)
assert cp2.done_ids() == {101, 102, 103} and pst.codes.get(200) == 9
cp2.close()
ok("run_pool e2e: 3/3 done, upsert=CARS_COLUMNS без description_ru, 3 req/car")

# ── run_pool: detail OK, но record(ДТП)/inspection недоступны (404) → машина DONE с NULL-полями ─
# Грейсфул-деградация «как у боевого скрейпера»: суб-промах НЕ валит машину в failed (иначе резюм
# гонял бы её вечно — failed не терминально). Закрепляем документированный компромисс. ──────────
def car_base_nosub(url, headers=None):
    if "/v1/readside/vehicle/" in url:
        return 200, DETAIL
    return 404, "nf"                                        # record + inspection не отдаются


captured.clear()
nsst = backfill.Stats()
nsnet = backfill.make_net_get(car_base_nosub, nsst)
cpp4 = tempfile.mktemp(suffix=".db")
cp4 = backfill.Checkpoint(cpp4)
d, f = backfill.run_pool([301], nsnet, nsst, cp4, threading.Event(), "nosub")
assert d == 1 and f == 0 and cp4.done_ids() == {301}       # DONE, не failed/gone
row = captured[-1]
assert row["my_accident_cnt"] is None and row["inspection_json"] is None  # суб-промахи → NULL
assert set(row.keys()) == set(storage.CARS_COLUMNS)
cp4.close()
ok("run_pool: record/inspection 404 → машина DONE с NULL-полями (грейсфул, не failed → резюм не зациклит)")

# ── run_pool: 404 → gone, не failed ───────────────────────────────────────────
gnet = backfill.make_net_get(lambda u, h=None: (404, "nf"), backfill.Stats())
cpp3 = tempfile.mktemp(suffix=".db")
cp3 = backfill.Checkpoint(cpp3)
d, f = backfill.run_pool([201, 202], gnet, backfill.Stats(), cp3, threading.Event(), "gone")
assert d == 0 and f == 0 and cp3.gone_ids() == {201, 202}
cp3.close()
ok("run_pool: detail 404 помечает 'gone' (не 'failed', не зацикливается)")

# ── excepthook редактирует traceback ──────────────────────────────────────────
backfill._install_redacting_excepthook()
buf = []
real, sys.stderr.write = sys.stderr.write, lambda s: buf.append(s)
try:
    sys.excepthook(ValueError, ValueError("boom FAKEUSER:FAKE@PWD_x@h"), None)
finally:
    sys.stderr.write = real
assert "FAKE@PWD" not in "".join(buf) and "***" in "".join(buf)
assert threading.excepthook is not threading.__excepthook__  # воркер-потоки тоже редактятся
ok("excepthook (main + threading) прогоняет traceback через _redact")

# ═══════════════ ЖЁСТКИЙ HTTP-ТАЙМАУТ: ФИКС «ВЕЧНОГО ВИСЯКА» ════════════════════
import time  # noqa: E402

# ── _curl_timeout (слой-1): curl_cffi/requests → (connect, read)-tuple (отдельный connect-cap + ──
# жёсткий total), urllib → скаляр (tuple не понимает). Передаётся в scraper.get как timeout=. ─────
ct = backfill._curl_timeout("curl_cffi")
assert isinstance(ct, tuple) and len(ct) == 2 and ct[0] == backfill.CONNECT_TIMEOUT
assert abs((ct[0] + ct[1]) - max(backfill.HTTP_TIMEOUT, backfill.CONNECT_TIMEOUT + 0.5)) < 1e-9
assert isinstance(backfill._curl_timeout("requests"), tuple)
assert not isinstance(backfill._curl_timeout("urllib"), tuple)
ok("_curl_timeout: curl_cffi/requests → (connect, read)-tuple, urllib → скаляр (слой-1 таймаута)")


# ── _call_with_deadline: результат / проброс исключения (тип сохраняется) / жёсткий таймаут ──────
def _boom(a, b):
    raise ValueError("boom")


assert backfill._call_with_deadline(lambda a, b: (a, b), (1, 2), 1.0) == (1, 2)
try:
    backfill._call_with_deadline(_boom, (1, 2), 1.0)
    assert False
except ValueError:
    pass
_t0 = time.monotonic()
try:
    backfill._call_with_deadline(lambda a, b: time.sleep(1.0), (1, 2), 0.05)
    assert False
except backfill._CallTimeout:
    pass
assert time.monotonic() - _t0 < 0.8   # вернулся по дедлайну ~0.05с, а не ждал 1.0с зависший вызов
ok("_call_with_deadline: результат/проброс исключения/жёсткий wall-clock таймаут зависшего вызова")

# ── (ЗАДАЧА) base_get спит ДОЛЬШЕ дедлайна → прерывается в пределах ~дедлайна, считается -1, уходит ─
# в ОГРАНИЧЕННЫЙ ретрай; после исчерпания попыток — проброс (loud-fail, без вечного цикла/висяка). ─
slow_calls = {"n": 0}


def slow_get(url, headers=None):
    slow_calls["n"] += 1
    time.sleep(0.5)                       # дольше дедлайна 0.1с → сторож прервёт ДО возврата
    return 200, "не дойдёт вовремя"


sa = backfill.Stats()
sa_net = backfill.make_net_get(slow_get, sa, max_attempts=3, sleeper=lambda s: None, call_timeout=0.1)
_t0 = time.monotonic()
try:
    sa_net("u")
    assert False, "ожидался проброс после исчерпания ретраев"
except Exception:
    pass
_elapsed = time.monotonic() - _t0
assert _elapsed < 2.0, _elapsed                       # 3×0.1с дедлайнов, НЕ 3×0.5с висяка
assert sa.codes.get(-1) == 3 and sa.codes.get(200) is None  # ровно 3 таймаута, ни одного «успеха»
ok(f"per-request дедлайн: медленный base_get прерван за ~дедлайн → 3 ретрая → проброс (без висяка, {_elapsed:.2f}s)")

# ── (ЗАДАЧА) таймаут → успех: 1-й вызов виснет (прерван), 2-й успевает → ограниченный ретрай добирает ─
rec_calls = {"n": 0}


def recover_get(url, headers=None):
    rec_calls["n"] += 1
    if rec_calls["n"] == 1:
        time.sleep(0.5)                   # 1-й — за дедлайн
        return 200, "поздно"
    return 200, "ok-на-ретрае"            # 2-й — мгновенно


rb = backfill.Stats()
rb_net = backfill.make_net_get(recover_get, rb, max_attempts=3, sleeper=lambda s: None, call_timeout=0.1)
rcode, rtext = rb_net("u")
assert rcode == 200 and rtext == "ok-на-ретрае" and rb.codes.get(-1) == 1 and rb.codes.get(200) == 1
ok("per-request дедлайн: таймаут→успех — ограниченный ретрай добирает запрос")

# ── (ЗАДАЧА, РЕГРЕССИЯ) per-request таймаут на ОДНОЙ странице нарезки → дыра в incomplete (id НЕ ──
# теряются молча, coverage-проверка не обходится); recover добирает дыру. То же поведение, что и при
# обычном ConnectionError — таймаут не «особенный». ──────────────────────────────────────────────
TO_OFF = 100
to_fail = {TO_OFF}


def list_timeout(url, headers=None):
    off, lim = _off(url)
    if "0|1" in unquote(url):
        return 200, json.dumps({"Count": 200, "SearchResults": []})
    if off in to_fail:
        time.sleep(0.3)                   # за дедлайн → -1 → ретраи → HttpFail → fetch_page=None
        return 200, json.dumps({"SearchResults": []})
    if off >= 200:
        return 200, json.dumps({"SearchResults": []})
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})


tnet = backfill.make_net_get(list_timeout, backfill.Stats(), max_attempts=2,
                             sleeper=lambda s: None, call_timeout=0.05)
tinc = []
_, tcollect, tpage = backfill.make_list_io(tnet, [100000], tinc)
tids, ttrunc = tcollect({}, 200)
assert len(tids) == 150 and 100 not in tids and 199 in tids and ttrunc is False
assert len(tinc) == 1 and tinc[0]["offset"] == TO_OFF          # таймаут-дыра записана, не потеряна
to_fail.clear()
assert backfill.recover_incomplete(tinc, tpage, tids) == [] and len(tids) == 200 and 100 in tids
ok("регрессия: per-request таймаут на странице → дыра в incomplete (id не теряются), recover добирает")

# ── (ЗАДАЧА) StallWatchdog: нет НОВЫХ id за интервал → trip + StallError с диагностикой ───────────
# (границы текущего среза, собрано/Count, глубина бисекции). Детерминированно — фейковые часы. ────
clock = {"t": 1000.0}
wd = backfill.StallWatchdog(timeout=5.0, monotonic=lambda: clock["t"])
wd.update({"filters": {"Price": ("range", 1000, 1200)}, "field": "Price", "lo": 1000, "hi": 1200,
           "di": 0, "cnt": 11864, "n_ids": 10212, "n_slices": 137}, grew=True)   # старт: новые id
clock["t"] += 2.0
assert wd.evaluate() is False                                  # 2с < 5с — ещё не висяк
wd.update({"filters": {"Price": ("range", 1100, 1200)}, "field": "Price", "lo": 1100, "hi": 1200,
           "di": 0, "cnt": 5000, "n_ids": 10212, "n_slices": 150}, grew=False)  # шаг БЕЗ новых id
clock["t"] += 6.0
assert wd.evaluate() is True                                   # 8с без новых id ≥ 5с → взвёлся
try:
    wd.raise_if_tripped()
    assert False
except backfill.StallError as e:
    diag = str(e)
assert "Price.range(1100..1200)" in diag and "собрано_id=10212" in diag
assert "cnt=5000" in diag and "глубина_бисекции=0" in diag
ok("StallWatchdog: нет прогресса за интервал → StallError с диагностикой (срез/collected/Count/глубина)")

# ── StallWatchdog: демон РЕАЛЬНО взводится без update за timeout (живой поток, не только evaluate) ─
wd2 = backfill.StallWatchdog(timeout=0.05).start()
_deadline = time.monotonic() + 2.0
while not wd2._tripped and time.monotonic() < _deadline:
    time.sleep(0.02)
wd2.stop()
assert wd2._tripped
ok("StallWatchdog: демон-поток реально взводит trip за timeout (живость нарезки под наблюдением)")

# ── deadline-ordering: python-сторож СТРОГО позже транспортного total при любом конфиге (libcurl ──
# первым = чистая ошибка → быстрый ретрай; сторож — backstop, без преждевременного брошенного потока) ─
assert backfill._libcurl_total() == backfill.CONNECT_TIMEOUT + max(0.5, backfill.HTTP_TIMEOUT - backfill.CONNECT_TIMEOUT)
assert (backfill._libcurl_total() + max(backfill.WATCHDOG_GRACE, 1.0)) > backfill._libcurl_total()
ok("deadline-ordering: python-дедлайн строго > транспортного total (libcurl первым, сторож backstop)")

# ── (РЕГРЕССИЯ false-trip) медленный-но-ЗДОРОВЫЙ лист (десятки страниц с джиттером) НЕ ложно-фейлит ─
# сторож: per-page heartbeat сбрасывает таймер на каждой странице. Контроль: без heartbeat тот же
# медленный сбор взвёл бы сторож — значит heartbeat и есть несущий фикс. Фейковые часы = детерминизм. ─
hclock = {"t": 0.0}
PAGE_STEP = 3.0   # «джиттер» 3с на страницу: поодиночке < timeout 5с, в сумме (11×3=33с) >> 5с


def slow_leaf_base(url, headers=None):
    off, lim = _off(url)
    hclock["t"] += PAGE_STEP                            # «прошло» время на запрос+джиттер
    if off >= 500:
        return 200, json.dumps({"SearchResults": []})
    return 200, json.dumps({"SearchResults": [{"Id": off + j} for j in range(lim)]})


# С heartbeat — НЕ взводится
hb_wd = backfill.StallWatchdog(timeout=5.0, monotonic=lambda: hclock["t"])  # baseline _last = 0.0
hb_net = backfill.make_net_get(slow_leaf_base, backfill.Stats(), 3, sleeper=lambda s: None, call_timeout=10.0)
_, hb_collect, _ = backfill.make_list_io(hb_net, [100000], [], heartbeat=hb_wd.touch)
hb_got, _ = hb_collect({}, 500)
assert len(hb_got) == 500 and hclock["t"] >= 30.0       # «прошло» >> timeout, но per-page touch
assert hb_wd.evaluate() is False                        # каждая страница сбросила таймер → НЕ висяк

# Контроль: тот же медленный сбор БЕЗ heartbeat → таймер не сбрасывался → взвёлся бы (ложно)
hclock["t"] = 0.0
nohb_wd = backfill.StallWatchdog(timeout=5.0, monotonic=lambda: hclock["t"])  # _last = 0.0
nohb_net = backfill.make_net_get(slow_leaf_base, backfill.Stats(), 3, sleeper=lambda s: None, call_timeout=10.0)
_, nohb_collect, _ = backfill.make_list_io(nohb_net, [100000], [])           # heartbeat=None
nohb_collect({}, 500)
assert nohb_wd.evaluate() is True                       # без heartbeat 33с >> 5с → ложный trip
ok("StallWatchdog: per-page heartbeat → медленный здоровый лист НЕ ложно-фейлит (фикс false-trip; контроль взводится)")

# ── StallError из progress_guard НЕ глушится discover_universe — улетает наружу (громкий стоп, ────
# id собранные до висяка уже в on_leaf/ids, coverage НЕ обходится молчаливым успехом). ────────────
guard_calls = {"n": 0}
leaf_seen = set()


def tripping_guard(state, grew):
    guard_calls["n"] += 1
    if guard_calls["n"] >= 3:             # дать собрать лист (grew → on_leaf), затем «висяк»
        raise backfill.StallError(f"stall@{state.get('field')} cnt={state.get('cnt')}")


try:
    backfill.discover_universe(
        lambda f: 5, lambda f, c: [1, 2, 3, 4, 5], ceiling=10, dims=[("Price", 0, 100)],
        on_leaf=leaf_seen.update, progress_guard=tripping_guard)
    assert False, "StallError должен был пробросить"
except backfill.StallError as e:
    assert "stall@" in str(e)
ok("discover_universe: StallError из progress_guard пробрасывается наружу (нарезка падает громко)")

# ═══════ РАУНД 2: реально-прерывающий дедлайн + watchdog по «запрос не завершился» ═══════════════

def _settle(max_wait=5.0):
    """Барьер: ждём, пока счётчик брошенных потоков сам дренирует до 0. count==0 ⟺ НИ одного
    брошенного потока не живёт (каждый abandon-инкремент компенсирован finish-декрементом). НИКОГДА
    не присваиваем _hung_count напрямую — это сломало бы инвариант, если поток ещё жив (его поздний
    декремент «протёк» бы в следующий тест → off-by-one). Все мок-потоки конечны (event/finite sleep),
    поэтому барьер сходится. Плюс снимаем стики-флаг «прокси мёртв» (cap-тест его взводит)."""
    end = time.monotonic() + max_wait
    while backfill.hung_thread_count() > 0 and time.monotonic() < end:
        time.sleep(0.01)
    backfill._PROXY_DEAD.clear()


def _drain(ev, max_wait=5.0):
    """Отпускаем зависшие мок-потоки (ev.set) и ждём их естественного дренажа до 0 (без force-reset)."""
    ev.set()
    _settle(max_wait)


# ── (ПРЯМОЙ РЕГРЕСС на текущий баг) base_get «висит вечно» (дольше дедлайна) → _call_with_deadline ──
# ВОЗВРАЩАЕТ управление за ~дедлайн, НЕ дожидаясь смерти потока; поднимает _CallTimeout; зависший
# поток брошен (жив, посчитан). Это и есть «join строго с таймаутом + is_alive→бросок». ───────────
_eternal_ev = threading.Event()


def _eternal(url, headers=None):
    _eternal_ev.wait(10.0)                 # «вечный» висяк относительно дедлайна
    return 200, "не успеет"


_settle()                                   # дренируем брошенные потоки прошлых тестов до чистого 0
_t0 = time.monotonic()
try:
    backfill._call_with_deadline(_eternal, ("u", None), 0.2)
    assert False, "ожидался _CallTimeout"
except backfill._CallTimeout:
    pass
_el = time.monotonic() - _t0
assert _el < 0.7, _el                       # вернулся за ~0.2с, НЕ ждал 10с зависший поток
assert backfill.hung_thread_count() >= 1    # поток брошен и посчитан (для cap'а)
_drain(_eternal_ev)
ok(f"_call_with_deadline: вечно-висящий base_get → возврат за ~дедлайн ({_el:.2f}s), поток брошен (НЕ join-навсегда)")

# ── cap брошенных потоков: > MAX_HUNG_THREADS одновременно зависших → HungProxyError (терминально, ─
# громко), а не молчаливая утечка потоков/сокетов на длинном прогоне. ─────────────────────────────
_cap_ev = threading.Event()


def _blocker(url, headers=None):
    _cap_ev.wait(5.0)                      # держим поток живым (брошенным), пока не отпустим
    return 200, "late"


_settle()                                   # чистый 0 перед точным счётным тестом
_old_max = backfill.MAX_HUNG_THREADS
backfill.MAX_HUNG_THREADS = 3
try:
    _timeouts = 0
    _hung = False
    for i in range(6):
        try:
            backfill._call_with_deadline(_blocker, (f"u{i}", None), 0.05)
        except backfill.HungProxyError:
            _hung = True
            break
        except backfill._CallTimeout:
            _timeouts += 1
    assert _hung and _timeouts == 3, (_hung, _timeouts)   # 1,2,3 ≤cap → _CallTimeout; 4-й (=4>3) → Hung
    assert backfill.proxy_dead()                          # стики-флаг взведён (для терминального стопа ВНЕ scraper.fetch)
finally:
    backfill.MAX_HUNG_THREADS = _old_max
    _drain(_cap_ev)
ok("cap брошенных потоков: >MAX_HUNG_THREADS зависших → HungProxyError + стики-флаг (терминально, не утечка)")

# ── (ФИКС HIGH-ревью) HungProxyError из _call_with_deadline ПРОГЛАТЫВАЕТСЯ scraper.fetch (его ──────
# `except Exception`→HttpFail), поэтому cap был бы мёртвым кодом. Стики-флаг _PROXY_DEAD + проверка
# _assert_proxy_alive в make_list_io (ВНЕ scraper.fetch) делают стоп РЕАЛЬНО терминальным. ───────────
# (a) _assert_proxy_alive поднимает HungProxyError при взведённом флаге, иначе no-op.
backfill._PROXY_DEAD.clear()
backfill._assert_proxy_alive()                            # no-op, флаг снят
backfill._PROXY_DEAD.set()
try:
    backfill._assert_proxy_alive()
    assert False
except backfill.HungProxyError:
    pass
# (b) count_fn И collect_fn поднимают HungProxyError НАРУЖУ (не глушится в HttpFail/ListFetchError),
#     даже когда сам сетевой вызов «успешен» — флаг проверяется ПЕРЕД запросом.
_pdnet = backfill.make_net_get(
    lambda u, h=None: (200, json.dumps({"Count": 5, "SearchResults": [{"Id": 1}]})),
    backfill.Stats(), 3, sleeper=lambda s: None)
_pdcount, _pdcollect, _ = backfill.make_list_io(_pdnet, [1000], [])
try:
    _pdcount({})
    assert False, "count_fn должен пробросить HungProxyError ВНЕ scraper.fetch"
except backfill.HungProxyError:
    pass
try:
    _pdcollect({}, 5)
    assert False, "collect_fn должен пробросить HungProxyError ВНЕ scraper.fetch"
except backfill.HungProxyError:
    pass
backfill._PROXY_DEAD.clear()
ok("терминальный cap: _PROXY_DEAD + _assert_proxy_alive → count_fn/collect_fn падают HungProxyError (не мёртвый код)")

# ── (ФИКС MEDIUM-ревью) run_pool при мёртвом прокси НЕ грайндит — мгновенно ставит stop_event ─────
# (терминальный громкий стоп, а не тысячи failed). ────────────────────────────────────────────────
backfill._PROXY_DEAD.set()
_pdcp = tempfile.mktemp(suffix=".db")
_pdcp_obj = backfill.Checkpoint(_pdcp)
_pdstop = threading.Event()
_t0 = time.monotonic()
_d, _f = backfill.run_pool([1, 2, 3, 4, 5], lambda u, h=None: (200, "x"),
                           backfill.Stats(), _pdcp_obj, _pdstop, label="dead")
_el = time.monotonic() - _t0
assert _pdstop.is_set() and _d == 0 and _el < 3.0, (_pdstop.is_set(), _d, _el)  # стоп, без грайнда
_pdcp_obj.close()
for _suf in ("", "-wal", "-shm"):
    try:
        os.remove(_pdcp + _suf)
    except OSError:
        pass
backfill._PROXY_DEAD.clear()
ok("run_pool: мёртвый прокси (_PROXY_DEAD) → мгновенный stop_event (терминальный стоп, не грайнд failed)")

# ── wrapped: HungProxyError ТЕРМИНАЛЬНА — НЕ ретраится (прокси мёртв), сразу наружу. ──────────────
_cwd_calls = {"n": 0}
_real_cwd = backfill._call_with_deadline


def _cwd_hung(fn, args, deadline):
    _cwd_calls["n"] += 1
    raise backfill.HungProxyError("dead")


backfill._call_with_deadline = _cwd_hung
try:
    _n = backfill.make_net_get(lambda u, h=None: (200, "x"), backfill.Stats(),
                               max_attempts=5, sleeper=lambda s: None)
    try:
        _n("u")
        assert False, "HungProxyError должна пробросить"
    except backfill.HungProxyError:
        pass
    assert _cwd_calls["n"] == 1, _cwd_calls          # НЕ ретраили
finally:
    backfill._call_with_deadline = _real_cwd
ok("wrapped: HungProxyError терминальна — не ретраится")

# ── (ЗАДАЧА) вечный таймаут на страницах → loud-fail: страницы в incomplete (id НЕ теряются), ─────
# collect bounded не виснет. ──────────────────────────────────────────────────────────────────────
_slow_ev = threading.Event()


def _always_slow(url, headers=None):
    _slow_ev.wait(2.0)
    return 200, "late"


_settle()
_slownet = backfill.make_net_get(_always_slow, backfill.Stats(), max_attempts=2,
                                 sleeper=lambda s: None, call_timeout=0.05)
_, _scollect, _ = backfill.make_list_io(_slownet, [100], _sinc := [])   # потолок 100 → 2 страницы
_t0 = time.monotonic()
_sg, _str = _scollect({}, 50)
_el = time.monotonic() - _t0
assert _el < 5.0, _el                       # bounded, НЕ бесконечный висяк
assert len(_sg) == 0 and len(_sinc) >= 1    # все страницы None → дыры в incomplete (хвост не потерян)
_drain(_slow_ev)
ok(f"loud-fail: вечный таймаут страниц → дыры в incomplete (id не теряются), collect bounded ({_el:.2f}s)")

# ── RequestMonitor: completion сбрасывает таймер, timeout — НЕТ; oldest_inflight для диагностики. ─
_fc = {"t": 100.0}
_mon = backfill.RequestMonitor(monotonic=lambda: _fc["t"])
assert _mon.seconds_since_completion() == 0.0
_tk = _mon.start("u")
_fc["t"] = 105.0
assert abs(_mon.seconds_since_completion() - 5.0) < 1e-9       # без завершения: 5с с конструкции
_age = _mon.oldest_inflight()
assert _age and abs(_age[0] - 5.0) < 1e-9 and _age[1] == "u"   # «висит запрос» 5с
_mon.finish(_tk, timed_out=False)
assert _mon.seconds_since_completion() == 0.0 and _mon.completions == 1 and _mon.oldest_inflight() is None
_fc["t"] = 110.0
_tk2 = _mon.start("v")
_mon.finish(_tk2, timed_out=True)                              # таймаут ≠ завершение
assert abs(_mon.seconds_since_completion() - 5.0) < 1e-9 and _mon.timeouts == 1
ok("RequestMonitor: completion сбрасывает таймер, timeout — нет; oldest_inflight (диагностика)")

# ── (ЗАДАЧА) watchdog-критерий B «запрос не завершился за timeout» — НЕЗАВИСИМ от heartbeat: touch ─
# сбрасывает A, но completion-таймер всё равно взводит StallError; диагностика показывает «висит». ─
_wc = {"t": 0.0}
_wmono = lambda: _wc["t"]
_wmon = backfill.RequestMonitor(monotonic=_wmono)
_wd = backfill.StallWatchdog(timeout=5.0, monotonic=_wmono,
                             completion_source=_wmon.seconds_since_completion,
                             inflight_source=_wmon.oldest_inflight)
_wtok = _wmon.start("http://api.encar.com/list")    # запрос ушёл в t=0 и НЕ вернётся
for _t in (2.0, 4.0, 6.0):
    _wc["t"] = _t
    _wd.touch()                                     # heartbeat (A) бодро сбрасывается каждый шаг
assert _wd.evaluate() is True                       # но B (6с без завершения ≥5) всё равно взвёл
try:
    _wd.raise_if_tripped()
    assert False
except backfill.StallError as e:
    _diag = str(e)
assert "не вернул" in _diag.lower() or "не вернулся" in _diag or "завершённого" in _diag
assert "висит_запрос=6s" in _diag                   # диагностика: сколько висит запрос
ok("StallWatchdog: критерий B «запрос не завершился» взводит ДАЖЕ при бодром heartbeat (независим)")

# ── контроль: здоровый лист с РЕГУЛЯРНЫМИ завершениями (<timeout) НЕ ложно-фейлит критерий B ──────
_hc = {"t": 0.0}
_hmono = lambda: _hc["t"]
_hmon = backfill.RequestMonitor(monotonic=_hmono)
_hwd = backfill.StallWatchdog(timeout=5.0, monotonic=_hmono,
                              completion_source=_hmon.seconds_since_completion)
for _step in range(20):
    _hc["t"] = _step * 3.0                          # +3с/шаг (< timeout 5с)
    _t = _hmon.start("u")
    _hmon.finish(_t, timed_out=False)               # каждый запрос ЗАВЕРШАЕТСЯ (B сброшен)
    _hwd.touch()                                    # успешная страница → heartbeat (A) сброшен (как в make_list_io)
    assert _hwd.evaluate() is False, _step
ok("StallWatchdog: здоровый лист (touch+завершения <timeout) НЕ ложно-фейлит ни A, ни B")

# ── make_list_io check(): взведённый сторож размотает длинный collect_fn — StallError из page-цикла ─
def _raiser():
    raise backfill.StallError("tripped-mid-leaf")


_okget = backfill.make_net_get(
    lambda u, h=None: (200, json.dumps({"SearchResults": [{"Id": 1}]})),
    backfill.Stats(), 3, sleeper=lambda s: None)
_cnt_fn, _col_fn, _ = backfill.make_list_io(_okget, [1000], [], check=_raiser)
try:
    _col_fn({}, 100)
    assert False, "StallError из check() должна выйти из collect_fn"
except backfill.StallError:
    pass
try:
    _cnt_fn({})
    assert False, "StallError из check() должна выйти из count_fn"
except backfill.StallError:
    pass
ok("make_list_io check(): взведённый сторож раскручивает count_fn/collect_fn (StallError не глушится)")

# ── каждый таймаут ЛОГируется видимой строкой (redacted url, попытка, сколько ждали). ────────────
_logs = []
_real_log = backfill.log
backfill.log = lambda m: _logs.append(m)
_tlog_ev = threading.Event()


def _slow_log(u, h=None):
    _tlog_ev.wait(1.0)
    return 200, "x"


_settle()
try:
    _ln = backfill.make_net_get(_slow_log, backfill.Stats(), max_attempts=2,
                                sleeper=lambda s: None, call_timeout=0.05)
    try:
        _ln("http://api.encar.com/v1/x")
    except Exception:
        pass
finally:
    backfill.log = _real_log
    _drain(_tlog_ev)
assert any("таймаут" in m and "попытка" in m for m in _logs), _logs
ok("make_net_get: каждый таймаут логируется (url/попытка/ждали) — флак виден количественно")

# ── panic-backstop: затяжной висяк (кооп. стоп не размотал главный поток) → демон зовёт panic ─────
# (в проде = форс-выход; в тесте panic — безобидный колбэк). Контроль panic=None уже покрыт выше. ──
_panicked = []
_pmon = backfill.RequestMonitor()                   # никогда не finish → seconds_since_completion растёт
_pwd = backfill.StallWatchdog(timeout=0.05, completion_source=_pmon.seconds_since_completion,
                              panic=lambda d: _panicked.append(d), hard_factor=2.0).start()
_deadline = time.monotonic() + 2.0
while not _panicked and time.monotonic() < _deadline:
    time.sleep(0.02)
_pwd.stop()
assert _panicked, "panic должен сработать при затяжном висяке"
ok("StallWatchdog: panic-backstop при затяжном висяке (кооп. стоп не размотал) → форс-выход")

# ═══════ РАУНД 3: low-speed-обрыв ЗАВИСШЕГО тела (детектор stalled-коннекта) ══════════════════════
import socket  # noqa: E402
from curl_cffi.const import CurlOpt as _CO  # noqa: E402

# ── (ЗАДАЧА) make_curl_get: LOW_SPEED_LIMIT/TIME проброшены в curl_options; СВЕЖИЙ коннект (новый ───
# вызов модульного cffi.get = новая Session) на КАЖДЫЙ запрос → ретрай НЕ залипает на мёртвой сессии. ─
import curl_cffi.requests as _cffi_req  # noqa: E402


class _FakeResp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


_cffi_calls = []
_orig_cffi_get = _cffi_req.get


def _fake_cffi_get(url, **kw):
    _cffi_calls.append(kw)
    return _FakeResp(200, '{"Count": 1}')


_cffi_req.get = _fake_cffi_get
try:
    _g = backfill.make_curl_get(proxies=None)
    _r1 = _g("http://api.encar.com/a")
    _r2 = _g("http://api.encar.com/b")
finally:
    _cffi_req.get = _orig_cffi_get
assert _r1 == (200, '{"Count": 1}') and _r2 == (200, '{"Count": 1}')
assert len(_cffi_calls) == 2                       # СВЕЖИЙ модульный вызов (новая сессия/коннект) на каждый
for _kw in _cffi_calls:
    assert _kw["curl_options"][_CO.LOW_SPEED_LIMIT] == backfill.LOW_SPEED_LIMIT
    assert _kw["curl_options"][_CO.LOW_SPEED_TIME] == backfill.LOW_SPEED_TIME
    assert _kw["timeout"] == config.REQUEST_TIMEOUT and "content_callback" not in _kw  # тело из r.text (буфер цел)
ok("make_curl_get: LOW_SPEED_* в curl_options, свежий коннект на каждый запрос (ретрай ≠ залипшая сессия)")

# ── _low_speed_opts / _build_base_get: curl_cffi → low-speed-base_get; requests/urllib → fallback; ─
# выключение env (LIMIT/TIME=0) → fallback (детектор off, чистый total). ──────────────────────────
_opts = backfill._low_speed_opts()
assert _opts[_CO.LOW_SPEED_LIMIT] == backfill.LOW_SPEED_LIMIT and _opts[_CO.LOW_SPEED_TIME] == backfill.LOW_SPEED_TIME
_sentinel = lambda u, h=None: (200, "x")          # noqa: E731
assert backfill._build_base_get("requests", _sentinel) is _sentinel   # libcurl-опции неприменимы → как есть
assert backfill._build_base_get("urllib", _sentinel) is _sentinel
assert backfill._build_base_get("curl_cffi", _sentinel) is not _sentinel  # curl_cffi → low-speed-обёртка
_old_t = backfill.LOW_SPEED_TIME
backfill.LOW_SPEED_TIME = 0
try:
    assert backfill._low_speed_opts() == {}                               # выключено env → пусто
    assert backfill._build_base_get("curl_cffi", _sentinel) is _sentinel  # → fallback (детектор off)
finally:
    backfill.LOW_SPEED_TIME = _old_t
ok("_low_speed_opts/_build_base_get: curl_cffi→low-speed; requests/urllib→fallback; env-выключение→fallback")

# ── _describe_neterr: классификация обрыва для лога + байты из e.response (low-speed/timeout/connect/dns) ─
class _RespDL:
    download_size = 1234


def _err(msg, code=None, resp=None):
    e = Exception(msg)
    if code is not None:
        e.code = code
    if resp is not None:
        e.response = resp
    return e


_lk, _lb = backfill._describe_neterr(_err("curl: (28) Operation too slow. Less than 100 bytes/sec", 28, _RespDL()))
assert _lk == "low-speed-abort" and _lb == 1234     # low-speed: вид + сколько байт успело прийти
assert backfill._describe_neterr(_err("curl: (28) Operation timed out after 9000 ms", 28))[0] == "timeout"
assert backfill._describe_neterr(_err("curl: (7) Couldn't connect to server", 7))[0] == "connect-fail"
assert backfill._describe_neterr(_err("curl: (6) Could not resolve host: api.encar.com", 6))[0] == "dns-fail"
assert backfill._describe_neterr(ConnectionError("flaky"))[0] == "сетевая"      # не-curl → мягкая деградация
ok("_describe_neterr: low-speed/timeout/connect-fail/dns-fail/сетевая + байты из e.response")

# ── (ЗАДАЧА) low-speed-обрыв = РЕТРАИВАЕМОЕ исключение: 1-й запрос «завис на частичном теле» и оборван ─
# low-speed'ом (как поднимает curl_cffi: Timeout, code 28, response.download_size), ретрай — быстрый ─
# успех → страница собирается. Обрыв учтён как -1 (та же ветка) + агрегат low-speed вырос + лог виден. ─
class _LowSpeedResp:
    download_size = 3805


class _LowSpeedErr(Exception):
    code = 28
    response = _LowSpeedResp()

    def __init__(self):
        super().__init__("Failed to perform, curl: (28) Operation too slow. "
                         "Less than 100 bytes/sec transferred the last 2 seconds.")


_ls_calls = {"n": 0}


def _ls_get(url, headers=None):
    _ls_calls["n"] += 1
    if _ls_calls["n"] == 1:
        raise _LowSpeedErr()                        # имитируем low-speed-обрыв зависшего тела
    return 200, json.dumps({"SearchResults": [{"Id": 1}, {"Id": 2}]})


_ls_logs = []
_real_log3 = backfill.log
backfill.log = lambda m: _ls_logs.append(m)
_ls_stats = backfill.Stats()
_ls_before = backfill.lowspeed_aborts()
try:
    _ls_net = backfill.make_net_get(_ls_get, _ls_stats, max_attempts=3, sleeper=lambda s: None)
    _lcode, _ltext = _ls_net("http://api.encar.com/v1/x")
finally:
    backfill.log = _real_log3
assert _lcode == 200 and "Id" in _ltext                       # ретрай на свежем коннекте добрал
assert _ls_stats.codes.get(-1) == 1 and _ls_stats.codes.get(200) == 1   # обрыв = -1 (та же ретрай-ветка)
assert backfill.lowspeed_aborts() == _ls_before + 1           # агрегатный счётчик low-speed вырос
assert any("low-speed-abort" in m and "3805B" in m and "попытка 1/3" in m for m in _ls_logs), _ls_logs
ok("low-speed-обрыв → ретраиваемое исключение (-1) → ретрай добирает; лог: вид+байты+попытка; агрегат растёт")

# ── (ЗАДАЧА, real libcurl) зависший-на-частичном-теле запрос РЕАЛЬНО рвётся low-speed'ом за ~TIME, ──
# НЕ за полный total. Локальный сервер: шлёт хедеры (Content-Length большой) + 0 тела, потом молчит. ─
# curl_cffi с LOW_SPEED_TIME=1 обязан оборвать ~1с, total = 20с → доказуемо режет время. Детерминир.,
# быстро (~1с). Без low-speed тот же запрос висел бы все 20с (контроль — эмпирика Никиты на проде). ──
def _stall_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def loop():
        try:
            c, _ = srv.accept()
            c.recv(65536)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                      b"Content-Length: 100000\r\n\r\n")   # обещаем 100000, шлём 0 → libcurl ждёт тело
            _stall_ev.wait(15.0)                            # молчим (stalled), пока тест не отпустит
        except OSError:
            pass
        finally:
            try:
                c.close()
            except (OSError, NameError, UnboundLocalError):
                pass
            srv.close()
    threading.Thread(target=loop, daemon=True).start()
    return port


_stall_ev = threading.Event()
_stall_port = _stall_server()
_old_to = config.REQUEST_TIMEOUT
config.REQUEST_TIMEOUT = (3, 17)                    # total 20с — заведомо больше любого low-speed-обрыва
try:
    _lsget = backfill.make_curl_get(proxies=None,
                                    opts={_CO.LOW_SPEED_LIMIT: 100, _CO.LOW_SPEED_TIME: 1})
    _t0 = time.monotonic()
    _kind = None
    try:
        _lsget(f"http://127.0.0.1:{_stall_port}/v1/x")
        assert False, "ожидался low-speed-обрыв зависшего тела"
    except Exception as e:                          # noqa: BLE001 — curl_cffi Timeout (CURLE_OPERATION_TIMEDOUT)
        _kind, _ = backfill._describe_neterr(e)
    _ls_el = time.monotonic() - _t0
finally:
    config.REQUEST_TIMEOUT = _old_to
    _stall_ev.set()
assert _kind == "low-speed-abort", _kind            # реально low-speed (libcurl: «too slow»), не total
assert 0.3 < _ls_el < 6.0, _ls_el                   # оборвано за ~1с (≈TIME), НЕ за 20с total — режет время
ok(f"real libcurl: зависшее тело рвётся low-speed'ом за {_ls_el:.2f}s (≪ total 20s), вид=low-speed-abort")

# ── (ДИАГНОСТИКА) BACKFILL_DEBUG_URLS: [COUNT]/[PAGE] печатают ПОЛНЫЙ encar-URL + Count + сколько id ─
# извлечено + ключи строки. Ловит ведущую гипотезу «ответ 200, но парсер достаёт 0 id» (ключ ≠ Id).
# Захватываем РЕАЛЬНЫЙ stdout — _dbg печатает напрямую (мимо полного _redact из log(), чтобы URL был цел). ─
import io as _io  # noqa: E402
import contextlib as _ctxlib  # noqa: E402

_old_dbg = backfill.DEBUG_URLS
backfill.DEBUG_URLS = True
_buf = _io.StringIO()
try:
    with _ctxlib.redirect_stdout(_buf):
        # (a) корректный ключ "Id" → id извлекаются; debug показывает Count и id_извлечено
        _good = backfill.make_net_get(
            lambda u, h=None: (200, json.dumps({"Count": 2, "SearchResults": [{"Id": 11}, {"Id": 22}]})),
            backfill.Stats(), 3, sleeper=lambda s: None)
        _gc, _gcol, _gpage = backfill.make_list_io(_good, [1000], [])
        _good_ids = _gpage("(And.x.)", 0, 50)
        _good_cnt = _gc({})
        # (b) НЕВЕРНЫЙ ключ строки ("id" вместо "Id") → 200 OK, но 0 id извлечено (диагноз парсера)
        _bad = backfill.make_net_get(
            lambda u, h=None: (200, json.dumps({"Count": 2, "SearchResults": [{"id": 11}, {"id": 22}]})),
            backfill.Stats(), 3, sleeper=lambda s: None)
        _bc, _bcol, _bpage = backfill.make_list_io(_bad, [1000], [])
        _bad_ids = _bpage("(And.x.)", 0, 50)
finally:
    backfill.DEBUG_URLS = _old_dbg
_out = _buf.getvalue()
assert _good_ids == [11, 22] and _good_cnt == 2 and _bad_ids == []   # поведение неизменно (200 но 0 id → [])
assert "/search/car/list/premium?count=true" in _out and "sr=%7CModifiedDate%7C0%7C50" in _out  # URL ЦЕЛИКОМ (offset/limit)
assert "[PAGE]" in _out and "id_извлечено=2" in _out                 # корректный ключ → 2 id
assert "id_извлечено=0" in _out and "SearchResults=2" in _out and "'id'" in _out  # «200 но 0 id» + реальные ключи видны
assert "[COUNT]" in _out and "Count=2" in _out                       # count виден
ok("BACKFILL_DEBUG_URLS: [COUNT]/[PAGE] печатают URL целиком+Count+id_извлечено+row_keys (ловит «200 но 0 id»)")

# ── (ДИАГНОСТИКА → ФИКС) governor режет параллельность по СТОЙЛ-рейту (-1), не только по бану. ──────
# Диагностика показала: дохлый пул прокси виснет как -1 (бан=0%), а старый governor держал conc высоким
# → connect-timeout-шторм. Проверяем recent_stall_rate + чистую _throttle_target на РОВНО том сценарии. ─
_ss = backfill.Stats(window=10)
for _ in range(7):
    _ss.record(-1, 0)                 # 7 обрывов (таймаут/low-speed/коннект)
for _ in range(3):
    _ss.record(200, 100)              # 3 успеха
assert abs(_ss.recent_stall_rate() - 0.7) < 1e-9        # 70% обрывов
assert _ss.recent_ban_rate() == 0.0                     # бан 0% (нет 403/429) — старый сигнал слеп
# _throttle_target: высокий стойл при 0% бана РЕЖЕТ conc (наш баг), ниже 1 не режет, оба низких — поднимает
assert backfill._throttle_target(8, 0.0, 0.73, 8) == 4  # обрывы 73%, бан 0 → режем вдвое
assert backfill._throttle_target(4, 0.0, 0.73, 8) == 2
assert backfill._throttle_target(2, 0.0, 0.73, 8) == 1
assert backfill._throttle_target(1, 0.0, 0.99, 8) == 1  # ниже 1 не опускаем
assert backfill._throttle_target(8, 0.10, 0.0, 8) == 4  # высокий бан по-прежнему режет (регресс прежнего)
assert backfill._throttle_target(2, 0.0, 0.0, 8) == 3   # оба низкие → +1
assert backfill._throttle_target(8, 0.0, 0.0, 8) == 8   # уже на максимуме → без изменений
assert backfill._throttle_target(3, 0.0, 0.20, 8) == 3  # обрывы 20% < порога 30% и бан 0 но >LOW → держим
ok("governor: recent_stall_rate + _throttle_target режут conc по обрывам (-1), не только по бану (фикс диагностики)")

# ── Production runner fail-closed: no requests/urllib fallback, and rejection precedes storage. ──
_proxy_good = "http://FAKEUSER:FAKEPASS@proxy.invalid:12321"
backfill._validate_proxy_url(_proxy_good)
backfill._validate_proxy_url(os.environ["BACKFILL_PROXY_URL"])  # fake password contains a literal '@'
for _bad_proxy in ("", "proxy.invalid:12321", "http://proxy.invalid:12321", "ftp://u:p@proxy.invalid:21"):
    try:
        backfill._validate_proxy_url(_bad_proxy)
        assert False, _bad_proxy
    except backfill.ProxyClientRequired:
        pass
_sentinel_get = object()
assert backfill._make_fail_closed_client(lambda: ("curl_cffi", _sentinel_get)) == ("curl_cffi", _sentinel_get)
for _fallback_name in ("requests", "urllib"):
    try:
        backfill._make_fail_closed_client(lambda n=_fallback_name: (n, _sentinel_get))
        assert False, _fallback_name
    except backfill.ProxyClientRequired:
        pass

_old_proxy = backfill.BACKFILL_PROXY
_old_workers = backfill.WORKERS
_old_factory = scraper._make_client
_old_storage_init = storage.init
_old_sys_hook = sys.excepthook
_old_thread_hook = threading.excepthook
_storage_touched = []
try:
    backfill.BACKFILL_PROXY = _proxy_good
    backfill.WORKERS = 1
    scraper._make_client = lambda: ("urllib", _sentinel_get)
    storage.init = lambda: _storage_touched.append(True)
    try:
        backfill.main()
        assert False, "main должен завершиться на direct-capable fallback"
    except SystemExit as e:
        assert "curl_cffi" in str(e) and "fallback запрещён" in str(e)
finally:
    backfill.BACKFILL_PROXY = _old_proxy
    backfill.WORKERS = _old_workers
    scraper._make_client = _old_factory
    storage.init = _old_storage_init
    sys.excepthook = _old_sys_hook
    threading.excepthook = _old_thread_hook
assert _storage_touched == []
ok("fail-closed: authenticated proxy + curl_cffi required; fallback exits before storage/network")

# ── Runner SQLite state is redirected out of the immutable application directory. ──
_old_backend = config.DB_BACKEND
_old_db_path = config.DB_PATH
_old_sqlite_path = backfill.SQLITE_PATH
try:
    config.DB_BACKEND = "sqlite"
    backfill.SQLITE_PATH = "/var/lib/encar/encar.db"
    backfill._configure_sqlite_path()
    assert config.DB_PATH == "/var/lib/encar/encar.db"
    backfill.SQLITE_PATH = "relative.db"
    try:
        backfill._configure_sqlite_path()
        assert False, "relative SQLite path must fail"
    except ValueError:
        pass
finally:
    config.DB_BACKEND = _old_backend
    config.DB_PATH = _old_db_path
    backfill.SQLITE_PATH = _old_sqlite_path
ok("runner SQLite path: absolute BACKFILL_SQLITE_PATH override without changing demo defaults")

for p in (cpp, cpp2, cpp3, cpp4, cpp5, cpp_count, cpp_fp, cpp_reslice, cpp_validate, cpp_report):
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(p + suf)
        except OSError:
            pass

print(f"\n>>> ВСЕ {len(PASS)} ПРОВЕРОК ПРОЙДЕНЫ")
