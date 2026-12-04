"""API синхронизации: разборы из канала оплат и статусы из группы."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.config import STATUSES
from app.database import db
from app.services import media, tg_sync
from app.services.notify import get_job, start_job
from app.services.order_service import OrderService
from app.services.tg_payments import PAY_CHAT

from .core import require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sync")
_running = {"job": None}


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный JSON")
    return data if isinstance(data, dict) else {}


async def _states() -> dict:
    async with db.pool.acquire() as conn:
        rows = {r["chat"]: dict(r) for r in await conn.fetch("SELECT * FROM tg_sync_state")}
        pay_posts = await conn.fetchval("SELECT COUNT(*) FROM tg_pay_posts")
        status_posts = await conn.fetchval("SELECT COUNT(*) FROM tg_status_posts")
    pay, st = rows.get(PAY_CHAT, {}), rows.get(tg_sync.CHAT, {})
    last = max([r.get("last_run_at") for r in (pay, st) if r.get("last_run_at")] or [None])
    return {
        "last_run_at": last, "last_run_by": pay.get("last_run_by") or st.get("last_run_by"),
        "pay_posts": pay_posts, "status_posts": status_posts,
        "pay_url": f"https://t.me/{PAY_CHAT}", "status_url": f"https://t.me/{tg_sync.CHAT}",
    }


@router.get("")
async def overview(days: int = 90, admin: dict = Depends(require("orders.view"))):
    data = await tg_sync.diff(days=max(0, min(days, 3650)))
    running = _running["job"]
    return {
        "state": to_jsonable(await _states()),
        "missing": to_jsonable(data["missing"]),
        "people": to_jsonable(data["people"]),
        "changed": to_jsonable(data["changed"]),
        "job": to_jsonable(running) if running and not running.get("done") else None,
    }


@router.post("/run")
async def run(request: Request, admin: dict = Depends(require("orders.view"))):
    current = _running["job"]
    if current and not current.get("done"):
        return {"success": True, "job": to_jsonable(current)}
    data = await _json(request)
    rescan = min(max(int(data.get("rescan") or 0), 0), 3000)

    async def worker(job):
        await tg_sync.run_sync(job, admin["username"], rescan=rescan)

    job = start_job("tg_sync", admin["username"], 0, worker)
    _running["job"] = job
    return {"success": True, "job": to_jsonable(job)}


@router.get("/jobs/{job_id}")
async def job_status(job_id: str, admin: dict = Depends(require("orders.view"))):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return {"job": to_jsonable(job)}


@router.post("/import")
async def import_orders(request: Request, admin: dict = Depends(require("orders.create"))):
    """Создать разборы из канала оплат вместе с участниками. items: [{order_id, status}]."""
    data = await _json(request)
    items = [i for i in (data.get("items") or [])[:300] if isinstance(i, dict) and i.get("order_id")]
    if not items:
        raise HTTPException(400, "Не выбраны разборы")
    status_by_key = {tg_sync._norm(i["order_id"]): i.get("status") for i in items}
    result = await tg_sync.create_orders([i["order_id"] for i in items], status_by_key,
                                         admin["username"], notify=bool(data.get("notify")))
    return {"success": True, **result}


@router.post("/people")
async def apply_people(request: Request, admin: dict = Depends(require("participants.edit"))):
    """Добавить новых участников и отметить оплаты по каналу. order_ids: [...]."""
    ids = [str(i) for i in ((await _json(request)).get("order_ids") or [])][:500]
    if not ids:
        raise HTTPException(400, "Не выбраны разборы")
    return {"success": True, **(await tg_sync.apply_people(ids, admin["username"]))}


@router.post("/statuses")
async def apply_statuses(request: Request, admin: dict = Depends(require("orders.edit"))):
    """Обновить статусы по группе. items: [{order_id, status}]."""
    data = await _json(request)
    notify = bool(data.get("notify", True))
    updated, failed = 0, 0
    for it in (data.get("items") or [])[:500]:
        status = it.get("status")
        if status not in STATUSES:
            failed += 1
            continue
        if await OrderService.update_order(str(it.get("order_id")), {"status": status}, notify=notify):
            updated += 1
        else:
            failed += 1
    return {"success": True, "updated": updated, "failed": failed}


@router.get("/photo/{message_id}")
async def status_photo(message_id: int, admin: dict = Depends(require("orders.view"))):
    """Превью фото из статусного поста группы (через наш сервер — прямые ссылки Telegram протухают)."""
    key = f"tgpost:{tg_sync.CHAT}:{message_id}"
    data = media.cache_get(key)
    if data is None:
        async with db.pool.acquire() as conn:
            url = await conn.fetchval("SELECT photo_url FROM tg_status_posts WHERE chat = $1 AND message_id = $2",
                                      tg_sync.CHAT, message_id)
        if not url:
            raise HTTPException(404, "У поста нет фото")
        data = await tg_sync.fetch_post_photo(message_id, url)
        if not data:
            raise HTTPException(404, "Фото больше недоступно в группе")
        media.cache_put(key, data)
    small = media.thumbnail(key, data, side=160)
    return Response(content=small or data, media_type="image/jpeg" if small else (media.sniff(data) or "image/jpeg"),
                    headers={"Cache-Control": "private, max-age=86400"})
