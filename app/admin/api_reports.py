"""Дашборд, аналитика и выгрузки.

Статусов разборов больше нет: вместо них у каждого клиента в разборе свой этап
(🛒 выкуплен → 📦 оплата коробки → ✅ получил, см. app/services/razbor.py).
"""
import io
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.database import db
from app.services.razbor import STAGE_EXPR, STAGE_IDS, STAGE_JOIN, STAGES, stage_counts

from .core import get_current_admin, has_perm, require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STAGE_LABELS = {s["id"]: f"{s['emoji']} {s['title']}" for s in STAGES}
NO_STAGES = {"bought": 0, "box": 0, "received": 0, "total": 0}


async def _analytics() -> dict:
    """Сводка для главной и отчётов: разборы, этапы клиентов (всего и по странам), оплаты, динамика."""
    async with db.pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM orders") or 0
        # «в работе» — есть клиент, который ещё не получил; «получены» — все клиенты разбора получили
        done = await conn.fetchrow(
            """SELECT COUNT(*) FILTER (WHERE waiting > 0) AS active,
                      COUNT(*) FILTER (WHERE waiting = 0) AS completed
               FROM (SELECT p.order_id, COUNT(*) FILTER (WHERE p.received_at IS NULL) AS waiting
                     FROM participants p JOIN orders o ON o.order_id = p.order_id
                     GROUP BY p.order_id) s""")
        stage_rows = await conn.fetch(
            f"""SELECT COALESCE(o.country, '—') AS country, {STAGE_EXPR} AS stage, COUNT(*) AS n
                FROM participants p LEFT JOIN orders o ON o.order_id = p.order_id
                {STAGE_JOIN}
                GROUP BY 1, 2""")
        country_rows = await conn.fetch(
            "SELECT COALESCE(country, '—') AS country, COUNT(*) AS c FROM orders GROUP BY 1 ORDER BY c DESC")
        pay = await conn.fetchrow(
            "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE paid) AS paid, "
            "COUNT(DISTINCT lower(username)) AS uniq FROM participants")
        clients = await conn.fetchval("SELECT COUNT(*) FROM addresses") or 0
        bot_users = await conn.fetchval("SELECT COUNT(*) FROM tg_users") or 0
        week = await conn.fetchval("SELECT COUNT(*) FROM orders WHERE created_at > NOW() - INTERVAL '7 days'") or 0
        daily = await conn.fetch(
            "SELECT date_trunc('day', created_at)::date AS d, COUNT(*) AS c FROM orders "
            "WHERE created_at > NOW() - INTERVAL '30 days' GROUP BY 1 ORDER BY 1")

    stages = {s: 0 for s in STAGE_IDS}
    by_country: dict = {}
    for r in stage_rows:
        stages[r["stage"]] += r["n"]
        c = by_country.setdefault(r["country"], dict(NO_STAGES))
        c[r["stage"]] += r["n"]
        c["total"] += r["n"]
    by_country = dict(sorted(by_country.items(), key=lambda kv: -kv[1]["total"]))
    pay_total, paid = pay["total"] or 0, pay["paid"] or 0
    return {
        "total_orders": total,
        "active_orders": done["active"] or 0,
        "completed_orders": done["completed"] or 0,
        "orders_last_7_days": week,
        "unique_participants": pay["uniq"] or 0,
        "total_clients": clients,
        "bot_users": bot_users,
        "stage_stats": stages,
        "stage_by_country": by_country,
        "country_stats": {r["country"]: r["c"] for r in country_rows},
        "payment_stats": {"total": pay_total, "paid": paid, "unpaid": pay_total - paid},
        "daily_orders": [{"date": r["d"].isoformat(), "count": r["c"]} for r in daily],
    }


@router.get("/stats")
async def stats(admin: dict = Depends(get_current_admin)):
    data = await _analytics()
    async with db.pool.acquire() as conn:
        subs = await conn.fetchval("SELECT COUNT(*) FROM subscriptions") or 0
    return {
        "total_orders": data["total_orders"],
        "active_orders": data["active_orders"],
        "completed_orders": data["completed_orders"],
        "orders_last_7_days": data["orders_last_7_days"],
        "total_participants": data["unique_participants"],
        "total_subscriptions": subs,
        "total_clients": data["total_clients"],
        "bot_users": data["bot_users"],
        "unpaid": data["payment_stats"]["unpaid"],
        "stages": data["stage_stats"],
    }


@router.get("/dashboard")
async def dashboard(admin: dict = Depends(get_current_admin)):
    """Всё для главной страницы одним запросом."""
    data = await _analytics()
    recent = []
    if has_perm(admin, "orders.view"):
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT order_id, client_name, country, note, created_at, updated_at
                   FROM orders ORDER BY updated_at DESC NULLS LAST LIMIT 8""")
        counts = await stage_counts([r["order_id"] for r in rows]) if rows else {}
        recent = [{**dict(r), "stages": counts.get(r["order_id"], dict(NO_STAGES))} for r in rows]
    async with db.pool.acquire() as conn:
        unpaid_orders = await conn.fetch(
            """SELECT order_id, COUNT(*) AS unpaid FROM participants
               WHERE paid = FALSE GROUP BY order_id ORDER BY unpaid DESC LIMIT 5""")
    data["recent_orders"] = to_jsonable(recent)
    data["top_unpaid_orders"] = [dict(r) for r in unpaid_orders] if has_perm(admin, "participants.view") else []
    return data


@router.get("/reports/analytics")
async def analytics(admin: dict = Depends(require("reports.view"))):
    return await _analytics()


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


async def _orders_rows(stage: Optional[str] = None, country: Optional[str] = None):
    """Разборы с числом участников, оплат и клиентов на каждом этапе.
    stage — только разборы, где есть клиенты на этом этапе."""
    where, params = [], []
    if country:
        params.append(country.upper())
        where.append(f"o.country = ${len(params)}")
    having = ""
    if stage:
        params.append(stage)
        having = f"HAVING COUNT(s.username) FILTER (WHERE s.stage = ${len(params)}) > 0"
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            f"""SELECT o.order_id, o.client_name, o.country, o.note, o.created_at, o.updated_at,
                       COUNT(s.username) AS participants,
                       COUNT(s.username) FILTER (WHERE s.paid) AS paid,
                       COUNT(s.username) FILTER (WHERE s.stage = 'bought') AS bought,
                       COUNT(s.username) FILTER (WHERE s.stage = 'box') AS box,
                       COUNT(s.username) FILTER (WHERE s.stage = 'received') AS received
                FROM orders o
                LEFT JOIN (SELECT p.order_id, p.username, p.paid, {STAGE_EXPR} AS stage
                           FROM participants p {STAGE_JOIN}) s ON s.order_id = o.order_id
                {where_sql}
                GROUP BY o.order_id, o.client_name, o.country, o.note, o.created_at, o.updated_at
                {having}
                ORDER BY o.updated_at DESC NULLS LAST""", *params)
    titles = {s["id"]: s["title"].capitalize() for s in STAGES}
    return [{
        "Заказ": r["order_id"], "Клиенты": r["client_name"], "Страна": r["country"], "Метка": r["note"] or "",
        "Участников": r["participants"], "Оплатили": r["paid"],
        **{titles[s]: r[s] for s in STAGE_IDS},
        "Создан": _fmt(r["created_at"]), "Обновлён": _fmt(r["updated_at"]),
    } for r in rows]


async def _participants_rows(paid: Optional[bool] = None):
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            f"""SELECT p.order_id, p.username, p.paid, p.received_at, p.created_at, p.updated_at,
                       {STAGE_EXPR} AS stage, bx.box_title
                FROM participants p {STAGE_JOIN}
                WHERE $1::boolean IS NULL OR p.paid = $1
                ORDER BY p.order_id, p.username""", paid)
    return [{
        "Заказ": r["order_id"], "Username": f"@{r['username']}", "Оплачено": "Да" if r["paid"] else "Нет",
        "Этап": STAGE_LABELS.get(r["stage"], r["stage"]), "Коробка": r["box_title"] or "",
        "Получил": _fmt(r["received_at"]), "Добавлен": _fmt(r["created_at"]), "Обновлён": _fmt(r["updated_at"]),
    } for r in rows]


@router.get("/reports/export/{report_type}")
async def export_report(report_type: str, stage: Optional[str] = Query(None), country: Optional[str] = Query(None),
                        admin: dict = Depends(require("reports.export"))):
    if stage and stage not in STAGE_IDS:
        raise HTTPException(400, "Неизвестный этап")
    if report_type == "orders":
        return _xlsx_response({"Заказы": await _orders_rows(stage, country)}, "orders")
    if report_type == "participants":
        return _xlsx_response({"Участники": await _participants_rows()}, "participants")
    if report_type == "unpaid":
        return _xlsx_response({"Неоплаченные": await _participants_rows(paid=False)}, "unpaid")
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
