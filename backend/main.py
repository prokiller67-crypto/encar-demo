"""Продуктовый API каталога корейских авто (FastAPI) + превью-витрина.

Читает инвентарь из БД (слой сбора наполняет её отдельно, мы только читаем), переводит энумы на
русский через корневой i18n_ru, считает цену в ₽ и отметку проходимости в РФ. Отдаёт JSON для
фронта (React — следующий шаг) и статический превью-каталог по '/' — чтобы витрину было ВИДНО сразу.

Запуск (локально, на данных encar.db):
    cd backend && DB_BACKEND=sqlite uvicorn main:app --reload --port 8000
    открыть http://localhost:8000
На бой смотрит через .env (DB_BACKEND=postgres, POSTGRES_URL).
"""
import json
import os
import re
import sys
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for p in (_HERE, _ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

import auth        # noqa: E402  — хэш пароля + подписанный токен
import carsdb as db  # noqa: E402  — доступ к таблице cars (carsdb, чтобы не затенять корневой db.py)
import eligibility  # noqa: E402  — проходимость ввоза в РФ
import fx          # noqa: E402  — курс ₩→₽
import i18n_ru     # noqa: E402  — перевод энумов/марок/моделей на русский (корневой модуль)
import storage     # noqa: E402  -- initializes the inventory schema before API startup
import userdb      # noqa: E402  — аккаунты/избранное/заметки/подборки
import passkeys    # noqa: E402
import google_login  # noqa: E402


@asynccontextmanager
async def lifespan(_app):
    """Fail startup if the database is unavailable; initialize additive schemas once."""
    storage.init()
    userdb.init()
    passkeys.settings()
    google_login.settings()
    yield


app = FastAPI(title="Korean Cars Catalog API", version="0.3.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=db.config.CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(passkeys.router)
app.include_router(google_login.router)


# ── аутентификация (зависимости) ─────────────────────────────────────────────
def get_uid(authorization: str = Header(None)):
    """user_id из Bearer-токена или None (аноним). Не падает — просто нет пользователя."""
    if authorization and authorization.lower().startswith("bearer "):
        session = auth.read_session(authorization[7:])
        if session and userdb.session_is_current(*session):
            return session[0]
    return None


def require_uid(uid: int = Depends(get_uid)):
    if uid is None:
        raise HTTPException(status_code=401, detail="Требуется вход")
    return uid


class Creds(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=6, max_length=256)


class Registration(Creds):
    password: str = Field(min_length=8, max_length=256)


class NoteIn(BaseModel):
    text: str = Field(default="", max_length=5000)


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    filters: dict = Field(default_factory=dict)
    notify: bool = False


# ───────────────────────── перевод/сериализация ─────────────────────────────
def _brand_ru(make, manufacturer_en=None):
    return i18n_ru.BRAND_MAP.get(make) or manufacturer_en or make or ""


def _model_ru(model, model_group_en=None):
    translated = i18n_ru.MODEL_MAP.get(model)
    if translated:
        return translated
    if model_group_en and any("\uac00" <= c <= "\ud7a3" for c in (model or "")):
        return model_group_en
    return model or model_group_en or ""


def _photos(raw):
    """photo_urls в БД — JSON-строка со списком URL. Возвращаем list[str]."""
    if not raw:
        return []
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _serialize_list(row, fav_set=None):
    """Лёгкая карточка для сетки каталога (перевод + ₩/₽ + проходимость + 1 фото + избранное)."""
    photos = _photos(row.get("photo_urls"))
    elig = eligibility.check(row.get("year"), row.get("fuel"))
    return {
        "id": row.get("id"),
        "is_favorite": bool(fav_set and row.get("id") in fav_set),
        "make": _brand_ru(row.get("make"), row.get("manufacturer_en")),
        "model": _model_ru(row.get("model"), row.get("model_group_en")),
        "year": row.get("year"),
        "price_krw": row.get("price"),
        "price_rub": fx.krw_to_rub(row.get("price")),
        "mileage": row.get("mileage"),
        "fuel": i18n_ru.fuel_ru(row.get("fuel")),
        "transmission": i18n_ru.trans_ru(row.get("transmission")),
        "color": i18n_ru.color_ru(row.get("color")),
        "region": i18n_ru.region_ru(row.get("address")) if row.get("address") else None,
        "car_type": i18n_ru.car_type_ru(row.get("car_type")),
        "photo": photos[0] if photos else None,
        "eligible": elig["eligible"],
        "eligibility": elig,
        "url": f"https://fem.encar.com/cars/detail/{row.get('id')}",
    }


def _serialize_card(row):
    """Полная карточка: перевод, все характеристики, галерея, описание RU, ₩/₽, проходимость."""
    base = _serialize_list(row)
    base.update({
        "make_kr": row.get("make"),
        "model_kr": row.get("model"),
        "grade": row.get("grade_en") or row.get("grade"),
        "displacement": row.get("displacement"),
        "seat_count": row.get("seat_count"),
        "year_month": row.get("year_month"),
        "first_advertised": row.get("first_advertised"),
        "modify_dt": row.get("modify_dt"),
        "view_count": row.get("view_count"),
        "photos": _photos(row.get("photo_urls")),
        "description": row.get("description_ru") or row.get("description"),
        "description_original": row.get("description"),
        "description_translated": bool(row.get("description_ru")),
        "address": row.get("address"),
    })
    return base


# ───────────────────────────── маршруты API ─────────────────────────────────
@app.get("/api/health")
def health():
    try:
        return {"ok": True, "backend": db.config.DB_BACKEND,
                "revision": os.environ.get("APP_REVISION", "local"), **db.health_status()}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="База данных недоступна") from exc


@app.get("/api/live")
def live():
    """Process liveness without touching external dependencies."""
    return {"ok": True}


@app.get("/api/meta")
def meta():
    """Опции фильтров (марки/топливо/КПП/тип), границы цены/года, курс — для панели фильтров фронта."""
    return {
        "makes": [{"value": v, "label": _brand_ru(v, en)} for v, en in db.make_options()],
        "fuels": [{"value": v, "label": i18n_ru.fuel_ru(v)} for v in db.distinct_values("fuel")],
        "transmissions": [{"value": v, "label": i18n_ru.trans_ru(v)}
                          for v in db.distinct_values("transmission")],
        "car_types": [{"value": v, "label": i18n_ru.car_type_ru(v)}
                      for v in db.distinct_values("car_type")],
        "regions": [{"value": k, "label": v} for k, v in i18n_ru.REGION_RU.items()],
        "bounds": db.price_year_bounds(),
        "fx": fx.get_rate(),
        "sorts": list(db.SORT_SQL.keys()),
        "refresh": db.refresh_status(),
    }


@app.get("/api/cars")
def list_cars(
    q: str = "", make: str = "", model: str = "", fuel: str = "",
    transmission: str = "", car_type: str = "", region: str = "",
    year_min: int = None, year_max: int = None,
    price_min: int = None, price_max: int = None, mileage_max: int = None,
    eligible_only: bool = False,
    sort: str = db.DEFAULT_SORT, page: int = Query(1, ge=1), page_size: int = Query(24, ge=1, le=100),
    uid: int = Depends(get_uid),
):
    """Ведущая функция: поиск + многопараметрическая фильтрация по всему инвентарю."""
    filters = {k: v for k, v in dict(
        q=q, make=make, model=model, fuel=fuel, transmission=transmission,
        car_type=car_type, region=region, year_min=year_min, year_max=year_max,
        price_min=price_min, price_max=price_max, mileage_max=mileage_max,
        eligible_only=eligible_only).items()
        if v is not None and v != ""}
    filters = checked_filters(filters)
    # проходимость теперь фильтруется в SQL (eligibility.eligible_sql) → total/пагинация корректны
    # по всему инвентарю, не только по странице.
    total, rows = db.query_cars(filters, sort=sort, page=page, page_size=page_size)
    fav = set(userdb.list_favorite_ids(uid)) if uid else None
    return {"total": total, "page": page, "page_size": page_size,
            "items": [_serialize_list(r, fav) for r in rows]}


@app.get("/api/cars/{car_id}")
def car_card(car_id: int, uid: int = Depends(get_uid)):
    row = db.get_car(car_id)
    if not row:
        raise HTTPException(status_code=404, detail="Автомобиль не найден")
    card = _serialize_card(row)
    if uid:  # для вошедшего — состояние избранного и его заметка к этой машине
        card["is_favorite"] = car_id in set(userdb.list_favorite_ids(uid))
        card["note"] = userdb.get_note(uid, car_id)
    return card


# ─────────────────────────── accounts ────────────────────────────────────────
def _auth_response(uid, email, auth_version=0):
    return {"token": auth.make_token(uid, auth_version), "user": userdb.get_user(uid)}


@app.post("/api/auth/register", status_code=201)
def register(c: Registration):
    email = c.email.strip().lower()
    # Match ordinary mailbox addresses accepted by the browser's email input.
    local, _, domain = email.rpartition("@")
    if (len(email) > 254 or not 1 <= len(local) <= 64 or
            not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+", local) or
            local.startswith(".") or local.endswith(".") or ".." in local or
            "." not in domain or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                     for label in domain.split("."))):
        raise HTTPException(status_code=422, detail="Введите корректный email")
    if not c.password.strip():
        raise HTTPException(status_code=422, detail="Пароль не должен состоять только из пробелов")
    uid = userdb.create_user(email, auth.hash_password(c.password))
    if uid is None:
        raise HTTPException(status_code=409, detail="Аккаунт с этим email уже существует. Войдите в него.")
    return _auth_response(uid, email)


@app.post("/api/auth/login")
def login(c: Creds):
    u = userdb.get_user_by_email(c.email or "")
    if not u or not auth.verify_password(c.password or "", u["password_hash"]):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    return _auth_response(u["id"], u["email"], u["auth_version"])


@app.get("/api/auth/me")
def me(uid: int = Depends(require_uid)):
    u = userdb.get_user(uid)
    if not u:
        raise HTTPException(status_code=401, detail="Сессия недействительна")
    return u


# ─────────────────────────── избранное (заявка, п.5) ─────────────────────────
@app.get("/api/favorites")
def favorites(uid: int = Depends(require_uid)):
    ids = userdb.list_favorite_ids(uid)
    fav = set(ids)
    items = []
    for cid in ids:
        row = db.get_car(cid)
        if row:
            items.append(_serialize_list(row, fav))
    return {"total": len(items), "items": items}


@app.post("/api/favorites/{car_id}")
def add_favorite(car_id: int, uid: int = Depends(require_uid)):
    if not db.get_car(car_id):
        raise HTTPException(status_code=404, detail="Автомобиль не найден")
    userdb.add_favorite(uid, car_id)
    return {"ok": True, "is_favorite": True}


@app.delete("/api/favorites/{car_id}")
def remove_favorite(car_id: int, uid: int = Depends(require_uid)):
    userdb.remove_favorite(uid, car_id)
    return {"ok": True, "is_favorite": False}


# ─────────────────────────── заметки (заявка, п.9) ───────────────────────────
@app.put("/api/notes/{car_id}")
def set_note(car_id: int, body: NoteIn, uid: int = Depends(require_uid)):
    if not db.get_car(car_id):
        raise HTTPException(status_code=404, detail="Автомобиль не найден")
    userdb.set_note(uid, car_id, body.text)
    return {"ok": True, "text": (body.text or "").strip() or None}


# ────────── подборки = сохранённые фильтры (заявка, п.5) + уведомления (п.8) ──────────
def checked_filters(filters):
    try:
        return db.validate_filters(filters)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/collections")
def collections(uid: int = Depends(require_uid)):
    return {"items": userdb.list_collections(uid)}


@app.post("/api/collections")
def create_collection(c: CollectionIn, uid: int = Depends(require_uid)):
    if not (c.name or "").strip():
        raise HTTPException(status_code=400, detail="Нужно название подборки")
    filters = checked_filters(c.filters)
    cid = userdb.add_collection(uid, c.name.strip(), filters, c.notify)
    return {"id": cid, "ok": True}


@app.delete("/api/collections/{cid}")
def delete_collection(cid: int, uid: int = Depends(require_uid)):
    userdb.delete_collection(uid, cid)
    return {"ok": True}


@app.get("/api/collections/{cid}/new")
def collection_new(cid: int, uid: int = Depends(require_uid)):
    """Count every matching arrival since the user's last inventory snapshot."""
    col = userdb.get_collection(uid, cid)
    if not col:
        raise HTTPException(status_code=404, detail="Подборка не найдена")
    total, rows = db.query_cars(col["filters"], page_size=100, unseen_collection=cid)
    return {"count": total, "items": [_serialize_list(r) for r in rows]}


@app.post("/api/collections/{cid}/seen")
def collection_seen(cid: int, uid: int = Depends(require_uid)):
    col = userdb.get_collection(uid, cid)
    if not col:
        raise HTTPException(status_code=404, detail="Подборка не найдена")
    userdb.mark_collection_seen(uid, cid)
    return {"ok": True}


# Serve only the built React app at '/'. The legacy preview used innerHTML with
# catalog data, so it is deliberately excluded. The API still runs without a build.
_DIST = os.path.join(_ROOT, "frontend", "dist")
if os.path.isdir(_DIST):
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="frontend")
else:
    @app.get("/", include_in_schema=False)
    def frontend_not_built():
        return {"service": "encar-catalog-api", "frontend": "not-built"}
