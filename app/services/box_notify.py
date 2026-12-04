"""Уведомления клиентам по коробкам: счёт, напоминание, подтверждение/отклонение оплаты."""
import logging
from datetime import date, datetime
from typing import Dict, List, Optional

from app.config import PUBLIC_URL
from app.services.box_service import CURRENCY_SIGN, BoxService
from app.services.notify import SEND_DELAY, esc, get_bot, send_one, start_job

logger = logging.getLogger(__name__)

FALLBACK_BOT = "seabluu_helper_bot"
REMIND_COOLDOWN_HOURS = 12


def bot_username() -> str:
    bot = get_bot()
    try:
        return (bot.username if bot else None) or FALLBACK_BOT
    except Exception:
        return FALLBACK_BOT


def public_url(box: dict) -> str:
    base = (PUBLIC_URL or "https://seabluu.webtap.kz").rstrip("/")
    return f"{base}/box/{box['token']}"


def bot_link(box: dict) -> str:
    return f"https://t.me/{bot_username()}?start=box_{box['token']}"


def money(totals: Dict[str, int]) -> str:
    parts = [f"{v:,}".replace(",", " ") + f" {CURRENCY_SIGN.get(c, c)}" for c, v in totals.items() if v]
    return " + ".join(parts) or "0"


def proof_caption(box: dict, items: List[dict], username: str, source: str = "бот") -> str:
    """Подпись к чеку в канале-хранилище: по ней чек легко найти поиском по каналу."""
    totals: Dict[str, int] = {}
    for it in items:
        totals[it["currency"]] = totals.get(it["currency"], 0) + (it.get("amount") or 0)
    labels = sorted({i.get("order_label") or "без номера" for i in items})
    return (f"🧾 Чек · @{(username or '').lstrip('@').lower()} · {source}\n"
            f"📦 {box['title']}\n"
            f"Сумма: {money(totals)} · позиций: {len(items)}\n"
            f"Разборы: {', '.join(labels)[:300]}")


def fmt_deadline(value) -> Optional[str]:
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value.strftime("%d.%m.%Y")


def _lines(items: List[dict]) -> str:
    out = []
    for it in items:
        amount = f"{(it.get('amount') or 0):,}".replace(",", " ") + f" {CURRENCY_SIGN.get(it['currency'], '')}"
        mark = {"paid": "✅", "claimed": "🕐"}.get(it["status"], "▫️")
        label = esc(it.get("order_label") or "—")
        out.append(f"{mark} {label} · {esc(it.get('positions') or '')} — <b>{amount}</b>")
    return "\n".join(out)


def keyboard(box: dict, with_pay: bool = True):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    rows = []
    if with_pay:
        rows.append([InlineKeyboardButton("✅ Я оплатил — отправить чек", callback_data=f"boxpay:{box['id']}")])
    rows.append([InlineKeyboardButton("📋 Открыть таблицу коробки", url=public_url(box))])
    return InlineKeyboardMarkup(rows)


def invoice_text(box: dict, person: dict, reminder: bool = False) -> str:
    head = "⏰ <b>Напоминание об оплате доставки</b>" if reminder else "📦 <b>Коробка едет в Казахстан!</b>"
    parts = [head, "", f"<b>{esc(box['title'])}</b>", "", "Ваши позиции:", _lines(person["items"]), ""]
    if person["totals"]:
        parts.append(f"К оплате за доставку: <b>{money(person['totals'])}</b>")
    else:
        parts.append("Всё уже оплачено — спасибо! 💙")
    dl = fmt_deadline(box.get("deadline"))
    if dl and person["totals"]:
        parts.append(f"Оплатить до: <b>{dl}</b>")
    if box.get("payment_details") and person["totals"]:
        parts += ["", "<b>Реквизиты:</b>", esc(box["payment_details"])]
    if person["totals"]:
        parts += ["", "После оплаты нажмите «Я оплатил» и пришлите чек (скрин или PDF) — админ проверит и подтвердит."]
    return "\n".join(parts)


def status_text(box: dict, items: List[dict], status: str, reason: Optional[str] = None) -> str:
    total = {}
    for it in items:
        total[it["currency"]] = total.get(it["currency"], 0) + (it.get("amount") or 0)
    if status == "paid":
        return (f"✅ <b>Оплата подтверждена</b>\n\n{esc(box['title'])}\n{_lines(items)}\n\n"
                f"Сумма: <b>{money(total)}</b>. Спасибо! 💙")
    text = (f"⚠️ <b>Оплата не подтверждена</b>\n\n{esc(box['title'])}\n{_lines(items)}\n")
    if reason:
        text += f"\nПричина: {esc(reason)}\n"
    text += "\nПроверьте сумму и реквизиты и отправьте чек ещё раз кнопкой ниже. Если что-то не так — напишите админу."
    return text


# --- рассылки -----------------------------------------------------------------

async def send_box_notifications(box: dict, kind: str, usernames: Optional[List[str]], actor: str,
                                 force: bool = False) -> dict:
    """Счёт (invoice) или напоминание (reminder). Защита от повторов:
    счёт одному человеку уходит один раз, напоминание — не чаще раза в 12 часов (если не force)."""
    people = await BoxService.recipients(box["id"], kind)
    if usernames is not None:
        wanted = {u.lower().lstrip("@") for u in usernames}
        people = [p for p in people if p["username"] in wanted]

    def skip_reason(p):
        if not p["user_id"]:
            return "нет связи с ботом"
        if kind == "reminder" and not p["totals"]:
            return "уже оплачено"
        if p["last_sent"] and not force:
            if kind == "invoice":
                return "счёт уже отправлен"
            age = (datetime.now(p["last_sent"].tzinfo) - p["last_sent"]).total_seconds() / 3600
            if age < REMIND_COOLDOWN_HOURS:
                return f"напоминали {int(age)} ч назад"
        return None

    targets = [p for p in people if not skip_reason(p)]

    async def worker(job):
        import asyncio
        bot = get_bot()
        for p in targets:
            ok, error = False, None
            if not bot:
                error = "бот не запущен"
            else:
                ok = await send_one(bot, p["user_id"], invoice_text(box, p, reminder=kind == "reminder"),
                                    reply_markup=keyboard(box, with_pay=bool(p["totals"])))
                error = None if ok else "не доставлено (бот заблокирован или чат недоступен)"
            await BoxService.record_notification(box["id"], p["username"], kind, p["user_id"], ok, error, actor)
            job["sent" if ok else "failed"] += 1
            job["log"].append({"username": p["username"], "ok": ok, "error": error})
            await asyncio.sleep(SEND_DELAY)

    job = start_job(f"box_{kind}", actor, len(targets), worker)
    job["skipped"] = [{"username": p["username"], "reason": skip_reason(p)} for p in people if skip_reason(p)]
    return job


async def notify_status(box: dict, items: List[dict], status: str, reason: Optional[str], actor: str):
    """Сообщить клиентам о подтверждении/отклонении (сгруппировав строки по человеку)."""
    bot = get_bot()
    if not bot or not items:
        return
    by_user: Dict[str, List[dict]] = {}
    for it in items:
        if it.get("username"):
            by_user.setdefault(it["username"], []).append(it)
    recipients = {p["username"]: p["user_id"] for p in await BoxService.recipients(box["id"], "invoice")}
    for username, its in by_user.items():
        user_id = next((i["user_id"] for i in its if i.get("user_id")), None) or recipients.get(username)
        if not user_id:
            continue
        ok = await send_one(bot, user_id, status_text(box, its, status, reason),
                            reply_markup=keyboard(box, with_pay=status != "paid"))
        await BoxService.record_notification(box["id"], username, f"status_{status}", user_id, ok, None, actor)
