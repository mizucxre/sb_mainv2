"""API «Активность клиентов»: сводка и лента действий в боте и мини-аппе."""
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends

from app.database import db
from app.services.activity import ACTIONS, SOURCES

from .core import require, to_jsonable

router = APIRouter(prefix="/api")
PAGE = 50
TZ = "Asia/Almaty"


@router.get("/activity/summary")
async def activity_summary(admin: dict = Depends(require("reports.view"))):
    async with db.pool.acquire() as conn:
        stats = await conn.fetchrow("""
            SELECT
              COUNT(DISTINCT user_id) FILTER (WHERE created_at > NOW() - INTERVAL '24 hours') AS users_24h,
              COUNT(*) FILTER (WHERE created_at > NOW() - INTERVAL '24 hours') AS events_24h,
              COUNT(DISTINCT user_id) FILTER (WHERE created_at > NOW() - INTERVAL '7 days') AS users_7d,
              COUNT(DISTINCT user_id) FILTER (WHERE created_at > NOW() - INTERVAL '30 days') AS users_30d,
              COUNT(DISTINCT user_id) FILTER (WHERE source = 'app' AND created_at > NOW() - INTERVAL '7 days') AS app_users_7d,
              COUNT(DISTINCT user_id) FILTER (WHERE source = 'bot' AND created_at > NOW() - INTERVAL '7 days') AS bot_users_7d
            FROM client_events WHERE created_at > NOW() - INTERVAL '30 days'""")
        new_7d = await conn.fetchval("""
            SELECT COUNT(*) FROM (SELECT user_id, MIN(created_at) AS first FROM client_events GROUP BY user_id) t
            WHERE first > NOW() - INTERVAL '7 days'""")
        bot_known = await conn.fetchval("SELECT COUNT(*) FROM tg_users")
        daily = await conn.fetch(f"""
            SELECT (created_at AT TIME ZONE '{TZ}')::date AS d,
                   COUNT(DISTINCT user_id) AS users,
                   COUNT(DISTINCT user_id) FILTER (WHERE source = 'app') AS app_users,
                   COUNT(*) AS events
            FROM client_events WHERE created_at > NOW() - INTERVAL '15 days'
            GROUP BY d ORDER BY d""")
        top_actions = await conn.fetch("""
            SELECT source, action, COUNT(*) AS n, COUNT(DISTINCT user_id) AS users
            FROM client_events WHERE created_at > NOW() - INTERVAL '7 days'
            GROUP BY source, action ORDER BY n DESC LIMIT 10""")
        top_users = await conn.fetch("""
            SELECT username, COUNT(*) AS n, MAX(created_at) AS last
            FROM client_events WHERE created_at > NOW() - INTERVAL '7 days' AND username IS NOT NULL
            GROUP BY username ORDER BY n DESC LIMIT 8""")
    by_day = {r["d"]: dict(r) for r in daily}
    today = datetime.now(timezone(timedelta(hours=5))).date()
    days = []
    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        r = by_day.get(d, {})
        days.append({"date": d, "users": r.get("users", 0), "app_users": r.get("app_users", 0), "events": r.get("events", 0)})
    return to_jsonable({
        "stats": {**dict(stats), "new_7d": new_7d, "bot_known": bot_known},
        "days": days,
        "top_actions": [dict(r) for r in top_actions],
        "top_users": [dict(r) for r in top_users],
        "actions": ACTIONS,
        "sources": SOURCES,
    })


@router.get("/activity")
async def activity_feed(source: str = "", action: str = "", q: str = "", page: int = 1,
                        admin: dict = Depends(require("reports.view"))):
    where, params = [], []
    if source in SOURCES:
        params.append(source)
        where.append(f"e.source = ${len(params)}")
    if action in ACTIONS:
        params.append(action)
        where.append(f"e.action = ${len(params)}")
    if q.strip():
        params.append(f"%{q.strip().lstrip('@').lower()}%")
        where.append(f"e.username LIKE ${len(params)}")
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    page = max(1, min(page, 200))
    async with db.pool.acquire() as conn:
        rows = await conn.fetch(f"""
            SELECT e.id, e.user_id, e.username, e.source, e.action, e.detail, e.created_at, u.first_name
            FROM client_events e LEFT JOIN tg_users u ON u.user_id = e.user_id
            {sql_where} ORDER BY e.created_at DESC, e.id DESC LIMIT {PAGE + 1} OFFSET {(page - 1) * PAGE}""", *params)
    return to_jsonable({"events": [dict(r) for r in rows[:PAGE]], "page": page, "more": len(rows) > PAGE})
