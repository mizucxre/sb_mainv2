"""API участников разборов и адресов клиентов."""
import io
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.database import db
from app.services.group_service import GroupService
from app.services.order_service import ParticipantService
from app.services.razbor import STAGE_EXPR, STAGE_IDS, STAGE_JOIN, stage_totals

from .core import require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


# --- Участники ---------------------------------------------------------------------

@router.get("/participants")
async def list_participants(
    order_id: Optional[str] = None,
    paid: Optional[bool] = None,
    search: Optional[str] = None,
    group_id: Optional[int] = None,
    stage: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    admin: dict = Depends(require("participants.view")),
):
    """Участники с этапом клиента в разборе (stage: bought | box | received)."""
    if stage and stage not in STAGE_IDS:
        raise HTTPException(400, "Неизвестный этап")
    order_ids = None
    if group_id:
        order_ids = await GroupService.get_group_order_ids(group_id)
        if not order_ids:
            return {"participants": [], "total": 0, "has_more": False, "offset": offset, "limit": limit}

    where, params = [], []

    def add(cond, value):
        params.append(value)
        where.append(cond.replace("$?", f"${len(params)}"))

    if order_id:
        add("p.order_id = $?", order_id)
    if order_ids:
        add("p.order_id = ANY($?::text[])", list(order_ids))
    if paid is not None:
        add("p.paid = $?", paid)
    if search:
        add("(p.username ILIKE $? OR p.order_id ILIKE $?)", f"%{search.strip()}%")
    if stage:
        add(f"({STAGE_EXPR}) = $?", stage)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    count_join = STAGE_JOIN if stage else ""  # этап в счётчике нужен только при фильтре по нему

    async with db.pool.acquire() as conn:
        total = await conn.fetchval(f"SELECT COUNT(*) FROM participants p {count_join} {where_sql}", *params)
        rows = await conn.fetch(
            f"""SELECT p.order_id, p.username, p.paid, p.qty, p.received_at, p.created_at, p.updated_at,
                       {STAGE_EXPR} AS stage, bx.box_id, bx.box_title
                FROM participants p {STAGE_JOIN}
                {where_sql}
                ORDER BY p.updated_at DESC NULLS LAST, p.id DESC
                LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}""", *params, limit, offset)
        summary = await conn.fetchrow(
            "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE paid) AS paid FROM participants"
        )
    return {
        "participants": to_jsonable([dict(r) for r in rows]),
        "total": total,
        "has_more": (offset + limit) < total,
        "offset": offset,
        "limit": limit,
        "summary": {"total": summary["total"], "paid": summary["paid"],
                    "unpaid": summary["total"] - summary["paid"],
                    "stages": await stage_totals()},
    }


@router.put("/participants/{order_id}/{username}/paid")
async def toggle_paid(order_id: str, username: str, admin: dict = Depends(require("participants.edit"))):
    if not await ParticipantService.toggle_participant_paid(order_id, username):
        raise HTTPException(404, "Участник не найден")
    async with db.pool.acquire() as conn:
        paid = await conn.fetchval(
            "SELECT paid FROM participants WHERE order_id = $1 AND username = $2",
            order_id, username.lower().lstrip("@"),
        )
    return {"success": True, "paid": bool(paid), "message": "Статус оплаты обновлён"}


# --- Адреса ------------------------------------------------------------------------

_ADDRESS_COLUMNS = "user_id, username, full_name, phone, city, address, postcode, created_at, updated_at"


async def _query_addresses(search: Optional[str], city: Optional[str],
                           search_name: Optional[str] = None, search_username: Optional[str] = None):
    where, params = [], []

    def add(cond, value):
        params.append(value)
        where.append(cond.replace("$?", f"${len(params)}"))

    if search:
        add("(full_name ILIKE $? OR username ILIKE $? OR phone ILIKE $? OR address ILIKE $?)", f"%{search.strip()}%")
    if search_name:
        add("full_name ILIKE $?", f"%{search_name.strip()}%")
    if search_username:
        add("username ILIKE $?", f"%{search_username.strip().lstrip('@')}%")
    if city:
        add("city = $?", city)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            f"SELECT {_ADDRESS_COLUMNS} FROM addresses {where_sql} ORDER BY updated_at DESC NULLS LAST", *params
        )
    return [dict(r) for r in rows]


@router.get("/addresses")
async def list_addresses(
    search: Optional[str] = None,
    search_name: Optional[str] = None,
    search_username: Optional[str] = None,
    city: Optional[str] = None,
    admin: dict = Depends(require("addresses.view")),
):
    addresses = await _query_addresses(search, city, search_name, search_username)
    async with db.pool.acquire() as conn:
        cities = [r["city"] for r in await conn.fetch(
            "SELECT city, COUNT(*) FROM addresses WHERE city IS NOT NULL AND city <> '' GROUP BY city ORDER BY COUNT(*) DESC"
        )]
    return {"addresses": to_jsonable(addresses), "cities": cities, "total": len(addresses)}


@router.get("/addresses/export/xlsx")
async def export_addresses(
    search: Optional[str] = None,
    city: Optional[str] = None,
    admin: dict = Depends(require("addresses.export")),
):
    import pandas as pd

    rows = await _query_addresses(search, city)
    df = pd.DataFrame([{
        "Telegram ID": r["user_id"],
        "Username": f"@{r['username']}" if r["username"] else "",
        "ФИО": r["full_name"],
        "Телефон": r["phone"],
        "Город": r["city"],
        "Адрес": r["address"],
        "Индекс": r["postcode"],
        "Обновлён": r["updated_at"].strftime("%Y-%m-%d %H:%M") if r["updated_at"] else "",
    } for r in rows])
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        df.to_excel(writer, sheet_name="Адреса", index=False)
    logger.info(f"Addresses exported by {admin['username']} ({len(rows)} rows)")
    filename = f"addresses_{datetime.now():%Y-%m-%d}.xlsx"
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
