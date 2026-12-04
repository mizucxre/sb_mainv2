"""Публичный сайт: лендинг и публичная оферта."""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from app.admin.core import ASSET_VERSION, templates
from app.services.razbor import STAGES

router = APIRouter()


def _render(request: Request, name: str):
    return templates.TemplateResponse(name, {
        "request": request,
        # демо в блоке «трекинг»: три этапа клиента вместо старых статусов разбора
        "statuses": [f"{s['emoji']} {s['title']}" for s in STAGES],
        "year": datetime.now().year,
        "asset_version": ASSET_VERSION,
    })


@router.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def landing(request: Request):
    return _render(request, "site/landing.html")


@router.get("/offer", response_class=HTMLResponse)
async def offer(request: Request):
    return _render(request, "site/offer.html")


@router.get("/robots.txt", response_class=PlainTextResponse)
async def robots():
    return "User-agent: *\nDisallow: /admin/\nSitemap: https://seabluu.webtap.kz/sitemap.xml\n"


@router.get("/sitemap.xml")
async def sitemap():
    from fastapi import Response
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://seabluu.webtap.kz/</loc></url>'
        '<url><loc>https://seabluu.webtap.kz/offer</loc></url>'
        '</urlset>'
    )
    return Response(content=body, media_type="application/xml")


@router.get("/box/{token}", response_class=HTMLResponse)
async def box_public(request: Request, token: str):
    """Публичная таблица коробки — ссылка для канала. Черновики не видны."""
    from fastapi import HTTPException
    from app.services.box_notify import bot_link, fmt_deadline
    from app.services.box_service import BoxService

    box = await BoxService.get_by_token(token)
    if not box or box["status"] == "draft":
        return templates.TemplateResponse("site/box.html", {
            "request": request, "asset_version": ASSET_VERSION, "year": datetime.now().year, "box": None,
        }, status_code=404)
    items = await BoxService.items(box["id"])
    groups = []
    for it in items:
        label = it.get("order_label") or "без номера"
        if not groups or groups[-1]["label"] != label:
            groups.append({"label": label, "items": []})
        groups[-1]["items"].append(it)
    days_left = None
    if box.get("deadline"):
        days_left = (box["deadline"] - datetime.now().date()).days
    return templates.TemplateResponse("site/box.html", {
        "request": request, "asset_version": ASSET_VERSION, "year": datetime.now().year,
        "box": box, "groups": groups, "totals": BoxService.totals(items),
        "deadline": fmt_deadline(box.get("deadline")), "days_left": days_left,
        "bot_link": bot_link(box),
    })
