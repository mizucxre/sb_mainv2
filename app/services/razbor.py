"""Разборы из канала оплат t.me/seabluupay и три этапа у клиента.

Вместо статусов разбора у каждого клиента в разборе свой этап:

  🛒 выкуплен        — его ник появился в посте канала оплат (ставится сам);
  📦 оплата коробки  — разбор попал в опубликованную коробку с его ником (ставится сам);
  ✅ получил         — клиент отметил в мини-аппе (participants.received_at).

Канал читается сам каждые SYNC_EVERY секунд: новые посты → разборы и участники (с суммой,
строкой «что взял», отметкой оплаты ✔️, фото поста); клиенту, который запускал бота,
приходит «разбор выкуплен». База трогается, только если в канале что-то изменилось.
"""
import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

import httpx

from app.database import db

logger = logging.getLogger(__name__)

STAGES = [
    {"id": "bought", "emoji": "🛒", "title": "выкуплен"},
    {"id": "box", "emoji": "📦", "title": "оплата коробки"},
    {"id": "received", "emoji": "✅", "title": "получил"},
]
STAGE_IDS = [s["id"] for s in STAGES]
LEGACY_STATUS = "🛒 выкуплен"     # orders.status NOT NULL — колонку не используем, но заполняем
SYNC_EVERY = 10 * 60
FIRST_SYNC_DELAY = 60
LOOKBACK = 120                   # перечитываем последние посты: в них дописывают ✔️ об оплате
NOTIFY_WITHIN = timedelta(days=3)

_lock = asyncio.Lock()
_seen: Dict[int, str] = {}       # message_id → отпечаток поста: если ничего не поменялось, базу не трогаем
_status = {"last_run": None, "last_error": None, "created": 0, "added": 0, "notified": 0}


def norm_order(order_id: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (order_id or "").upper())


# Этап участника: SQL-кусок для JOIN-а (p — participants)
STAGE_JOIN = """
LEFT JOIN LATERAL (
    SELECT b.id AS box_id, b.title AS box_title, b.status AS box_status, i.status AS box_item_status
    FROM box_items i JOIN boxes b ON b.id = i.box_id
    WHERE b.status IN ('published', 'closed')
      AND lower(i.username) = lower(p.username)
      AND regexp_replace(upper(i.order_label), '[^A-Z0-9]', '', 'g') = regexp_replace(upper(p.order_id), '[^A-Z0-9]', '', 'g')
    ORDER BY b.published_at DESC NULLS LAST
    LIMIT 1
) bx ON TRUE
"""
STAGE_EXPR = "CASE WHEN p.received_at IS NOT NULL THEN 'received' WHEN bx.box_id IS NOT NULL THEN 'box' ELSE 'bought' END"


# --- клиент (мини-апп, бот) -----------------------------------------------------------

async def client_razbors(username: str) -> List[dict]:
    """Разборы клиента с этапом, его строкой из поста и фото поста."""
    if not username:
        return []
    from app.services.tg_payments import PAY_CHAT
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT p.order_id, o.country, p.qty, p.paid, p.amount, p.line, p.received_at,
                   p.created_at AS joined_at, {STAGE_EXPR} AS stage,
                   bx.box_id, bx.box_title, bx.box_item_status,
                   post.message_id AS post_id, post.posted_at, jsonb_array_length(COALESCE(post.photos, '[]')) AS photos
            FROM participants p
            JOIN orders o ON o.order_id = p.order_id
            {STAGE_JOIN}
            LEFT JOIN LATERAL (
                SELECT t.message_id, t.posted_at, t.photos FROM tg_pay_posts t
                WHERE t.chat = $2 AND regexp_replace(upper(t.order_id), '[^A-Z0-9]', '', 'g')
                                    = regexp_replace(upper(p.order_id), '[^A-Z0-9]', '', 'g')
                ORDER BY (jsonb_array_length(t.photos) > 0) DESC, t.message_id DESC LIMIT 1
            ) post ON TRUE
            WHERE lower(p.username) = lower($1)
            ORDER BY COALESCE(post.posted_at, p.created_at) DESC
            LIMIT 300""", username, PAY_CHAT)
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("amount"), str):
            d["amount"] = json.loads(d["amount"])
        d["post_url"] = f"https://t.me/{PAY_CHAT}/{d['post_id']}" if d.get("post_id") else None
        out.append(d)
    return out


async def set_received(order_id: str, username: str, received: bool) -> bool:
    async with db.pool.acquire() as conn:
        res = await conn.execute(
            f"UPDATE participants SET received_at = {'NOW()' if received else 'NULL'}, updated_at = NOW() "
            "WHERE order_id = $1 AND lower(username) = lower($2)", order_id, username)
    return res.endswith(" 1")


async def track_user(user_id: int, username: Optional[str], first_name: Optional[str] = None):
    """Запоминаем Telegram ID ↔ ник: так бот может написать клиенту о новом разборе."""
    async with db.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO tg_users (user_id, username, first_name, last_seen) VALUES ($1, $2, $3, NOW())
               ON CONFLICT (user_id) DO UPDATE SET username = EXCLUDED.username,
                   first_name = COALESCE(EXCLUDED.first_name, tg_users.first_name), last_seen = NOW()""",
            user_id, (username or "").lower() or None, (first_name or None) and first_name[:100])


# --- админка ---------------------------------------------------------------------------

async def stage_counts(order_ids: Optional[Iterable[str]] = None) -> Dict[str, dict]:
    """{order_id: {"bought": n, "box": n, "received": n, "total": n}} — сводка этапов по разборам."""
    ids = list(order_ids) if order_ids is not None else None
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT p.order_id, {STAGE_EXPR} AS stage, COUNT(*) AS n
            FROM participants p {STAGE_JOIN}
            WHERE $1::text[] IS NULL OR p.order_id = ANY($1::text[])
            GROUP BY p.order_id, stage""", ids)
    out: Dict[str, dict] = {}
    for r in rows:
        c = out.setdefault(r["order_id"], {"bought": 0, "box": 0, "received": 0, "total": 0})
        c[r["stage"]] += r["n"]
        c["total"] += r["n"]
    return out


async def stage_totals() -> dict:
    """Сколько клиентов на каждом этапе — для главной админки."""
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(f"SELECT {STAGE_EXPR} AS stage, COUNT(*) AS n FROM participants p {STAGE_JOIN} GROUP BY stage")
    out = {s: 0 for s in STAGE_IDS}
    out.update({r["stage"]: r["n"] for r in rows})
    return out


async def participants_with_stage(order_id: str) -> List[dict]:
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT p.username, p.paid, p.qty, p.amount, p.line, p.received_at, {STAGE_EXPR} AS stage,
                   bx.box_id, bx.box_title, bx.box_item_status
            FROM participants p {STAGE_JOIN}
            WHERE p.order_id = $1 ORDER BY p.username""", order_id)
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("amount"), str):
            d["amount"] = json.loads(d["amount"])
        out.append(d)
    return out


# --- уведомления -----------------------------------------------------------------------

def _money(amount) -> str:
    sign = {"KZT": "₸", "RUB": "₽"}
    if isinstance(amount, str):
        amount = json.loads(amount)
    parts = [f"{v:,}".replace(",", " ") + f" {sign.get(c, c)}" for c, v in (amount or {}).items() if v]
    return " + ".join(parts)


def bought_text(order_id: str, country: Optional[str], amount=None, paid: bool = False, line: Optional[str] = None) -> str:
    from app.services.notify import esc
    flag = {"KR": "🇰🇷", "CN": "🇨🇳", "JP": "🇯🇵", "US": "🇺🇸"}.get((country or "").upper(), "🌊")
    text = f"🛒 <b>Разбор {esc(order_id)} {flag} выкуплен!</b>\n"
    if line:
        text += f"\n{esc(line)}"
    elif amount:
        text += f"\nТвоя часть: {esc(_money(amount))}"
    text += "\n" + ("✔️ оплата отмечена" if paid else "⏳ не забудь оплатить — реквизиты в посте канала")
    text += "\n\nВсе разборы и коробки — в приложении 👇"
    return text


async def notify_bought(pairs: List[tuple]) -> int:
    """pairs: [(order_id, username)] — написать клиентам, которых знает бот. Возвращает число отправленных."""
    if not pairs:
        return 0
    from app.handlers.miniapp_handlers import open_app_kb
    from app.services.notify import SEND_DELAY, get_bot, send_one
    bot = get_bot()
    order_ids = [p[0] for p in pairs]
    names = [p[1].lower() for p in pairs]
    async with db.pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT p.order_id, p.username, p.paid, p.amount, p.line, o.country, u.user_id
            FROM unnest($1::text[], $2::text[]) AS k(order_id, username)
            JOIN participants p ON p.order_id = k.order_id AND lower(p.username) = k.username
            JOIN orders o ON o.order_id = p.order_id
            LEFT JOIN LATERAL (SELECT user_id FROM tg_users WHERE lower(username) = k.username
                               ORDER BY last_seen DESC LIMIT 1) u ON TRUE""", order_ids, names)
        await conn.execute(
            """UPDATE participants p SET notified_at = NOW()
               FROM unnest($1::text[], $2::text[]) AS k(order_id, username)
               WHERE p.order_id = k.order_id AND lower(p.username) = k.username""", order_ids, names)
    sent = 0
    if not bot:
        return 0
    for r in rows:
        if not r["user_id"]:
            continue
        ok = await send_one(bot, r["user_id"], bought_text(r["order_id"], r["country"], r["amount"], r["paid"], r["line"]),
                            reply_markup=open_app_kb("📱 Мои разборы"))
        sent += 1 if ok else 0
        await asyncio.sleep(SEND_DELAY)
    return sent


# --- чтение канала ------------------------------------------------------------------------

def _fingerprint(post: dict) -> str:
    raw = json.dumps([post.get("text"), post.get("photos")], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


async def sync(actor: str = "auto", full: bool = False) -> dict:
    """Прочитать канал оплат и применить изменения: разборы, участники, оплаты, фото, уведомления."""
    from app.services.tg_payments import PAY_CHAT, fetch_channel, parse_post

    async with _lock:
        async with db.pool.acquire() as conn:
            last = await conn.fetchval("SELECT last_message_id FROM tg_sync_state WHERE chat = $1", PAY_CHAT) or 0
        stop_below = 0 if (full or not last) else max(0, last - LOOKBACK)
        posts = await fetch_channel(PAY_CHAT, stop_below=stop_below)
        changed = [p for p in posts if full or _seen.get(p["message_id"]) != _fingerprint(p)]
        result = {"read": len(posts), "changed": len(changed), "created": 0, "added": 0, "paid": 0, "notified": 0}
        if not changed:
            _status.update(last_run=datetime.now(timezone.utc), last_error=None)
            return result

        keys = set()
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                for p in changed:
                    info = parse_post(p["text"])
                    if not info:
                        continue
                    keys.add(norm_order(info["order_id"]))
                    await conn.execute(
                        """INSERT INTO tg_pay_posts (chat, message_id, order_id, country, order_number, admin_mark,
                               participants, posted_at, photos, text, updated_at)
                           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, NOW())
                           ON CONFLICT (chat, message_id) DO UPDATE SET order_id = EXCLUDED.order_id,
                               participants = EXCLUDED.participants, admin_mark = EXCLUDED.admin_mark,
                               photos = EXCLUDED.photos, text = EXCLUDED.text, updated_at = NOW()""",
                        PAY_CHAT, p["message_id"], info["order_id"], info["country"], info["number"], info["admin_mark"],
                        json.dumps(info["participants"], ensure_ascii=False), p["posted_at"],
                        json.dumps(p.get("photos") or []), (p["text"] or "")[:4000])
                newest = max([p["message_id"] for p in posts] + [last])
                await conn.execute(
                    """INSERT INTO tg_sync_state (chat, last_message_id, last_run_at, last_run_by) VALUES ($1, $2, NOW(), $3)
                       ON CONFLICT (chat) DO UPDATE SET last_message_id = GREATEST(tg_sync_state.last_message_id, EXCLUDED.last_message_id),
                           last_run_at = NOW(), last_run_by = EXCLUDED.last_run_by""", PAY_CHAT, newest, actor)

        applied = await apply(keys)
        result.update({k: applied[k] for k in ("created", "added", "paid")})
        fresh = [pair for pair in applied["new_pairs"] if pair[2]]
        result["notified"] = await notify_bought([(o, u) for o, u, _ in fresh])
        stale = [(o, u) for o, u, is_fresh in applied["new_pairs"] if not is_fresh]
        if stale:
            async with db.pool.acquire() as conn:
                await conn.execute(
                    """UPDATE participants p SET notified_at = NOW() FROM unnest($1::text[], $2::text[]) AS k(o, u)
                       WHERE p.order_id = k.o AND lower(p.username) = k.u""",
                    [s[0] for s in stale], [s[1] for s in stale])
        for p in changed:
            _seen[p["message_id"]] = _fingerprint(p)
        for p in posts:
            _seen.setdefault(p["message_id"], _fingerprint(p))
        _status.update(last_run=datetime.now(timezone.utc), last_error=None)
        for k in ("created", "added", "notified"):
            _status[k] += result[k]
        logger.info(f"Razbor sync by {actor}: {result}")
        return result


async def apply(keys: Iterable[str]) -> dict:
    """Разборы из постов канала → orders и participants. Только добавляем и отмечаем оплату (false → true)."""
    from app.services.tg_sync import _merged_pay
    keys = [k for k in keys if k]
    out = {"created": 0, "added": 0, "paid": 0, "new_pairs": []}
    if not keys:
        return out
    pay = await _merged_pay(0, only=keys)
    now = datetime.now(timezone.utc)
    async with db.pool.acquire() as conn:
        existing = {r["k"]: r["order_id"] for r in await conn.fetch(
            "SELECT order_id, regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') AS k FROM orders "
            "WHERE regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') = ANY($1)", list(pay))}
        for key, m in pay.items():
            async with conn.transaction():
                order_id = existing.get(key)
                if not order_id:
                    order_id = m["order_id"]
                    client = " ".join("@" + p["username"] for p in m["participants"])[:250]
                    created = await conn.fetchval(
                        """INSERT INTO orders (order_id, client_name, country, status, note) VALUES ($1, $2, $3, $4, '')
                           ON CONFLICT (order_id) DO NOTHING RETURNING 1""",
                        order_id, client, m["country"], LEGACY_STATUS)
                    out["created"] += 1 if created else 0
                posted = m.get("posted_at")
                is_fresh = bool(posted and now - posted < NOTIFY_WITHIN)
                added_names = []
                for p in m["participants"]:
                    amount = json.dumps(p.get("amount") or {}) if p.get("amount") else None
                    row = await conn.fetchrow(
                        """INSERT INTO participants (order_id, username, paid, qty, amount, line)
                           VALUES ($1, $2, $3, $4, $5::jsonb, $6)
                           ON CONFLICT (order_id, username) DO UPDATE SET
                               paid = participants.paid OR EXCLUDED.paid,
                               amount = COALESCE(EXCLUDED.amount, participants.amount),
                               line = COALESCE(EXCLUDED.line, participants.line),
                               updated_at = CASE WHEN participants.paid = FALSE AND EXCLUDED.paid THEN NOW()
                                                 ELSE participants.updated_at END
                           RETURNING (xmax = 0) AS inserted, paid""",
                        order_id, p["username"], bool(p.get("paid")), int(p.get("qty") or 1), amount, p.get("line"))
                    if row["inserted"]:
                        out["added"] += 1
                        added_names.append(p["username"])
                        out["new_pairs"].append((order_id, p["username"].lower(), is_fresh))
                if added_names and existing.get(key):
                    names = await conn.fetch("SELECT username FROM participants WHERE order_id = $1 ORDER BY username", order_id)
                    await conn.execute("UPDATE orders SET client_name = $1, updated_at = NOW() WHERE order_id = $2",
                                       " ".join("@" + r["username"] for r in names)[:250], order_id)
    return out


async def sync_loop():
    """Фоновый цикл: канал оплат каждые SYNC_EVERY секунд."""
    await asyncio.sleep(FIRST_SYNC_DELAY)
    while True:
        try:
            await sync("auto")
        except Exception as e:
            _status["last_error"] = str(e)[:300]
            logger.error(f"Razbor auto-sync failed: {e}")
        await asyncio.sleep(SYNC_EVERY)


def status() -> dict:
    return dict(_status)


# --- фото поста (для мини-аппа) ------------------------------------------------------------

async def post_photo(message_id: int, index: int = 0) -> Optional[bytes]:
    """Фото поста канала оплат. Ссылки CDN Telegram протухают — тогда берём свежие из поста."""
    from app.services import media
    from app.services.tg_payments import PAY_CHAT, _PHOTO_RE
    from app.services.tg_sync import _safe_photo_url

    key = f"pay:{message_id}:{index}"
    data = media.cache_get(key)
    if data is not None:
        return data
    async with db.pool.acquire() as conn:
        photos = await conn.fetchval("SELECT photos FROM tg_pay_posts WHERE chat = $1 AND message_id = $2",
                                     PAY_CHAT, message_id)
    photos = json.loads(photos) if isinstance(photos, str) else (photos or [])
    if index >= len(photos):
        return None
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SEABLUU-miniapp)"}
    async with httpx.AsyncClient(timeout=20, headers=headers, follow_redirects=True) as client:
        for attempt in range(2):
            url = photos[index] if index < len(photos) else None
            if _safe_photo_url(url):
                try:
                    r = await client.get(url)
                    if r.status_code == 200 and media.sniff(r.content) in media.BROWSER_IMAGES:
                        media.cache_put(key, r.content)
                        return r.content
                except httpx.HTTPError:
                    pass
            if attempt:
                break
            try:
                page = await client.get(f"https://t.me/{PAY_CHAT}/{message_id}", params={"embed": 1, "mode": "tme"})
            except httpx.HTTPError:
                return None
            fresh = _PHOTO_RE.findall(page.text)[:10]
            if not fresh or fresh == photos:
                return None
            photos = fresh
            async with db.pool.acquire() as conn:
                await conn.execute("UPDATE tg_pay_posts SET photos = $3 WHERE chat = $1 AND message_id = $2",
                                   PAY_CHAT, message_id, json.dumps(fresh))
    return None
