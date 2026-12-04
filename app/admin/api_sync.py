"""API страницы «Канал оплат»: разборы из t.me/seabluupay приходят сами (razbor.sync_loop),
здесь — сводка, последние посты и кнопка «проверить сейчас»."""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException

from app.database import db
from app.services import razbor
from app.services.notify import get_job, start_job
from app.services.tg_payments import PAY_CHAT

from .core import require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sync")
_running = {"job": None}
LATEST = 30


def _as_list(value) -> list:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


async def _latest(limit: int = LATEST) -> list:
    """Свежие посты разборов из канала + ссылка на разбор в админке (номер сверяем без дефисов/пробелов)."""
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT message_id, order_id, country, admin_mark, posted_at, participants, photos
               FROM tg_pay_posts WHERE chat = $1 ORDER BY message_id DESC LIMIT $2""", PAY_CHAT, limit)
        keys = list({razbor.norm_order(r["order_id"]) for r in rows})
        in_admin = {r["k"]: r["order_id"] for r in await conn.fetch(
            "SELECT order_id, regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') AS k FROM orders "
            "WHERE regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') = ANY($1)", keys)} if keys else {}
    out = []
    for r in rows:
        people = [p for p in _as_list(r["participants"]) if isinstance(p, dict)]
        admin_id = in_admin.get(razbor.norm_order(r["order_id"]))
        out.append({
            "message_id": r["message_id"], "order_id": r["order_id"], "country": r["country"],
            "admin_mark": r["admin_mark"], "posted_at": r["posted_at"],
            "people": len(people), "paid": sum(1 for p in people if p.get("paid")),
            "photos": len(_as_list(r["photos"])),
            "post_url": f"https://t.me/{PAY_CHAT}/{r['message_id']}",
            "admin_order_id": admin_id,
        })
    return out


@router.get("")
async def overview(admin: dict = Depends(require("orders.view"))):
    async with db.pool.acquire() as conn:
        state = await conn.fetchrow(
            "SELECT last_message_id, last_run_at, last_run_by FROM tg_sync_state WHERE chat = $1", PAY_CHAT)
        counts = await conn.fetchrow(
            """SELECT (SELECT COUNT(*) FROM tg_pay_posts WHERE chat = $1) AS posts,
                      (SELECT COUNT(*) FROM orders) AS orders,
                      (SELECT COUNT(*) FROM participants) AS participants""", PAY_CHAT)
    running = _running["job"]
    return to_jsonable({
        "channel": {"chat": PAY_CHAT, "url": f"https://t.me/{PAY_CHAT}"},
        "state": dict(state) if state else {"last_message_id": 0, "last_run_at": None, "last_run_by": None},
        "auto": {**razbor.status(), "every_minutes": razbor.SYNC_EVERY // 60},
        "counts": dict(counts),
        "razbors": await _latest(),
        "job": running if running and not running.get("done") else None,
    })


@router.post("/run")
async def run(admin: dict = Depends(require("orders.view"))):
    """Прочитать канал сейчас, не дожидаясь автопроверки. Работает в фоне — статус в /jobs/{id}."""
    current = _running["job"]
    if current and not current.get("done"):
        return {"success": True, "job": to_jsonable(current)}

    async def worker(job):
        job["stage"] = "канал оплат"
        result = await razbor.sync(admin["username"])
        job["total"] = result.get("read", 0)
        job["result"] = result

    job = start_job("razbor_sync", admin["username"], 0, worker)
    _running["job"] = job
    return {"success": True, "job": to_jsonable(job)}


@router.get("/jobs/{job_id}")
async def job_status(job_id: str, admin: dict = Depends(require("orders.view"))):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return {"job": to_jsonable(job)}
