"""Вход через Telegram: проверка данных мини-аппа и привязка Telegram к админам.

Мини-апп получает от Telegram initData, подписанные токеном бота. Сервер проверяет подпись —
так мы точно знаем Telegram ID пользователя без паролей.

Админ привязывает свой Telegram одноразовой ссылкой t.me/<бот>?start=link_<код>
(создаётся в «Профиле» или супер-админом в карточке админа). Доступ из Telegram даёт только
привязанный, активный админ с включённым «Вход через Telegram»; права — те же роли, что на сайте.
"""
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Optional
from urllib.parse import parse_qsl

from app.config import BOT_TOKEN
from app.database import db

logger = logging.getLogger(__name__)

INIT_DATA_MAX_AGE = 24 * 3600
LINK_TTL_MINUTES = 30


class LinkError(Exception):
    pass


def validate_init_data(init_data: str, bot_token: Optional[str] = None,
                       max_age: int = INIT_DATA_MAX_AGE) -> Optional[dict]:
    """Проверка подписи initData (https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app).
    Возвращает {"user": {...}, "auth_date": int, "start_param": str|None} или None."""
    token = bot_token or BOT_TOKEN
    if not init_data or not token or len(init_data) > 8192:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", None)
    if not received:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return None
    try:
        auth_date = int(pairs.get("auth_date") or 0)
        user = json.loads(pairs.get("user") or "null")
    except (ValueError, TypeError):
        return None
    if max_age and time.time() - auth_date > max_age:
        return None
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        return None
    return {"user": user, "auth_date": auth_date, "start_param": pairs.get("start_param")}


# --- админы ----------------------------------------------------------------------

async def admin_for_telegram(telegram_id: int) -> Optional[dict]:
    """Админ, привязанный к этому Telegram, если ему разрешён вход через Telegram."""
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, role_id, is_active, tg_access FROM admin_users WHERE telegram_id = $1", telegram_id)
    if not row or not row["is_active"] or not row["tg_access"]:
        return None
    return dict(row)


async def telegram_status(admin_id: int) -> dict:
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT telegram_id, telegram_username, tg_access FROM admin_users WHERE id = $1", admin_id)
    if not row:
        return {"linked": False, "telegram_username": None, "tg_access": False}
    return {"linked": row["telegram_id"] is not None, "telegram_username": row["telegram_username"],
            "tg_access": row["tg_access"]}


async def create_link(admin_id: int, created_by: str) -> dict:
    """Одноразовый код привязки. Старые неиспользованные коды этого админа сгорают."""
    code = secrets.token_urlsafe(12)
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM admin_tg_links WHERE admin_id = $1 AND used_at IS NULL", admin_id)
            await conn.execute("DELETE FROM admin_tg_links WHERE expires_at < NOW() - INTERVAL '7 days'")
            await conn.execute(
                """INSERT INTO admin_tg_links (code, admin_id, created_by, expires_at)
                   VALUES ($1, $2, $3, NOW() + make_interval(mins => $4))""",
                code, admin_id, created_by, LINK_TTL_MINUTES)
    return {"code": code, "minutes": LINK_TTL_MINUTES}


async def consume_link(code: str, telegram_id: int, telegram_username: Optional[str]) -> dict:
    """Привязать Telegram по коду. Возвращает {"id", "username"} админа или бросает LinkError."""
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            link = await conn.fetchrow(
                "SELECT * FROM admin_tg_links WHERE code = $1 FOR UPDATE", code)
            if not link or link["used_at"] is not None:
                raise LinkError("Ссылка уже использована или неверна — создайте новую в админке.")
            if link["expires_at"].timestamp() < time.time():
                raise LinkError("Ссылка устарела — создайте новую в админке (она живёт 30 минут).")
            other = await conn.fetchrow(
                "SELECT id, username FROM admin_users WHERE telegram_id = $1 AND id <> $2",
                telegram_id, link["admin_id"])
            if other:
                raise LinkError(f"Этот Telegram уже привязан к админу «{other['username']}». "
                                "Сначала отвяжите его там.")
            admin = await conn.fetchrow(
                """UPDATE admin_users SET telegram_id = $2, telegram_username = $3, updated_at = NOW()
                   WHERE id = $1 AND is_active RETURNING id, username, tg_access""",
                link["admin_id"], telegram_id, (telegram_username or None) and telegram_username[:100])
            if not admin:
                raise LinkError("Аккаунт админа не найден или отключён.")
            await conn.execute("UPDATE admin_tg_links SET used_at = NOW() WHERE code = $1", code)
    logger.info(f"Telegram {telegram_id} linked to admin '{admin['username']}' (link by {link['created_by']})")
    return dict(admin)


async def unlink(admin_id: int):
    async with db.pool.acquire() as conn:
        await conn.execute(
            "UPDATE admin_users SET telegram_id = NULL, telegram_username = NULL, updated_at = NOW() WHERE id = $1",
            admin_id)
        await conn.execute("DELETE FROM admin_tg_links WHERE admin_id = $1 AND used_at IS NULL", admin_id)


async def set_access(admin_id: int, allowed: bool):
    async with db.pool.acquire() as conn:
        await conn.execute("UPDATE admin_users SET tg_access = $2, updated_at = NOW() WHERE id = $1",
                           admin_id, bool(allowed))
