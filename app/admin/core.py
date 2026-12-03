"""Общие вещи админки: шаблоны, авторизация, проверка прав, утилиты."""
import logging
import os
import time
from collections import defaultdict, deque
from datetime import date, datetime
from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from app.config import STATUSES
from app.services.admin_service import AdminService
from app.services.role_service import RoleService
from app.utils.security import verify_token

logger = logging.getLogger(__name__)

SUPER_ADMIN_ROLE = "Супер-администратор"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")
ASSET_VERSION = str(int(time.time()))  # сброс кеша статики при каждом деплое

templates = Jinja2Templates(directory=TEMPLATES_DIR)


def _status_meta(status: str) -> dict:
    """Порядковый номер статуса и «тон» бейджа для UI."""
    try:
        idx = STATUSES.index(status)
    except ValueError:
        return {"index": -1, "tone": "neutral", "progress": 0}
    last = max(len(STATUSES) - 1, 1)
    if idx == last:
        tone = "success"
    elif idx <= 2:
        tone = "info"
    elif idx <= 5:
        tone = "sea"
    else:
        tone = "warn"
    return {"index": idx, "tone": tone, "progress": round(idx / last * 100)}


templates.env.globals.update(
    STATUSES=STATUSES,
    status_meta=_status_meta,
    asset_version=ASSET_VERSION,
)


# --- Авторизация ---------------------------------------------------------------

class NotAuthenticated(Exception):
    """Нет или протухла сессия — для страниц редиректим на логин, для API отдаём 401."""


async def get_current_admin(request: Request) -> dict:
    token = request.cookies.get("admin_token")
    payload = verify_token(token) if token else None
    user_id = payload.get("user_id") if payload else None
    if not user_id:
        raise NotAuthenticated()

    user = await AdminService.get_user_by_id(user_id)
    if not user or not user.is_active:
        raise NotAuthenticated()

    role_name, permissions = "Без роли", []
    if user.role_id:
        role = await RoleService.get_role_by_id(user.role_id)
        if role:
            role_name = role.get("name") or role_name
            permissions = role.get("permissions") or []

    is_super = role_name == SUPER_ADMIN_ROLE
    return {
        "user_id": user.id,
        "username": user.username,
        "email": user.email,
        "role": role_name,
        "role_id": user.role_id,
        "permissions": permissions,
        "is_super": is_super,
        "avatar_url": user.avatar_url,
    }


def has_perm(admin: dict, permission: Optional[str]) -> bool:
    if not permission:
        return True
    return bool(admin.get("is_super")) or RoleService.check_permission(admin.get("permissions", []), permission)


def require(permission: Optional[str] = None):
    """Зависимость FastAPI: текущий админ + проверка разрешения."""
    async def dependency(admin: dict = Depends(get_current_admin)) -> dict:
        if not has_perm(admin, permission):
            raise HTTPException(status_code=403, detail="Недостаточно прав для этого действия")
        return admin
    return dependency


def require_any(*permissions: str):
    """Достаточно любого из перечисленных разрешений."""
    async def dependency(admin: dict = Depends(get_current_admin)) -> dict:
        if not any(has_perm(admin, p) for p in permissions):
            raise HTTPException(status_code=403, detail="Недостаточно прав для этого действия")
        return admin
    return dependency


def require_super():
    async def dependency(admin: dict = Depends(get_current_admin)) -> dict:
        if not admin.get("is_super"):
            raise HTTPException(status_code=403, detail="Доступно только супер-администратору")
        return admin
    return dependency


# --- Рендер страниц ------------------------------------------------------------

def render(request: Request, template: str, admin: Optional[dict] = None, page: str = "", **context):
    ctx = {
        "request": request,
        "current_admin": admin,
        "current_page": page,
        "super_admin_role": SUPER_ADMIN_ROLE,
        "can": (lambda perm: has_perm(admin, perm)) if admin else (lambda perm: False),
        "statuses": STATUSES,
    }
    ctx.update(context)
    return templates.TemplateResponse(template, ctx)


# --- Защита от перебора паролей -------------------------------------------------

class LoginThrottle:
    """Не более MAX_FAILS неудачных попыток за WINDOW секунд с одного IP."""
    MAX_FAILS = 8
    WINDOW = 15 * 60

    def __init__(self):
        self._fails = defaultdict(deque)

    def _prune(self, key: str):
        q = self._fails[key]
        now = time.time()
        while q and now - q[0] > self.WINDOW:
            q.popleft()
        if not q:
            self._fails.pop(key, None)

    def retry_after(self, key: str) -> int:
        self._prune(key)
        q = self._fails.get(key)
        if q and len(q) >= self.MAX_FAILS:
            return int(self.WINDOW - (time.time() - q[0])) + 1
        return 0

    def fail(self, key: str):
        self._fails[key].append(time.time())

    def reset(self, key: str):
        self._fails.pop(key, None)


login_throttle = LoginThrottle()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip() == "https"


# --- Сериализация --------------------------------------------------------------

def to_jsonable(value):
    """Pydantic-модели / dict / list → JSON-совместимые структуры (даты в ISO)."""
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    if isinstance(value, dict):
        return {k: to_jsonable(v) for k, v in value.items() if k != "password_hash"}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value
