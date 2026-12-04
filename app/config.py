import os
from dotenv import load_dotenv

load_dotenv()

# Bot Configuration
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_BOT_TOKEN = os.getenv("ADMIN_BOT_TOKEN")
CHANNEL_USERNAME = os.getenv("CHANNEL_USERNAME", "@seabluushop")
ADMIN_GROUP_ID = os.getenv("ADMIN_GROUP_ID") # ID группы админов

# Database Configuration
NEON_DATABASE_URL = os.getenv("NEON_DATABASE_URL")

# Приватный Telegram-канал — хранилище фото и чеков (основной бот должен быть в нём админом).
# ID вида -100…; бот сам напишет его в канал, когда его добавят админом.
try:
    MEDIA_CHAT_ID = int(os.getenv("MEDIA_CHAT_ID") or 0) or None
except ValueError:
    MEDIA_CHAT_ID = None

# Webhook Configuration
PUBLIC_URL = os.getenv("PUBLIC_URL", "")


def _https_base(url: str) -> str:
    """«host.koyeb.app» или «http://host» → «https://host»: кнопкам Telegram нужен https."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.startswith("http://"):
        url = url[len("http://"):]
    return url if url.startswith("https://") else "https://" + url


# Адрес сайта для ссылок в боте и мини-аппа (всегда https)
PUBLIC_BASE_URL = _https_base(PUBLIC_URL) or "https://seabluu.webtap.kz"
PORT = int(os.getenv("PORT", "8080"))

# Web Admin Configuration
# Пароль для первого супер-админа. Используется только если в базе ещё нет ни одного администратора.
ADMIN_DEFAULT_PASSWORD = os.getenv("ADMIN_DEFAULT_PASSWORD") or None

# Ключ подписи сессий админки. Обязательно задайте SECRET_KEY в окружении (Coolify).
# Если он не задан — генерируется случайный: это безопасно, но после каждого
# перезапуска все администраторы будут разлогинены.
_INSECURE_KEYS = {"", "your-secret-key-change-in-production", "temp-secret-key"}
SECRET_KEY = os.getenv("SECRET_KEY", "")
SECRET_KEY_IS_EPHEMERAL = SECRET_KEY in _INSECURE_KEYS
if SECRET_KEY_IS_EPHEMERAL:
    import logging as _logging
    import secrets as _secrets
    SECRET_KEY = _secrets.token_urlsafe(48)
    _logging.getLogger(__name__).warning(
        "SECRET_KEY не задан или небезопасен — сгенерирован временный ключ. "
        "Задайте SECRET_KEY в переменных окружения, чтобы сессии переживали перезапуск."
    )

# Status Configuration
STATUSES = [
    "🛒 выкуплен",
    "📦 отправка на адрес (Корея)",
    "📦 отправка на адрес (Китай)",
    "📬 приехал на адрес (Корея)",
    "📬 приехал на адрес (Китай)",
    "🛫 ожидает доставку в Казахстан",
    "🚚 отправлен на адрес в Казахстан",
    "🏠 приехал админу в Казахстан",
    "📦 ожидает отправку по Казахстану",
    "🚚 отправлен по Казахстану",
    "✅ получен заказчиком",
]
