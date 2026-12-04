"""Журнал действий клиентов в боте и мини-аппе — чтобы видеть, что люди ими пользуются.

Пишем только тип действия и номер разбора/коробки. Тексты сообщений, адреса и коды привязки
в журнал не попадают.
"""
import logging
import re
import time
from typing import Optional

from app.database import db

logger = logging.getLogger(__name__)

SOURCES = {"bot": "бот", "app": "мини-апп"}
ACTIONS = {
    # бот
    "start": "запустил бота",
    "track": "«Отследить разбор»",
    "track_query": "искал разбор по номеру",
    "my_razbors": "«Мои разборы»",
    "my_boxes": "«Мои коробки»",
    "address": "«Мой адрес»",
    "help": "«Помощь»",
    "back": "«Назад»",
    "text": "написал сообщение",
    "file": "прислал фото или файл",
    "button": "нажал кнопку",
    "command": "команда",
    # мини-апп
    "app_open": "открыл приложение",
    "box_open": "открыл коробку",
    "proof": "отправил чек",
    "received": "отметил «получил»",
    "unreceived": "снял «получил»",
    "address_save": "сохранил адрес",
    "address_delete": "удалил адрес",
    "admin_login": "вошёл в админку",
}

_BUTTONS = {
    "track": {"🔍 отследить разбор", "отследить разбор"},
    "address": {"🏠 мой адрес", "мой адрес", "мои адреса"},
    "my_razbors": {"🦑 мои разборы", "мои разборы", "🔔 мои подписки", "мои подписки"},
    "my_boxes": {"📦 мои коробки", "мои коробки"},
    "help": {"❓ помощь", "помощь"},
    "back": {"⬅️ назад", "назад", "back"},
}
_ORDER_RE = re.compile(r"\b([A-ZА-Я]{2})[\s\-–—_#]*(\d{3,5})\b", re.IGNORECASE)
_recent: dict = {}


async def log(user_id: Optional[int], username: Optional[str], source: str, action: str,
              detail: Optional[str] = None, every: int = 0):
    """Записать действие. every — не чаще раза в N секунд на человека и действие (например, открытие приложения)."""
    if every:
        key = (user_id, action)
        now = time.time()
        if now - _recent.get(key, 0) < every:
            return
        _recent[key] = now
        if len(_recent) > 20000:
            _recent.clear()
    try:
        async with db.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO client_events (user_id, username, source, action, detail) VALUES ($1, $2, $3, $4, $5)",
                user_id, (username or "").lstrip("@").lower()[:100] or None, source, action[:40],
                (detail or None) and str(detail)[:200])
    except Exception as e:
        logger.warning(f"activity log failed ({source}/{action}): {e}")


def bot_action(update, mode: Optional[str] = None) -> Optional[tuple]:
    """Что сделал клиент в боте: (action, detail) или None, если это не действие клиента.
    mode — режим диалога: номер разбора из текста берём только в режиме «Отследить разбор»."""
    chat = update.effective_chat
    if not chat or chat.type != "private":
        return None
    if update.callback_query:
        return "button", (update.callback_query.data or "").split(":")[0][:40] or None
    msg = update.message or update.edited_message
    if not msg:
        return None
    if msg.text:
        text = msg.text.strip()
        if text.startswith("/"):
            parts = text.split()
            cmd = parts[0][1:].split("@")[0].lower()
            # из параметра /start берём только тип ссылки (box_, link_…), без самих кодов
            param = parts[1].split("_")[0][:20] if len(parts) > 1 else None
            return ("start", param) if cmd == "start" else ("command", cmd[:40])
        low = text.lower()
        for action, variants in _BUTTONS.items():
            if low in variants:
                return action, None
        if mode == "track":
            m = _ORDER_RE.search(text)
            return "track_query", (f"{m.group(1).upper()}-{m.group(2)}" if m else None)
        return "text", None
    if msg.photo or msg.document:
        return "file", None
    return None
