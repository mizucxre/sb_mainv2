"""Мини-апп SEABLUU в основном боте: кнопка меню, команда /app, привязка Telegram админа по ссылке."""
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Update, WebAppInfo
from telegram.ext import CommandHandler, ContextTypes, filters

from app.config import PUBLIC_URL
from app.services import tg_auth

logger = logging.getLogger(__name__)


def app_url(go: str = "") -> str:
    base = (PUBLIC_URL or "https://seabluu.webtap.kz").rstrip("/")
    return f"{base}/app" + (f"?go={go}" if go else "")


def open_app_kb(text: str = "📱 Открыть SEABLUU", go: str = "") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(text, web_app=WebAppInfo(app_url(go)))]])


async def app_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Твои разборы, коробки и адрес — в приложении 💙", reply_markup=open_app_kb())


async def link_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """t.me/<бот>?start=link_<код> — одноразовая ссылка из админки."""
    code = (context.args[0] if context.args else "").removeprefix("link_")
    user = update.effective_user
    try:
        admin = await tg_auth.consume_link(code, user.id, user.username)
    except tg_auth.LinkError as e:
        await update.message.reply_text(f"⚠️ {e}")
        return
    if admin["tg_access"]:
        await update.message.reply_text(
            f"✅ Telegram привязан к админу «{admin['username']}».\n\n"
            "Админка теперь открывается прямо из бота: кнопка меню «SEABLUU» → вкладка «Админка».",
            reply_markup=open_app_kb("🛠 Открыть админку", go="admin"))
    else:
        await update.message.reply_text(
            f"✅ Telegram привязан к админу «{admin['username']}».\n"
            "Вход через Telegram для вас пока выключен — его включает супер-администратор.")


# Результат последней настройки кнопки меню — виден в /health (логи Koyeb смотреть неудобно)
MENU_STATUS = {"state": "not set"}


async def setup_menu_button(bot):
    """Кнопка меню бота (слева от поля ввода) открывает мини-апп — для всех чатов с ботом."""
    url = app_url()
    try:
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="SEABLUU", web_app=WebAppInfo(url)))
        MENU_STATUS.clear()
        MENU_STATUS.update(state="ok", url=url)
        logger.info(f"Menu button → {url}")
    except Exception as e:
        MENU_STATUS.clear()
        MENU_STATUS.update(state="error", url=url, error=str(e)[:200])
        logger.warning(f"Can't set menu button ({url}): {e}")


def register(application):
    application.add_handler(CommandHandler("start", link_start, filters=filters.Regex(r"^/start\s+link_")))
    application.add_handler(CommandHandler("app", app_cmd))
