"""Рассылки клиентам через основного бота."""
import logging
from typing import Iterable, List, Optional, Tuple

import re

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile

from app.database import db
from app.services import media
from app.services.notify import get_job, send_many, start_broadcast_job
from app.services.razbor import STAGE_EXPR, STAGE_IDS, STAGE_JOIN

from .core import require

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/broadcast")

MAX_MESSAGE = 4000  # лимит Telegram — 4096 символов
MAX_PHOTOS = 10      # альбом в Telegram — до 10 фото
MAX_PHOTO_BYTES = 15 * 1024 * 1024
MAX_PICK = 500
_NICK_RE = re.compile(r"[A-Za-z0-9_]{3,32}")

AUDIENCES = {
    "all": "Все клиенты с адресом",
    "unpaid": "Неоплатившие участники",
    "stage": "Клиенты с разбором на этапе",
    "pick": "Выбранные клиенты",
}


def _usernames(raw) -> List[str]:
    """Ники из списка или строки «@a, @b c»: без @, в нижнем регистре, без повторов."""
    if isinstance(raw, str):
        raw = re.split(r"[\s,;]+", raw)
    names = []
    for u in raw or []:
        u = str(u or "").strip().lstrip("@").lower()
        if _NICK_RE.fullmatch(u) and u not in names:
            names.append(u)
    return names[:MAX_PICK]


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


async def _audience_ids(audience: str, group_id: Optional[int] = None, stage: Optional[str] = None,
                        usernames: Optional[List[str]] = None, missing: Optional[list] = None) -> List[int]:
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
        elif audience == "pick":
            names = _usernames(usernames)
            if not names:
                raise HTTPException(400, "Выберите клиентов")
            pairs = await _resolve(conn, names)
            if missing is not None:
                found = {u for u, _ in pairs}
                missing.extend(u for u in names if u not in found)
            return list(dict.fromkeys(uid for _, uid in pairs))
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

def _message(data: dict, allow_empty: bool = False) -> str:
    message = (data.get("message") or "").strip()
    if not message and not allow_empty:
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
async def audience_size(audience: str = "all", group_id: Optional[int] = None, stage: Optional[str] = None,
                        usernames: str = "", admin: dict = Depends(require("broadcast.send"))):
    missing: list = []
    ids = await _audience_ids(audience, group_id, stage, _usernames(usernames), missing)
    return {"audience": audience, "count": len(ids), "missing": missing}


@router.get("/clients")
async def find_clients(q: str = "", admin: dict = Depends(require("broadcast.send"))):
    """Поиск клиентов для выборочной рассылки: кто запускал бота, участники разборов, адреса."""
    q = q.strip().lstrip("@").lower()
    async with db.pool.acquire() as conn:
        if q:
            names = [r["u"] for r in await conn.fetch(
                """SELECT u FROM (
                       SELECT lower(username) AS u FROM tg_users WHERE username ILIKE $1
                       UNION SELECT lower(username) FROM participants WHERE username ILIKE $1
                       UNION SELECT lower(username) FROM addresses WHERE username ILIKE $1
                   ) t WHERE u <> '' LIMIT 200""", f"%{q}%")]
        else:  # без поиска — кто недавно заходил в бота
            names = [r["u"] for r in await conn.fetch(
                "SELECT lower(username) AS u FROM tg_users WHERE username IS NOT NULL ORDER BY last_seen DESC LIMIT 20")]
        if not names:
            return {"clients": []}
        rows = await conn.fetch(
            """SELECT n AS username,
                      (SELECT first_name FROM tg_users t WHERE lower(t.username) = n ORDER BY last_seen DESC LIMIT 1) AS first_name,
                      (SELECT full_name FROM addresses a WHERE lower(a.username) = n LIMIT 1) AS full_name,
                      (EXISTS (SELECT 1 FROM tg_users t WHERE lower(t.username) = n)
                       OR EXISTS (SELECT 1 FROM addresses a WHERE lower(a.username) = n AND a.user_id IS NOT NULL)) AS reachable,
                      (SELECT COUNT(*) FROM participants p WHERE lower(p.username) = n) AS razbors
               FROM unnest($1::text[]) AS n""", names)
    clients = sorted((dict(r) for r in rows), key=lambda c: (not c["reachable"], -c["razbors"], c["username"]))
    if q:  # точное совпадение — первым
        clients.sort(key=lambda c: c["username"] != q)
    return {"clients": clients[:20]}


@router.post("/photo")
async def upload_photo(file: UploadFile = File(...), admin: dict = Depends(require("broadcast.send"))):
    """Фото для рассылки: кладём в канал-хранилище один раз, клиентам уходит по file_id."""
    data = await file.read(MAX_PHOTO_BYTES + 1)
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(400, "Фото больше 15 МБ")
    if media.sniff(data) not in media.BROWSER_IMAGES:
        raise HTTPException(400, "Нужна картинка: JPG, PNG или WEBP")
    try:
        up = await media.upload_photo(data, source="broadcast", ref="broadcast",
                                      caption=f"📣 Фото для рассылки · {admin['username']}", created_by=admin["username"])
    except ValueError:
        raise HTTPException(400, "Не получилось прочитать картинку")
    except media.MediaUnavailable as e:
        raise HTTPException(503, str(e))
    except Exception as e:
        logger.error(f"Broadcast photo upload failed: {e}")
        raise HTTPException(502, "Telegram не принял фото — попробуйте ещё раз")
    return {"success": True, "id": up["id"], "file_id": up["file_id"], "url": f"/admin/api/media/{up['id']}?s=480"}


async def _photos(data: dict) -> List[str]:
    """file_id фото рассылки: только загруженные через /photo (из таблицы media)."""
    raw = data.get("photos") or []
    if not isinstance(raw, list) or len(raw) > MAX_PHOTOS:
        raise HTTPException(400, f"Можно приложить до {MAX_PHOTOS} фото")
    ids = [str(x) for x in raw if x]
    if not ids:
        return []
    async with db.pool.acquire() as conn:
        known = {r["file_id"] for r in await conn.fetch(
            "SELECT file_id FROM media WHERE source = 'broadcast' AND file_id = ANY($1::text[])", ids)}
    if any(i not in known for i in ids):
        raise HTTPException(400, "Фото не найдено — загрузите его заново")
    return ids


@router.post("/send")
async def send(request: Request, admin: dict = Depends(require("broadcast.send"))):
    data = await _json(request)
    photos = await _photos(data)
    message = _message(data, allow_empty=bool(photos))
    audience = data.get("audience") or "all"
    ids = await _audience_ids(audience, data.get("group_id"), data.get("stage"), data.get("usernames"))
    if not ids:
        return {"success": True, "message": "Получателей не найдено", "job": None,
                "result": {"sent": 0, "failed": 0, "total": 0}}
    job = start_broadcast_job(ids, message, audience, admin["username"], photos=photos or None)
    logger.info(f"Broadcast '{audience}' to {len(ids)} users ({len(photos)} photos) started by {admin['username']}")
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
