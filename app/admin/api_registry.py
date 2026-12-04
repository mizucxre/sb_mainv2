"""API реестров отправки по Казахстану (раздел «Адреса» → «Реестры»)."""
import logging
import re
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.services import registry

from .core import require, to_jsonable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/registries")

PERM = "addresses.export"  # в реестре — полные адреса клиентов, как при выгрузке адресов
MAX_SOURCE = 12000


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Некорректный JSON")
    if not isinstance(data, dict):
        raise HTTPException(400, "Некорректный JSON")
    return data


def _title(raw) -> str:
    title = re.sub(r"\s+", " ", str(raw or "")).strip()[:120]
    return title or registry.default_title()


@router.get("")
async def list_registries(admin: dict = Depends(require(PERM))):
    return {"registries": to_jsonable(await registry.list_registries())}


@router.post("")
async def create_registry(request: Request, admin: dict = Depends(require(PERM))):
    """{"source": "t.me/канал/123" или текст поста}; {"mode": "manual"} — пустой реестр."""
    data = await _json(request)
    title = _title(data.get("title"))
    if data.get("mode") == "manual":
        reg = await registry.create(title, [], admin["username"])
        logger.info(f"Registry {reg['id']} (manual) created by {admin['username']}")
        return {"success": True, "registry": to_jsonable(reg)}

    source = (data.get("source") or data.get("url") or data.get("text") or "").strip()[:MAX_SOURCE]
    if not source:
        raise HTTPException(400, "Вставьте ссылку на пост или его текст")
    text, source_url = source, None
    if registry.is_link(source):
        try:
            post = await registry.fetch_post(source)
        except registry.PostError as e:
            raise HTTPException(400, str(e))
        text, source_url = post["text"], post["url"]
    items = registry.parse_post(text)
    if not items:
        raise HTTPException(400, "В посте не нашли строк с никами вида «@ник — 1700 тг»")
    found = await registry.fill_addresses(items)
    reg = await registry.create(title, items, admin["username"], source_url=source_url, source_text=text)
    logger.info(f"Registry {reg['id']} from post ({len(items)} rows, {found} addresses) created by {admin['username']}")
    return {"success": True, "registry": to_jsonable(reg), "found": found}


@router.get("/lookup")
async def lookup(q: str = "", admin: dict = Depends(require(PERM))):
    """Поиск адреса по нику, имени или телефону — чтобы добавить строку или сменить адрес группы."""
    return {"addresses": await registry.search_addresses(q)}


@router.get("/{registry_id}")
async def get_registry(registry_id: int, admin: dict = Depends(require(PERM))):
    reg = await registry.get(registry_id)
    if not reg:
        raise HTTPException(404, "Реестр не найден")
    return {"registry": to_jsonable(reg)}


@router.put("/{registry_id}")
async def save_registry(registry_id: int, request: Request, admin: dict = Depends(require(PERM))):
    data = await _json(request)
    try:
        items = registry.clean_items(data.get("items"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        reg = await registry.save(registry_id, _title(data.get("title")), items, admin["username"], data.get("base"))
    except registry.Conflict as e:
        raise HTTPException(409, f"Реестр только что изменил {e.by} — обновите страницу, чтобы не затереть его правки")
    if not reg:
        raise HTTPException(404, "Реестр не найден")
    return {"success": True, "updated_at": to_jsonable(reg["updated_at"]), "counts": reg["counts"]}


@router.post("/{registry_id}/fill")
async def fill_missing(registry_id: int, admin: dict = Depends(require(PERM))):
    """Подтянуть адреса из базы строкам, где их ещё нет (клиент мог заполнить адрес позже)."""
    reg = await registry.get(registry_id)
    if not reg:
        raise HTTPException(404, "Реестр не найден")
    items = reg["items"]
    found = await registry.fill_addresses(items)
    if found:
        reg = await registry.save(registry_id, reg["title"], items, admin["username"], None)
    return {"success": True, "found": found, "registry": to_jsonable(reg)}


@router.delete("/{registry_id}")
async def delete_registry(registry_id: int, admin: dict = Depends(require(PERM))):
    if not await registry.delete(registry_id):
        raise HTTPException(404, "Реестр не найден")
    logger.info(f"Registry {registry_id} deleted by {admin['username']}")
    return {"success": True}


@router.get("/{registry_id}/xlsx")
async def export_registry(registry_id: int, admin: dict = Depends(require(PERM))):
    reg = await registry.get(registry_id)
    if not reg:
        raise HTTPException(404, "Реестр не найден")
    content = registry.build_xlsx(reg["items"])
    name = re.sub(r'[\\/:*?"<>|]+', " ", reg["title"]).strip() or "реестр"
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]+", "", name).strip() or f"registry_{registry_id}"
    logger.info(f"Registry {registry_id} exported by {admin['username']}")
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}.xlsx\"; filename*=UTF-8''{quote(name + '.xlsx')}"},
    )
