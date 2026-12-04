"""Веб-админка SEABLUU (монтируется в app.webhook по пути /admin)."""
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (api_activity, api_boxes, api_broadcast, api_media, api_orders, api_people, api_registry, api_reports,
               api_sync, api_team, pages)
from .core import STATIC_DIR, NotAuthenticated, get_current_admin, render

logger = logging.getLogger(__name__)

app = FastAPI(title="SEABLUU Admin", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

for module in (pages, api_orders, api_sync, api_boxes, api_people, api_registry, api_broadcast, api_reports, api_team,
               api_media, api_activity):
    app.include_router(module.router)


def _is_api(request: Request) -> bool:
    return "/api/" in request.url.path or request.headers.get("accept", "").startswith("application/json")


@app.exception_handler(NotAuthenticated)
async def not_authenticated(request: Request, exc: NotAuthenticated):
    if _is_api(request):
        return JSONResponse(status_code=401, content={"detail": "Сессия истекла — войдите снова"})
    target = request.url.path
    if request.url.query:
        target += "?" + request.url.query
    response = RedirectResponse(url=f"/admin/login?next={target}", status_code=302)
    response.delete_cookie("admin_token")
    return response


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if _is_api(request):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    admin = None
    try:
        admin = await get_current_admin(request)
    except Exception:
        pass
    titles = {403: "Нет доступа", 404: "Страница не найдена"}
    response = render(
        request, "error.html", admin, "",
        code=exc.status_code,
        title=titles.get(exc.status_code, "Что-то пошло не так"),
        message=exc.detail if isinstance(exc.detail, str) else "",
    )
    response.status_code = exc.status_code
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": "Некорректные параметры запроса"})


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    logger.exception(f"Unhandled error on {request.method} {request.url.path}: {exc}")
    return JSONResponse(status_code=500, content={"detail": "Внутренняя ошибка сервера"})


__all__ = ["app", "HTTPException"]
