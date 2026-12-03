"""API синхронизации разборов со статусами из Telegram-группы."""
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request

from app.config import STATUSES
from app.models import Order
from app.services import tg_sync
from app.services.notify import get_job, start_job
from app.services.order_service import OrderService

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


@router.get("")
async def overview(days: int = 90, admin: dict = Depends(require("orders.view"))):
    data = await tg_sync.diff(days=max(0, min(days, 3650)))
    running = _running["job"]
    return {
        "state": to_jsonable(await tg_sync.state()),
        "missing": to_jsonable(data["missing"]),
        "changed": to_jsonable(data["changed"]),
        "job": to_jsonable(running) if running and not running.get("done") else None,
        "chat_url": f"https://t.me/{tg_sync.CHAT}",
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
    """Создать разборы, которых нет в админке. items: [{number, country, status}]."""
    items = (await _json(request)).get("items") or []
    created, skipped = [], []
    for it in items[:300]:
        number = re.sub(r"\D", "", str(it.get("number") or ""))
        country = (it.get("country") or "").upper()
        status = it.get("status") if it.get("status") in STATUSES else STATUSES[0]
        if not number or country not in ("KR", "CN", "JP"):
            skipped.append({"number": number, "reason": "не выбрана страна"})
            continue
        order_id = f"{country}-{number}"
        if await OrderService.get_order(order_id):
            skipped.append({"number": number, "reason": f"{order_id} уже есть"})
            continue
        ok = await OrderService.add_order(Order(order_id=order_id, client_name="", country=country,
                                                status=status, note=""))
        (created if ok else skipped).append({"number": number, "order_id": order_id} if ok
                                            else {"number": number, "reason": "ошибка базы"})
    logger.info(f"TG sync import by {admin['username']}: {len(created)} created, {len(skipped)} skipped")
    return {"success": True, "created": created, "skipped": skipped}


@router.post("/statuses")
async def apply_statuses(request: Request, admin: dict = Depends(require("orders.edit"))):
    """Обновить статусы существующих разборов по группе. items: [{order_id, status}]."""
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
