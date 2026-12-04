"""Рассылки клиентам через основного бота."""
import logging
from typing import Iterable, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request

from app.database import db
from app.services.notify import get_job, send_many, start_broadcast_job
from app.services.razbor import STAGE_EXPR, STAGE_IDS, STAGE_JOIN

from .core import require

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/broadcast")

MAX_MESSAGE = 4000  # лимит Telegram — 4096 символов

AUDIENCES = {
    "all": "Все клиенты с адресом",
    "unpaid": "Неоплатившие участники",
    "stage": "Клиенты с разбором на этапе",
}


async def _resolve(conn, usernames: Iterable[str]) -> List[Tuple[str, int]]:
    """Ники → Telegram ID, которым бот может написать: кто запускал бота (tg_users, самый свежий ID
    для ника) и кто заполнил адрес (addresses). Возвращает [(username, user_id)]."""
    names = sorted({str(u or "").lower().lstrip("@") for u in usernames} - {""})
    if not names:
        return []
    rows = await conn.fetch(
        """SELECT u, user_id FROM (
               SELECT DISTINCT ON (lower(username)) lower(username) AS u, user_id
               FROM tg_users WHERE lower(username) = ANY($1::text[])
               ORDER BY lower(username), last_seen DESC NULLS LAST
           ) t
           UNION
           SELECT lower(username), user_id FROM addresses WHERE lower(username) = ANY($1::text[])""", names)
    return [(r["u"], r["user_id"]) for r in rows if r["user_id"]]


async def _audience_ids(audience: str, group_id: Optional[int] = None, stage: Optional[str] = None) -> List[int]:
    try:
        group_id = int(group_id) if group_id not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(400, "Некорректная группа")
    async with db.pool.acquire() as conn:
        if audience == "all":
            return [r["user_id"] for r in await conn.fetch("SELECT DISTINCT user_id FROM addresses")]
        if audience == "unpaid":
            rows = await conn.fetch("SELECT DISTINCT lower(username) AS u FROM participants WHERE paid = FALSE")
        elif audience == "group":
            if not group_id:
                raise HTTPException(400, "Выберите группу")
            rows = await conn.fetch(
                """SELECT DISTINCT lower(p.username) AS u FROM group_orders go
                   JOIN participants p ON p.order_id = go.order_id
                   WHERE go.group_id = $1""", group_id)
        elif audience == "stage":
            if stage not in STAGE_IDS:
                raise HTTPException(400, "Выберите этап")
            rows = await conn.fetch(
                f"SELECT DISTINCT lower(p.username) AS u FROM participants p {STAGE_JOIN} WHERE ({STAGE_EXPR}) = $1",
                stage)
        else:
            raise HTTPException(400, "Неизвестная аудитория")
        pairs = await _resolve(conn, [r["u"] for r in rows])
    return list(dict.fromkeys(uid for _, uid in pairs))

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
                        stage: Optional[str] = None, admin: dict = Depends(require("broadcast.send"))):
    ids = await _audience_ids(audience, group_id, stage)
    return {"audience": audience, "count": len(ids)}


@router.post("/send")
async def send(request: Request, admin: dict = Depends(require("broadcast.send"))):
    data = await _json(request)
    message = _message(data)
    audience = data.get("audience") or "all"
    ids = await _audience_ids(audience, data.get("group_id"), data.get("stage"))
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
    usernames = list(dict.fromkeys(str(u).lower().lstrip("@") for u in (data.get("usernames") or []) if u))
    if not usernames:
        raise HTTPException(400, "Не выбраны получатели")
    if len(usernames) > 200:
        raise HTTPException(400, "Слишком много получателей — используйте раздел «Рассылки»")
    async with db.pool.acquire() as conn:
        pairs = await _resolve(conn, usernames)
    ids = list(dict.fromkeys(uid for _, uid in pairs))
    not_found = len(set(usernames) - {u for u, _ in pairs})
    if not ids:
        return {"success": False, "message": "Эти клиенты ещё не запускали бота — написать им не получится",
                "result": {"sent": 0, "failed": 0, "total": 0, "not_found": not_found}}
    stats = await send_many(ids, message)
    return {
        "success": stats.get("sent", 0) > 0,
        "message": f"Отправлено {stats.get('sent', 0)} из {len(ids)}",
        "result": {"sent": stats.get("sent", 0), "failed": stats.get("failed", 0), "total": len(ids),
                   "not_found": not_found},
    }
