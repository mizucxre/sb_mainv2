"""Мини-апп SEABLUU в Telegram (/app).

Клиент: свои разборы со статусами, подписки, коробки к оплате с чеком прямо из приложения, адрес.
Админ (привязал Telegram на сайте): вход в мобильную админку без пароля.

Каждый запрос API несёт заголовок X-Telegram-Init-Data — подписанные Telegram данные;
без валидной подписи API не отвечает.
"""
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

from app.admin.core import ASSET_VERSION, is_https, templates, to_jsonable
from app.config import STATUSES
from app.database import db
from app.models import Address
from app.services import media, tg_auth
from app.services.box_notify import bot_link, bot_username, fmt_deadline, proof_caption, public_url
from app.services.box_service import BoxService, norm_username
from app.services.order_service import OrderService
from app.services.user_service import AddressService, SubscriptionService
from app.utils.validators import extract_order_id, normalize_phone, validate_postcode

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_UPLOAD = 20 * 1024 * 1024
PROOF_TYPES = media.BROWSER_IMAGES | {"application/pdf"}


@router.get("/app", response_class=HTMLResponse)
async def miniapp_page(request: Request):
    return templates.TemplateResponse("miniapp/index.html", {
        "request": request, "asset_version": ASSET_VERSION, "statuses": STATUSES, "bot_username": bot_username(),
    })


async def tg_user(request: Request) -> dict:
    data = tg_auth.validate_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not data:
        raise HTTPException(401, "Откройте приложение из Telegram")
    u = data["user"]
    return {"id": u["id"], "username": norm_username(u.get("username")), "first_name": u.get("first_name") or "",
            "photo_url": u.get("photo_url")}


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный запрос")
    if not isinstance(data, dict):
        raise HTTPException(400, "Некорректный запрос")
    return data


def _need_username(user: dict):
    if not user["username"]:
        raise HTTPException(400, "Укажите @username в настройках Telegram — по нему мы находим ваши разборы")


# --- разборы -----------------------------------------------------------------------

async def _my_orders(user: dict) -> list:
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT o.order_id, o.status, o.country, o.updated_at, p.paid, p.qty, TRUE AS mine,
                      EXISTS (SELECT 1 FROM subscriptions s WHERE s.user_id = $2 AND s.order_id = o.order_id) AS subscribed
               FROM participants p JOIN orders o ON o.order_id = p.order_id
               WHERE $1 <> '' AND lower(p.username) = $1
               UNION ALL
               SELECT o.order_id, o.status, o.country, o.updated_at, NULL, NULL, FALSE, TRUE
               FROM subscriptions s JOIN orders o ON o.order_id = s.order_id
               WHERE s.user_id = $2 AND NOT EXISTS (
                   SELECT 1 FROM participants p2 WHERE p2.order_id = o.order_id AND $1 <> '' AND lower(p2.username) = $1)
               ORDER BY updated_at DESC NULLS LAST
               LIMIT 200""",
            user["username"], user["id"])
    return [dict(r) for r in rows]


def _unpaid_total(items: list) -> dict:
    out = {}
    for it in items:
        if it["status"] == "unpaid":
            out[it["currency"]] = out.get(it["currency"], 0) + (it.get("amount") or 0)
    return out


async def _my_boxes(user: dict) -> list:
    if not user["username"]:
        return []
    boxes = []
    for b in await BoxService.boxes_for_user(user["username"]):
        items = await BoxService.user_items(b["id"], user["username"])
        boxes.append({"id": b["id"], "title": b["title"], "deadline": b["deadline"],
                      "deadline_text": fmt_deadline(b["deadline"]), "unpaid": b["unpaid"], "claimed": b["claimed"],
                      "paid": b["paid"], "due": _unpaid_total(items)})
    return boxes


@router.get("/app/api/me")
async def me(user: dict = Depends(tg_user)):
    addr = await AddressService.list_addresses(user["id"])
    admin = await tg_auth.admin_for_telegram(user["id"])
    return to_jsonable({
        "user": user,
        "orders": await _my_orders(user),
        "boxes": await _my_boxes(user),
        "address": addr[0].model_dump() if addr else None,
        "is_admin": bool(admin),
    })


@router.get("/app/api/order")
async def find_order(q: str, user: dict = Depends(tg_user)):
    order = None
    for candidate in dict.fromkeys(filter(None, (q.strip().upper()[:50], extract_order_id(q)))):
        order = await OrderService.get_order(candidate)
        if order:
            break
    if not order:
        raise HTTPException(404, "Такой разбор не найден. Номер пишется так: KR-2563 или CN-1200")
    return to_jsonable({
        "order_id": order.order_id, "status": order.status, "country": order.country, "updated_at": order.updated_at,
        "subscribed": await SubscriptionService.is_subscribed(user["id"], order.order_id),
    })


@router.post("/app/api/subscribe")
async def subscribe(request: Request, user: dict = Depends(tg_user)):
    data = await _json(request)
    order_id = str(data.get("order_id") or "")
    if not await OrderService.get_order(order_id):
        raise HTTPException(404, "Разбор не найден")
    if data.get("on"):
        await SubscriptionService.subscribe(user["id"], order_id)
    else:
        await SubscriptionService.unsubscribe(user["id"], order_id)
    return {"success": True, "subscribed": bool(data.get("on"))}


# --- коробки -----------------------------------------------------------------------

async def _box_view(box_id: int, user: dict) -> dict:
    _need_username(user)
    box = await BoxService.get(box_id)
    if not box or box["status"] == "draft":
        raise HTTPException(404, "Коробка не найдена")
    items = await BoxService.user_items(box_id, user["username"])
    if not items:
        raise HTTPException(404, "В этой коробке нет ваших позиций")
    days_left = (box["deadline"] - datetime.now().date()).days if box.get("deadline") else None
    return {
        "id": box["id"], "title": box["title"], "status": box["status"], "description": box.get("description"),
        "payment_details": box.get("payment_details"), "deadline_text": fmt_deadline(box.get("deadline")),
        "days_left": days_left, "public_url": public_url(box), "bot_link": bot_link(box),
        "items": [{k: it[k] for k in ("id", "order_label", "positions", "amount", "currency", "status", "reject_reason")}
                  for it in items],
        "due": _unpaid_total(items),
        "can_pay": box["status"] == "published" and any(i["status"] == "unpaid" for i in items),
        "upload_ready": media.configured(),
    }


@router.get("/app/api/box/{box_id}")
async def box_detail(box_id: int, user: dict = Depends(tg_user)):
    return to_jsonable(await _box_view(box_id, user))


@router.post("/app/api/box/{box_id}/proof")
async def box_proof(box_id: int, file: UploadFile = File(...), user: dict = Depends(tg_user)):
    view = await _box_view(box_id, user)
    if not view["can_pay"]:
        raise HTTPException(400, "Неоплаченных позиций нет — всё оплачено или чек уже на проверке")
    if not media.configured():
        raise HTTPException(503, "Загрузка чеков из приложения ещё не настроена — отправьте чек в бот")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(400, "Файл больше 20 МБ — пришлите скриншот")
    if media.sniff(data) not in PROOF_TYPES:
        raise HTTPException(400, "Нужен скриншот (JPG/PNG) или PDF-файл чека")
    box = await BoxService.get(box_id)
    unpaid = [i for i in await BoxService.user_items(box_id, user["username"]) if i["status"] == "unpaid"]
    name = (file.filename or "чек")[:120]
    try:
        up = await media.upload(data, name, source="box_proof", ref=f"box:{box_id}",
                                caption=proof_caption(box, unpaid, user["username"], source="приложение"),
                                created_by=f"@{user['username']}")
    except media.MediaUnavailable as e:
        raise HTTPException(503, f"{e} — отправьте чек в бот")
    except Exception as e:
        logger.error(f"Proof upload to storage failed (box {box_id}, @{user['username']}): {e}")
        raise HTTPException(502, "Telegram не принял файл — попробуйте ещё раз или отправьте чек в бот")
    claimed = await BoxService.claim(box_id, user["username"], user["id"], up["file_id"], up["kind"], name)
    if not claimed:
        raise HTTPException(409, "Неоплаченных позиций не осталось — возможно, чек уже отправлен")
    await BoxService.set_proof_media([i["id"] for i in claimed], up["file_id"], up["id"])
    logger.info(f"Box {box_id}: payment proof from @{user['username']} via mini app ({len(claimed)} items)")
    return to_jsonable(await _box_view(box_id, user))


# --- адрес ---------------------------------------------------------------------------

def _clean(value, lo: int, hi: int, label: str) -> str:
    text = " ".join(str(value or "").split())
    if not lo <= len(text) <= hi:
        raise HTTPException(400, f"Проверьте поле «{label}»")
    return text


@router.post("/app/api/address")
async def save_address(request: Request, user: dict = Depends(tg_user)):
    data = await _json(request)
    phone = normalize_phone(str(data.get("phone") or ""))
    if not phone:
        raise HTTPException(400, "Телефон в формате 8 7XX XXX XX XX")
    postcode = str(data.get("postcode") or "").strip()
    if not validate_postcode(postcode):
        raise HTTPException(400, "Индекс — 5–6 цифр")
    address = Address(
        user_id=user["id"], username=user["username"],
        full_name=_clean(data.get("full_name"), 3, 120, "ФИО"),
        phone=phone,
        city=_clean(data.get("city"), 2, 80, "Город"),
        address=_clean(data.get("address"), 5, 300, "Адрес"),
        postcode=postcode,
    )
    if not await AddressService.upsert_address(address):
        raise HTTPException(500, "Не удалось сохранить адрес")
    return {"success": True, "address": to_jsonable(address.model_dump())}


@router.delete("/app/api/address")
async def delete_address(user: dict = Depends(tg_user)):
    await AddressService.delete_address(user["id"])
    return {"success": True}


# --- вход в админку ------------------------------------------------------------------

@router.post("/app/api/admin-login")
async def admin_login(request: Request, user: dict = Depends(tg_user)):
    from app.services.admin_service import AdminService
    from app.utils.security import ACCESS_TOKEN_EXPIRE_MINUTES, create_access_token

    admin = await tg_auth.admin_for_telegram(user["id"])
    if not admin:
        raise HTTPException(403, "Этот Telegram не привязан к админу или вход через Telegram выключен")
    token = create_access_token({"sub": admin["username"], "user_id": admin["id"], "via": "telegram"})
    response = JSONResponse({"success": True, "url": "/admin/"})
    response.set_cookie(key="admin_token", value=token, httponly=True, max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
                        secure=is_https(request), samesite="lax")
    await AdminService.update_last_login(admin["id"])
    logger.info(f"Admin '{admin['username']}' signed in via Telegram {user['id']}")
    return response
