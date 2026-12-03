"""Рассылки клиентам через основного бота."""
import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from app.config import STATUSES
from app.database import db
from app.services.notify import get_job, send_many, start_broadcast_job

from .core import require

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/broadcast")

MAX_MESSAGE = 4000  # лимит Telegram — 4096 символов

AUDIENCES = {
    "all": "Все клиенты с адресом",
    "unpaid": "Неоплатившие участники",
    "group": "Участники заказов группы",
    "status": "Участники заказов в статусе",
}


async def _audience_ids(audience: str, group_id: Optional[int] = None, status: Optional[str] = None) -> List[int]:
    try:
        group_id = int(group_id) if group_id not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(400, "Некорректная группа")
    async with db.pool.acquire() as conn:
        if audience == "all":
            rows = await conn.fetch("SELECT DISTINCT user_id FROM addresses")
        elif audience == "unpaid":
            rows = await conn.fetch(
                """SELECT DISTINCT a.user_id FROM participants p
                   JOIN addresses a ON lower(a.username) = lower(p.username)
                   WHERE p.paid = FALSE""")
        elif audience == "group":
            if not group_id:
                raise HTTPException(400, "Выберите группу")
            rows = await conn.fetch(
                """SELECT DISTINCT a.user_id FROM group_orders go
                   JOIN participants p ON p.order_id = go.order_id
                   JOIN addresses a ON lower(a.username) = lower(p.username)
                   WHERE go.group_id = $1""", group_id)
        elif audience == "status":
            if status not in STATUSES:
                raise HTTPException(400, "Выберите статус")
            rows = await conn.fetch(
                """SELECT DISTINCT a.user_id FROM orders o
                   JOIN participants p ON p.order_id = o.order_id
                   JOIN addresses a ON lower(a.username) = lower(p.username)
                   WHERE o.status = $1""", status)
        else:
            raise HTTPException(400, "Неизвестная аудитория")
    return [r["user_id"] for r in rows]


def _message(data: dict) -> str:
    message = (data.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "Сообщение не может быть пустым")
    if len(message) > MAX_MESSAGE:
        raise HTTPException(400, f"Сообщение длиннее {MAX_MESSAGE} символов")
    return message


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный JSON")
    return data if isinstance(data, dict) else {}


@router.get("/audience")
async def audience_size(audience: str = "all", group_id: Optional[int] = None,
                        status: Optional[str] = None, admin: dict = Depends(require("broadcast.send"))):
    ids = await _audience_ids(audience, group_id, status)
    return {"audience": audience, "count": len(ids)}


@router.post("/send")
async def send(request: Request, admin: dict = Depends(require("broadcast.send"))):
    data = await _json(request)
    message = _message(data)
    audience = data.get("audience") or "all"
    ids = await _audience_ids(audience, data.get("group_id"), data.get("status"))
    if not ids:
        return {"success": True, "message": "Получателей не найдено", "job": None,
                "result": {"sent": 0, "failed": 0, "total": 0}}
    job = start_broadcast_job(ids, message, audience, admin["username"])
    logger.info(f"Broadcast '{audience}' to {len(ids)} users started by {admin['username']}")
    return {"success": True, "message": f"Рассылка запущена: {len(ids)} получателей",
            "job": job, "result": {"sent": 0, "failed": 0, "total": len(ids)}}


@router.post("/unpaid")
async def broadcast_unpaid(request: Request, admin: dict = Depends(require("broadcast.send"))):
    data = await _json(request)
    data["audience"] = "unpaid"
    message = _message(data)
    ids = await _audience_ids("unpaid")
    job = start_broadcast_job(ids, message, "unpaid", admin["username"]) if ids else None
    return {"success": True, "message": "Рассылка запущена" if ids else "Нет неплательщиков для рассылки",
            "job": job, "result": {"sent": 0, "failed": 0, "total": len(ids)}}


@router.post("/all")
async def broadcast_all(request: Request, admin: dict = Depends(require("broadcast.send"))):
    data = await _json(request)
    message = _message(data)
    ids = await _audience_ids("all")
    job = start_broadcast_job(ids, message, "all", admin["username"]) if ids else None
    return {"success": True, "message": "Рассылка запущена" if ids else "Нет получателей",
            "job": job, "result": {"sent": 0, "failed": 0, "total": len(ids)}}


@router.get("/jobs/{job_id}")
async def job_status(job_id: str, admin: dict = Depends(require("broadcast.send"))):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "Рассылка не найдена (возможно, сервер перезапускался)")
    return {"job": job}


@router.post("/reminder")
async def reminder(request: Request, admin: dict = Depends(require("participants.edit"))):
    """Напоминание конкретным участникам (небольшие списки — отправляем сразу)."""
    data = await _json(request)
    message = _message(data)
    usernames = [str(u).lower().lstrip("@") for u in (data.get("usernames") or []) if u]
    if not usernames:
        raise HTTPException(400, "Не выбраны получатели")
    if len(usernames) > 200:
        raise HTTPException(400, "Слишком много получателей — используйте раздел «Рассылки»")
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT user_id FROM addresses WHERE lower(username) = ANY($1)", usernames)
    ids = [r["user_id"] for r in rows]
    if not ids:
        return {"success": False, "message": "У этих пользователей нет связи с ботом (не заполнен адрес)",
                "result": {"sent": 0, "failed": 0, "total": 0}}
    stats = await send_many(ids, message)
    return {
        "success": stats.get("sent", 0) > 0,
        "message": f"Отправлено {stats.get('sent', 0)} из {len(ids)}",
        "result": {"sent": stats.get("sent", 0), "failed": stats.get("failed", 0), "total": len(ids),
                   "not_found": len(usernames) - len(ids)},
    }
