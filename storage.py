"""Шов хранилища: ВЕСЬ доступ к БД идёт ТОЛЬКО через этот модуль.

scraper.py / report.py / view.py / liveness.py импортируют storage, а НЕ sqlite3.
Бэкенд выбирается флагом config.DB_BACKEND ('sqlite' дефолт | 'postgres').
В Фазе B Postgres подключается добавлением storage_postgres.py и сменой флага —
сигнатуры функций ниже не меняются.

Публичный API (одинаков для всех бэкендов):
    init()
    upsert_cars(rows)          rows: list[dict] с ключами схемы cars (+ idempotent по id)
    write_run(ts_start, ts_end, status, records_collected, last_http_code, error_msg)
    recent_cars(limit)  -> list[dict]  (photo_urls уже распарсен в list)
    recent_runs(limit)  -> list[dict]
    runs_in_window(start_date, end_date) -> list[(date_str, status_str)]
"""
import config

# Канонический порядок столбцов cars (полный набор полей Евгения, 1:1 с detail).
# Источник истины для ОБОИХ бэкендов и build_row() в скрейпере — чтобы 31 колонка
# не разъехалась между sqlite/postgres/parse.
CARS_COLUMNS = [
    "id", "raw_json",
    # имена/модель (KR + English)
    "make", "manufacturer_en", "model", "model_group", "model_group_en",
    "grade", "grade_en",
    # год
    "year", "year_month",
    # цена/пробег
    "price", "mileage",
    # spec
    "color", "fuel", "displacement", "seat_count", "transmission",
    # прочее
    "trust", "vehicle_no", "car_type", "address", "url",
    # даты/счётчики
    "view_count", "first_advertised", "regist_dt", "modify_dt",
    # страховая/ДТП-история (record/open, см. RECON_ACCIDENT.md). cost — в СЫРЫХ вонах.
    "my_accident_cnt", "my_accident_cost", "other_accident_cnt", "other_accident_cost",
    "accident_json",
    # инспекция (성능점검, inspection/vehicle/{id}). Сводка + проблемные панели (outers).
    "inspection_json",
    # контент/фото
    "description", "photo_urls",
    # служебное
    "first_seen", "last_seen",
]
# Числовые столбцы (остальные — TEXT). Бэкенды берут типы отсюда.
CARS_INT_COLS = {
    "id", "year", "price", "mileage", "displacement", "seat_count", "view_count",
    "my_accident_cnt", "my_accident_cost", "other_accident_cnt", "other_accident_cost",
}

# Обратная совместимость со старым именем.
CARS_FIELDS = CARS_COLUMNS


def _backend():
    if getattr(config, "DB_BACKEND", "sqlite") == "postgres":
        import storage_postgres as b  # добавляется в Фазе B
        return b
    import storage_sqlite as b
    return b


def init():
    return _backend().init()


def upsert_cars(rows):
    return _backend().upsert_cars(rows)


def write_run(ts_start, ts_end, status, records_collected, last_http_code, error_msg):
    return _backend().write_run(
        ts_start, ts_end, status, records_collected, last_http_code, error_msg
    )


def recent_cars(limit=60):
    return _backend().recent_cars(limit)


def recent_runs(limit=30):
    return _backend().recent_runs(limit)


def runs_in_window(start_date, end_date):
    return _backend().runs_in_window(start_date, end_date)


# description_ru — кэш машинного перевода. ВНЕ CARS_COLUMNS специально: upsert скрейпера её
# НЕ трогает (иначе следующий скрейп затёр бы кэш null'ом). Пишет ТОЛЬКО translate.py.
def update_description_ru(car_id, text):
    return _backend().update_description_ru(car_id, text)


def description_rows():
    return _backend().description_rows()


def save_description_translation(car_id, original, translated):
    return _backend().save_description_translation(car_id, original, translated)


def backend_name():
    return getattr(config, "DB_BACKEND", "sqlite")
