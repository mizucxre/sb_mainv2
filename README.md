# SEABLUU — бот и админка

Telegram-бот для отслеживания заказов SEABLUU (выкуп из Кореи и Китая с доставкой по Казахстану)
и веб-админка для команды. Деплой — Coolify (Dockerfile), домен `seabluu.webtap.kz`.

- `/telegram`, `/telegram_admin` — вебхуки основного и админского ботов
- `/admin/` — веб-админка
- `/health` — проверка БД и бота

## Стек

Python 3.11 · FastAPI · python-telegram-bot 21 · asyncpg + PostgreSQL (Neon) · Jinja2 + Alpine.js · Tailwind CSS 3

## Переменные окружения

| Переменная | Обязательна | Назначение |
| --- | --- | --- |
| `BOT_TOKEN` | да | токен основного бота |
| `ADMIN_BOT_TOKEN` | нет | токен админского бота |
| `ADMIN_GROUP_ID` | нет | чат админов для админского бота |
| `NEON_DATABASE_URL` | да | строка подключения PostgreSQL |
| `PUBLIC_URL` | да | публичный адрес (`https://seabluu.webtap.kz`) для вебхуков |
| `SECRET_KEY` | **да** | ключ подписи сессий админки (длинная случайная строка). Без него ключ генерируется при каждом старте и всех разлогинивает |
| `ADMIN_DEFAULT_PASSWORD` | нет | пароль первого супер-админа `admin` — используется, только если в базе нет ни одного администратора. Если не задан — генерируется и пишется в лог |
| `CHANNEL_USERNAME` | нет | канал магазина, по умолчанию `@seabluushop` |

Сгенерировать `SECRET_KEY`:

```
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## Структура админки

```
app/admin/
  __init__.py      FastAPI-приложение, обработка ошибок (401 → логин, 403/404 → страница)
  core.py          авторизация, проверка прав require("perm"), рендер, защита от перебора паролей
  pages.py         HTML-страницы, вход/выход
  api_orders.py    заказы, группы, импорт из Excel
  api_people.py    участники, адреса
  api_broadcast.py рассылки (фоновые задачи с прогрессом)
  api_reports.py   дашборд, аналитика, выгрузки xlsx
  api_team.py      администраторы, роли, профиль, чат команды
app/services/notify.py  отправка сообщений клиентам (экранирование, лимиты Telegram)
app/templates/          страницы (base.html — общий каркас)
app/static/css/app.src.css → app.css (Tailwind)
docs/ADMIN_DESIGN.md    дизайн-система
```

Права: у каждой роли список разрешений (`orders.view`, `orders.delete`, `broadcast.send`, …),
супер-администратор имеет всё. Каждый API-эндпоинт проверяет своё разрешение на сервере.

## Разработка

```
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
npm install
npm run watch:css      # пересборка CSS при правке шаблонов
```

`app/static/css/app.css` собирается Tailwind и **коммитится** — Docker-образ ничего не собирает.
После правки шаблонов обязательно `npm run build:css`, иначе новые классы не появятся.

## База данных

Таблицы создаются автоматически (`CREATE TABLE IF NOT EXISTS`), существующие данные не изменяются:
`orders`, `participants`, `addresses`, `subscriptions`, `groups`, `group_orders`,
`admin_users`, `roles`, `admin_chat_messages`.
