"""API коробок: общая доставка в Казахстан, оплата по публичной таблице."""
import logging
from datetime import date
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.services.box_notify import bot_link, notify_status, public_url, send_box_notifications
from app.services.box_service import BOX_STATUSES, CURRENCIES, BoxService, parse_sheet_paste, price_stem
from app.services import media
from app.services.notify import get_job, run_in_background

from .core import require, require_any, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/boxes")

VIEW = "orders.view"
EDIT = "orders.edit"
PAY = "participants.edit"


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Ожидался JSON-объект")
    return data


async def _box_or_404(box_id: int) -> dict:
    box = await BoxService.get(box_id)
    if not box:
        raise HTTPException(404, "Коробка не найдена")
    return box


def _not_closed(box: dict):
    if box["status"] == "closed":
        raise HTTPException(400, "Коробка закрыта — сначала откройте её снова")


def _ids(data: dict, key: str = "item_ids") -> List[int]:
    ids = data.get(key) or []
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        raise HTTPException(400, "Некорректный список строк")
    if not ids:
        raise HTTPException(400, "Не выбраны строки")
    return ids


def _summary(box: dict, items: list) -> dict:
    return {
        "box": to_jsonable(box),
        "items": to_jsonable(items),
        "totals": BoxService.totals(items),
        "issues": BoxService.validate(items),
        "public_url": public_url(box),
        "bot_link": bot_link(box),
    }


# --- коробки ---------------------------------------------------------------------

@router.get("")
async def list_boxes(admin: dict = Depends(require(VIEW))):
    return {"boxes": to_jsonable(await BoxService.list_boxes())}


@router.get("/claims")
async def pending_claims(admin: dict = Depends(require(VIEW))):
    """Сколько оплат ждут проверки (для бейджа в меню и дашборда)."""
    boxes = await BoxService.list_boxes()
    pending = [{"id": b["id"], "title": b["title"], "claimed": b["claimed_count"]} for b in boxes if b["claimed_count"]]
    return {"total": sum(b["claimed"] for b in pending), "boxes": pending}


@router.post("")
async def create_box(request: Request, admin: dict = Depends(require(EDIT))):
    data = await _json(request)
    title = (data.get("title") or "").strip()
    if not title or len(title) > 200:
        raise HTTPException(400, "Название коробки — от 1 до 200 символов")
    box = await BoxService.create(title, admin["username"])
    return {"success": True, "box": to_jsonable(box)}


@router.get("/{box_id}")
async def get_box(box_id: int, admin: dict = Depends(require(VIEW))):
    box = await _box_or_404(box_id)
    return _summary(box, await BoxService.items(box_id))


@router.put("/{box_id}")
async def update_box(box_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    box = await _box_or_404(box_id)
    _not_closed(box)
    data = await _json(request)
    fields = {}
    if "title" in data:
        title = (data.get("title") or "").strip()
        if not title or len(title) > 200:
            raise HTTPException(400, "Название коробки — от 1 до 200 символов")
        fields["title"] = title
    for key in ("description", "payment_details"):
        if key in data:
            value = (data.get(key) or "").strip()
            if len(value) > 2000:
                raise HTTPException(400, "Слишком длинный текст (макс. 2000)")
            fields[key] = value or None
    if "deadline" in data:
        raw = data.get("deadline")
        try:
            fields["deadline"] = date.fromisoformat(raw) if raw else None
        except ValueError:
            raise HTTPException(400, "Некорректная дата дедлайна")
    if "prices" in data:
        prices = []
        for p in data.get("prices") or []:
            name = (p.get("name") or "").strip()
            if not name:
                continue
            try:
                kzt = int(p["kzt"]) if p.get("kzt") not in (None, "") else None
                rub = int(p["rub"]) if p.get("rub") not in (None, "") else None
            except (TypeError, ValueError):
                raise HTTPException(400, f"Цена для «{name}» должна быть числом")
            match = price_stem(name)
            prices.append({"name": name, "match": match, "kzt": kzt, "rub": rub})
        fields["prices"] = prices
    box = await BoxService.update(box_id, fields, admin["username"])
    return {"success": True, **_summary(box, await BoxService.items(box_id))}


@router.post("/{box_id}/status")
async def set_box_status(box_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    box = await _box_or_404(box_id)
    status = (await _json(request)).get("status")
    if status not in BOX_STATUSES:
        raise HTTPException(400, "Неизвестный статус")
    items = await BoxService.items(box_id)
    if status == "published":
        if not items:
            raise HTTPException(400, "В коробке нет ни одной строки")
        errors = [i for i in BoxService.validate(items) if i["level"] == "error"]
        if errors:
            raise HTTPException(400, f"Исправьте ошибки перед публикацией: {len(errors)} шт. (подсвечены в таблице)")
    box = await BoxService.set_status(box_id, status, admin["username"])
    return {"success": True, **_summary(box, items)}


@router.delete("/{box_id}")
async def delete_box(box_id: int, admin: dict = Depends(require("orders.delete"))):
    box = await _box_or_404(box_id)
    if box["status"] != "draft":
        raise HTTPException(400, "Удалить можно только черновик. Опубликованную коробку можно закрыть.")
    await BoxService.delete(box_id)
    return {"success": True}


@router.get("/{box_id}/events")
async def box_events(box_id: int, admin: dict = Depends(require(VIEW))):
    await _box_or_404(box_id)
    return {"events": to_jsonable(await BoxService.events(box_id))}


# --- строки ----------------------------------------------------------------------

def _clean_row(row: dict) -> dict:
    amount = row.get("amount")
    try:
        amount = int(amount) if amount not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(400, "Сумма должна быть числом")
    return {
        "order_label": row.get("order_label"), "username": row.get("username"),
        "positions": row.get("positions"), "mark": row.get("mark"),
        "currency": row.get("currency") if row.get("currency") in CURRENCIES else "KZT",
        "amount": amount, "status": row.get("status"),
    }


@router.post("/{box_id}/items")
async def add_items(box_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    box = await _box_or_404(box_id)
    _not_closed(box)
    rows = (await _json(request)).get("rows") or []
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "Нет строк")
    result = await BoxService.add_items(box_id, [_clean_row(r) for r in rows[:1000]], admin["username"])
    return {"success": True, **result, **_summary(box, await BoxService.items(box_id))}


@router.post("/{box_id}/items/from-orders")
async def add_from_orders(box_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    box = await _box_or_404(box_id)
    _not_closed(box)
    ids = [str(i) for i in ((await _json(request)).get("order_ids") or [])][:500]
    if not ids:
        raise HTTPException(400, "Не выбраны разборы")
    result = await BoxService.add_from_orders(box_id, ids, admin["username"])
    return {"success": True, **result, **_summary(box, await BoxService.items(box_id))}


@router.get("/{box_id}/order-suggestions")
async def order_suggestions(box_id: int, q: str = "", admin: dict = Depends(require(VIEW))):
    await _box_or_404(box_id)
    return {"orders": to_jsonable(await BoxService.order_suggestions(box_id, q[:60]))}


@router.post("/{box_id}/items/import")
async def import_items(box_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    """Импорт строк, скопированных из Google-таблицы. dry_run=true — только предпросмотр."""
    box = await _box_or_404(box_id)
    _not_closed(box)
    data = await _json(request)
    rows = parse_sheet_paste(data.get("text") or "")
    if not rows:
        raise HTTPException(400, "Не нашёл строк с @никами — скопируйте строки таблицы целиком")
    if data.get("dry_run", True):
        return {"success": True, "rows": rows, "count": len(rows)}
    result = await BoxService.add_items(box_id, rows[:1000], admin["username"], source="sheet")
    return {"success": True, **result, **_summary(box, await BoxService.items(box_id))}


@router.put("/items/{item_id}")
async def update_item(item_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    item = await BoxService.get_item(item_id)
    if not item:
        raise HTTPException(404, "Строка не найдена")
    box = await _box_or_404(item["box_id"])
    _not_closed(box)
    data = await _json(request)
    try:
        updated = await BoxService.update_item(item_id, data, admin["username"])
    except (TypeError, ValueError):
        raise HTTPException(400, "Сумма должна быть числом")
    updated.pop("proof_file_id", None)
    return {"success": True, "item": to_jsonable(updated)}


@router.post("/{box_id}/items/delete")
async def delete_items(box_id: int, request: Request, admin: dict = Depends(require(EDIT))):
    box = await _box_or_404(box_id)
    _not_closed(box)
    deleted = await BoxService.delete_items(box_id, _ids(await _json(request)), admin["username"])
    return {"success": True, "deleted": deleted, **_summary(box, await BoxService.items(box_id))}


# --- оплаты ----------------------------------------------------------------------

@router.post("/{box_id}/payments")
async def set_payments(box_id: int, request: Request, admin: dict = Depends(require(PAY))):
    """action: confirm (оплачено), reject (вернуть с причиной), reset (снять отметку)."""
    box = await _box_or_404(box_id)
    data = await _json(request)
    ids = _ids(data)
    action = data.get("action")
    reason = (data.get("reason") or "").strip() or None
    if action == "reject" and not reason:
        raise HTTPException(400, "Укажите причину — клиент увидит её в боте")
    status = {"confirm": "paid", "reject": "unpaid", "reset": "unpaid"}.get(action)
    if not status:
        raise HTTPException(400, "Неизвестное действие")
    changed = await BoxService.set_item_status(ids, status, admin["username"], reason if action == "reject" else None)
    if changed and data.get("notify", True) and action in ("confirm", "reject"):
        run_in_background(notify_status(box, changed, "paid" if action == "confirm" else "rejected",
                                        reason, admin["username"]))
    return {"success": True, "changed": len(changed), **_summary(box, await BoxService.items(box_id))}


@router.get("/items/{item_id}/proof")
async def get_proof(item_id: int, thumb: bool = False, admin: dict = Depends(require(VIEW))):
    """Чек клиента: файл лежит в Telegram (копия — в канале-хранилище), отдаём из кэша.
    thumb=1 — уменьшенное превью для списка."""
    item = await BoxService.get_item(item_id)
    if not item or not item.get("proof_file_id"):
        raise HTTPException(404, "Чек не прикреплён")
    file_id = item["proof_file_id"]
    try:
        content = await media.download(file_id)
    except media.MediaUnavailable as e:
        logger.error(f"Proof download failed for item {item_id}: {e}")
        raise HTTPException(502, str(e))
    headers = {"Cache-Control": "private, max-age=86400"}
    if thumb:
        small = media.thumbnail(file_id, content)
        if small:
            return Response(content=small, media_type="image/jpeg", headers=headers)
    media_type = media.sniff(content) or "application/octet-stream"
    if media_type in media.BROWSER_IMAGES or media_type == "application/pdf":
        headers["Content-Disposition"] = "inline"
    else:
        # HEIC и прочее браузер не покажет — отдаём файлом
        headers["Content-Disposition"] = f"attachment; filename=\"proof-{item_id}\""
    return Response(content=content, media_type=media_type, headers=headers)


# --- уведомления -------------------------------------------------------------------

@router.get("/{box_id}/recipients")
async def recipients(box_id: int, kind: str = "invoice", admin: dict = Depends(require(PAY))):
    await _box_or_404(box_id)
    if kind not in ("invoice", "reminder"):
        raise HTTPException(400, "Неизвестный тип уведомления")
    people = await BoxService.recipients(box_id, kind)
    return {"recipients": to_jsonable([
        {"username": p["username"], "reachable": bool(p["user_id"]), "totals": p["totals"],
         "items": len(p["items"]), "last_sent": p["last_sent"]} for p in people])}


@router.post("/{box_id}/notify")
async def notify(box_id: int, request: Request, admin: dict = Depends(require(PAY))):
    box = await _box_or_404(box_id)
    if box["status"] != "published":
        raise HTTPException(400, "Сначала опубликуйте коробку")
    data = await _json(request)
    kind = data.get("kind")
    if kind not in ("invoice", "reminder"):
        raise HTTPException(400, "Неизвестный тип уведомления")
    usernames = data.get("usernames")
    job = await send_box_notifications(box, kind, usernames if isinstance(usernames, list) else None,
                                       admin["username"], force=bool(data.get("force")))
    return {"success": True, "job": to_jsonable(job)}


@router.get("/jobs/{job_id}")
async def job_status(job_id: str, admin: dict = Depends(require_any(PAY, VIEW))):
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена (возможно, сервер перезапускался)")
    return {"job": to_jsonable(job)}
