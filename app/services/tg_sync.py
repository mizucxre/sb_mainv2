"""Помощники для разборов из канала оплат t.me/seabluupay.

Сам канал читает и применяет app/services/razbor.py (razbor.sync — сам каждые 10 минут
или по кнопке на странице «Канал оплат»). Здесь остались общие куски, которые он использует:
объединение постов одного разбора и проверка ссылок на фото.

Группа статусов t.me/seabluuveryimportant больше не читается: таблица tg_status_posts
остаётся в базе как есть, но код её не трогает.
"""
import json
import re
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urlparse

from app.database import db

_PHOTO_HOSTS = (".telesco.pe", ".telegram.org", ".t.me")


def _safe_photo_url(url: Optional[str]) -> bool:
    """Качаем только с CDN Telegram — ссылка лежит в базе, не даём ходить куда попало."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host.endswith(h) or host == h.lstrip(".") for h in _PHOTO_HOSTS)


def _norm(order_id: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (order_id or "").upper())


async def _merged_pay(days: int, only: Optional[List[str]] = None) -> Dict[str, dict]:
    """Посты одного разбора объединяем: по каждому нику берём данные из самого свежего поста."""
    from app.services.tg_payments import PAY_CHAT
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM tg_pay_posts WHERE chat = $1 ORDER BY message_id", PAY_CHAT)
    merged: Dict[str, dict] = {}
    for r in rows:
        key = _norm(r["order_id"])
        if only is not None and key not in only:
            continue
        m = merged.setdefault(key, {"order_id": r["order_id"], "country": r["country"], "number": r["order_number"],
                                    "people": {}, "posts": 0})
        m.update({"admin_mark": r["admin_mark"] or m.get("admin_mark"), "posted_at": r["posted_at"],
                  "message_id": r["message_id"], "link": f"https://t.me/{PAY_CHAT}/{r['message_id']}"})
        m["posts"] += 1
        parts = r["participants"]
        parts = json.loads(parts) if isinstance(parts, str) else (parts or [])
        for p in parts:
            m["people"][p["username"]] = p
    out = {}
    for key, m in merged.items():
        if days and m["posted_at"] and (datetime.now(m["posted_at"].tzinfo) - m["posted_at"]).days > days:
            continue
        m["participants"] = list(m.pop("people").values())
        out[key] = m
    return out
