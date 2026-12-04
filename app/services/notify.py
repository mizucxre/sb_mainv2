"""Отправка сообщений клиентам через основного бота.

- экранирование данных в HTML-сообщениях (раньше `<` или `&` в имени клиента ломали отправку);
- ограничение скорости, чтобы не упираться в лимиты Telegram (~30 сообщений/сек);
- обработка RetryAfter и фолбэк на обычный текст, если HTML в рассылке невалиден;
- фоновые задачи рассылки с прогрессом (запрос админки больше не висит минутами).
"""
import asyncio
import html
import logging
import time
import uuid
from typing import Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

SEND_DELAY = 0.05  # ~20 сообщений в секунду
_background_tasks: set = set()
_jobs: Dict[str, dict] = {}


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def get_bot():
    try:
        from app.webhook import application
    except Exception:
        return None
    return application.bot if application else None


def run_in_background(coro) -> asyncio.Task:
    """Запустить корутину в фоне, сохранив ссылку на задачу."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def send_one(bot, chat_id: int, text: str, parse_mode: Optional[str] = "HTML", reply_markup=None) -> bool:
    from telegram.error import BadRequest, Forbidden, RetryAfter

    for attempt in range(3):
        try:
            await bot.send_message(chat_id=chat_id, text=text, parse_mode=parse_mode, reply_markup=reply_markup)
            return True
        except RetryAfter as e:
            await asyncio.sleep(float(getattr(e, "retry_after", 1)) + 0.5)
        except BadRequest as e:
            if parse_mode and "parse" in str(e).lower():
                # Невалидная HTML-разметка в тексте админа — отправляем как есть
                parse_mode = None
                continue
            logger.warning(f"Telegram BadRequest for {chat_id}: {e}")
            return False
        except Forbidden:
            return False  # пользователь заблокировал бота
        except Exception as e:
            logger.warning(f"Error sending message to {chat_id}: {e}")
            return False
    return False


async def send_many(chat_ids: Iterable[int], text: str, parse_mode: Optional[str] = "HTML",
                    reply_markup=None, job: Optional[dict] = None) -> dict:
    bot = get_bot()
    ids: List[int] = list(dict.fromkeys(int(c) for c in chat_ids if c))
    stats = job if job is not None else {}
    stats.update({"total": len(ids), "sent": 0, "failed": 0})
    if not bot:
        stats["failed"] = len(ids)
        stats["error"] = "Бот не запущен"
        return stats
    for chat_id in ids:
        ok = await send_one(bot, chat_id, text, parse_mode, reply_markup)
        stats["sent" if ok else "failed"] += 1
        await asyncio.sleep(SEND_DELAY)
    return stats


# --- Фоновые рассылки с прогрессом -------------------------------------------------

def start_broadcast_job(chat_ids: Iterable[int], text: str, kind: str, author: str) -> dict:
    ids = list(dict.fromkeys(int(c) for c in chat_ids if c))
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id, "kind": kind, "author": author, "total": len(ids),
        "sent": 0, "failed": 0, "done": False, "started_at": time.time(),
    }
    _jobs[job_id] = job
    _prune_jobs()

    async def _run():
        try:
            await send_many(ids, text, job=job)
        except Exception as e:
            logger.error(f"Broadcast job {job_id} failed: {e}")
            job["error"] = str(e)
        finally:
            job["done"] = True
            job["finished_at"] = time.time()

    run_in_background(_run())
    return job


def get_job(job_id: str) -> Optional[dict]:
    return _jobs.get(job_id)


def _prune_jobs(keep: int = 50):
    if len(_jobs) > keep:
        for key in sorted(_jobs, key=lambda k: _jobs[k]["started_at"])[:-keep]:
            _jobs.pop(key, None)


# --- Уведомления по заказам -------------------------------------------------------

async def notify_order_created(order, usernames: List[str]):
    """Разбор создан в админке: «разбор выкуплен» участникам, которых знает бот."""
    if not usernames:
        return
    from app.services import razbor
    try:
        await razbor.notify_bought([(order.order_id, u.lstrip("@").lower()) for u in usernames])
    except Exception as e:
        logger.error(f"Error notifying participants of {order.order_id}: {e}")


def start_job(kind: str, author: str, total: int, worker) -> dict:
    """Фоновая задача с прогрессом. worker(job) — корутина, сама увеличивает job['sent'/'failed']."""
    job_id = uuid.uuid4().hex[:12]
    job = {"id": job_id, "kind": kind, "author": author, "total": total,
           "sent": 0, "failed": 0, "done": False, "started_at": time.time(), "log": []}
    _jobs[job_id] = job
    _prune_jobs()

    async def _run():
        try:
            await worker(job)
        except Exception as e:
            logger.error(f"Job {job_id} failed: {e}")
            job["error"] = str(e)
        finally:
            job["done"] = True
            job["finished_at"] = time.time()

    run_in_background(_run())
    return job
