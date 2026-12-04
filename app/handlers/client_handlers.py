import logging
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ContextTypes, CommandHandler, MessageHandler, filters

from app.utils.helpers import reply_animated, reply_markdown_animated
from app.utils.keyboards import MAIN_KB, BACK_KB
from telegram.constants import ParseMode

from app.handlers.miniapp_handlers import open_app_kb
from app.services import razbor
from app.services.notify import esc
from app.services.user_service import AddressService
from app.services.order_service import OrderService
from app.utils.validators import extract_order_id, normalize_phone, validate_postcode
from app.models import Address

logger = logging.getLogger(__name__)

# Текст кнопок для идентификации
CLIENT_ALIASES = {
    "track": {"🔍 отследить разбор", "отследить разбор"},
    "addrs": {"🏠 мой адрес", "мой адрес", "мои адреса"}, 
    "subs": {"🦑 мои разборы", "мои разборы", "🔔 мои подписки", "мои подписки"},
    "help": {"❓ помощь", "помощь"},
    "back": {"⬅️ назад", "назад", "back"},
}

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /start"""
    hello = (
        "✨ Привет! Я *SEABLUU* Helper — твои разборы, коробки и адрес в одном месте.\n\n"
        "*Что умею:*\n"
        "• 🦑 Мои разборы — всё, что выкуплено для тебя. Появляются сами, как только твой ник "
        "есть в посте канала оплат, и я сразу напишу.\n"
        "• 📦 Мои коробки — оплата доставки в Казахстан и чек.\n"
        "• 🔍 Отследить разбор — по номеру, например CN-2591 или KR-1525.\n"
        "• 🏠 Мой адрес — куда везти посылку.\n\n"
        "Получила посылку — отметь «получил» в приложении 💙"
    )
    await reply_markdown_animated(update, context, hello, reply_markup=MAIN_KB)
    from app.handlers.miniapp_handlers import open_app_kb
    await update.message.reply_text(
        "📱 Всё то же — разборы, коробки с оплатой и адрес — удобнее в приложении:",
        reply_markup=open_app_kb())

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /help"""
    await reply_animated(
        update, context,
        "📘 Помощь:\n"
        "• 🔍 Отследить разбор — статус по номеру\n"
        "• 🏠 Мои адреса — добавить/изменить адрес\n"
        "• 🔔 Мои подписки — список подписок\n"
    )

async def admin_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Информация о веб-админке"""
    message = (
        "🛠 *Веб-админка SEABLUU*\n\n"
        "Для управления заказами используйте веб-интерфейс:\n"
        "Там вы можете:\n"
        "• Добавлять и редактировать заказы\n"
        "• Управлять статусами\n"
        "• Просматривать участников\n"
        "• Делать массовые операции\n"
        "• Выгружать отчеты"
    )
    await reply_markdown_animated(update, context, message)

def _is_text(text: str, group: set[str]) -> bool:
    """Проверка соответствия текста группе алиасов"""
    return text.strip().lower() in {x.lower() for x in group}

async def handle_client_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка текстовых сообщений от пользователей"""
    user_id = update.effective_user.id
    raw_text = (update.message.text or "").strip()
    text = raw_text.lower()
    
    logger.info(f"👤 Клиентский обработчик: сообщение от {user_id}: {raw_text}")

    # Обработка кнопок
    if _is_text(text, CLIENT_ALIASES["help"]):
        await show_help_info(update, context)
        return

    if _is_text(text, CLIENT_ALIASES["back"]):
        context.user_data.clear()
        await reply_animated(update, context, "Вернулись в главное меню. Что дальше? 🙂", reply_markup=MAIN_KB)
        return
    
    if _is_text(text, CLIENT_ALIASES["track"]):
        context.user_data["mode"] = "track"
        await reply_animated(update, context, "🔎 Отправьте номер заказа (например: CN-12345):", reply_markup=BACK_KB)
        return

    if _is_text(text, CLIENT_ALIASES["addrs"]):
        context.user_data["mode"] = None
        await show_addresses(update, context)
        return

    if _is_text(text, CLIENT_ALIASES["subs"]):
        context.user_data["mode"] = None
        await show_subscriptions(update, context)
        return

    # Обработка режимов
    mode = context.user_data.get("mode")
    if mode == "track":
        await query_status(update, context, raw_text)
        return

    # Мастер добавления адреса
    if mode == "add_address_fullname":
        context.user_data["full_name"] = raw_text
        await reply_animated(update, context, "📞 Телефон (пример: 87001234567):", reply_markup=BACK_KB)
        context.user_data["mode"] = "add_address_phone"
        return

    if mode == "add_address_phone":
        normalized = normalize_phone(raw_text)
        if not normalized:
            await reply_animated(update, context, "Нужно 11 цифр и обязательно с 8. Пример: 87001234567\nВведи номер ещё раз или нажми «Назад».", reply_markup=BACK_KB)
            return
        context.user_data["phone"] = normalized
        await reply_animated(update, context, "🏙 Город (пример: Астана):", reply_markup=BACK_KB)
        context.user_data["mode"] = "add_address_city"
        return

    if mode == "add_address_city":
        context.user_data["city"] = raw_text
        await reply_animated(update, context, "🏠 Адрес (свободный формат):", reply_markup=BACK_KB)
        context.user_data["mode"] = "add_address_address"
        return

    if mode == "add_address_address":
        context.user_data["address"] = raw_text
        await reply_animated(update, context, "📮 Почтовый индекс (пример: 010000):", reply_markup=BACK_KB)
        context.user_data["mode"] = "add_address_postcode"
        return

    if mode == "add_address_postcode":
        if not validate_postcode(raw_text):
            await reply_animated(update, context, "Индекс выглядит странно. Пример: 010000\nВведи индекс ещё раз или нажми «Назад».", reply_markup=BACK_KB)
            return
        context.user_data["postcode"] = raw_text
        await save_address(update, context)
        return

    # Если ничего не подошло
    logger.info(f"❓ Клиентский обработчик: не распознано сообщение от {user_id}: {raw_text}")
    await reply_animated(
        update, context,
        "Хмм, не понял. Выберите кнопку ниже или введите номер заказа. Если что — «Помощь».",
        reply_markup=MAIN_KB,
    )

FLAGS = {"KR": "🇰🇷", "CN": "🇨🇳", "JP": "🇯🇵", "US": "🇺🇸"}


async def query_status(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str):
    """Разбор по номеру: есть ли он и на каком этапе у этого клиента."""
    order_id = extract_order_id(order_id) or order_id.strip().upper()
    order = await OrderService.get_order(order_id)
    context.user_data["mode"] = None
    if not order:
        await reply_animated(update, context, "🙈 Такой разбор не найден. Номер пишется так: CN-2591 или KR-1525.",
                             reply_markup=MAIN_KB)
        return
    user = update.effective_user
    mine = [r for r in await razbor.client_razbors(user.username or "") if r["order_id"] == order.order_id]
    text = f"📦 <b>Разбор {esc(order.order_id)}</b> {FLAGS.get((order.country or '').upper(), '')}"
    if mine:
        r = mine[0]
        st = next(s for s in razbor.STAGES if s["id"] == r["stage"])
        text += f"\nТвой этап: {st['emoji']} <b>{esc(st['title'])}</b>"
        if r.get("line"):
            text += f"\n{esc(r['line'])}"
        text += "\n" + ("✔️ оплата отмечена" if r["paid"] else "⏳ оплата ещё не отмечена")
        if r.get("post_url"):
            text += f'\n<a href="{esc(r["post_url"])}">пост в канале оплат</a>'
    else:
        text += "\nТвоего ника в этом разборе нет. Если это ошибка — напиши админу."
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
                                    reply_markup=open_app_kb("📱 Мои разборы"))

async def show_addresses(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать адрес пользователя"""
    user_id = update.effective_user.id
    addrs = await AddressService.list_addresses(user_id)
    
    if not addrs:
        await reply_animated(
            update, context,
            "У вас пока нет адреса. Добавим?",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("➕ Добавить адрес", callback_data="addr:add")]]),
        )
        return
    
    lines = []
    for a in addrs:
        lines.append(f"• {a.full_name} — {a.phone}\n{a.city}, {a.address}, {a.postcode}")
    
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Изменить адрес", callback_data="addr:add")],
        [InlineKeyboardButton("🗑 Удалить адрес", callback_data="addr:del")],
    ])
    
    await reply_animated(update, context, "📍 Ваш адрес доставки:\n" + "\n\n".join(lines), reply_markup=kb)

async def save_address(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сохранить адрес пользователя"""
    u = update.effective_user
    
    address = Address(
        user_id=u.id,
        username=u.username or "",
        full_name=context.user_data.get("full_name", ""),
        phone=context.user_data.get("phone", ""),
        city=context.user_data.get("city", ""),
        address=context.user_data.get("address", ""),
        postcode=context.user_data.get("postcode", ""),
    )
    
    success = await AddressService.upsert_address(address)
    
    if success:
        context.user_data.clear()
        msg = (
            "✅ Адрес сохранён!\n\n"
            f"👤 ФИО: {address.full_name}\n"
            f"📞 Телефон: {address.phone}\n"
            f"🏙 Город: {address.city}\n"
            f"🏠 Адрес: {address.address}\n"
            f"📮 Индекс: {address.postcode}"
        )
        await reply_animated(update, context, msg, reply_markup=MAIN_KB)
    else:
        await reply_animated(update, context, "❌ Ошибка сохранения адреса. Попробуйте ещё раз.")

async def show_help_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показать информацию помощи"""
    help_text = (
        "📘 *Помощь по боту SEABLUU Helper*\n\n"
        "*Основные функции:*\n"
        "• 🦑 *Мои разборы* — всё, что выкуплено для тебя, по этапам: выкуплен → оплата коробки → получил\n"
        "• 📦 *Мои коробки* — оплата доставки и чек\n"
        "• 🔍 *Отследить разбор* — по номеру (например, CN-2591)\n"
        "• 🏠 *Мой адрес* — адрес доставки\n\n"
        "*Как это работает:*\n"
        "1. Твой ник появляется в посте канала оплат — разбор сам приезжает сюда, я пишу\n"
        "2. Разбор попал в коробку — оплати доставку в «Мои коробки»\n"
        "3. Посылка у тебя — отметь «получил» в приложении\n\n"
        "*Полезные ссылки:*\n"
        "• Телеграм-канал: @seabluushop\n"
        "• Техническая поддержка: @sb_bot_manager\n"
    )
    await reply_markdown_animated(update, context, help_text, reply_markup=MAIN_KB)

async def show_subscriptions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """«Мои разборы»: разборы клиента по этапам (выкуплен → оплата коробки → получил)."""
    user = update.effective_user
    if not user.username:
        await reply_animated(update, context, "Разборы ищутся по @username, а у тебя он не указан 🙈\n"
                             "Добавь username в настройках Telegram и нажми кнопку ещё раз.", reply_markup=MAIN_KB)
        return
    items = await razbor.client_razbors(user.username)
    if not items:
        await reply_animated(update, context, "Пока не вижу твоих разборов в канале оплат.\n"
                             "Как только твой ник появится в посте @seabluupay — разбор приедет сюда, и я напишу 💙",
                             reply_markup=MAIN_KB)
        return
    lines = []
    for st in razbor.STAGES:
        group = [r for r in items if r["stage"] == st["id"]]
        if not group:
            continue
        lines.append(f"\n{st['emoji']} <b>{esc(st['title'])}</b> — {len(group)}")
        for r in group[:8]:
            paid = " · ✔️" if r["paid"] else (" · ⏳ не оплачен" if st["id"] == "bought" else "")
            lines.append(f"• {esc(r['order_id'])} {FLAGS.get((r['country'] or '').upper(), '')}{paid}")
        if len(group) > 8:
            lines.append(f"  …и ещё {len(group) - 8}")
    await update.message.reply_text("🦑 <b>Мои разборы</b>\n" + "\n".join(lines) + "\n\nФото, суммы и «получил» — в приложении 👇",
                                    parse_mode=ParseMode.HTML, reply_markup=open_app_kb("📱 Открыть разборы"))

def register(application):
    """Регистрация клиентских хэндлеров"""
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CommandHandler("admin", admin_info))
    application.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_client_text))
    logger.info("✅ Клиентские хэндлеры зарегистрированы")
