"""Хранилище фото и файлов — приватный Telegram-канал.

Telegram хранит файлы бесплатно и без лимита по объёму (боту можно скачать файл до 20 МБ).
Каждый файл — чек из бота, загрузка из мини-аппа — бот кладёт в канал MEDIA_CHAT_ID с подписью,
а в таблицу media записывает file_id и сообщение в канале. Админы видят архив прямо в канале.

Показ в админке: файл скачивается у Telegram один раз и держится в памяти (LRU),
для списков отдаётся уменьшенное превью.
"""
import asyncio
import io
import logging
from collections import OrderedDict
from typing import Optional

from app.config import BOT_TOKEN, MEDIA_CHAT_ID
from app.database import db

logger = logging.getLogger(__name__)

MAX_DOWNLOAD = 20 * 1024 * 1024   # больше Bot API скачать не даёт
CACHE_BYTES = 48 * 1024 * 1024
THUMB_SIDE = 480
BROWSER_IMAGES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


class MediaUnavailable(Exception):
    """Файл не получить: бот не настроен, хранилище не подключено или Telegram не отдал файл."""


def configured() -> bool:
    return bool(MEDIA_CHAT_ID)


def channel_link(chat_id, message_id) -> Optional[str]:
    """Ссылка на сообщение в приватном канале (откроется у тех, кто в канале)."""
    s = str(chat_id or "")
    if not s.startswith("-100") or not message_id:
        return None
    return f"https://t.me/c/{s[4:]}/{message_id}"


# --- бот ---------------------------------------------------------------------------

_standalone_bot = None
_bot_lock = asyncio.Lock()


async def get_bot():
    """Бот основного приложения, а если он в этом процессе не запущен — отдельный клиент по токену."""
    from app.services.notify import get_bot as app_bot
    bot = app_bot()
    if bot:
        return bot
    if not BOT_TOKEN:
        return None
    global _standalone_bot
    async with _bot_lock:
        if _standalone_bot is None:
            from telegram import Bot
            bot = Bot(BOT_TOKEN)
            await bot.initialize()
            _standalone_bot = bot
    return _standalone_bot


async def _with_retry(call, attempts: int = 3):
    """Telegram ограничивает постинг в канал (~20 сообщений в минуту) — ждём и повторяем."""
    from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut
    for attempt in range(attempts):
        try:
            return await call()
        except RetryAfter as e:
            wait = e.retry_after.total_seconds() if hasattr(e.retry_after, "total_seconds") else float(e.retry_after)
            await asyncio.sleep(wait + 0.5)
        except (BadRequest, Forbidden):
            raise
        except (TimedOut, NetworkError):
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(1 + attempt)
    return await call()


# --- кэш -------------------------------------------------------------------------

class _LRU:
    def __init__(self, limit: int):
        self.limit, self.size, self.items = limit, 0, OrderedDict()

    def get(self, key: str) -> Optional[bytes]:
        value = self.items.get(key)
        if value is not None:
            self.items.move_to_end(key)
        return value

    def put(self, key: str, value: bytes):
        if len(value) > self.limit // 4:
            return
        old = self.items.pop(key, None)
        if old is not None:
            self.size -= len(old)
        self.items[key] = value
        self.size += len(value)
        while self.size > self.limit:
            _, dropped = self.items.popitem(last=False)
            self.size -= len(dropped)


_cache = _LRU(CACHE_BYTES)


def cache_get(key: str) -> Optional[bytes]:
    return _cache.get(key)


def cache_put(key: str, value: bytes):
    _cache.put(key, value)


# --- чтение ----------------------------------------------------------------------

async def download(file_id: str) -> bytes:
    data = _cache.get(file_id)
    if data is not None:
        return data
    bot = await get_bot()
    if not bot:
        raise MediaUnavailable("Бот не настроен — файл недоступен")
    try:
        tg_file = await _with_retry(lambda: bot.get_file(file_id))
        data = bytes(await tg_file.download_as_bytearray())
    except Exception as e:
        logger.warning(f"Telegram file download failed: {e}")
        raise MediaUnavailable("Не удалось получить файл из Telegram") from e
    _cache.put(file_id, data)
    return data


def sniff(data: bytes) -> Optional[str]:
    """Тип файла по первым байтам — расширению/подписи доверять нельзя."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return None


def thumbnail(key: str, data: bytes, side: int = THUMB_SIDE) -> Optional[bytes]:
    """Уменьшенная JPEG-копия для списков. None — если это не картинка, которую понимает Pillow."""
    cache_key = f"{key}:thumb{side}"
    cached = _cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as src:
            src.draft("RGB", (side * 2, side * 2))  # быстрее для больших JPEG
            img = ImageOps.exif_transpose(src)
            img.thumbnail((side, side * 2))  # длинные скриншоты чеков остаются читаемыми
            if img.mode not in ("RGB", "L"):
                rgba = img.convert("RGBA")
                img = Image.new("RGB", rgba.size, "white")
                img.paste(rgba, mask=rgba.split()[-1])
            out = io.BytesIO()
            img.save(out, "JPEG", quality=80, optimize=True)
    except Exception as e:
        logger.info(f"Thumbnail failed for {key}: {e}")
        return None
    thumb = out.getvalue()
    _cache.put(cache_key, thumb)
    return thumb


def square_image(data: bytes, side: int = 512) -> bytes:
    """Аватар: центр картинки в квадрат side×side, JPEG. Бросает ValueError, если это не картинка."""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data)) as src:
            img = ImageOps.exif_transpose(src)
            img = ImageOps.fit(img.convert("RGBA") if img.mode in ("P", "LA") else img, (side, side), Image.LANCZOS)
            if img.mode not in ("RGB", "L"):
                rgba = img.convert("RGBA")
                img = Image.new("RGB", rgba.size, "white")
                img.paste(rgba, mask=rgba.split()[-1])
            out = io.BytesIO()
            img.save(out, "JPEG", quality=88, optimize=True)
    except Exception as e:
        raise ValueError("Не похоже на картинку") from e
    return out.getvalue()


async def get(media_id: int) -> Optional[dict]:
    async with db.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM media WHERE id = $1", media_id)
    return dict(row) if row else None


# --- запись ----------------------------------------------------------------------

def _message_file(msg):
    if msg.photo:
        return msg.photo[-1]
    return msg.document


async def _insert(kind, file_id, file_unique_id, mime, name, size, source, ref, chat_id, message_id, created_by) -> int:
    async with db.pool.acquire() as conn:
        return await conn.fetchval(
            """INSERT INTO media (kind, file_id, file_unique_id, mime, name, size, source, ref,
                   storage_chat_id, storage_message_id, created_by)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) RETURNING id""",
            kind, file_id, file_unique_id, mime, (name or None) and name[:200], size, source,
            (ref or None) and ref[:120], chat_id, message_id, (created_by or None) and created_by[:100])


async def archive(file_id: str, tg_type: str, *, kind: str, source: str, mime: Optional[str] = None,
                  name: Optional[str] = None, size: Optional[int] = None, ref: Optional[str] = None,
                  caption: Optional[str] = None, created_by: Optional[str] = None) -> Optional[int]:
    """Файл уже пришёл боту (есть file_id): копия в канал-хранилище + строка в media.

    tg_type — как файл пришёл в Telegram: "photo" или "document". Ошибки не пробрасываются:
    архив не должен ломать основной сценарий (клиенту уже ответили).
    """
    stored_id, unique_id, chat_id, message_id = file_id, None, None, None
    if MEDIA_CHAT_ID:
        bot = await get_bot()
        try:
            if not bot:
                raise MediaUnavailable("бот не настроен")
            text = (caption or "")[:1024] or None
            if tg_type == "photo":
                msg = await _with_retry(lambda: bot.send_photo(MEDIA_CHAT_ID, photo=file_id, caption=text))
            else:
                msg = await _with_retry(lambda: bot.send_document(MEDIA_CHAT_ID, document=file_id, caption=text))
            f = _message_file(msg)
            if f:
                stored_id, unique_id = f.file_id, f.file_unique_id
            chat_id, message_id = msg.chat_id, msg.message_id
        except Exception as e:
            logger.error(f"Media archive to channel failed ({source} {ref}): {e}")
    else:
        logger.warning("MEDIA_CHAT_ID не задан — файл не скопирован в канал-хранилище")
    try:
        return await _insert(kind, stored_id, unique_id, mime, name, size, source, ref, chat_id, message_id, created_by)
    except Exception as e:
        logger.error(f"Media row insert failed ({source} {ref}): {e}")
        return None


def photo_for_telegram(data: bytes, max_side: int = 2560) -> bytes:
    """Фото для отправки «фотографией»: JPEG, длинная сторона ≤ 2560 px (лимиты Telegram на фото)."""
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data)) as src:
            img = ImageOps.exif_transpose(src)
            img.thumbnail((max_side, max_side))
            if img.mode not in ("RGB", "L"):
                rgba = img.convert("RGBA")
                img = Image.new("RGB", rgba.size, "white")
                img.paste(rgba, mask=rgba.split()[-1])
            out = io.BytesIO()
            img.save(out, "JPEG", quality=90, optimize=True)
    except Exception as e:
        raise ValueError("Не похоже на картинку") from e
    return out.getvalue()


async def upload_photo(data: bytes, *, source: str, ref: Optional[str] = None,
                       caption: Optional[str] = None, created_by: Optional[str] = None) -> dict:
    """Фото в канал-хранилище именно фотографией — его file_id потом шлём клиентам (рассылки)."""
    if not MEDIA_CHAT_ID:
        raise MediaUnavailable("Хранилище фото не подключено (MEDIA_CHAT_ID)")
    bot = await get_bot()
    if not bot:
        raise MediaUnavailable("Бот не настроен")
    jpeg = photo_for_telegram(data)
    text = (caption or "")[:1024] or None
    msg = await _with_retry(lambda: bot.send_photo(MEDIA_CHAT_ID, photo=jpeg, caption=text))
    f = _message_file(msg)
    if not f:
        raise MediaUnavailable("Telegram не вернул фото")
    media_id = await _insert("photo", f.file_id, f.file_unique_id, "image/jpeg", "photo.jpg", len(jpeg), source, ref,
                             msg.chat_id, msg.message_id, created_by)
    _cache.put(f.file_id, jpeg)
    return {"id": media_id, "file_id": f.file_id}


async def upload(data: bytes, filename: str, *, source: str, ref: Optional[str] = None,
                 caption: Optional[str] = None, created_by: Optional[str] = None) -> dict:
    """Файл с сайта или мини-аппа: отправляем документом в канал (без пережатия) и записываем в media."""
    if not MEDIA_CHAT_ID:
        raise MediaUnavailable("Хранилище фото не подключено (MEDIA_CHAT_ID)")
    if len(data) > MAX_DOWNLOAD:
        raise MediaUnavailable("Файл больше 20 МБ")
    bot = await get_bot()
    if not bot:
        raise MediaUnavailable("Бот не настроен")
    mime = sniff(data)
    kind = "photo" if mime in BROWSER_IMAGES else "document"
    text = (caption or "")[:1024] or None
    msg = await _with_retry(lambda: bot.send_document(MEDIA_CHAT_ID, document=data, filename=filename, caption=text))
    f = _message_file(msg)
    if not f:
        raise MediaUnavailable("Telegram не вернул файл")
    media_id = await _insert(kind, f.file_id, f.file_unique_id, mime, filename, len(data), source, ref,
                             msg.chat_id, msg.message_id, created_by)
    _cache.put(f.file_id, data)
    return {"id": media_id, "file_id": f.file_id, "kind": kind, "mime": mime, "name": filename}
