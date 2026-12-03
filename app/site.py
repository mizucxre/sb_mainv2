"""Публичный сайт: лендинг и публичная оферта."""
from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from app.admin.core import ASSET_VERSION, templates
from app.config import STATUSES

router = APIRouter()


def _render(request: Request, name: str):
    return templates.TemplateResponse(name, {
        "request": request,
        "statuses": STATUSES,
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
