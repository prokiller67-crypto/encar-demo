"""Отметка допустимости ввоза автомобиля в РФ (ведущая отличительная функция продукта).

ГРУБЫЕ пороги, вынесенные в КОНФИГ (см. риск №3 заявки: возрастные/эко-ограничения РФ меняются →
держим значения здесь, уточняем позже, логику не переписываем). Чистые функции — юнит-тестируемо.

Два гейта:
  • ЭКО-КЛАСС: для ввоза физлицом в РФ требуется Евро-5. Грубый прокси — год выпуска: авто с
    EURO5_MIN_YEAR и новее считаем проходными по эко (электромобили — всегда). Старше — НЕ проходит.
  • ВОЗРАСТ (пошлина): пошлина для физлиц минимальна на авто 3–5 лет. Возраст сам по себе НЕ
    запрещает ввоз, но влияет на выгодность → отдаём справочную «полосу пошлины», не блокируя.

Порог по эко — единственный жёсткий (eligible=False с причиной). Полоса возраста — информативная.
"""
import datetime

# ── КОНФИГ порогов (грубо; уточняется без правки логики) ──────────────────────
EURO5_MIN_YEAR = 2014       # авто этого года и новее считаем проходными по эко-классу (Евро-5)
DUTY_SWEET_MIN = 3          # 3–5 лет — оптимальная возрастная полоса (минимальная пошлина физлицу)
DUTY_SWEET_MAX = 5
# топлива, у которых эко-гейт не применяется (электро — всегда проходит)
ECO_EXEMPT_FUELS = ("전기", "Электро", "electric", "EV")


def current_year():
    return datetime.date.today().year


def car_age(year, as_of=None):
    """Возраст авто в годах (по году выпуска). None → None."""
    if not year:
        return None
    return max(0, (as_of or current_year()) - int(year))


def _is_electric(fuel):
    f = (fuel or "").strip().lower()
    return any(x.lower() in f for x in ECO_EXEMPT_FUELS)


# KR-термин электро в БД (fuel хранится как оригинал KR); i18n — только при сериализации
_KR_ELECTRIC = "전기"


def eligible_sql(ph):
    """SQL-предикат ЖЁСТКОГО эко-гейта проходимости под плейсхолдер движка (sqlite '?', pg '%s').
    Возвращает (clause, params). Проходит: год ≥ EURO5_MIN_YEAR ИЛИ электро (по KR-термину в fuel).
    Держим В ОДНОМ МЕСТЕ с check(), чтобы SQL-фильтр и отметка на карточке не разъезжались.
    NULL год/топливо → предикат ложен → не проходит (как и check при неизвестном годе)."""
    clause = f"(year >= {ph} OR fuel LIKE {ph})"
    return clause, [EURO5_MIN_YEAR, f"%{_KR_ELECTRIC}%"]


def duty_band(age):
    """Справочная полоса пошлины по возрасту: 'optimal' (3–5), 'under' (<3), 'over' (>5), None."""
    if age is None:
        return None
    if age < DUTY_SWEET_MIN:
        return "under"
    if age > DUTY_SWEET_MAX:
        return "over"
    return "optimal"


_BAND_NOTE = {
    "optimal": "Оптимальный возраст (3–5 лет) — минимальная пошлина для физлица.",
    "under": "Моложе 3 лет — повышенная пошлина/утильсбор.",
    "over": "Старше 5 лет — повышенная пошлина, растёт с возрастом.",
}


def check(year=None, fuel=None, as_of=None):
    """Отметка проходимости. Возвращает dict:
      eligible: bool         — проходит ли по ЖЁСТКОМУ гейту (эко-класс)
      reasons:  list[str]    — причины непроходимости (пусто если проходит)
      age:      int|None     — возраст в годах
      duty_band: str|None    — 'optimal'|'under'|'over' (справочно)
      note:     str          — краткое пояснение (полоса пошлины / причина)
    """
    age = car_age(year, as_of)
    electric = _is_electric(fuel)
    reasons = []

    eco_ok = electric or (year is not None and int(year) >= EURO5_MIN_YEAR)
    if year is None:
        reasons.append("Год выпуска неизвестен — проходимость не определить.")
        eligible = False
    elif not eco_ok:
        reasons.append(f"Не проходит по эко-классу: нужен Евро-5 (год ≥ {EURO5_MIN_YEAR}), "
                       f"у авто {int(year)}.")
        eligible = False
    else:
        eligible = True

    band = duty_band(age)
    note = _BAND_NOTE.get(band, "") if eligible else reasons[0]
    return {"eligible": eligible, "reasons": reasons, "age": age,
            "duty_band": band, "note": note}
