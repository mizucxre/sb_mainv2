"""Синхронизация разборов со статусами из публичной Telegram-группы.

Админы публикуют в группе посты вида:

    — #2563 🦑
    статус: на новом кит адресе

Веб-превью у группы закрыто, но отдельные сообщения открываются как embed
(https://t.me/<chat>/<id>?embed=1). Читаем новые сообщения подряд, разбираем статусные
посты и сохраняем в tg_status_posts. Дальше админ в админке видит разборы, которых нет
в базе, и разборы с более свежим статусом, и сам решает, что создать/обновить.
"""
import asyncio
import html
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional

import httpx

from app.config import STATUSES
from app.database import db

logger = logging.getLogger(__name__)

CHAT = "seabluuveryimportant"
FIRST_SCAN = 3000          # при самом первом запуске — сколько последних сообщений просмотреть
MISS_LIMIT = 60            # столько подряд «пустых» id — считаем, что дошли до конца
CONCURRENCY = 6

_HEAD_RE = re.compile(r"^\s*[—–\-]\s*#\s?(\d{3,5})\s*(.*)$")
_STATUS_RE = re.compile(r"статус\s*[:\-–—]\s*(.+)", re.IGNORECASE)
_TEXT_RE = re.compile(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_DATE_RE = re.compile(r'datetime="([^"]+)"')
_PHOTO_RE = re.compile(r"tgme_widget_message_photo_wrap[^>]*background-image:url\('([^']+)'\)")


def _status(name_part: str) -> Optional[str]:
    """Найти статус из config.STATUSES по куску текста."""
    for s in STATUSES:
        if name_part in s:
            return s
    return None


def map_status(text: str):
    """Текст статуса из группы → (страна, статус из списка админки)."""
    t = (text or "").lower()
    country = "KR" if "кор" in t else ("CN" if "кит" in t else None)
    mapped = None
    if "выкуп" in t:
        mapped = _status("выкуплен")
    elif "адрес" in t and country:
        mapped = _status("приехал на адрес (Корея)" if country == "KR" else "приехал на адрес (Китай)")
    elif "отправ" in t and "казахстан" in t:
        mapped = _status("отправлен на адрес в Казахстан")
    elif "казахстан" in t and ("приех" in t or "прибыл" in t):
        mapped = _status("приехал админу в Казахстан")
    return country, mapped


def parse_post(text: str) -> Optional[dict]:
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    if not lines:
        return None
    head = _HEAD_RE.match(lines[0])
    if not head:
        return None  # вопросы клиентов «можно узнать статус #2043» сюда не попадают
    status_line = next((m.group(1).strip() for l in lines[1:] for m in [_STATUS_RE.search(l)] if m), None)
    if not status_line:
        return None
    country, mapped = map_status(status_line)
    return {
        "order_number": head.group(1),
        "admin_mark": head.group(2).strip()[:20] or None,
        "status_text": status_line[:200],
        "country": country,
        "mapped_status": mapped,
    }


async def _fetch(client: httpx.AsyncClient, chat: str, mid: int) -> Optional[dict]:
    """None — сообщения нет (удалено/служебное). dict — сообщение (возможно, не статусное)."""
    for attempt in range(3):
        try:
            r = await client.get(f"https://t.me/{chat}/{mid}", params={"embed": 1, "mode": "tme"})
            break
        except httpx.HTTPError:
            await asyncio.sleep(1 + attempt)
    else:
        raise RuntimeError(f"t.me недоступен (сообщение {mid})")
    page = r.text
    if r.status_code != 200 or "tgme_widget_message_error" in page or "tgme_widget_message_text" not in page and "tgme_widget_message_photo" not in page:
        return None
    m = _TEXT_RE.search(page)
    text = ""
    if m:
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", m.group(1)))).strip()
    d = _DATE_RE.search(page)
    photo = _PHOTO_RE.search(page)
    return {
        "message_id": mid, "text": text,
        "posted_at": datetime.fromisoformat(d.group(1)) if d else None,
        "photo_url": photo.group(1) if photo else None,
    }


async def run_sync(job: dict, actor: str, chat: str = CHAT, rescan: int = 0):
    """Прочитать новые сообщения группы. job — словарь прогресса (см. notify.start_job)."""
    async with db.pool.acquire() as conn:
        last = await conn.fetchval("SELECT last_message_id FROM tg_sync_state WHERE chat = $1", chat) or 0

    headers = {"User-Agent": "Mozilla/5.0 (compatible; SEABLUU-admin-sync)"}
    async with httpx.AsyncClient(timeout=20, headers=headers, follow_redirects=True) as client:
        if not last:
            # первый запуск: ищем конец ленты (у части id сообщений нет — проверяем окно вокруг точки)
            lo, hi = 0, 0
            point = 128
            while point <= 4_000_000:
                if await _probe(client, chat, point):
                    lo = point
                elif lo:
                    hi = point
                    break
                point *= 2
            hi = hi or point
            while hi - lo > 8:
                mid = (lo + hi) // 2
                if await _probe(client, chat, mid):
                    lo = mid
                else:
                    hi = mid
            start = max(1, lo - FIRST_SCAN)
        else:
            start = max(1, last + 1 - rescan)

        job["total"] = 0
        mid, misses, found, newest = start, 0, 0, last
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(i):
            async with sem:
                return await _fetch(client, chat, i)

        while misses < MISS_LIMIT:
            batch = list(range(mid, mid + CONCURRENCY * 4))
            results = await asyncio.gather(*(one(i) for i in batch))
            rows = []
            for i, res in zip(batch, results):
                job["total"] += 1
                if res is None:
                    misses += 1
                    continue
                misses = 0
                newest = max(newest, i)
                parsed = parse_post(res["text"])
                if parsed:
                    rows.append({**res, **parsed})
            if rows:
                async with db.pool.acquire() as conn:
                    for p in rows:
                        await conn.execute(
                            """INSERT INTO tg_status_posts (chat, message_id, order_number, admin_mark, status_text,
                                   country, mapped_status, photo_url, posted_at)
                               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                               ON CONFLICT (chat, message_id) DO UPDATE SET status_text = EXCLUDED.status_text,
                                   mapped_status = EXCLUDED.mapped_status, country = EXCLUDED.country,
                                   photo_url = EXCLUDED.photo_url""",
                            chat, p["message_id"], p["order_number"], p["admin_mark"], p["status_text"],
                            p["country"], p["mapped_status"], p["photo_url"], p["posted_at"])
                found += len(rows)
            job["sent"] = found  # для полосы прогресса: найдено статусных постов
            mid += len(batch)

    async with db.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO tg_sync_state (chat, last_message_id, last_run_at, last_run_by) VALUES ($1, $2, NOW(), $3)
               ON CONFLICT (chat) DO UPDATE SET last_message_id = GREATEST(tg_sync_state.last_message_id, EXCLUDED.last_message_id),
                   last_run_at = NOW(), last_run_by = EXCLUDED.last_run_by""",
            chat, newest, actor)
    job["found"] = found
    job["last_message_id"] = newest
    logger.info(f"TG sync {chat}: scanned {job['total']} ids, {found} status posts, last id {newest}")


async def _probe(client, chat, mid) -> bool:
    # удалённые сообщения встречаются часто — смотрим небольшое окно
    for k in range(0, 30, 5):
        if await _fetch(client, chat, mid + k):
            return True
    return False


async def state(chat: str = CHAT) -> dict:
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM tg_sync_state WHERE chat = $1", chat)
        posts = await conn.fetchval("SELECT COUNT(*) FROM tg_status_posts WHERE chat = $1", chat)
    return {"chat": chat, "posts": posts, **(dict(row) if row else {"last_message_id": 0})}


async def diff(chat: str = CHAT, days: int = 90) -> Dict[str, List[dict]]:
    """Последний статус каждого разбора из группы против того, что есть в админке.
    days — показывать разборы, чей последний пост не старше N дней (0 — все)."""
    async with db.pool.acquire() as conn:
        latest = await conn.fetch(
            """SELECT * FROM (
                   SELECT DISTINCT ON (order_number) order_number, message_id, admin_mark, status_text, country,
                          mapped_status, photo_url, posted_at
                   FROM tg_status_posts WHERE chat = $1
                   ORDER BY order_number, message_id DESC
               ) t WHERE $2 = 0 OR posted_at > NOW() - make_interval(days => $2)""", chat, days)
        numbers = [r["order_number"] for r in latest]
        orders = await conn.fetch(
            """SELECT order_id, status, country, client_name, updated_at,
                      substring(order_id from '(\\d+)\\s*$') AS num
               FROM orders WHERE substring(order_id from '(\\d+)\\s*$') = ANY($1)""", numbers)
    by_num: Dict[str, List[dict]] = {}
    for o in orders:
        by_num.setdefault(o["num"], []).append(dict(o))

    missing, changed = [], []
    for r in latest:
        post = dict(r)
        post["link"] = f"https://t.me/{chat}/{r['message_id']}"
        candidates = by_num.get(r["order_number"], [])
        if r["country"]:
            same = [o for o in candidates if (o["country"] or "").upper() == r["country"]]
            candidates = same or candidates
        if not candidates:
            post["suggested_id"] = f"{r['country']}-{r['order_number']}" if r["country"] else None
            missing.append(post)
            continue
        order = candidates[0]
        post["order"] = order
        if r["mapped_status"] and r["mapped_status"] != order["status"]:
            # не откатываем назад: статус из группы должен быть дальше по пути
            try:
                newer = STATUSES.index(r["mapped_status"]) > STATUSES.index(order["status"])
            except ValueError:
                newer = True
            if newer:
                changed.append(post)
    missing.sort(key=lambda p: int(p["order_number"]), reverse=True)
    changed.sort(key=lambda p: int(p["order_number"]), reverse=True)
    return {"missing": missing, "changed": changed}
