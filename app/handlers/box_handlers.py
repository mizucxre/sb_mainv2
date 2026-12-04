"""Коробки в основном боте: счёт клиента, «Я оплатил» + чек (фото/PDF), «Мои коробки»."""
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from app.services import media
from app.services.box_notify import invoice_text, keyboard, money, proof_caption, public_url
from app.services.box_service import BoxService, norm_username
from app.services.notify import run_in_background
from app.utils.keyboards import BACK_KB, MAIN_KB

logger = logging.getLogger(__name__)

MAX_PROOF_BYTES = 20 * 1024 * 1024
OK_MIME = ("application/pdf", "image/")


def _person(items):
    totals = {}
    for it in items:
        if it["status"] != "paid":
            totals[it["currency"]] = totals.get(it["currency"], 0) + (it.get("amount") or 0)
    return {"items": items, "totals": totals}


async def _reply(update: Update, text: str, **kw):
    msg = update.message or update.callback_query.message
    return await msg.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, **kw)


async def show_box(update: Update, context: ContextTypes.DEFAULT_TYPE, box: dict):
    user = update.effective_user
    if not user.username:
        await _reply(update,
                     "У вас в Telegram не указан @username, поэтому я не могу найти ваши позиции 🙈\n"
                     "Добавьте username в настройках Telegram или напишите админу.",
                     reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📋 Таблица коробки", url=public_url(box))]]))
        return
    items = await BoxService.user_items(box["id"], user.username)
    if not items:
        await _reply(update,
                     f"В коробке «{box['title']}» нет позиций для @{user.username}.\n"
                     "Проверьте таблицу — если вы там под другим ником, напишите админу.",
                     reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📋 Таблица коробки", url=public_url(box))]]))
        return
    person = _person(items)
    can_pay = box["status"] == "published" and any(i["status"] == "unpaid" for i in items)
    text = invoice_text(box, person)
    if any(i["status"] == "claimed" for i in items):
        text += "\n\n🕐 Чек по части позиций уже на проверке — админ подтвердит, и я напишу."
    if box["status"] == "closed":
        text += "\n\nСбор по этой коробке закрыт. Вопросы — админу."
    await _reply(update, text, reply_markup=keyboard(box, with_pay=can_pay))


async def box_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Глубокая ссылка t.me/<bot>?start=box_<token> со страницы коробки."""
    token = (context.args[0] if context.args else "").removeprefix("box_")
    box = await BoxService.get_by_token(token) if token else None
    if not box or box["status"] == "draft":
        await update.message.reply_text("Коробка не найдена — возможно, ссылка устарела.", reply_markup=MAIN_KB)
        return
    await show_box(update, context, box)


async def my_boxes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user.username:
        await update.message.reply_text("Чтобы найти ваши коробки, укажите @username в настройках Telegram.", reply_markup=MAIN_KB)
        return
    boxes = await BoxService.boxes_for_user(user.username)
    if not boxes:
        await update.message.reply_text("Сейчас нет коробок, где нужно оплатить доставку 💙", reply_markup=MAIN_KB)
        return
    rows = []
    for b in boxes[:10]:
        mark = "🔴" if b["unpaid"] else ("🕐" if b["claimed"] else "✅")
        rows.append([InlineKeyboardButton(f"{mark} {b['title']}"[:60], callback_data=f"boxshow:{b['id']}")])
    await update.message.reply_text("📦 Ваши коробки (🔴 — ждёт оплаты, 🕐 — чек на проверке, ✅ — оплачено):",
                                    reply_markup=InlineKeyboardMarkup(rows))


async def box_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    action, _, raw_id = (query.data or "").partition(":")
    try:
        box = await BoxService.get(int(raw_id))
    except ValueError:
        box = None
    if not box or box["status"] == "draft":
        await _reply(update, "Коробка не найдена.")
        return

    if action == "boxshow":
        await show_box(update, context, box)
        return

    if action == "boxpay":
        if box["status"] != "published":
            await _reply(update, "Сбор по этой коробке закрыт — напишите админу.")
            return
        user = update.effective_user
        items = await BoxService.user_items(box["id"], user.username or "")
        unpaid = [i for i in items if i["status"] == "unpaid"]
        if not unpaid:
            await _reply(update, "Неоплаченных позиций нет: всё оплачено или уже на проверке 💙")
            return
        context.user_data["mode"] = "box_proof"
        context.user_data["box_id"] = box["id"]
        await _reply(update,
                     f"Отлично! К оплате: <b>{money(_person(unpaid)['totals'])}</b>\n\n"
                     "📎 Пришлите чек одним сообщением — <b>скриншот или PDF-файл</b> из банка.\n"
                     "Передумали — нажмите «Назад».",
                     reply_markup=BACK_KB)


async def proof_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Фото или документ. Принимаем как чек, только если клиент нажал «Я оплатил»."""
    msg = update.message
    if context.user_data.get("mode") != "box_proof":
        user = update.effective_user
        boxes = await BoxService.boxes_for_user(user.username or "") if user.username else []
        waiting = [b for b in boxes if b["unpaid"]]
        if waiting:
            rows = [[InlineKeyboardButton(f"✅ Это чек за «{b['title']}»"[:60], callback_data=f"boxpay:{b['id']}")] for b in waiting[:5]]
            await msg.reply_text("Это чек за доставку коробки? Выберите коробку, а потом отправьте чек ещё раз:",
                                 reply_markup=InlineKeyboardMarkup(rows))
        else:
            await msg.reply_text("Я пока не умею работать с файлами вне оплаты коробок 🙂", reply_markup=MAIN_KB)
        return

    if msg.photo:
        file_id, kind, name, size = msg.photo[-1].file_id, "photo", "photo.jpg", msg.photo[-1].file_size or 0
        tg_type, mime = "photo", "image/jpeg"
    elif msg.document:
        doc = msg.document
        mime = (doc.mime_type or "").lower()
        if not any(mime.startswith(m) for m in OK_MIME):
            await msg.reply_text("Нужен скриншот или PDF-файл чека. Этот формат я не могу принять.", reply_markup=BACK_KB)
            return
        file_id, kind, name, size = doc.file_id, ("photo" if mime.startswith("image/") else "document"), doc.file_name or "чек", doc.file_size or 0
        tg_type = "document"
    else:
        return
    if size > MAX_PROOF_BYTES:
        await msg.reply_text("Файл слишком большой (больше 20 МБ). Пришлите скриншот.", reply_markup=BACK_KB)
        return

    box_id = context.user_data.get("box_id")
    box = await BoxService.get(box_id) if box_id else None
    user = update.effective_user
    if not box or box["status"] != "published":
        context.user_data.clear()
        await msg.reply_text("Сбор по этой коробке уже закрыт — напишите админу.", reply_markup=MAIN_KB)
        return

    claimed = await BoxService.claim(box["id"], user.username or "", user.id, file_id, kind, name)
    context.user_data.clear()
    if not claimed:
        await msg.reply_text("Неоплаченных позиций не осталось — возможно, чек уже отправлен 💙", reply_markup=MAIN_KB)
        return
    await msg.reply_text(
        "🧾 Чек получен и отправлен на проверку!\n\n"
        f"Позиций: {len(claimed)} · сумма {money(_person(claimed)['totals'])}\n"
        "Как только админ подтвердит оплату, я пришлю сообщение. Обычно это занимает до суток.",
        reply_markup=MAIN_KB)
    logger.info(f"Box {box['id']}: payment proof from @{norm_username(user.username)} ({len(claimed)} items)")
    run_in_background(archive_proof(box, claimed, user.username or "", file_id, tg_type, kind, mime, name, size))


async def archive_proof(box: dict, items: list, username: str, file_id: str, tg_type: str,
                        kind: str, mime: str, name: str, size: int):
    """Копия чека в канал-хранилище (фоном: клиенту уже ответили)."""
    media_id = await media.archive(
        file_id, tg_type, kind=kind, mime=mime, name=name, size=size, source="box_proof",
        ref=f"box:{box['id']}", caption=proof_caption(box, items, username),
        created_by=f"@{norm_username(username)}")
    if media_id:
        try:
            await BoxService.set_proof_media([i["id"] for i in items], file_id, media_id)
        except Exception as e:
            logger.error(f"Box {box['id']}: can't link proof to media {media_id}: {e}")


def register(application):
    application.add_handler(CommandHandler("start", box_start, filters=filters.Regex(r"^/start\s+box_")))
    application.add_handler(CallbackQueryHandler(box_callback, pattern=r"^box(pay|show):"))
    application.add_handler(MessageHandler(filters.Regex(r"(?i)^\s*📦?\s*мои коробки\s*$"), my_boxes))
    application.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, proof_received))
    logger.info("✅ Хэндлеры коробок зарегистрированы")
