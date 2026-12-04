"""Канал-хранилище фото: когда бота добавляют админом в приватный канал, он пишет туда ID канала."""
import logging

from telegram import Update
from telegram.constants import ChatMemberStatus, ChatType
from telegram.ext import ChatMemberHandler, ContextTypes

from app.config import MEDIA_CHAT_ID

logger = logging.getLogger(__name__)

_OUTSIDE = {ChatMemberStatus.LEFT, ChatMemberStatus.BANNED}


async def bot_added_to_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    change = update.my_chat_member
    chat = change.chat
    # только приватные каналы и только момент добавления — чтобы не написать лишнего в публичный канал
    if chat.type != ChatType.CHANNEL or chat.username:
        return
    if change.new_chat_member.status != ChatMemberStatus.ADMINISTRATOR or change.old_chat_member.status not in _OUTSIDE:
        return
    logger.info(f"Bot added as admin to private channel {chat.id} ({chat.title})")
    if MEDIA_CHAT_ID == chat.id:
        text = "✅ Хранилище фото SEABLUU работает в этом канале."
    else:
        text = ("📦 Этот канал можно сделать хранилищем фото и чеков SEABLUU.\n\n"
                f"Добавьте в Koyeb переменную окружения\nMEDIA_CHAT_ID = {chat.id}\n"
                "и сделайте Redeploy.")
    try:
        await context.bot.send_message(chat.id, text)
    except Exception as e:
        logger.warning(f"Can't post to channel {chat.id}: {e}")


def register(application):
    application.add_handler(ChatMemberHandler(bot_added_to_channel, ChatMemberHandler.MY_CHAT_MEMBER))
