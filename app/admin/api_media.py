"""Файлы из канала-хранилища для админки и аватарки админов.

Аватар: админ загружает фото → обрезаем в квадрат → бот кладёт его в закрытый канал MEDIA_CHAT_ID →
в admin_users.avatar_url пишем ссылку /admin/api/media/<id>, которая отдаёт картинку из Telegram (с кэшем).
"""
import logging

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile

from app.models import AdminUserUpdate
from app.services import media
from app.services.admin_service import AdminService

from .api_team import _editable_target
from .core import get_current_admin, require

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

MAX_AVATAR = 10 * 1024 * 1024


@router.get("/media/{media_id}")
async def media_file(media_id: int, s: int = 0, admin: dict = Depends(get_current_admin)):
    """Файл из канала-хранилища (только для вошедших админов). s — сторона превью в px."""
    row = await media.get(media_id)
    if not row:
        raise HTTPException(404, "Файла нет")
    try:
        data = await media.download(row["file_id"])
    except media.MediaUnavailable as e:
        raise HTTPException(502, str(e))
    headers = {"Cache-Control": "private, max-age=604800, immutable"}
    if s:
        small = media.thumbnail(f"m{media_id}", data, side=max(64, min(s, 1024)))
        if small:
            return Response(content=small, media_type="image/jpeg", headers=headers)
    return Response(content=data, media_type=media.sniff(data) or "application/octet-stream", headers=headers)


async def _store_avatar(target_id: int, username: str, file: UploadFile, actor: str) -> str:
    if not media.configured():
        raise HTTPException(503, "Хранилище фото не подключено (MEDIA_CHAT_ID)")
    data = await file.read(MAX_AVATAR + 1)
    if len(data) > MAX_AVATAR:
        raise HTTPException(400, "Фото больше 10 МБ")
    try:
        square = media.square_image(data)
    except ValueError:
        raise HTTPException(400, "Нужна картинка: JPG, PNG или WEBP")
    try:
        up = await media.upload(square, f"avatar-{username}.jpg", source="avatar", ref=f"admin:{target_id}",
                                caption=f"🖼 Аватар админа {username}", created_by=actor)
    except media.MediaUnavailable as e:
        raise HTTPException(503, str(e))
    except Exception as e:
        logger.error(f"Avatar upload failed for admin {target_id}: {e}")
        raise HTTPException(502, "Telegram не принял фото — попробуйте ещё раз")
    url = f"/admin/api/media/{up['id']}?s=256"
    await AdminService.update_user(target_id, AdminUserUpdate(avatar_url=url))
    logger.info(f"Avatar for admin '{username}' stored as media {up['id']} by {actor}")
    return url


@router.post("/admin/profile/avatar")
async def my_avatar(file: UploadFile = File(...), admin: dict = Depends(get_current_admin)):
    url = await _store_avatar(admin["user_id"], admin["username"], file, admin["username"])
    return {"success": True, "avatar_url": url, "message": "Аватар обновлён"}


@router.delete("/admin/profile/avatar")
async def my_avatar_remove(admin: dict = Depends(get_current_admin)):
    await AdminService.update_user(admin["user_id"], AdminUserUpdate(avatar_url=""))
    return {"success": True, "message": "Аватар убран"}


@router.post("/admin/users/{user_id}/avatar")
async def user_avatar(user_id: int, file: UploadFile = File(...), admin: dict = Depends(require("admin_users.edit"))):
    target = await _editable_target(user_id, admin)
    url = await _store_avatar(user_id, target.username, file, admin["username"])
    return {"success": True, "avatar_url": url, "message": "Аватар обновлён"}
