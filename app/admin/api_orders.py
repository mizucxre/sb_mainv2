"""API заказов (разборов) и импорта.

Статусов разбора больше нет: у каждого клиента в разборе свой этап (🛒 выкуплен → 📦 оплата коробки →
✅ получил), см. app/services/razbor.py. Колонка orders.status осталась в БД (NOT NULL) — при создании
пишем туда razbor.LEGACY_STATUS, больше нигде её не читаем и не меняем.
"""
import io
import logging
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from app.database import db
from app.models import Order
from app.services import razbor
from app.services.notify import notify_order_created, run_in_background
from app.services.order_service import OrderService, ParticipantService
from app.services.tg_payments import PAY_CHAT
from app.utils.validators import extract_usernames

from .core import require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

COUNTRY_RE = re.compile(r"^[A-Z]{2,3}$")


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Ожидался JSON-объект")
    return data


def _order_json(order: Order) -> dict:
    """Заказ для админки — без устаревшего поля статуса."""
    data = to_jsonable(order)
    data.pop("status", None)
    return data


def _new_order(clean: dict) -> Order:
    return Order(status=razbor.LEGACY_STATUS, note=clean.get("note", ""),
                 **{k: v for k, v in clean.items() if k != "note"})


def _empty_stages() -> dict:
    return {**{s: 0 for s in razbor.STAGE_IDS}, "total": 0}


async def _stage_counts(order_ids: List[str]) -> dict:
    """Сводка этапов по разборам страницы. Если запрос упал — список всё равно отдаём, без этапов."""
    if not order_ids:
        return {}
    try:
        return await razbor.stage_counts(order_ids)
    except Exception as e:
        logger.error(f"Stage counts failed: {e}")
        return {}


async def _participants(order_id: str) -> list:
    """Участники с этапом, строкой из поста, суммой и коробкой + даты добавления и изменения."""
    rows = await razbor.participants_with_stage(order_id)
    times = {p.username.lower(): p for p in await ParticipantService.get_participants(order_id)}
    for r in rows:
        p = times.get((r.get("username") or "").lower())
        r["created_at"] = p.created_at if p else None
        r["updated_at"] = p.updated_at if p else None
    return to_jsonable(rows)


def _validate_order_fields(data: dict, partial: bool) -> tuple:
    errors, clean = {}, {}

    if "order_id" in data or not partial:
        order_id = (data.get("order_id") or "").strip().upper()
        if not order_id:
            errors["order_id"] = "Укажите номер заказа"
        elif len(order_id) > 50:
            errors["order_id"] = "Слишком длинный номер (макс. 50)"
        else:
            clean["order_id"] = order_id

    if "client_name" in data or not partial:
        client = (data.get("client_name") or "").strip()
        if not client:
            errors["client_name"] = "Укажите клиентов (например, @username)"
        else:
            clean["client_name"] = client

    if "country" in data or not partial:
        country = (data.get("country") or "").strip().upper()
        if not COUNTRY_RE.match(country):
            errors["country"] = "Код страны из 2–3 букв (KR, CN…)"
        else:
            clean["country"] = country

    if "note" in data:
        note = (data.get("note") or "").strip()
        if len(note) > 1000:
            errors["note"] = "Метка слишком длинная (макс. 1000)"
        else:
            clean["note"] = note

    return clean, errors


# --- Заказы ------------------------------------------------------------------------

@router.get("/orders")
async def list_orders(
    country: Optional[str] = None,
    note: Optional[str] = None,
    search: Optional[str] = None,
    group_id: Optional[int] = None,
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    admin: dict = Depends(require("orders.view")),
):
    orders, total = await OrderService.search_orders(
        country=country, note=note, search=search,
        group_id=group_id, limit=limit, offset=offset,
    )
    counts = await _stage_counts([o.order_id for o in orders])
    items = []
    for o in orders:
        item = _order_json(o)
        item["stages"] = counts.get(o.order_id) or _empty_stages()
        items.append(item)
    return {
        "orders": items,
        "total": total,
        "has_more": total > offset + limit,
        "offset": offset,
        "limit": limit,
    }


@router.post("/orders/exists")
async def orders_exist(request: Request, admin: dict = Depends(require("orders.view"))):
    """Какие из переданных номеров уже есть в базе (для предпросмотра импорта)."""
    ids = [str(i).strip().upper() for i in ((await _json(request)).get("order_ids") or []) if i][:5000]
    if not ids:
        return {"existing": []}
    async with db.pool.acquire() as conn:
        rows = await conn.fetch("SELECT order_id FROM orders WHERE upper(order_id) = ANY($1)", ids)
    return {"existing": [r["order_id"] for r in rows]}


@router.get("/orders/unique-notes")
async def unique_notes(admin: dict = Depends(require("orders.view"))):
    return {"notes": await OrderService.get_unique_notes()}


@router.get("/orders/{order_id}")
async def get_order(order_id: str, admin: dict = Depends(require("orders.view"))):
    order = await OrderService.get_order(order_id)
    if not order:
        raise HTTPException(404, "Заказ не найден")
    participants = await _participants(order.order_id)
    async with db.pool.acquire() as conn:
        subs = await conn.fetch(
            """SELECT s.user_id, a.username
               FROM subscriptions s
               LEFT JOIN LATERAL (
                   SELECT username FROM addresses WHERE user_id = s.user_id LIMIT 1
               ) a ON TRUE
               WHERE s.order_id = $1""",
            order.order_id,
        )
        # последний пост разбора в канале оплат (номер сравниваем без дефисов и регистра)
        post = await conn.fetchrow(
            """SELECT message_id, posted_at, jsonb_array_length(photos) AS photos FROM tg_pay_posts
               WHERE chat = $1 AND regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') = $2
               ORDER BY (jsonb_array_length(photos) > 0) DESC, message_id DESC LIMIT 1""",
            PAY_CHAT, razbor.norm_order(order.order_id),
        )
    return {
        "order": _order_json(order),
        "participants": participants,
        "post_url": f"https://t.me/{PAY_CHAT}/{post['message_id']}" if post else None,
        "post_at": post["posted_at"].isoformat() if post and post["posted_at"] else None,
        # фото поста отдаёт публичный адрес мини-аппа /app/photo/<post_id>/<n> (канал публичный)
        "post_id": post["message_id"] if post else None,
        "photos": post["photos"] if post else 0,
        "subscribers": len(subs),
        "subscribers_list": [r["username"] for r in subs if r["username"]],
    }


@router.post("/orders/create")
async def create_order(request: Request, admin: dict = Depends(require("orders.create"))):
    data = await _json(request)
    clean, errors = _validate_order_fields(data, partial=False)
    if errors:
        return JSONResponse(status_code=400, content={"success": False, "errors": errors,
                                                      "detail": next(iter(errors.values()))})
    if await OrderService.get_order(clean["order_id"]):
        return JSONResponse(status_code=400, content={"success": False,
                                                      "errors": {"order_id": "Такой заказ уже есть"},
                                                      "detail": "Заказ с таким номером уже существует"})

    order = _new_order(clean)
    if not await OrderService.add_order(order):
        raise HTTPException(500, "Не удалось создать заказ")

    usernames = extract_usernames(order.client_name)
    if usernames:
        await ParticipantService.ensure_participants(order.order_id, usernames)
        run_in_background(notify_order_created(order, usernames))


    return {"success": True, "message": "Заказ создан", "order_id": order.order_id}


@router.put("/orders/{order_id}")
async def update_order(order_id: str, request: Request, admin: dict = Depends(require("orders.edit"))):
    order = await OrderService.get_order(order_id)
    if not order:
        return JSONResponse(status_code=404, content={"success": False, "detail": "Заказ не найден"})

    data = await _json(request)
    clean, errors = _validate_order_fields(data, partial=True)
    new_id = clean.get("order_id")
    if new_id and new_id != order.order_id and await OrderService.get_order(new_id):
        errors["order_id"] = "Заказ с таким номером уже существует"
    if errors:
        return JSONResponse(status_code=400, content={"success": False, "errors": errors,
                                                      "detail": next(iter(errors.values()))})
    if new_id == order.order_id:
        clean.pop("order_id")
    if not clean:
        return {"success": True, "message": "Нет изменений", "order_id": order.order_id}

    if not await OrderService.update_order(order_id, clean):
        return JSONResponse(status_code=500, content={"success": False, "detail": "Ошибка при обновлении заказа"})

    current_id = clean.get("order_id", order_id)
    new_client = clean.get("client_name")
    if new_client:
        existing = {p.username for p in await ParticipantService.get_participants(current_id)}
        added = [u for u in extract_usernames(new_client) if u.lower() not in existing]
        if added:
            await ParticipantService.ensure_participants(current_id, added)
            updated = await OrderService.get_order(current_id)
            if updated:
                run_in_background(notify_order_created(updated, added))

    return {"success": True, "message": "Заказ обновлён", "order_id": current_id}


@router.delete("/orders/{order_id}")
async def delete_order(order_id: str, admin: dict = Depends(require("orders.delete"))):
    if not await OrderService.get_order(order_id):
        raise HTTPException(404, "Заказ не найден")
    if not await OrderService.delete_order(order_id):
        raise HTTPException(500, "Ошибка при удалении заказа")
    logger.info(f"Order {order_id} deleted by {admin['username']}")
    return {"success": True, "message": "Заказ удалён"}


def _order_ids(data: dict) -> List[str]:
    ids = data.get("order_ids") or []
    if not isinstance(ids, list) or not ids:
        raise HTTPException(400, "Не выбраны заказы")
    if len(ids) > 2000:
        raise HTTPException(400, "Слишком много заказов за раз (макс. 2000)")
    return [str(i) for i in ids]


@router.post("/orders/bulk-delete")
async def bulk_delete(request: Request, admin: dict = Depends(require("orders.delete"))):
    data = await _json(request)
    ids = _order_ids(data)
    deleted = 0
    for oid in ids:
        if await OrderService.delete_order(oid):
            deleted += 1
    logger.info(f"Bulk delete of {deleted} orders by {admin['username']}")
    return {
        "success": True,
        "message": f"Удалено {deleted} из {len(ids)} заказов",
        "deleted": deleted,
        "errors": len(ids) - deleted,
    }


# --- Этапы участников ----------------------------------------------------------------

@router.put("/orders/{order_id}/participants/{username}/received")
async def set_participant_received(order_id: str, username: str, request: Request,
                                   admin: dict = Depends(require("participants.edit"))):
    """Отметить или снять «✅ получил» за клиента (обычно клиент отмечает сам в мини-аппе)."""
    received = (await _json(request)).get("received")
    if not isinstance(received, bool):
        raise HTTPException(400, "Передайте received: true или false")
    username = username.strip().lstrip("@")
    if not await razbor.set_received(order_id, username, received):
        raise HTTPException(404, "Участник не найден")
    logger.info(f"Participant @{username} in {order_id}: received={received} by {admin['username']}")
    row = next((p for p in await razbor.participants_with_stage(order_id)
                if (p.get("username") or "").lower() == username.lower()), None)
    return {
        "success": True,
        "received": received,
        "participant": to_jsonable(row) if row else None,
        "message": f"@{username}: отмечено «получил»" if received else f"@{username}: отметка «получил» снята",
    }


# --- Импорт ------------------------------------------------------------------------

@router.post("/orders/bulk")
async def bulk_create(request: Request, admin: dict = Depends(require("orders.create"))):
    data = await _json(request)
    rows = data.get("orders") or []
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "Нет данных для импорта")
    if len(rows) > 2000:
        raise HTTPException(400, "Слишком много строк за раз (макс. 2000)")

    results = {"total": len(rows), "success": 0, "errors": 0, "duplicates": 0, "errorList": []}
    created = []
    for row in rows:
        row = row if isinstance(row, dict) else {}
        clean, errors = _validate_order_fields(row, partial=False)
        oid = clean.get("order_id") or row.get("order_id") or "—"
        if errors:
            results["errors"] += 1
            results["errorList"].append({"order_id": oid, "message": "; ".join(errors.values())})
            continue
        if await OrderService.get_order(clean["order_id"]):
            results["duplicates"] += 1
            results["errorList"].append({"order_id": oid, "message": "Заказ уже существует"})
            continue
        order = _new_order(clean)
        if not await OrderService.add_order(order):
            results["errors"] += 1
            results["errorList"].append({"order_id": oid, "message": "Ошибка базы данных"})
            continue
        usernames = extract_usernames(order.client_name)
        if usernames:
            await ParticipantService.ensure_participants(order.order_id, usernames)
        created.append((order, usernames))
        results["success"] += 1

    if created and data.get("notify", True):
        async def _notify_all():
            for order, usernames in created:
                try:
                    await notify_order_created(order, usernames)
                except Exception as e:
                    logger.error(f"Import notification error for {order.order_id}: {e}")
        run_in_background(_notify_all())

    return results


COLUMN_ALIASES = {
    "order_number": ["order_number", "order_id", "номер", "номер заказа", "заказ"],
    "client_name": ["client_name", "client", "клиент", "клиенты", "участники"],
    "country": ["country", "страна"],
    "note": ["note", "метка", "примечание", "комментарий"],
}


@router.post("/orders/parse-excel")
async def parse_excel(file: UploadFile = File(...), admin: dict = Depends(require("orders.create"))):
    if not (file.filename or "").lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Поддерживаются только файлы .xlsx и .xls")
    contents = await file.read()
    if len(contents) > 10 * 1024 * 1024:
        raise HTTPException(400, "Файл больше 10 МБ")

    import pandas as pd
    try:
        df = pd.read_excel(io.BytesIO(contents))
    except Exception as e:
        raise HTTPException(400, f"Не удалось прочитать файл: {e}")

    columns = {str(c).strip().lower(): c for c in df.columns}

    def pick(row, field, default=""):
        for alias in COLUMN_ALIASES[field]:
            if alias in columns:
                value = row[columns[alias]]
                if pd.isna(value):
                    return default
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                return str(value).strip()
        return default

    orders, warnings = [], []
    for index, row in df.iterrows():
        number = pick(row, "order_number")
        client = pick(row, "client_name")
        if not number or not client:
            if number or client:
                warnings.append(f"Строка {index + 2}: нет {'клиента' if number else 'номера'} — пропущена")
            continue
        country = (pick(row, "country", "CN") or "CN").upper()
        order_id = number.upper() if number.upper().startswith(f"{country}-") else f"{country}-{number}".upper()
        orders.append({
            "order_id": order_id,
            "client_name": client,
            "country": country,
            "note": pick(row, "note"),
        })

    return {"success": True, "orders": orders, "total": len(orders), "warnings": warnings[:50]}


