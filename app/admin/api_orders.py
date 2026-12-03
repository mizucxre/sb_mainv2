"""API заказов, групп и импорта."""
import io
import logging
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from app.config import STATUSES
from app.database import db
from app.models import Order
from app.services.group_service import GroupService
from app.services.notify import notify_order_created, run_in_background
from app.services.order_service import OrderService, ParticipantService
from app.utils.validators import extract_usernames

from .core import get_current_admin, require, require_any, to_jsonable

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


def _match_status(value: str) -> Optional[str]:
    """Найти статус из списка: точное совпадение или без учёта регистра/эмодзи."""
    if not value:
        return None
    value = str(value).strip()
    if value in STATUSES:
        return value

    def norm(s):
        return re.sub(r"[^\w\s()]", "", s, flags=re.UNICODE).strip().lower()

    target = norm(value)
    for status in STATUSES:
        if norm(status) == target:
            return status
    return None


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

    if "status" in data or not partial:
        status = _match_status(data.get("status"))
        if not status:
            errors["status"] = "Выберите статус из списка"
        else:
            clean["status"] = status

    if "note" in data:
        note = (data.get("note") or "").strip()
        if len(note) > 1000:
            errors["note"] = "Метка слишком длинная (макс. 1000)"
        else:
            clean["note"] = note

    return clean, errors


# --- Заказы ------------------------------------------------------------------------

@router.get("/statuses")
async def get_statuses(admin: dict = Depends(get_current_admin)):
    return {"statuses": STATUSES}


@router.get("/orders")
async def list_orders(
    status: Optional[str] = None,
    country: Optional[str] = None,
    note: Optional[str] = None,
    search: Optional[str] = None,
    group_id: Optional[int] = None,
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    admin: dict = Depends(require("orders.view")),
):
    orders, total = await OrderService.search_orders(
        status=status, country=country, note=note, search=search,
        group_id=group_id, limit=limit, offset=offset,
    )
    return {
        "orders": to_jsonable(orders),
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
    participants = await ParticipantService.get_participants(order_id)
    async with db.pool.acquire() as conn:
        subs = await conn.fetch(
            """SELECT s.user_id, a.username
               FROM subscriptions s
               LEFT JOIN LATERAL (
                   SELECT username FROM addresses WHERE user_id = s.user_id LIMIT 1
               ) a ON TRUE
               WHERE s.order_id = $1""",
            order_id,
        )
    groups = await GroupService.get_groups_for_order(order_id)
    return {
        "order": to_jsonable(order),
        "participants": to_jsonable(participants),
        "subscribers": len(subs),
        "subscribers_list": [r["username"] for r in subs if r["username"]],
        "groups": to_jsonable(groups),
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

    order = Order(note=clean.get("note", ""), **{k: v for k, v in clean.items() if k != "note"})
    if not await OrderService.add_order(order):
        raise HTTPException(500, "Не удалось создать заказ")

    usernames = extract_usernames(order.client_name)
    if usernames:
        await ParticipantService.ensure_participants(order.order_id, usernames)
        run_in_background(notify_order_created(order, usernames))

    group_id = data.get("group_id")
    if group_id:
        try:
            await GroupService.add_orders_to_group(int(group_id), [order.order_id])
        except Exception as e:
            logger.warning(f"Could not add order {order.order_id} to group {group_id}: {e}")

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


@router.post("/orders/bulk-update-status")
async def bulk_update_status(request: Request, admin: dict = Depends(require("orders.edit"))):
    data = await _json(request)
    ids = _order_ids(data)
    status = _match_status(data.get("status"))
    if not status:
        raise HTTPException(400, "Выберите статус из списка")
    updated = await OrderService.bulk_update_order_statuses(ids, status)
    return {
        "success": True,
        "message": f"Статус обновлён у {updated} из {len(ids)} заказов",
        "updated": updated,
        "errors": 0,
    }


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
        row.setdefault("status", STATUSES[0])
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
        order = Order(note=clean.get("note", ""), **{k: v for k, v in clean.items() if k != "note"})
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
    "status": ["status", "статус"],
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
            continue
        country = (pick(row, "country", "CN") or "CN").upper()
        raw_status = pick(row, "status")
        matched = _match_status(raw_status)
        status = matched or STATUSES[0]
        if raw_status and not matched:
            warnings.append(f"Строка {index + 2}: статус «{raw_status}» не найден — поставлен «{status}»")
        order_id = number.upper() if number.upper().startswith(f"{country}-") else f"{country}-{number}".upper()
        orders.append({
            "order_id": order_id,
            "client_name": client,
            "country": country,
            "status": status,
            "note": pick(row, "note"),
        })

    return {"success": True, "orders": orders, "total": len(orders), "warnings": warnings[:50]}


# --- Группы ------------------------------------------------------------------------

@router.get("/groups")
async def list_groups(admin: dict = Depends(require_any("orders.view", "broadcast.send"))):
    return {"groups": to_jsonable(await GroupService.list_groups())}


@router.post("/groups")
async def create_group(request: Request, admin: dict = Depends(require("orders.create"))):
    data = await _json(request)
    name = (data.get("name") or "").strip()
    if not name or len(name) > 100:
        raise HTTPException(400, "Название группы — от 1 до 100 символов")
    try:
        group = await GroupService.create_group(name)
    except Exception:
        raise HTTPException(400, "Группа с таким названием уже есть")
    return {"success": True, "group": to_jsonable(group)}


@router.put("/groups/{group_id}")
async def update_group(group_id: int, request: Request, admin: dict = Depends(require("orders.edit"))):
    data = await _json(request)
    name = (data.get("name") or "").strip()
    if not name or len(name) > 100:
        raise HTTPException(400, "Название группы — от 1 до 100 символов")
    try:
        group = await GroupService.update_group(group_id, name)
    except Exception:
        raise HTTPException(400, "Группа с таким названием уже есть")
    if not group:
        raise HTTPException(404, "Группа не найдена")
    return {"success": True, "group": to_jsonable(group)}


@router.delete("/groups/{group_id}")
async def delete_group(group_id: int, admin: dict = Depends(require("orders.delete"))):
    await GroupService.delete_group(group_id)
    return {"success": True}


@router.get("/groups/{group_id}/orders")
async def group_orders(group_id: int, admin: dict = Depends(require("orders.view"))):
    return {"orders": to_jsonable(await GroupService.get_group_orders(group_id))}


@router.post("/groups/{group_id}/orders")
async def add_group_orders(group_id: int, request: Request, admin: dict = Depends(require("orders.edit"))):
    ids = _order_ids(await _json(request))
    await GroupService.add_orders_to_group(group_id, ids)
    return {"success": True}


@router.delete("/groups/{group_id}/orders")
async def remove_group_orders(group_id: int, request: Request, admin: dict = Depends(require("orders.edit"))):
    ids = _order_ids(await _json(request))
    await GroupService.remove_orders_from_group(group_id, ids)
    return {"success": True}


@router.post("/groups/{group_id}/update_status")
async def group_update_status(group_id: int, request: Request, admin: dict = Depends(require("orders.edit"))):
    data = await _json(request)
    status = _match_status(data.get("status"))
    if not status:
        raise HTTPException(400, "Выберите статус из списка")
    ids = await GroupService.get_group_order_ids(group_id)
    updated = await OrderService.bulk_update_order_statuses(ids, status)
    return {"success": True, "count": updated, "total": len(ids)}
