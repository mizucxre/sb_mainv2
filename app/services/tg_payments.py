"""Разборы из канала оплат t.me/seabluupay.

Пост канала:

    ❄️ | PAYMENT SEABLUU
    #CN #2587 🇨🇳

    @aisailu -  3 060 тг ✔️
    1. @loeynad 2040 + 1000 = 3 040 тенге
    3@kiwi_kiwi17 ☑️

    💳 Оплата для 🇰🇿: …

Отсюда: заказ CN-2587, значок админа, участники (ник встречается N раз → N позиций),
сумма к оплате и отметка «оплачено» (✔️ ✅ ☑️). Канал публичный — читаем веб-превью
t.me/s/<канал>?before=<id> постранично.
"""
import html
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

PAY_CHAT = "seabluupay"
PAID_MARKS = ("✔", "✅", "☑")
IGNORED_USERS = {"seabluu_helper_bot", "sbadmins_bot", "seabluuanonbot"}

_HEAD_RE = re.compile(r"#(CN|KR|JP|US)\b[^\n]*?#\s?(\d{1,5})", re.IGNORECASE)
_HEAD_RE2 = re.compile(r"#\s?(\d{1,5})[^\n]*?#(CN|KR|JP|US)\b", re.IGNORECASE)
_FLAG = {"🇨🇳": "CN", "🇰🇷": "KR", "🇯🇵": "JP", "🇺🇸": "US"}
_USER_RE = re.compile(r"@([A-Za-z0-9_]{4,32})")
_STOP_RE = re.compile(r"(💳|оплата для|дедлайн|правила оплаты|реквизит)", re.IGNORECASE)
_MARK_RE = re.compile(r"^\s*(\S{1,3})\s*\|\s*PAYMENT", re.IGNORECASE)


def _amount(line: str) -> Optional[dict]:
    """«4800 + 1000 = 5 800 тенге» → 5800 KZT; «3 060 тг» → 3060; «618 руб» → RUB."""
    low = line.lower()
    currency = "RUB" if re.search(r"руб|₽|rub", low) else "KZT"
    tail = low.split("=")[-1] if "=" in low else low
    tail = _USER_RE.sub("", tail)
    nums = re.findall(r"\d[\d\s]*\d|\d", tail)
    nums = [int(re.sub(r"\s", "", n)) for n in nums]
    nums = [n for n in nums if n >= 50]  # отсекаем номера позиций «1.», «3@»
    if not nums:
        return None
    return {"value": nums[-1], "currency": currency}


_NUMBERING = re.compile(r"^\s*[-–—•·]?\s*\d{0,2}\s*[.)]?\s*(?=@)")


def _client_line(line: str) -> str:
    """«1. @nick (плюш - 1) - 30 000 тенге ✔️» → «(плюш - 1) - 30 000 тенге»."""
    text = _NUMBERING.sub("", line)          # номер пункта «1.», «3@», «- @» перед ником
    text = _USER_RE.sub("", text)
    for m in PAID_MARKS:
        text = text.replace(m, "")
    text = text.replace("️", "").replace("\xa0", " ")
    text = text.strip(" \t-–—:")
    return re.sub(r"\s{2,}", " ", text)[:200]


def parse_post(text: str) -> Optional[dict]:
    text = text or ""
    if "payment" not in text.lower():
        return None
    head = _HEAD_RE.search(text)
    if head:
        country, number = head.group(1).upper(), head.group(2)
    else:
        head = _HEAD_RE2.search(text)
        if not head:
            return None
        number, country = head.group(1), head.group(2).upper()
    mark = _MARK_RE.search(text)

    people: Dict[str, dict] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _STOP_RE.search(line):
            break
        users = _USER_RE.findall(line)
        if not users:
            continue
        paid = any(m in line for m in PAID_MARKS)
        amount = _amount(line)
        for u in users:
            name = u.lower()
            if name in IGNORED_USERS:
                continue
            p = people.setdefault(name, {"username": name, "qty": 0, "paid_lines": 0, "amounts": [], "lines": []})
            p["qty"] += 1
            desc = _client_line(line)
            if desc and len(users) == 1 and desc not in p["lines"]:
                p["lines"].append(desc)
            p["paid_lines"] += 1 if paid else 0
            if amount and len(users) == 1:
                p["amounts"].append(amount)
    participants = []
    for p in people.values():
        totals: Dict[str, int] = {}
        for a in p["amounts"]:
            totals[a["currency"]] = totals.get(a["currency"], 0) + a["value"]
        participants.append({
            "username": p["username"], "qty": p["qty"],
            "paid": p["paid_lines"] == p["qty"],
            "amount": totals,
            "line": "; ".join(p["lines"])[:300] or None,
        })
    return {
        "order_id": f"{country}-{number}",
        "country": country,
        "number": number,
        "admin_mark": (mark.group(1) if mark else None),
        "participants": participants,
    }


# --- чтение канала ------------------------------------------------------------

_POST_SPLIT = re.compile(r'(?=<div class="tgme_widget_message_wrap)')
_PHOTO_RE = re.compile(r"tgme_widget_message_photo_wrap[^>]*background-image:url\('([^']+)'\)")


def _posts_from_page(doc: str) -> List[dict]:
    out = []
    for block in _POST_SPLIT.split(doc)[1:]:
        pid = re.search(r'data-post="[^/]+/(\d+)"', block)
        if not pid:
            continue
        m = re.search(r'class="tgme_widget_message_text js-message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)  # свой текст, не цитата ответа
        text = ""
        if m:
            text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", m.group(1)))).strip()
        d = re.search(r'datetime="([^"]+)"', block)
        out.append({"message_id": int(pid.group(1)), "text": text,
                    "posted_at": datetime.fromisoformat(d.group(1)) if d else None,
                    "photos": _PHOTO_RE.findall(block)[:10]})
    return out


async def fetch_channel(chat: str = PAY_CHAT, stop_below: int = 0, max_pages: int = 80) -> List[dict]:
    """Посты канала от новых к старым, пока не дойдём до stop_below (или до начала)."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; SEABLUU-admin-sync)"}
    posts: Dict[int, dict] = {}
    before = None
    async with httpx.AsyncClient(timeout=25, headers=headers, follow_redirects=True) as client:
        for _ in range(max_pages):
            r = await client.get(f"https://t.me/s/{chat}", params={"before": before} if before else None)
            if r.status_code != 200:
                raise RuntimeError(f"t.me ответил {r.status_code}")
            page = _posts_from_page(r.text)
            if not page:
                break
            for p in page:
                posts[p["message_id"]] = p
            oldest = min(p["message_id"] for p in page)
            if oldest <= max(stop_below, 1) or oldest == before:
                break
            before = oldest
    return sorted(posts.values(), key=lambda p: p["message_id"])
