"""API команды: администраторы, роли, профиль, внутренний чат."""
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from app.models import AdminUserCreate, AdminUserUpdate
from app.services.admin_chat_service import AdminChatService
from app.services.admin_service import AdminService
from app.services.role_service import RoleService

from .core import SUPER_ADMIN_ROLE, get_current_admin, require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,50}$")
MIN_PASSWORD = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _check_email(email):
    if email and (len(email) > 100 or not EMAIL_RE.match(email)):
        raise HTTPException(400, "Некорректный email")


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Ожидался JSON-объект")
    return data


async def _role_is_super(role_id) -> bool:
    if not role_id:
        return False
    role = await RoleService.get_role_by_id(int(role_id))
    return bool(role and role.get("name") == SUPER_ADMIN_ROLE)


def _check_password(password: str):
    if not password or len(password) < MIN_PASSWORD:
        raise HTTPException(400, f"Пароль должен быть не короче {MIN_PASSWORD} символов")


# --- Администраторы ---------------------------------------------------------------

@router.get("/admin/users")
async def list_admins(admin: dict = Depends(require("admin_users.view"))):
    return {"users": to_jsonable(await AdminService.get_all_users())}


@router.post("/admin/users")
async def create_admin(request: Request, admin: dict = Depends(require("admin_users.create"))):
    data = await _json(request)
    if data.get("role") and not data.get("role_id"):
        role = await RoleService.get_role_by_name(data["role"])
        data["role_id"] = role["id"] if role else None
    payload = {k: data.get(k) for k in ("username", "email", "password", "role_id")}
    payload["username"] = (payload.get("username") or "").strip()
    payload["email"] = (payload.get("email") or "").strip() or None

    if not USERNAME_RE.match(payload["username"]):
        raise HTTPException(400, "Логин: 3–50 символов, латиница, цифры, _ . -")
    _check_password(payload.get("password"))
    _check_email(payload["email"])
    if payload.get("role_id") and not await RoleService.get_role_by_id(int(payload["role_id"])):
        raise HTTPException(400, "Роль не найдена")
    if await _role_is_super(payload.get("role_id")) and not admin["is_super"]:
        raise HTTPException(403, "Назначать супер-администраторов может только супер-администратор")
    if await AdminService.get_user_by_username(payload["username"]):
        raise HTTPException(400, "Пользователь с таким логином уже существует")

    try:
        user = await AdminService.create_user(AdminUserCreate(**payload))
    except ValidationError:
        raise HTTPException(400, "Проверьте заполнение полей")
    except Exception as e:
        logger.error(f"Error creating admin user: {e}")
        raise HTTPException(500, "Не удалось создать администратора")
    logger.info(f"Admin user {user.username} created by {admin['username']}")
    return {"success": True, "user": to_jsonable(user), "message": "Администратор создан"}


@router.put("/admin/users/{user_id}")
async def update_admin(user_id: int, request: Request, admin: dict = Depends(require("admin_users.edit"))):
    target = await AdminService.get_user_by_id(user_id)
    if not target:
        raise HTTPException(404, "Пользователь не найден")
    data = await _json(request)
    allowed = {k: data[k] for k in ("email", "password", "role_id", "avatar_url", "is_active") if k in data}
    if "email" in allowed:
        allowed["email"] = (allowed["email"] or "").strip()
        _check_email(allowed["email"])
    if allowed.get("password") in ("", None):
        allowed.pop("password", None)
    else:
        _check_password(allowed["password"])

    target_is_super = await _role_is_super(target.role_id)
    if not admin["is_super"]:
        if target_is_super:
            raise HTTPException(403, "Редактировать супер-администратора может только супер-администратор")
        if await _role_is_super(allowed.get("role_id")):
            raise HTTPException(403, "Назначать супер-администраторов может только супер-администратор")
    if user_id == admin["user_id"]:
        if allowed.get("is_active") is False:
            raise HTTPException(400, "Нельзя отключить самого себя")
        if "role_id" in allowed and allowed["role_id"] != target.role_id:
            raise HTTPException(400, "Нельзя сменить роль самому себе")
    if allowed.get("role_id") and not await RoleService.get_role_by_id(int(allowed["role_id"])):
        raise HTTPException(400, "Роль не найдена")

    try:
        user = await AdminService.update_user(user_id, AdminUserUpdate(**allowed))
    except ValidationError:
        raise HTTPException(400, "Проверьте заполнение полей")
    if not user:
        raise HTTPException(500, "Не удалось обновить администратора")
    return {"success": True, "user": to_jsonable(user), "message": "Администратор обновлён"}


@router.delete("/admin/users/{user_id}")
async def delete_admin(user_id: int, admin: dict = Depends(require("admin_users.delete"))):
    if user_id == admin["user_id"]:
        raise HTTPException(400, "Нельзя удалить самого себя")
    target = await AdminService.get_user_by_id(user_id)
    if not target:
        raise HTTPException(404, "Пользователь не найден")
    if await _role_is_super(target.role_id) and not admin["is_super"]:
        raise HTTPException(403, "Удалить супер-администратора может только супер-администратор")
    if not await AdminService.delete_user(user_id):
        raise HTTPException(500, "Не удалось удалить администратора")
    logger.info(f"Admin user {target.username} deleted by {admin['username']}")
    return {"success": True, "message": "Администратор удалён"}


# --- Роли --------------------------------------------------------------------------

@router.get("/roles")
async def list_roles(admin: dict = Depends(require("roles.view"))):
    roles = await RoleService.get_all_roles()
    users = await AdminService.get_all_users()
    counts = {}
    for u in users:
        counts[u["role_id"]] = counts.get(u["role_id"], 0) + 1
    for role in roles:
        role["users_count"] = counts.get(role["id"], 0)
        role["is_super"] = role["name"] == SUPER_ADMIN_ROLE
    return {"roles": to_jsonable(roles)}


@router.get("/roles/permissions")
async def list_permissions(admin: dict = Depends(require("roles.view"))):
    return {"permissions": await RoleService.get_permissions_list()}


def _role_payload(data: dict) -> dict:
    name = (data.get("name") or "").strip()
    if not name or len(name) > 100:
        raise HTTPException(400, "Название роли — от 1 до 100 символов")
    perms = data.get("permissions") or []
    if not isinstance(perms, list):
        raise HTTPException(400, "Некорректный список разрешений")
    return {"name": name, "description": (data.get("description") or "").strip() or None,
            "permissions": perms, "is_default": bool(data.get("is_default", False))}


@router.post("/roles")
async def create_role(request: Request, admin: dict = Depends(require("roles.create"))):
    payload = _role_payload(await _json(request))
    if await RoleService.get_role_by_name(payload["name"]):
        raise HTTPException(400, "Роль с таким названием уже существует")
    role = await RoleService.create_role(**payload)
    if not role:
        raise HTTPException(500, "Не удалось создать роль")
    return {"success": True, "role": to_jsonable(role), "message": "Роль создана"}


@router.put("/roles/{role_id}")
async def update_role(role_id: int, request: Request, admin: dict = Depends(require("roles.edit"))):
    existing = await RoleService.get_role_by_id(role_id)
    if not existing:
        raise HTTPException(404, "Роль не найдена")
    if existing["name"] == SUPER_ADMIN_ROLE:
        raise HTTPException(400, "Роль супер-администратора изменить нельзя — у неё всегда полный доступ")
    payload = _role_payload(await _json(request))
    if payload["name"] != existing["name"] and await RoleService.get_role_by_name(payload["name"]):
        raise HTTPException(400, "Роль с таким названием уже существует")
    if existing.get("is_default"):
        payload["is_default"] = True
    role = await RoleService.update_role(role_id=role_id, **payload)
    if not role:
        raise HTTPException(500, "Не удалось обновить роль")
    return {"success": True, "role": to_jsonable(role), "message": "Роль обновлена"}


@router.delete("/roles/{role_id}")
async def delete_role(role_id: int, admin: dict = Depends(require("roles.delete"))):
    existing = await RoleService.get_role_by_id(role_id)
    if not existing:
        raise HTTPException(404, "Роль не найдена")
    if existing["name"] == SUPER_ADMIN_ROLE or existing.get("is_default"):
        raise HTTPException(400, "Системную роль удалить нельзя")
    if not await RoleService.delete_role(role_id):
        raise HTTPException(400, "Роль назначена администраторам — сначала смените им роль")
    return {"success": True, "message": "Роль удалена"}


# --- Профиль -----------------------------------------------------------------------

@router.get("/admin/me")
async def me(admin: dict = Depends(get_current_admin)):
    return admin


@router.put("/admin/profile")
async def update_profile(request: Request, admin: dict = Depends(get_current_admin)):
    data = await _json(request)
    update = {}
    if "email" in data:
        email = (data.get("email") or "").strip()
        _check_email(email)
        update["email"] = email
    if "avatar_url" in data:
        url = (data.get("avatar_url") or "").strip()
        if url and not url.startswith("https://"):
            raise HTTPException(400, "Ссылка на аватар должна начинаться с https://")
        if len(url) > 255:
            raise HTTPException(400, "Слишком длинная ссылка")
        update["avatar_url"] = url
    user = await AdminService.update_user(admin["user_id"], AdminUserUpdate(**update))
    if not user:
        raise HTTPException(500, "Не удалось обновить профиль")
    return {"success": True, "user": to_jsonable(user), "message": "Профиль обновлён"}


@router.put("/admin/profile/password")
async def change_password(request: Request, admin: dict = Depends(get_current_admin)):
    data = await _json(request)
    current, new = data.get("current_password"), data.get("new_password")
    if not current or not new:
        raise HTTPException(400, "Укажите текущий и новый пароль")
    _check_password(new)
    if not await AdminService.change_password(admin["user_id"], current, new):
        raise HTTPException(400, "Неверный текущий пароль")
    return {"success": True, "message": "Пароль изменён"}


# --- Чат команды -------------------------------------------------------------------

@router.get("/admin/chat/messages")
async def chat_messages(admin: dict = Depends(get_current_admin)):
    messages = await AdminChatService.get_recent_messages(100)
    return {"messages": to_jsonable(messages)}


@router.post("/admin/chat/messages")
async def chat_send(request: Request, admin: dict = Depends(get_current_admin)):
    data = await _json(request)
    text = (data.get("message") or "").strip()
    if not text:
        raise HTTPException(400, "Пустое сообщение")
    if len(text) > 2000:
        raise HTTPException(400, "Сообщение длиннее 2000 символов")
    message = await AdminChatService.create_message(admin["user_id"], text)
    return {"success": True, "message": to_jsonable(message)}
