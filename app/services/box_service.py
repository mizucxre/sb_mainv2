"""Коробки — общая доставка из-за рубежа в Казахстан.

Коробка = набор строк «разбор · @username · позиции · сумма». Клиенты видят публичную
таблицу по ссылке, оплачивают свою часть и отмечают оплату в боте (с чеком), админ
подтверждает в админке. Все изменения пишутся в журнал box_events.
"""
import json
import logging
import re
import secrets
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional

from app.database import db

logger = logging.getLogger(__name__)

BOX_STATUSES = ("draft", "published", "closed")
ITEM_STATUSES = ("unpaid", "claimed", "paid")
CURRENCIES = ("KZT", "RUB")
CURRENCY_SIGN = {"KZT": "₸", "RUB": "₽"}

DEFAULT_PRICES = [
    {"name": "карта", "match": "карт", "kzt": 500, "rub": 90},
    {"name": "альбом", "match": "альбом", "kzt": 2000, "rub": 360},
]

ITEM_COLUMNS = (
    "id, box_id, order_label, username, positions, currency, amount, amount_manual, mark, status, "
    "user_id, proof_file_id IS NOT NULL AS has_proof, proof_kind, proof_name, claimed_at, paid_at, "
    "confirmed_by, reject_reason, note, position, created_at, updated_at"
)


# --- утилиты ---------------------------------------------------------------------

def norm_username(value: Optional[str]) -> str:
    return (value or "").strip().lstrip("@").strip().lower()


def price_stem(name: str) -> str:
    """Основа слова для поиска в позициях: «карта» → «карт», «альбомы» → «альбом»."""
    word = (name or "").strip().lower()
    while len(word) > 3 and word[-1] in "аяыиоеуюьй":
        word = word[:-1]
    return word


def unit_form(name: str, n: int) -> str:
    """«карта» → 1 карта / 2 карты / 5 карт; «альбом» → альбом / альбома / альбомов."""
    name = (name or "").strip()
    if not name:
        return ""
    a, b = abs(n) % 100, abs(n) % 10
    form = 2 if 10 < a < 20 else (0 if b == 1 else (1 if 1 < b < 5 else 2))
    low = name.lower()
    if low.endswith("а"):
        stem = name[:-1]
        return [name, stem + ("и" if stem[-1:].lower() in "кгхжчшщ" else "ы"), stem][form]
    if low[-1:] in "аеёиоуыэюяь":
        return name
    return [name, name + "а", name + "ов"][form]


def positions_text(qty: int, unit: str) -> str:
    return f"{qty} {unit_form(unit, qty)}".strip()


def parse_qty(positions: Optional[str]) -> int:
    m = re.search(r"\d+", positions or "")
    return int(m.group()) if m else 1


def calc_amount(positions: Optional[str], currency: str, prices: List[dict]) -> Optional[int]:
    """Сумма по прайсу коробки: «3 карты» → 3 × цена карты. None — если позиция не распознана."""
    text = (positions or "").lower()
    if not text.strip():
        return None
    key = "rub" if currency == "RUB" else "kzt"
    for price in prices or []:
        match = (price.get("match") or price_stem(price.get("name") or "")).strip().lower()
        if match and match in text and price.get(key) not in (None, ""):
            return parse_qty(text) * int(price[key])
    return None


def _json(value, default):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return value if value is not None else default


def _box(row) -> Optional[dict]:
    if not row:
        return None
    data = dict(row)
    data["prices"] = _json(data.get("prices"), [])
    return data


async def log_event(conn, box_id: int, actor: str, action: str, item_id: Optional[int] = None, **details):
    await conn.execute(
        "INSERT INTO box_events (box_id, item_id, actor, action, details) VALUES ($1, $2, $3, $4, $5)",
        box_id, item_id, actor, action, json.dumps(details, ensure_ascii=False, default=str),
    )


# --- коробки ---------------------------------------------------------------------

class BoxService:

    @staticmethod
    async def list_boxes() -> List[dict]:
        async with db.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT b.*,
                       COUNT(i.id) AS items_count,
                       COUNT(i.id) FILTER (WHERE i.status = 'paid') AS paid_count,
                       COUNT(i.id) FILTER (WHERE i.status = 'claimed') AS claimed_count,
                       COALESCE(SUM(i.amount) FILTER (WHERE i.currency = 'KZT'), 0) AS due_kzt,
                       COALESCE(SUM(i.amount) FILTER (WHERE i.currency = 'KZT' AND i.status = 'paid'), 0) AS paid_kzt,
                       COALESCE(SUM(i.amount) FILTER (WHERE i.currency = 'RUB'), 0) AS due_rub,
                       COALESCE(SUM(i.amount) FILTER (WHERE i.currency = 'RUB' AND i.status = 'paid'), 0) AS paid_rub
                FROM boxes b LEFT JOIN box_items i ON i.box_id = b.id
                GROUP BY b.id
                ORDER BY (b.status = 'closed'), b.created_at DESC
            """)
        return [_box(r) for r in rows]

    @staticmethod
    async def get(box_id: int) -> Optional[dict]:
        async with db.pool.acquire() as conn:
            return _box(await conn.fetchrow("SELECT * FROM boxes WHERE id = $1", box_id))

    @staticmethod
    async def get_by_token(token: str) -> Optional[dict]:
        async with db.pool.acquire() as conn:
            return _box(await conn.fetchrow("SELECT * FROM boxes WHERE token = $1", token))

    @staticmethod
    async def create(title: str, actor: str) -> dict:
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                for _ in range(5):
                    token = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")
                    if not await conn.fetchval("SELECT 1 FROM boxes WHERE token = $1", token):
                        break
                row = await conn.fetchrow(
                    "INSERT INTO boxes (title, token, prices, created_by) VALUES ($1, $2, $3, $4) RETURNING *",
                    title, token, json.dumps(DEFAULT_PRICES, ensure_ascii=False), actor,
                )
                await log_event(conn, row["id"], actor, "box_created", title=title)
        return _box(row)

    @staticmethod
    async def update(box_id: int, fields: Dict[str, Any], actor: str) -> Optional[dict]:
        allowed = {"title", "description", "payment_details", "deadline", "prices"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return await BoxService.get(box_id)
        sets, values = [], []
        for key, value in fields.items():
            if key == "prices":
                value = json.dumps(value, ensure_ascii=False)
            values.append(value)
            sets.append(f"{key} = ${len(values)}")
        values.append(box_id)
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"UPDATE boxes SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(values)} RETURNING *",
                    *values,
                )
                if row:
                    await log_event(conn, box_id, actor, "box_updated", fields=sorted(fields))
                    if "prices" in fields:
                        await BoxService._recalc(conn, box_id, _json(row["prices"], []))
        return _box(row)

    @staticmethod
    async def set_status(box_id: int, status: str, actor: str) -> Optional[dict]:
        if status not in BOX_STATUSES:
            raise ValueError("bad status")
        stamp = {"published": ", published_at = COALESCE(published_at, NOW())", "closed": ", closed_at = NOW()"}.get(status, "")
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    f"UPDATE boxes SET status = $1, updated_at = NOW(){stamp} WHERE id = $2 RETURNING *", status, box_id)
                if row:
                    await log_event(conn, box_id, actor, f"box_{status}")
        return _box(row)

    @staticmethod
    async def delete(box_id: int) -> bool:
        async with db.pool.acquire() as conn:
            return (await conn.execute("DELETE FROM boxes WHERE id = $1", box_id)) == "DELETE 1"

    # --- строки ----------------------------------------------------------------

    @staticmethod
    async def items(box_id: int) -> List[dict]:
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {ITEM_COLUMNS} FROM box_items WHERE box_id = $1 ORDER BY position, id", box_id)
        return [dict(r) for r in rows]

    @staticmethod
    async def get_item(item_id: int) -> Optional[dict]:
        async with db.pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {ITEM_COLUMNS}, proof_file_id FROM box_items WHERE id = $1", item_id)
        return dict(row) if row else None

    @staticmethod
    async def _next_position(conn, box_id: int) -> int:
        return (await conn.fetchval("SELECT COALESCE(MAX(position), 0) FROM box_items WHERE box_id = $1", box_id)) + 1

    @staticmethod
    async def add_items(box_id: int, rows: Iterable[dict], actor: str, source: str = "manual") -> Dict[str, int]:
        """Добавить строки. Точные дубли (тот же разбор + ник + позиции) пропускаются."""
        box = await BoxService.get(box_id)
        prices = box["prices"] if box else []
        added = skipped = 0
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                pos = await BoxService._next_position(conn, box_id)
                for row in rows:
                    username = norm_username(row.get("username"))
                    label = (row.get("order_label") or "").strip() or None
                    positions = (row.get("positions") or "").strip() or None
                    currency = row.get("currency") if row.get("currency") in CURRENCIES else "KZT"
                    exists = await conn.fetchval(
                        """SELECT 1 FROM box_items WHERE box_id = $1 AND COALESCE(order_label, '') = COALESCE($2, '')
                           AND COALESCE(username, '') = $3 AND COALESCE(positions, '') = COALESCE($4, '')""",
                        box_id, label, username, positions)
                    if exists:
                        skipped += 1
                        continue
                    amount = row.get("amount")
                    manual = amount not in (None, "")
                    if not manual:
                        amount = calc_amount(positions, currency, prices)
                    status = row.get("status") if row.get("status") in ITEM_STATUSES else "unpaid"
                    await conn.execute(
                        """INSERT INTO box_items (box_id, order_label, username, positions, currency, amount,
                               amount_manual, mark, status, paid_at, confirmed_by, position)
                           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::varchar,
                                   CASE WHEN $9::varchar = 'paid' THEN NOW() END,
                                   CASE WHEN $9::varchar = 'paid' THEN $10::varchar END, $11)""",
                        box_id, label, username or None, positions, currency,
                        int(amount) if amount not in (None, "") else None, manual,
                        (row.get("mark") or "").strip()[:20] or None, status, actor, pos)
                    pos += 1
                    added += 1
                await log_event(conn, box_id, actor, "items_added", source=source, added=added, skipped=skipped)
        return {"added": added, "skipped": skipped}

    @staticmethod
    async def add_from_orders(box_id: int, order_ids: List[str], actor: str) -> Dict[str, int]:
        async with db.pool.acquire() as conn:
            parts = await conn.fetch(
                "SELECT order_id, username, qty FROM participants WHERE order_id = ANY($1) ORDER BY order_id, username",
                list(order_ids))
            found = {r["order_id"] for r in parts}
            orders_without = [oid for oid in order_ids if oid not in found]
        box = await BoxService.get(box_id)
        unit = (box["prices"][0]["name"] if box and box["prices"] else "карта")
        rows = [{"order_label": r["order_id"], "username": r["username"],
                 "positions": positions_text(max(1, r["qty"] or 1), unit)} for r in parts]
        # разбор без участников — строка-заготовка: ник впишут вручную
        rows += [{"order_label": oid, "positions": positions_text(1, unit)} for oid in orders_without]
        result = await BoxService.add_items(box_id, rows, actor, source="orders")
        result["orders"] = len(order_ids)
        return result

    @staticmethod
    async def order_suggestions(box_id: int, q: str = "", limit: int = 12) -> List[dict]:
        """Разборы, которых ещё нет в коробке: по поиску или последние обновлённые."""
        where = ["o.order_id NOT IN (SELECT order_label FROM box_items WHERE box_id = $1 AND order_label IS NOT NULL)"]
        params: list = [box_id]
        if q.strip():
            params.append(f"%{q.strip().lstrip('#@')}%")
            where.append(f"(o.order_id ILIKE ${len(params)} OR o.client_name ILIKE ${len(params)} OR o.note ILIKE ${len(params)})")
        params.append(limit)
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT o.order_id, o.country, o.status, o.note, o.updated_at,
                           (SELECT COUNT(*) FROM participants p WHERE p.order_id = o.order_id) AS people
                    FROM orders o WHERE {' AND '.join(where)}
                    ORDER BY o.updated_at DESC NULLS LAST LIMIT ${len(params)}""", *params)
        return [dict(r) for r in rows]

    @staticmethod
    async def update_item(item_id: int, fields: Dict[str, Any], actor: str) -> Optional[dict]:
        item = await BoxService.get_item(item_id)
        if not item:
            return None
        box = await BoxService.get(item["box_id"])
        allowed = {"order_label", "username", "positions", "currency", "amount", "mark", "note"}
        changes = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "username":
                value = norm_username(value) or None
            elif key == "currency":
                value = value if value in CURRENCIES else "KZT"
            elif key == "amount":
                value = int(value) if value not in (None, "") else None
            elif isinstance(value, str):
                value = value.strip() or None
            if item.get(key) != value:
                changes[key] = value

        manual = item["amount_manual"]
        if "amount" in changes:
            manual = changes["amount"] is not None  # пустая сумма → снова считать по прайсу
        if not manual and ({"positions", "currency"} & changes.keys() or "amount" in changes):
            changes["amount"] = calc_amount(changes.get("positions", item["positions"]),
                                            changes.get("currency", item["currency"]), box["prices"])
        if not changes and manual == item["amount_manual"]:
            return item

        sets, values = [], []
        for key, value in changes.items():
            values.append(value)
            sets.append(f"{key} = ${len(values)}")
        values.append(manual)
        sets.append(f"amount_manual = ${len(values)}")
        values.append(item_id)
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    f"UPDATE box_items SET {', '.join(sets)}, updated_at = NOW() WHERE id = ${len(values)}", *values)
                await log_event(conn, item["box_id"], actor, "item_updated", item_id,
                                before={k: item.get(k) for k in changes}, after=changes,
                                after_publish=box["status"] != "draft")
        return await BoxService.get_item(item_id)

    @staticmethod
    async def delete_items(box_id: int, item_ids: List[int], actor: str) -> int:
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    "DELETE FROM box_items WHERE box_id = $1 AND id = ANY($2) RETURNING order_label, username, amount",
                    box_id, list(item_ids))
                if rows:
                    await log_event(conn, box_id, actor, "items_deleted",
                                    items=[dict(r) for r in rows])
        return len(rows)

    @staticmethod
    async def _recalc(conn, box_id: int, prices: List[dict]):
        rows = await conn.fetch(
            "SELECT id, positions, currency FROM box_items WHERE box_id = $1 AND amount_manual = FALSE", box_id)
        for r in rows:
            await conn.execute("UPDATE box_items SET amount = $1, updated_at = NOW() WHERE id = $2",
                               calc_amount(r["positions"], r["currency"], prices), r["id"])

    # --- оплаты ----------------------------------------------------------------

    @staticmethod
    async def set_item_status(item_ids: List[int], status: str, actor: str, reason: Optional[str] = None) -> List[dict]:
        """Подтвердить / отклонить / вернуть в «не оплачено». Возвращает изменённые строки."""
        if status not in ITEM_STATUSES:
            raise ValueError("bad status")
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                if status == "paid":
                    rows = await conn.fetch(
                        f"""UPDATE box_items SET status = 'paid', paid_at = NOW(), confirmed_by = $2,
                               reject_reason = NULL, updated_at = NOW()
                            WHERE id = ANY($1) AND status <> 'paid' RETURNING {ITEM_COLUMNS}""",
                        list(item_ids), actor)
                else:
                    rows = await conn.fetch(
                        f"""UPDATE box_items SET status = $2::varchar, paid_at = NULL, confirmed_by = NULL,
                               reject_reason = $3, updated_at = NOW()
                            WHERE id = ANY($1) AND status <> $2::varchar RETURNING {ITEM_COLUMNS}""",
                        list(item_ids), status, reason)
                for r in rows:
                    action = {"paid": "payment_confirmed", "unpaid": "payment_rejected" if reason else "payment_reset",
                              "claimed": "payment_claimed"}[status]
                    await log_event(conn, r["box_id"], actor, action, r["id"], username=r["username"],
                                    amount=r["amount"], currency=r["currency"], reason=reason)
        return [dict(r) for r in rows]

    @staticmethod
    async def user_items(box_id: int, username: str) -> List[dict]:
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {ITEM_COLUMNS} FROM box_items WHERE box_id = $1 AND lower(username) = $2 ORDER BY position, id",
                box_id, norm_username(username))
        return [dict(r) for r in rows]

    @staticmethod
    async def claim(box_id: int, username: str, user_id: int, file_id: str, kind: str, name: Optional[str]) -> List[dict]:
        """Клиент прислал чек: все его неоплаченные строки → «на проверке»."""
        async with db.pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    f"""UPDATE box_items SET status = 'claimed', user_id = $3, proof_file_id = $4, proof_kind = $5,
                           proof_name = $6, claimed_at = NOW(), reject_reason = NULL, updated_at = NOW()
                        WHERE box_id = $1 AND lower(username) = $2 AND status = 'unpaid' RETURNING {ITEM_COLUMNS}""",
                    box_id, norm_username(username), user_id, file_id, kind, name)
                if rows:
                    await log_event(conn, box_id, f"@{norm_username(username)}", "payment_claimed",
                                    items=[r["id"] for r in rows], proof_kind=kind)
        return [dict(r) for r in rows]

    @staticmethod
    async def set_proof_media(item_ids: List[int], file_id: str, media_id: int):
        """Связать строки с копией чека в канале-хранилище (если чек за это время не сменился)."""
        async with db.pool.acquire() as conn:
            await conn.execute(
                "UPDATE box_items SET proof_media_id = $1 WHERE id = ANY($2) AND proof_file_id = $3",
                media_id, item_ids, file_id)

    @staticmethod
    async def boxes_for_user(username: str) -> List[dict]:
        """Опубликованные коробки, где у пользователя есть строки."""
        async with db.pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT b.id, b.title, b.token, b.deadline, b.payment_details,
                       COUNT(*) FILTER (WHERE i.status = 'unpaid') AS unpaid,
                       COUNT(*) FILTER (WHERE i.status = 'claimed') AS claimed,
                       COUNT(*) FILTER (WHERE i.status = 'paid') AS paid
                FROM boxes b JOIN box_items i ON i.box_id = b.id
                WHERE b.status = 'published' AND lower(i.username) = $1
                GROUP BY b.id ORDER BY b.published_at DESC NULLS LAST
            """, norm_username(username))
        return [dict(r) for r in rows]

    # --- сводка, проверка, журнал ------------------------------------------------

    @staticmethod
    def totals(items: List[dict]) -> dict:
        out = {c: {"due": 0, "paid": 0, "claimed": 0} for c in CURRENCIES}
        counts = {s: 0 for s in ITEM_STATUSES}
        for it in items:
            counts[it["status"]] = counts.get(it["status"], 0) + 1
            amount = it.get("amount") or 0
            bucket = out.setdefault(it["currency"], {"due": 0, "paid": 0, "claimed": 0})
            bucket["due"] += amount
            if it["status"] in ("paid", "claimed"):
                bucket[it["status"]] += amount
        people = {it["username"] for it in items if it.get("username")}
        return {"currency": out, "counts": counts, "items": len(items), "people": len(people)}

    @staticmethod
    def validate(items: List[dict]) -> List[dict]:
        """Подсказки «человеческий фактор»: дубли, пустые суммы, строки без ника."""
        issues, seen = [], {}
        for it in items:
            if not it.get("username"):
                issues.append({"item_id": it["id"], "level": "error", "text": "нет @ника — клиент не найдёт себя"})
            if it.get("amount") in (None, 0):
                issues.append({"item_id": it["id"], "level": "error",
                               "text": "нет суммы — позиция не распознана, впишите сумму вручную"})
            if not it.get("order_label"):
                issues.append({"item_id": it["id"], "level": "warn", "text": "не указан номер разбора"})
            key = ((it.get("order_label") or "").lower().lstrip("#"), it.get("username") or "")
            if key[0] and key[1]:
                if key in seen:
                    issues.append({"item_id": it["id"], "level": "warn",
                                   "text": f"повтор: этот @ник уже есть в разборе {it['order_label']} — проверьте, не дубль ли"})
                seen[key] = it["id"]
        return issues

    @staticmethod
    async def events(box_id: int, limit: int = 200) -> List[dict]:
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, item_id, actor, action, details, created_at FROM box_events WHERE box_id = $1 "
                "ORDER BY created_at DESC LIMIT $2", box_id, limit)
        return [{**dict(r), "details": _json(r["details"], {})} for r in rows]

    # --- уведомления -------------------------------------------------------------

    @staticmethod
    async def recipients(box_id: int, kind: str) -> List[dict]:
        """Кому уйдёт уведомление: один человек = одно сообщение со всеми его строками."""
        items = await BoxService.items(box_id)
        wanted = {
            "invoice": ("unpaid", "claimed", "paid"),
            "reminder": ("unpaid",),
        }.get(kind, ("unpaid",))
        people: "OrderedDict[str, dict]" = OrderedDict()
        for it in items:
            if not it.get("username") or it["status"] not in wanted:
                continue
            p = people.setdefault(it["username"], {"username": it["username"], "items": [], "user_id": it.get("user_id")})
            p["items"].append(it)
            p["user_id"] = p["user_id"] or it.get("user_id")
        if not people:
            return []
        async with db.pool.acquire() as conn:
            addr = await conn.fetch(
                "SELECT DISTINCT ON (lower(username)) lower(username) AS u, user_id FROM addresses "
                "WHERE lower(username) = ANY($1) ORDER BY lower(username), updated_at DESC", list(people))
            last = await conn.fetch(
                "SELECT username, MAX(created_at) AS at FROM box_notifications "
                "WHERE box_id = $1 AND kind = $2 AND ok GROUP BY username", box_id, kind)
        addr_map = {r["u"]: r["user_id"] for r in addr}
        last_map = {r["username"]: r["at"] for r in last}
        result = []
        for name, p in people.items():
            totals = {}
            for it in p["items"]:
                if it["status"] != "paid":
                    totals[it["currency"]] = totals.get(it["currency"], 0) + (it.get("amount") or 0)
            result.append({
                "username": name,
                "user_id": p["user_id"] or addr_map.get(name),
                "items": p["items"],
                "totals": totals,
                "last_sent": last_map.get(name),
            })
        return result

    @staticmethod
    async def record_notification(box_id: int, username: str, kind: str, user_id: Optional[int],
                                  ok: bool, error: Optional[str], actor: str):
        async with db.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO box_notifications (box_id, username, kind, user_id, ok, error, sent_by) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7)", box_id, username, kind, user_id, ok, error, actor)


# --- импорт строк из Google-таблицы (копипаст) ------------------------------------

_STATUS_WORDS = {"оплачено": "paid", "не оплачено": "unpaid", "неоплачено": "unpaid", "на проверке": "claimed"}
_ORDER_RE = re.compile(r"^(#?\d{2,}|[A-Za-zА-Яа-я]{1,3}[-\s]?\d{2,})$")


def parse_sheet_paste(text: str) -> List[dict]:
    """Строки, скопированные из Google-таблицы (колонки через Tab).

    Понимает формат текущей таблицы: знак админа · номер · @ник · позиции · ₸ · ₽ · статус.
    Строка без номера наследует номер предыдущей (как в таблице, где участники разбора идут подряд).
    """
    rows, last_label, last_mark = [], None, None
    for raw in (text or "").splitlines():
        cells = [c.strip() for c in raw.split("\t")]
        if not any(cells):
            continue
        try:
            u_idx = next(i for i, c in enumerate(cells) if c.startswith("@"))
        except StopIteration:
            continue
        before, after = cells[:u_idx], cells[u_idx + 1:]
        label = next((c for c in reversed(before) if _ORDER_RE.match(c)), None)
        mark = next((c for c in before if c and not _ORDER_RE.match(c)), None)
        if label:
            last_label, last_mark = label, mark or last_mark
        else:
            label, mark = last_label, mark or last_mark
        positions = after[0] if after else ""
        status = "unpaid"
        amounts = []
        for c in after[1:]:
            low = c.lower()
            if low in _STATUS_WORDS:
                status = _STATUS_WORDS[low]
                continue
            digits = re.sub(r"[^\d]", "", c)
            amounts.append(int(digits) if digits else None)
        kzt = amounts[0] if len(amounts) > 0 else None
        rub = amounts[1] if len(amounts) > 1 else None
        currency, amount = ("RUB", rub) if (rub and not kzt) else ("KZT", kzt)
        rows.append({
            "mark": mark, "order_label": label, "username": cells[u_idx], "positions": positions,
            "currency": currency, "amount": amount, "status": status,
        })
    return rows
