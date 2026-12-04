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


_PHOTO_HOSTS = (".telesco.pe", ".telegram.org", ".t.me")


def _safe_photo_url(url: Optional[str]) -> bool:
    """Качаем только с CDN Telegram — ссылка лежит в базе, не даём ходить куда попало."""
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host.endswith(h) or host == h.lstrip(".") for h in _PHOTO_HOSTS)


async def fetch_post_photo(message_id: int, url: Optional[str], chat: str = CHAT) -> Optional[bytes]:
    """Фото статусного поста. Ссылки CDN Telegram со временем протухают — тогда берём свежую из поста."""
    from app.services.media import BROWSER_IMAGES, sniff
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SEABLUU-admin-sync)"}
    async with httpx.AsyncClient(timeout=20, headers=headers, follow_redirects=True) as client:
        for attempt in range(2):
            if _safe_photo_url(url):
                try:
                    r = await client.get(url)
                    if r.status_code == 200 and sniff(r.content) in BROWSER_IMAGES:
                        return r.content
                except httpx.HTTPError:
                    pass
            if attempt:
                break
            try:
                post = await _fetch(client, chat, message_id)
            except RuntimeError:
                return None
            fresh = post and post.get("photo_url")
            if not fresh or fresh == url:
                return None
            url = fresh
            async with db.pool.acquire() as conn:
                await conn.execute("UPDATE tg_status_posts SET photo_url = $3 WHERE chat = $1 AND message_id = $2",
                                   chat, message_id, fresh)
    return None


async def sync_status_group(job: dict, actor: str, chat: str = CHAT, rescan: int = 0):
    """Прочитать новые сообщения группы статусов. job — словарь прогресса (см. notify.start_job)."""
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

        job.setdefault("total", 0)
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
            job["status_posts"] = found
            mid += len(batch)

    async with db.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO tg_sync_state (chat, last_message_id, last_run_at, last_run_by) VALUES ($1, $2, NOW(), $3)
               ON CONFLICT (chat) DO UPDATE SET last_message_id = GREATEST(tg_sync_state.last_message_id, EXCLUDED.last_message_id),
                   last_run_at = NOW(), last_run_by = EXCLUDED.last_run_by""",
            chat, newest, actor)
    job["status_posts"] = found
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


async def status_diff(chat: str = CHAT, days: int = 90) -> Dict[str, List[dict]]:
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


# =============================================================================
# Канал оплат t.me/seabluupay — разборы с участниками
# =============================================================================

PAY_LOOKBACK = 300  # каждый раз перечитываем последние N постов: в них ставят ✔️ об оплате


async def sync_payments(job: dict, actor: str, full: bool = False):
    import json
    from app.services.tg_payments import PAY_CHAT, fetch_channel, parse_post as parse_pay

    async with db.pool.acquire() as conn:
        last = await conn.fetchval("SELECT last_message_id FROM tg_sync_state WHERE chat = $1", PAY_CHAT) or 0
    stop_below = 0 if (full or not last) else max(0, last - PAY_LOOKBACK)
    posts = await fetch_channel(PAY_CHAT, stop_below=stop_below)
    parsed = 0
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            for p in posts:
                info = parse_pay(p["text"])
                if not info:
                    continue
                parsed += 1
                await conn.execute(
                    """INSERT INTO tg_pay_posts (chat, message_id, order_id, country, order_number, admin_mark,
                           participants, posted_at, updated_at)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW())
                       ON CONFLICT (chat, message_id) DO UPDATE SET order_id = EXCLUDED.order_id,
                           participants = EXCLUDED.participants, admin_mark = EXCLUDED.admin_mark, updated_at = NOW()""",
                    PAY_CHAT, p["message_id"], info["order_id"], info["country"], info["number"],
                    info["admin_mark"], json.dumps(info["participants"], ensure_ascii=False), p["posted_at"])
            newest = max([p["message_id"] for p in posts] + [last])
            await conn.execute(
                """INSERT INTO tg_sync_state (chat, last_message_id, last_run_at, last_run_by) VALUES ($1, $2, NOW(), $3)
                   ON CONFLICT (chat) DO UPDATE SET last_message_id = GREATEST(tg_sync_state.last_message_id, EXCLUDED.last_message_id),
                       last_run_at = NOW(), last_run_by = EXCLUDED.last_run_by""", PAY_CHAT, newest, actor)
    job["total"] = job.get("total", 0) + len(posts)
    job["pay_posts"] = parsed
    logger.info(f"TG payments sync: {len(posts)} posts read, {parsed} razbor posts")


async def run_sync(job: dict, actor: str, rescan: int = 0):
    """Канал оплат (разборы + участники) и группа статусов."""
    job["stage"] = "канал оплат"
    await sync_payments(job, actor, full=rescan > 0)
    job["stage"] = "группа статусов"
    await sync_status_group(job, actor, rescan=rescan)
    job["found"] = job.get("pay_posts", 0) + job.get("status_posts", 0)


def _norm(order_id: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (order_id or "").upper())


async def _merged_pay(days: int, only: Optional[List[str]] = None) -> Dict[str, dict]:
    """Посты одного разбора объединяем: по каждому нику берём данные из самого свежего поста."""
    import json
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


async def diff(days: int = 90) -> Dict[str, List[dict]]:
    pay = await _merged_pay(days)
    statuses = await status_diff(days=days)
    async with db.pool.acquire() as conn:
        status_rows = await conn.fetch(
            """SELECT DISTINCT ON (order_number) order_number, status_text, mapped_status, country
               FROM tg_status_posts ORDER BY order_number, message_id DESC""")
        orders = await conn.fetch(
            "SELECT order_id, status, country, regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') AS k FROM orders "
            "WHERE regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') = ANY($1)", list(pay))
        existing_ids = [o["order_id"] for o in orders]
        parts = await conn.fetch(
            "SELECT order_id, lower(username) AS username, paid FROM participants WHERE order_id = ANY($1)", existing_ids)
    st_map = {r["order_number"]: dict(r) for r in status_rows}
    by_key = {o["k"]: dict(o) for o in orders}
    have: Dict[str, Dict[str, bool]] = {}
    for p in parts:
        have.setdefault(p["order_id"], {})[p["username"]] = p["paid"]

    missing, people = [], []
    for key, m in pay.items():
        order = by_key.get(key)
        st = st_map.get(m["number"])
        if st and (not st["country"] or st["country"] == m["country"]):
            m["status"], m["status_text"] = st["mapped_status"] or STATUSES[0], st["status_text"]
        else:
            m["status"], m["status_text"] = STATUSES[0], None
        if not order:
            missing.append(m)
            continue
        current = have.get(order["order_id"], {})
        add = [p for p in m["participants"] if p["username"] not in current]
        paid = [p["username"] for p in m["participants"] if p["paid"] and current.get(p["username"]) is False]
        if add or paid:
            people.append({**m, "order": order, "add": add, "paid": paid})

    def fresh(x):
        return x.get("message_id") or 0  # свежие посты сверху (номера бывают с опечатками)
    missing.sort(key=fresh, reverse=True)
    people.sort(key=fresh, reverse=True)
    return {"missing": missing, "people": people, "changed": statuses["changed"]}


async def create_orders(order_keys: List[str], status_by_key: Dict[str, str], actor: str, notify: bool = False) -> dict:
    """Создать разборы из канала оплат вместе с участниками (qty, оплачено)."""
    from app.models import Order
    from app.services.order_service import OrderService
    keys = [_norm(k) for k in order_keys]
    pay = await _merged_pay(0, only=keys)
    created, skipped = [], []
    for key in keys:
        m = pay.get(key)
        if not m:
            skipped.append({"order_id": key, "reason": "нет в канале"})
            continue
        if await OrderService.get_order(m["order_id"]):
            skipped.append({"order_id": m["order_id"], "reason": "уже есть"})
            continue
        status = status_by_key.get(key) if status_by_key.get(key) in STATUSES else STATUSES[0]
        client = " ".join("@" + p["username"] for p in m["participants"])[:250]
        order = Order(order_id=m["order_id"], client_name=client, country=m["country"], status=status, note="")
        if not await OrderService.add_order(order):
            skipped.append({"order_id": m["order_id"], "reason": "ошибка базы"})
            continue
        await _upsert_participants(m["order_id"], m["participants"], add_only=True, touch_client=False)
        created.append(m["order_id"])
        if notify and m["participants"]:
            from app.services.notify import notify_order_created, run_in_background
            run_in_background(notify_order_created(order, [p["username"] for p in m["participants"]]))
    logger.info(f"TG import by {actor}: created {len(created)}, skipped {len(skipped)}")
    return {"created": created, "skipped": skipped}


async def apply_people(order_ids: List[str], actor: str) -> dict:
    """Добавить новых участников и проставить «оплачено» по отметкам из канала (только false → true)."""
    keys = [_norm(o) for o in order_ids]
    pay = await _merged_pay(0, only=keys)
    added = paid = 0
    for key, m in pay.items():
        async with db.pool.acquire() as conn:
            order_id = await conn.fetchval(
                "SELECT order_id FROM orders WHERE regexp_replace(upper(order_id), '[^A-Z0-9]', '', 'g') = $1", key)
        if not order_id:
            continue
        a, p = await _upsert_participants(order_id, m["participants"], add_only=False)
        added += a
        paid += p
    logger.info(f"TG people apply by {actor}: +{added} participants, {paid} marked paid")
    return {"added": added, "paid": paid}


async def _upsert_participants(order_id: str, participants: List[dict], add_only: bool, touch_client: bool = True):
    added = paid = 0
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            for p in participants:
                res = await conn.execute(
                    """INSERT INTO participants (order_id, username, paid, qty) VALUES ($1, $2, $3, $4)
                       ON CONFLICT (order_id, username) DO NOTHING""",
                    order_id, p["username"], bool(p.get("paid")), int(p.get("qty") or 1))
                if res.endswith(" 1"):
                    added += 1
                elif not add_only and p.get("paid"):
                    upd = await conn.execute(
                        "UPDATE participants SET paid = TRUE, updated_at = NOW() "
                        "WHERE order_id = $1 AND username = $2 AND paid = FALSE", order_id, p["username"])
                    paid += 1 if upd.endswith(" 1") else 0
            if added and touch_client:
                # дописываем новых участников в поле «Клиенты», чтобы карточка заказа была полной
                names = await conn.fetch("SELECT username FROM participants WHERE order_id = $1 ORDER BY username", order_id)
                await conn.execute("UPDATE orders SET client_name = $1, updated_at = NOW() WHERE order_id = $2",
                                   " ".join("@" + r["username"] for r in names)[:250], order_id)
    return added, paid
