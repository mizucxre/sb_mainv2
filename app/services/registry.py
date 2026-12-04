"""Реестры отправки по Казахстану (для Казпочты).

Пост с оплатами за отправку:

    🍓 ОПЛАТА ЗА ОТПРАВКУ ПО КАЗАХСТАНУ

    @kirikamiss — ✅
    @krisstofer97 — 1700 тг
    @laimiinnii — 800 тг (отправлю письмом)
    @kauwuii (@skrepkalol / @shiwoniw) — 1700 тг
    @sseviyurom + @kuandyk_ov — 1500 тенге💚

    🍎 КОНСОЛИДАЦИЯ АЛМАТЫ:
    @bjenaverse — 300 тенге💚

Каждая строка с ником — одно отправление: ник (и его группа), сумма, отметка «оплачено»,
пометка в скобках. Тип: «письмом» или сумма до 1000 тг — письмо, иначе посылка (бандероль);
без суммы — посылка с пометкой «проверь». Блоки «консолидация …» и рубли в реестр не идут.
Адрес берётся из таблицы addresses по нику (у группы — первый, у кого он есть).

Реестр — строки (items) в JSONB: их правят в админке и выгружают в xlsx как в образце:
«посылки» и «ПИСЬМА», в строке ФИО · телефон · «г. Город, адрес» · индекс.
"""
import html
import io
import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import httpx

from app.database import db

logger = logging.getLogger(__name__)

KZ_TZ = timezone(timedelta(hours=5))
KINDS = ("parcel", "letter", "skip")
KIND_TITLES = {"parcel": "посылки", "letter": "ПИСЬМА"}
LETTER_MAX = 1000          # сумма меньше — письмо (650 / 680 / 800 тг)
MAX_ITEMS = 500
PAID_MARKS = ("✅", "✔", "☑", "💚")
IGNORED_USERS = {"seabluu_helper_bot", "sbadmins_bot", "seabluuanonbot", "sbbotmanager"}

_USER_RE = re.compile(r"@([A-Za-z0-9_]{4,32})")
_PAREN_RE = re.compile(r"\(([^()]*)\)")
_NUM_RE = re.compile(r"\d[\d\s]*\d|\d")
_FOOTER_RE = re.compile(r"^\s*(->|➡|-->|→)|оплата через|реквизит|дедлайн|в комментари|штраф|по вопросам|бот\s*:", re.I)
_SKIP_SECTION_RE = re.compile(r"консол|самовывоз|по\s+рф|в\s+рф|росси|🇷🇺", re.I)
_LETTER_RE = re.compile(r"письм", re.I)
_PARCEL_RE = re.compile(r"бандерол|посылк|коробк", re.I)


# --- разбор поста --------------------------------------------------------------

def _amount(rest: str) -> Optional[int]:
    """«1700 тг» → 1700; «1800 + 2000(доплата…)» → 3800; «4800 + 1000 = 5 800» → 5800."""
    src = _PAREN_RE.sub(" ", rest)
    if "=" in src:
        src = src.split("=")[-1]
    nums = [int(re.sub(r"\s", "", n)) for n in _NUM_RE.findall(src)]
    nums = [n for n in nums if n >= 50]
    if not nums:
        return None
    return nums[-1] if "=" in rest else sum(nums)


def _clean_header(line: str) -> str:
    return re.sub(r"^[^\wА-Яа-яЁё]+|[\s:]+$", "", line).strip()


def new_id() -> str:
    return secrets.token_hex(5)


def blank_item(kind: str = "parcel", **fields) -> dict:
    item = {"id": new_id(), "kind": kind, "username": "", "others": [], "full_name": "", "phone": "",
            "address": "", "postcode": "", "amount": None, "currency": "KZT", "paid": False, "note": "",
            "line": "", "addr_from": "", "check": False}
    item.update(fields)
    return item


def parse_post(text: str) -> List[dict]:
    """Строки реестра из текста поста (без адресов)."""
    items: List[dict] = []
    seen = set()
    skip_section = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        nicks = [n for n in _USER_RE.findall(line) if n.lower() not in IGNORED_USERS]
        if not nicks:
            if not _FOOTER_RE.search(line):  # заголовок блока
                skip_section = _clean_header(line) if _SKIP_SECTION_RE.search(line) else ""
            continue
        if _FOOTER_RE.search(line) and not re.search(r"\d|✅|✔|☑|💚", _USER_RE.sub("", line)):
            continue
        if re.search(r"[A-Za-zА-Яа-яЁё]", line[:line.index("@")]):
            continue  # «1. Ваш @username» — текст, а не строка оплаты
        main = nicks[0]
        if main.lower() in seen:
            continue
        others = []
        for n in nicks[1:]:
            if n.lower() != main.lower() and n.lower() not in {o.lower() for o in others}:
                others.append(n)
        seen.update(n.lower() for n in [main, *others])

        rest = _USER_RE.sub(" ", line)
        low = line.lower()
        currency = "RUB" if re.search(r"руб|₽", low) else "KZT"
        amount = _amount(rest)
        notes = [p.strip(" ,;") for p in _PAREN_RE.findall(line) if "@" not in p and p.strip(" ,;/")]
        item = blank_item(username=main, others=others, amount=amount, currency=currency,
                          paid=any(m in line for m in PAID_MARKS), note="; ".join(notes)[:300], line=line[:500])
        if skip_section or currency == "RUB":
            item["kind"] = "skip"
            item["note"] = "; ".join(filter(None, [skip_section or "оплата в рублях", item["note"]]))[:300]
        elif _LETTER_RE.search(low):
            item["kind"] = "letter"
        elif _PARCEL_RE.search(low):
            item["kind"] = "parcel"
        elif amount is not None:
            item["kind"] = "letter" if amount < LETTER_MAX else "parcel"
        else:
            item["kind"] = "parcel"
            item["check"] = True  # «✅» или «скажу позже» — тип не понять
        items.append(item)
        if len(items) >= MAX_ITEMS:
            break
    return items


# --- адреса -----------------------------------------------------------------------

_NO_CITY_PREFIX = re.compile(r"^(г\.|г\s|город|с\.|село|пос|п\.|аул|мкр)|обл|район|р-н", re.I)


def address_line(city: Optional[str], address: Optional[str]) -> str:
    """«Петропавловск», «К. Сатпаева 15» → «г. Петропавловск, К. Сатпаева 15»."""
    city = re.sub(r"\s+", " ", city or "").strip(" ,")
    address = re.sub(r"\s+", " ", address or "").strip(" ,")
    bare = re.sub(r"^(г\.|г\s|город)\s*", "", city, flags=re.I)
    addr_bare = re.sub(r"^(г\.|г\s|город)\s*", "", address, flags=re.I)
    if bare and addr_bare.lower().startswith(bare.lower()):
        city = ""  # город уже в начале адреса
        if not _NO_CITY_PREFIX.search(bare):
            address = "г. " + addr_bare
    elif city and not _NO_CITY_PREFIX.search(city):
        city = "г. " + city
    return ", ".join(p for p in (city, address) if p)


def address_fields(row) -> dict:
    return {"full_name": (row["full_name"] or "").strip(), "phone": (row["phone"] or "").strip(),
            "address": address_line(row["city"], row["address"]), "postcode": (row["postcode"] or "").strip()}


async def addresses_for(nicks: List[str]) -> Dict[str, dict]:
    """{ник в нижнем регистре: поля адреса} — свежий адрес, если их несколько."""
    names = sorted({n.lower().lstrip("@") for n in nicks if n})
    if not names:
        return {}
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT DISTINCT ON (lower(username)) lower(username) AS u, username, full_name, phone, city, address, postcode
               FROM addresses WHERE lower(username) = ANY($1::text[])
               ORDER BY lower(username), updated_at DESC NULLS LAST""", names)
    return {r["u"]: {**address_fields(r), "username": r["username"]} for r in rows}


def has_address(item: dict) -> bool:
    return bool((item.get("address") or "").strip() or (item.get("phone") or "").strip())


async def fill_addresses(items: List[dict], only_missing: bool = True) -> int:
    """Подставить адреса по нику (у группы — первый с адресом). Возвращает, скольким нашли."""
    nicks = [n for it in items for n in [it.get("username"), *(it.get("others") or [])] if n]
    found = await addresses_for(nicks)
    filled = 0
    for it in items:
        if only_missing and has_address(it):
            continue
        for n in [it.get("username"), *(it.get("others") or [])]:
            a = found.get((n or "").lower())
            if a:
                it.update({k: a[k] for k in ("full_name", "phone", "address", "postcode")})
                it["addr_from"] = a["username"] or n
                filled += 1
                break
    return filled


async def search_addresses(q: str, limit: int = 12) -> List[dict]:
    q = (q or "").strip().lstrip("@")
    if not q:
        return []
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT username, full_name, phone, city, address, postcode FROM addresses
               WHERE username ILIKE $1 OR full_name ILIKE $1 OR phone ILIKE $1
               ORDER BY (lower(username) = lower($2)) DESC, updated_at DESC NULLS LAST LIMIT $3""",
            f"%{q}%", q, limit)
    return [{**address_fields(r), "username": r["username"] or ""} for r in rows]


# --- пост по ссылке ---------------------------------------------------------------

_LINK_RE = re.compile(r"(?:https?://)?(?:t|telegram)\.me/(?:s/)?([A-Za-z0-9_]{4,32})/(\d{1,9})", re.I)
_PRIVATE_RE = re.compile(r"(?:t|telegram)\.me/c/\d+/\d+", re.I)


class PostError(Exception):
    pass


def is_link(source: str) -> bool:
    """Во вставленном — только ссылка (а не текст поста)."""
    source = (source or "").strip()
    return bool(re.fullmatch(r"\S+", source)) and bool(re.search(r"(?:t|telegram)\.me/", source, re.I))


def parse_link(url: str):
    m = _LINK_RE.search(url or "")
    if not m:
        if _PRIVATE_RE.search(url or ""):
            raise PostError("Это ссылка на закрытый канал — Telegram не отдаёт такие посты. Вставьте текст поста.")
        raise PostError("Не похоже на ссылку на пост: нужна вида t.me/канал/1234")
    return m.group(1), int(m.group(2))


def post_text_from_html(doc: str) -> Optional[str]:
    """Текст поста из веб-превью (именно свой текст, не цитата поста, на который он отвечает)."""
    m = re.search(r'class="tgme_widget_message_text js-message_text[^"]*"[^>]*>(.*?)</div>', doc, re.S)
    if not m:
        return None
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", m.group(1)))).strip()


async def fetch_post(url: str) -> dict:
    chat, message_id = parse_link(url)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SEABLUU-admin)"}
    try:
        async with httpx.AsyncClient(timeout=20, headers=headers, follow_redirects=True) as client:
            r = await client.get(f"https://t.me/{chat}/{message_id}", params={"embed": "1", "mode": "tme"})
    except httpx.HTTPError as e:
        logger.warning(f"Registry post fetch failed: {e}")
        raise PostError("Telegram не ответил — попробуйте ещё раз или вставьте текст поста")
    text = post_text_from_html(r.text) if r.status_code == 200 else None
    if not text:
        raise PostError("Не нашли текст поста — канал закрытый или пост удалён. Вставьте текст поста.")
    return {"chat": chat, "message_id": message_id, "url": f"https://t.me/{chat}/{message_id}", "text": text}


# --- строки реестра ---------------------------------------------------------------

def _s(v, n: int) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(v if v is not None else "")).strip()[:n]


def clean_items(raw) -> List[dict]:
    """Строки из редактора → в том виде, в каком храним (без лишних полей и с лимитами)."""
    if not isinstance(raw, list):
        raise ValueError("items должен быть списком")
    if len(raw) > MAX_ITEMS:
        raise ValueError(f"В реестре не больше {MAX_ITEMS} строк")
    out = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        kind = it.get("kind") if it.get("kind") in KINDS else "parcel"
        amount = it.get("amount")
        try:
            amount = int(amount) if amount not in (None, "") else None
        except (TypeError, ValueError):
            amount = None
        others = [_s(o, 40).lstrip("@") for o in (it.get("others") or []) if _s(o, 40)][:20]
        out.append({
            "id": _s(it.get("id"), 20) or new_id(), "kind": kind,
            "username": _s(it.get("username"), 40).lstrip("@"), "others": others,
            "full_name": _s(it.get("full_name"), 200), "phone": _s(it.get("phone"), 40),
            "address": _s(it.get("address"), 500), "postcode": _s(it.get("postcode"), 20),
            "amount": amount, "currency": "RUB" if it.get("currency") == "RUB" else "KZT",
            "paid": bool(it.get("paid")), "note": _s(it.get("note"), 300), "line": _s(it.get("line"), 500),
            "addr_from": _s(it.get("addr_from"), 40).lstrip("@"), "check": bool(it.get("check")),
        })
    return out


def counts(items: List[dict]) -> dict:
    c = {"parcel": 0, "letter": 0, "skip": 0, "no_address": 0, "check": 0}
    for it in items:
        c[it.get("kind", "parcel")] = c.get(it.get("kind", "parcel"), 0) + 1
        if it.get("kind") != "skip":
            if not has_address(it):
                c["no_address"] += 1
            if it.get("check"):
                c["check"] += 1
    return c


def default_title() -> str:
    return f"Реестр {datetime.now(KZ_TZ):%d.%m}"


# --- база -------------------------------------------------------------------------

def _row(r, with_items: bool = True) -> dict:
    items = r["items"]
    items = json.loads(items) if isinstance(items, str) else (items or [])
    d = {"id": r["id"], "title": r["title"], "source_url": r["source_url"], "created_by": r["created_by"],
         "updated_by": r["updated_by"], "created_at": r["created_at"], "updated_at": r["updated_at"],
         "counts": counts(items)}
    if with_items:
        d["items"] = items
        d["source_text"] = r["source_text"]
    return d


async def list_registries(limit: int = 100) -> List[dict]:
    async with db.pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM registries ORDER BY updated_at DESC LIMIT $1", limit)
    return [_row(r, with_items=False) for r in rows]


async def get(registry_id: int) -> Optional[dict]:
    async with db.pool.acquire() as conn:
        r = await conn.fetchrow("SELECT * FROM registries WHERE id = $1", registry_id)
    return _row(r) if r else None


async def create(title: str, items: List[dict], actor: str, source_url: str = None, source_text: str = None) -> dict:
    async with db.pool.acquire() as conn:
        r = await conn.fetchrow(
            """INSERT INTO registries (title, source_url, source_text, items, created_by, updated_by)
               VALUES ($1, $2, $3, $4::jsonb, $5, $5) RETURNING *""",
            title, source_url, source_text, json.dumps(items, ensure_ascii=False), actor)
    return _row(r)


class Conflict(Exception):
    def __init__(self, by: str):
        self.by = by


async def save(registry_id: int, title: str, items: List[dict], actor: str, base: Optional[str]) -> Optional[dict]:
    """Сохранить; base — updated_at, с которого правили (чтобы не затереть чужие правки)."""
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            cur = await conn.fetchrow("SELECT updated_at, updated_by FROM registries WHERE id = $1 FOR UPDATE", registry_id)
            if not cur:
                return None
            if base and cur["updated_at"].isoformat() != base and cur["updated_by"] != actor:
                raise Conflict(cur["updated_by"] or "другой админ")
            r = await conn.fetchrow(
                """UPDATE registries SET title = $2, items = $3::jsonb, updated_by = $4, updated_at = NOW()
                   WHERE id = $1 RETURNING *""",
                registry_id, title, json.dumps(items, ensure_ascii=False), actor)
    return _row(r)


async def delete(registry_id: int) -> bool:
    async with db.pool.acquire() as conn:
        res = await conn.execute("DELETE FROM registries WHERE id = $1", registry_id)
    return res.endswith(" 1")


# --- xlsx как в образце ---------------------------------------------------------

def build_xlsx(items: List[dict]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Лист1"
    for col, width in zip("ABCD", (34, 25.88, 70.13, 29.5)):
        ws.column_dimensions[col].width = width
    row = 1
    first = True
    for kind in ("parcel", "letter"):
        part = [it for it in items if it.get("kind") == kind]
        if not part:
            continue
        if not first:
            row += 3  # три пустые строки между разделами
        first = False
        ws.cell(row=row, column=1, value=KIND_TITLES[kind]).font = Font(bold=True, size=14)
        row += 1
        for it in part:
            name = it.get("full_name") or (f"@{it['username']}" if it.get("username") else "")
            if not has_address(it):
                ws.cell(row=row, column=1, value=name or "—")
            else:
                ws.cell(row=row, column=1, value=name)
                for col, key in ((2, "phone"), (3, "address"), (4, "postcode")):
                    c = ws.cell(row=row, column=col, value=it.get(key) or None)
                    c.number_format = "@"  # телефон и индекс — текстом (не теряем ведущий 0)
            row += 1
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
