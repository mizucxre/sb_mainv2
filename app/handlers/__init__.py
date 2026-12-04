from .box_handlers import register as register_boxes
from .callback_handlers import register as register_callbacks
from .client_handlers import register as register_clients
from .media_handlers import register as register_media
from .miniapp_handlers import register as register_miniapp

_seen_users = {}


async def _track_user(update, context):
    """Запоминаем Telegram ID ↔ ник (раз в час на человека): так бот пишет о новых разборах."""
    import time
    from app.services import activity, razbor
    user = update.effective_user
    if not user or user.is_bot:
        return
    # журнал действий клиентов (видно в админке, «Активность»)
    mode = context.user_data.get("mode") if context.user_data is not None else None
    act = activity.bot_action(update, mode)
    if act:
        await activity.log(user.id, user.username, "bot", act[0], act[1])
    key = (user.id, user.username)
    if time.time() - _seen_users.get(key, 0) < 3600:
        return
    _seen_users[key] = time.time()
    try:
        await razbor.track_user(user.id, user.username, user.first_name)
    except Exception:
        _seen_users.pop(key, None)


def register_handlers(application):
    """Регистрация всех хэндлеров (коробки и мини-апп — первыми: у них узкие фильтры)"""
    from telegram import Update
    from telegram.ext import TypeHandler
    application.add_handler(TypeHandler(Update, _track_user), group=-1)
    register_media(application)
    register_miniapp(application)
    register_boxes(application)
    register_callbacks(application)
    register_clients(application)
