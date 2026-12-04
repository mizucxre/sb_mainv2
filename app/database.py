import asyncpg
import os
from typing import Optional

class Database:
    def __init__(self):
        self.pool: Optional[asyncpg.Pool] = None
    
    async def connect(self):
        """Подключение к Neon PostgreSQL"""
        database_url = os.getenv("NEON_DATABASE_URL")
        if not database_url:
            raise ValueError("NEON_DATABASE_URL not set in environment variables")
        
        self.pool = await asyncpg.create_pool(database_url, min_size=1, max_size=10, command_timeout=60)
        await self.init_tables()
    
    async def init_tables(self):
        """Инициализация таблиц"""
        async with self.pool.acquire() as conn:
            # Таблица ролей
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS roles (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) NOT NULL UNIQUE,
                    description TEXT,
                    permissions JSONB NOT NULL DEFAULT '[]',
                    is_default BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')

            # Таблица администраторов
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS admin_users (
                    id SERIAL PRIMARY KEY,
                    username VARCHAR(100) UNIQUE NOT NULL,
                    email VARCHAR(255) UNIQUE,
                    password_hash VARCHAR(255) NOT NULL,
                    role_id INTEGER REFERENCES roles(id),
                    avatar_url VARCHAR(500),
                    is_active BOOLEAN DEFAULT TRUE,
                    last_login TIMESTAMPTZ,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            
            # Таблица чата администраторов
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS admin_chat_messages (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
                    message TEXT NOT NULL,
                    is_system BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            
            # Таблица заказов
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    order_id VARCHAR(50) UNIQUE NOT NULL,
                    client_name TEXT,
                    phone VARCHAR(20),
                    origin VARCHAR(100),
                    status VARCHAR(100) NOT NULL,
                    note TEXT,
                    country VARCHAR(10),
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            
            # Таблица участников
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS participants (
                    id SERIAL PRIMARY KEY,
                    order_id VARCHAR(50) NOT NULL,
                    username VARCHAR(100) NOT NULL,
                    paid BOOLEAN DEFAULT FALSE,
                    qty INTEGER,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE(order_id, username)
                )
            ''')
            
            # Таблица адресов
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS addresses (
                    user_id BIGINT PRIMARY KEY,
                    username VARCHAR(100),
                    full_name TEXT NOT NULL,
                    phone VARCHAR(20) NOT NULL,
                    city VARCHAR(100) NOT NULL,
                    address TEXT NOT NULL,
                    postcode VARCHAR(20) NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            
            # Таблица подписок
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS subscriptions (
                    user_id BIGINT,
                    order_id VARCHAR(50),
                    last_sent_status VARCHAR(100),
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (user_id, order_id)
                )
            ''')
            
            

            

            # Таблица групп
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS groups (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) NOT NULL UNIQUE,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            
            # Таблица связи групп и заказов
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS group_orders (
                    group_id INTEGER REFERENCES groups(id) ON DELETE CASCADE,
                    order_id VARCHAR(50) REFERENCES orders(order_id) ON DELETE CASCADE,
                    PRIMARY KEY (group_id, order_id)
                )
            ''')

            # ---- Коробки: общая доставка из-за рубежа в Казахстан (новые таблицы) ----
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS boxes (
                    id SERIAL PRIMARY KEY,
                    title VARCHAR(200) NOT NULL,
                    token VARCHAR(32) NOT NULL UNIQUE,
                    status VARCHAR(20) NOT NULL DEFAULT 'draft',
                    description TEXT,
                    payment_details TEXT,
                    deadline DATE,
                    prices JSONB NOT NULL DEFAULT '[]',
                    created_by VARCHAR(100),
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    published_at TIMESTAMPTZ,
                    closed_at TIMESTAMPTZ
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS box_items (
                    id SERIAL PRIMARY KEY,
                    box_id INTEGER NOT NULL REFERENCES boxes(id) ON DELETE CASCADE,
                    order_label VARCHAR(60),
                    username VARCHAR(100),
                    positions TEXT,
                    currency VARCHAR(3) NOT NULL DEFAULT 'KZT',
                    amount INTEGER,
                    amount_manual BOOLEAN NOT NULL DEFAULT FALSE,
                    mark VARCHAR(20),
                    status VARCHAR(20) NOT NULL DEFAULT 'unpaid',
                    user_id BIGINT,
                    proof_file_id TEXT,
                    proof_kind VARCHAR(20),
                    proof_name TEXT,
                    claimed_at TIMESTAMPTZ,
                    paid_at TIMESTAMPTZ,
                    confirmed_by VARCHAR(100),
                    reject_reason TEXT,
                    note TEXT,
                    position INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS box_events (
                    id SERIAL PRIMARY KEY,
                    box_id INTEGER NOT NULL REFERENCES boxes(id) ON DELETE CASCADE,
                    item_id INTEGER,
                    actor VARCHAR(100),
                    action VARCHAR(40) NOT NULL,
                    details JSONB NOT NULL DEFAULT '{}',
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS box_notifications (
                    id SERIAL PRIMARY KEY,
                    box_id INTEGER NOT NULL REFERENCES boxes(id) ON DELETE CASCADE,
                    username VARCHAR(100) NOT NULL,
                    kind VARCHAR(30) NOT NULL,
                    user_id BIGINT,
                    ok BOOLEAN NOT NULL DEFAULT FALSE,
                    error TEXT,
                    sent_by VARCHAR(100),
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            # ---- Синхронизация статусов из Telegram-группы (новые таблицы) ----
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS tg_status_posts (
                    chat VARCHAR(100) NOT NULL,
                    message_id INTEGER NOT NULL,
                    order_number VARCHAR(20) NOT NULL,
                    admin_mark VARCHAR(20),
                    status_text TEXT,
                    country VARCHAR(3),
                    mapped_status VARCHAR(100),
                    photo_url TEXT,
                    posted_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (chat, message_id)
                )
            ''')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS tg_sync_state (
                    chat VARCHAR(100) PRIMARY KEY,
                    last_message_id INTEGER NOT NULL DEFAULT 0,
                    last_run_at TIMESTAMPTZ,
                    last_run_by VARCHAR(100)
                )
            ''')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_tg_posts_number ON tg_status_posts(order_number, message_id DESC)')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS tg_pay_posts (
                    chat VARCHAR(100) NOT NULL,
                    message_id INTEGER NOT NULL,
                    order_id VARCHAR(50) NOT NULL,
                    country VARCHAR(3),
                    order_number VARCHAR(20),
                    admin_mark VARCHAR(20),
                    participants JSONB NOT NULL DEFAULT '[]',
                    posted_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (chat, message_id)
                )
            ''')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_tg_pay_order ON tg_pay_posts(order_id, message_id DESC)')

            # ---- Хранилище фото/файлов в приватном Telegram-канале (новая таблица и колонка) ----
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS media (
                    id SERIAL PRIMARY KEY,
                    kind VARCHAR(20) NOT NULL,
                    file_id TEXT NOT NULL,
                    file_unique_id VARCHAR(100),
                    mime VARCHAR(100),
                    name TEXT,
                    size INTEGER,
                    source VARCHAR(30) NOT NULL,
                    ref VARCHAR(120),
                    storage_chat_id BIGINT,
                    storage_message_id BIGINT,
                    created_by VARCHAR(100),
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_media_ref ON media(ref)')
            await conn.execute('ALTER TABLE box_items ADD COLUMN IF NOT EXISTS proof_media_id INTEGER')

            # ---- Мини-апп: вход админов через Telegram (новые колонки и таблица) ----
            await conn.execute('ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS telegram_id BIGINT')
            await conn.execute('ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS telegram_username VARCHAR(100)')
            await conn.execute('ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS tg_access BOOLEAN NOT NULL DEFAULT TRUE')
            await conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_admin_users_tg ON admin_users(telegram_id) WHERE telegram_id IS NOT NULL')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS admin_tg_links (
                    code VARCHAR(40) PRIMARY KEY,
                    admin_id INTEGER NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
                    created_by VARCHAR(100),
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    expires_at TIMESTAMPTZ NOT NULL,
                    used_at TIMESTAMPTZ
                )
            ''')

            # ---- Три этапа у клиента вместо статусов разбора (новые колонки и таблицы) ----
            # выкуплен — участник появился в посте t.me/seabluupay; оплата коробки — разбор в
            # опубликованной коробке; получил — клиент отметил сам (received_at)
            await conn.execute('ALTER TABLE participants ADD COLUMN IF NOT EXISTS received_at TIMESTAMPTZ')
            await conn.execute('ALTER TABLE participants ADD COLUMN IF NOT EXISTS notified_at TIMESTAMPTZ')
            await conn.execute('ALTER TABLE participants ADD COLUMN IF NOT EXISTS amount JSONB')
            await conn.execute('ALTER TABLE participants ADD COLUMN IF NOT EXISTS line TEXT')
            await conn.execute("ALTER TABLE tg_pay_posts ADD COLUMN IF NOT EXISTS photos JSONB NOT NULL DEFAULT '[]'")
            await conn.execute('ALTER TABLE tg_pay_posts ADD COLUMN IF NOT EXISTS text TEXT')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS tg_users (
                    user_id BIGINT PRIMARY KEY,
                    username VARCHAR(100),
                    first_name TEXT,
                    last_seen TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_tg_users_username ON tg_users(lower(username))')
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS app_migrations (
                    name VARCHAR(100) PRIMARY KEY,
                    applied_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            await self._migrate_stages_v1(conn)

            # ---- Журнал действий клиентов в боте и мини-аппе (новая таблица) ----
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS client_events (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT,
                    username VARCHAR(100),
                    source VARCHAR(10) NOT NULL,
                    action VARCHAR(40) NOT NULL,
                    detail VARCHAR(200),
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_client_events_created ON client_events(created_at DESC)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_client_events_user ON client_events(user_id, created_at DESC)')

            # ---- Реестры отправки по Казахстану (новая таблица) ----
            await conn.execute('''
                CREATE TABLE IF NOT EXISTS registries (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    source_url TEXT,
                    source_text TEXT,
                    items JSONB NOT NULL DEFAULT '[]',
                    created_by VARCHAR(100),
                    updated_by VARCHAR(100),
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            ''')

            await conn.execute('CREATE INDEX IF NOT EXISTS idx_box_items_box ON box_items(box_id)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_box_items_username ON box_items(lower(username))')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_box_events_box ON box_events(box_id, created_at)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_box_notif_box ON box_notifications(box_id, username, kind)')

            # Индексы для производительности
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_orders_order_id ON orders(order_id)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_participants_order_id ON participants(order_id)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_participants_username ON participants(username)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_subscriptions_user_id ON subscriptions(user_id)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_admin_users_username ON admin_users(username)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_admin_chat_created_at ON admin_chat_messages(created_at)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_admin_users_role_id ON admin_users(role_id)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_roles_name ON roles(name)')
            await conn.execute('CREATE INDEX IF NOT EXISTS idx_groups_created_at ON groups(created_at)')

    async def _migrate_stages_v1(self, conn):
        """Один раз при переходе на три этапа: перенос «получен заказчиком» в «получил»,
        старые участники считаются уже уведомлёнными (не рассылаем по архиву),
        известные Telegram ID клиентов — в tg_users для уведомлений."""
        if await conn.fetchval("SELECT 1 FROM app_migrations WHERE name = 'stages_v1'"):
            return
        async with conn.transaction():
            await conn.execute("""
                UPDATE participants p SET received_at = COALESCE(o.updated_at, NOW())
                FROM orders o
                WHERE o.order_id = p.order_id AND o.status = '✅ получен заказчиком' AND p.received_at IS NULL""")
            await conn.execute("UPDATE participants SET notified_at = NOW() WHERE notified_at IS NULL")
            await conn.execute("""
                INSERT INTO tg_users (user_id, username, last_seen)
                SELECT DISTINCT ON (user_id) user_id, lower(username), updated_at FROM (
                    SELECT user_id, username, updated_at FROM addresses WHERE user_id IS NOT NULL AND username <> ''
                    UNION ALL
                    SELECT user_id, username, updated_at FROM box_items WHERE user_id IS NOT NULL AND username IS NOT NULL
                ) s ORDER BY user_id, updated_at DESC
                ON CONFLICT (user_id) DO NOTHING""")
            await conn.execute("INSERT INTO app_migrations (name) VALUES ('stages_v1')")


# Глобальный экземпляр базы данных
db = Database()
