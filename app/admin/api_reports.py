"""Дашборд, аналитика и выгрузки."""
import io
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.database import db
from app.services.order_service import OrderService

from .core import get_current_admin, has_perm, require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/stats")
async def stats(admin: dict = Depends(get_current_admin)):
    data = await OrderService.get_analytics()
    return {
        "total_orders": data["total_orders"],
        "active_orders": data["active_orders"],
        "completed_orders": data["completed_orders"],
        "orders_last_7_days": data["orders_last_7_days"],
        "total_participants": data["unique_participants"],
        "total_subscriptions": data["total_subscriptions"],
        "total_clients": data["total_clients"],
        "unpaid": data["payment_stats"]["unpaid"],
    }


@router.get("/dashboard")
async def dashboard(admin: dict = Depends(get_current_admin)):
    """Всё для главной страницы одним запросом."""
    data = await OrderService.get_analytics()
    recent = []
    if has_perm(admin, "orders.view"):
        recent, _ = await OrderService.search_orders(limit=8)
    async with db.pool.acquire() as conn:
        unpaid_orders = await conn.fetch(
            """SELECT order_id, COUNT(*) AS unpaid FROM participants
               WHERE paid = FALSE GROUP BY order_id ORDER BY unpaid DESC LIMIT 5""")
    data["recent_orders"] = to_jsonable(recent)
    data["top_unpaid_orders"] = [dict(r) for r in unpaid_orders] if has_perm(admin, "participants.view") else []
    return data


@router.get("/reports/analytics")
async def analytics(admin: dict = Depends(require("reports.view"))):
    return await OrderService.get_analytics()


def _xlsx_response(sheets: dict, name: str) -> Response:
    import pandas as pd

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        for sheet, rows in sheets.items():
            pd.DataFrame(rows).to_excel(writer, sheet_name=sheet, index=False)
    filename = f"{name}_{datetime.now():%Y-%m-%d}.xlsx"
    return Response(content=output.getvalue(), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""


async def _orders_rows(status=None, country=None):
    where, params = [], []
    if status:
        params.append(status)
        where.append(f"o.status = ${len(params)}")
    if country:
        params.append(country.upper())
        where.append(f"o.country = ${len(params)}")
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            f"""SELECT o.order_id, o.client_name, o.country, o.status, o.note, o.created_at, o.updated_at,
                       COUNT(p.username) AS participants,
                       COUNT(p.username) FILTER (WHERE p.paid) AS paid
                FROM orders o LEFT JOIN participants p ON p.order_id = o.order_id
                {where_sql}
                GROUP BY o.order_id, o.client_name, o.country, o.status, o.note, o.created_at, o.updated_at
                ORDER BY o.updated_at DESC NULLS LAST""", *params)
    return [{
        "Заказ": r["order_id"], "Клиенты": r["client_name"], "Страна": r["country"],
        "Статус": r["status"], "Метка": r["note"] or "",
        "Участников": r["participants"], "Оплатили": r["paid"],
        "Создан": _fmt(r["created_at"]), "Обновлён": _fmt(r["updated_at"]),
    } for r in rows]


async def _participants_rows():
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT p.order_id, p.username, p.paid, o.status, p.created_at, p.updated_at
               FROM participants p LEFT JOIN orders o ON o.order_id = p.order_id
               ORDER BY p.order_id, p.username""")
    return [{
        "Заказ": r["order_id"], "Username": f"@{r['username']}", "Оплачено": "Да" if r["paid"] else "Нет",
        "Статус заказа": r["status"] or "", "Добавлен": _fmt(r["created_at"]), "Обновлён": _fmt(r["updated_at"]),
    } for r in rows]


@router.get("/reports/export/{report_type}")
async def export_report(report_type: str, status: str = Query(None), country: str = Query(None),
                        admin: dict = Depends(require("reports.export"))):
    if report_type == "orders":
        return _xlsx_response({"Заказы": await _orders_rows(status, country)}, "orders")
    if report_type == "participants":
        return _xlsx_response({"Участники": await _participants_rows()}, "participants")
    if report_type == "unpaid":
        rows = [r for r in await _participants_rows() if r["Оплачено"] == "Нет"]
        return _xlsx_response({"Неоплаченные": rows}, "unpaid")
    if report_type == "full":
        return _xlsx_response({"Заказы": await _orders_rows(), "Участники": await _participants_rows()}, "full_report")
    raise HTTPException(400, "Неизвестный тип отчёта")


@router.get("/telegram/posts")
async def telegram_posts(limit: int = Query(5, ge=1, le=10), admin: dict = Depends(get_current_admin)):
    from app.services.telegram_service import telegram_service
    try:
        return {"posts": await telegram_service.get_channel_posts(limit)}
    except Exception as e:
        logger.error(f"Error fetching Telegram posts: {e}")
        return {"posts": []}
