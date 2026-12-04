"""HTML-страницы админки и вход/выход."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse

from app.config import SECRET_KEY_IS_EPHEMERAL
from app.services.admin_service import AdminService
from app.services.order_service import OrderService, ParticipantService
from app.utils.security import ACCESS_TOKEN_EXPIRE_MINUTES, create_access_token

from .core import client_ip, get_current_admin, is_https, login_throttle, render, require

logger = logging.getLogger(__name__)
router = APIRouter()


def _safe_next(url: str) -> str:
    if url and url.startswith("/admin/") and not url.startswith("//"):
        return url
    return "/admin/"


# --- Вход / выход ----------------------------------------------------------------

@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = ""):
    return render(request, "login.html", next=_safe_next(next), error=None, username="")


@router.post("/login")
async def login(request: Request):
    form = await request.form()
    username = (form.get("username") or "").strip()
    password = form.get("password") or ""
    next_url = _safe_next(form.get("next") or "")
    ip = client_ip(request)

    def fail(message: str, status: int = 400):
        return render(request, "login.html", next=next_url, error=message, username=username)

    wait = login_throttle.retry_after(ip)
    if wait:
        resp = fail(f"Слишком много попыток входа. Попробуйте через {max(1, wait // 60)} мин.")
        resp.status_code = 429
        return resp

    if not username or not password:
        return fail("Введите имя пользователя и пароль")

    user = await AdminService.authenticate_user(username, password)
    if not user:
        login_throttle.fail(ip)
        logger.warning(f"Failed admin login for '{username}' from {ip}")
        resp = fail("Неверное имя пользователя или пароль")
        resp.status_code = 401
        return resp

    login_throttle.reset(ip)
    token = create_access_token({"sub": user.username, "user_id": user.id})
    response = RedirectResponse(url=next_url, status_code=302)
    response.set_cookie(
        key="admin_token",
        value=token,
        httponly=True,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        secure=is_https(request),
        samesite="lax",
    )
    await AdminService.update_last_login(user.id)
    return response


@router.get("/logout")
async def logout():
    response = RedirectResponse(url="/admin/login", status_code=302)
    response.delete_cookie("admin_token")
    return response


# --- Страницы ----------------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, admin: dict = Depends(get_current_admin)):
    return render(request, "dashboard.html", admin, "dashboard")


@router.get("/orders", response_class=HTMLResponse)
async def orders_page(request: Request, admin: dict = Depends(require("orders.view"))):
    return render(request, "orders.html", admin, "orders")


@router.get("/orders/new", response_class=HTMLResponse)
async def new_order_page(request: Request, admin: dict = Depends(require("orders.create"))):
    return render(request, "order_form.html", admin, "orders", order=None)


@router.get("/orders/{order_id}/edit", response_class=HTMLResponse)
async def edit_order_page(request: Request, order_id: str, admin: dict = Depends(require("orders.edit"))):
    order = await OrderService.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Заказ не найден")
    return render(request, "order_form.html", admin, "orders", order=order)


@router.get("/orders/{order_id}", response_class=HTMLResponse)
async def view_order_page(request: Request, order_id: str, admin: dict = Depends(require("orders.view"))):
    order = await OrderService.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Заказ не найден")
    participants = await ParticipantService.get_participants(order_id)
    return render(request, "order_view.html", admin, "orders", order=order, participants=participants)


@router.get("/import", response_class=HTMLResponse)
async def import_page(request: Request, admin: dict = Depends(require("orders.create"))):
    return render(request, "import_orders.html", admin, "orders")



@router.get("/sync", response_class=HTMLResponse)
async def sync_page(request: Request, admin: dict = Depends(require("orders.view"))):
    return render(request, "sync.html", admin, "sync")


@router.get("/boxes", response_class=HTMLResponse)
async def boxes_page(request: Request, admin: dict = Depends(require("orders.view"))):
    return render(request, "boxes.html", admin, "boxes")


@router.get("/boxes/{box_id}", response_class=HTMLResponse)
async def box_page(request: Request, box_id: int, admin: dict = Depends(require("orders.view"))):
    from app.services.box_service import BoxService
    box = await BoxService.get(box_id)
    if not box:
        raise HTTPException(status_code=404, detail="Коробка не найдена")
    return render(request, "box_edit.html", admin, "boxes", box_id=box_id, box_title=box["title"])


@router.get("/participants", response_class=HTMLResponse)
async def participants_page(request: Request, admin: dict = Depends(require("participants.view"))):
    return render(request, "participants.html", admin, "participants")


@router.get("/addresses", response_class=HTMLResponse)
async def addresses_page(request: Request, admin: dict = Depends(require("addresses.view"))):
    return render(request, "addresses.html", admin, "addresses")


@router.get("/addresses/registries", response_class=HTMLResponse)
async def registries_page(request: Request, admin: dict = Depends(require("addresses.export"))):
    return render(request, "registries.html", admin, "addresses")


@router.get("/addresses/registries/{registry_id}", response_class=HTMLResponse)
async def registry_page(registry_id: int, request: Request, admin: dict = Depends(require("addresses.export"))):
    return render(request, "registry_edit.html", admin, "addresses", registry_id=registry_id)


@router.get("/reports", response_class=HTMLResponse)
async def reports_page(request: Request, admin: dict = Depends(require("reports.view"))):
    return render(request, "reports.html", admin, "reports")


@router.get("/broadcast", response_class=HTMLResponse)
async def broadcast_page(request: Request, admin: dict = Depends(require("broadcast.send"))):
    return render(request, "broadcast.html", admin, "broadcast")


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, admin: dict = Depends(require("settings.view"))):
    from app.services.notify import get_bot
    return render(
        request, "settings.html", admin, "settings",
        secret_key_ephemeral=SECRET_KEY_IS_EPHEMERAL,
        bot_running=get_bot() is not None,
    )


@router.get("/admin-users", response_class=HTMLResponse)
async def admin_users_page(request: Request, admin: dict = Depends(require("admin_users.view"))):
    return render(request, "admin_users.html", admin, "admin_users")


@router.get("/admin-users/new", response_class=HTMLResponse)
async def new_admin_user_page(request: Request, admin: dict = Depends(require("admin_users.create"))):
    return render(request, "admin_user_form.html", admin, "admin_users", user=None)


@router.get("/admin-users/{user_id}/edit", response_class=HTMLResponse)
async def edit_admin_user_page(request: Request, user_id: int, admin: dict = Depends(require("admin_users.edit"))):
    user = await AdminService.get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Администратор не найден")
    return render(request, "admin_user_form.html", admin, "admin_users", user=user)


@router.get("/roles", response_class=HTMLResponse)
async def roles_page(request: Request, admin: dict = Depends(require("roles.view"))):
    return render(request, "roles.html", admin, "roles")


@router.get("/activity", response_class=HTMLResponse)
async def activity_page(request: Request, admin: dict = Depends(require("reports.view"))):
    return render(request, "activity.html", admin, "activity")


@router.get("/profile", response_class=HTMLResponse)
async def profile_page(request: Request, admin: dict = Depends(get_current_admin)):
    return render(request, "profile.html", admin, "profile")
