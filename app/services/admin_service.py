import logging
import secrets
from typing import List, Optional

from app.database import db
from app.models import AdminUser, AdminUserCreate, AdminUserUpdate
from app.utils.security import hash_password, verify_password

logger = logging.getLogger(__name__)

SUPER_ADMIN_ROLE_NAME = "Супер-администратор"

_USER_COLUMNS = (
    "id, username, email, password_hash, role_id, avatar_url, "
    "is_active, last_login, created_at, updated_at"
)


def _to_user(row) -> Optional[AdminUser]:
    return AdminUser(**dict(row)) if row else None


class AdminService:

    @staticmethod
    async def initialize_admin_user():
        """Создать первого супер-админа, только если администраторов в базе ещё нет.

        Раньше здесь при отсутствии пользователя `admin` каждый рестарт заново
        создавал admin/admin123 — это была дыра. Теперь существующие данные не трогаем.
        """
        from app.config import ADMIN_DEFAULT_PASSWORD

        try:
            async with db.pool.acquire() as conn:
                count = await conn.fetchval("SELECT COUNT(*) FROM admin_users")
                if count:
                    return

                role_id = await conn.fetchval(
                    "SELECT id FROM roles WHERE name = $1", SUPER_ADMIN_ROLE_NAME
                )
                password = ADMIN_DEFAULT_PASSWORD
                if not password:
                    password = secrets.token_urlsafe(12)
                    logger.warning(
                        "Создан первый администратор 'admin' со случайным паролем: %s "
                        "— войдите и смените его в профиле.", password
                    )
                await conn.execute(
                    "INSERT INTO admin_users (username, password_hash, role_id, is_active) "
                    "VALUES ('admin', $1, $2, TRUE)",
                    hash_password(password), role_id,
                )
                logger.info("Default super admin created")
        except Exception as e:
            logger.error(f"Error initializing admin user: {e}")

    @staticmethod
    async def authenticate_user(username: str, password: str) -> Optional[AdminUser]:
        """Аутентификация пользователя"""
        try:
            async with db.pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"SELECT {_USER_COLUMNS} FROM admin_users WHERE username = $1 AND is_active = TRUE",
                    username,
                )
            if not row or not verify_password(password, row["password_hash"]):
                return None
            return _to_user(row)
        except Exception as e:
            logger.error(f"Error authenticating user {username}: {e}")
            return None

    @staticmethod
    async def get_user_by_id(user_id: int) -> Optional[AdminUser]:
        try:
            async with db.pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"SELECT {_USER_COLUMNS} FROM admin_users WHERE id = $1", user_id
                )
            return _to_user(row)
        except Exception as e:
            logger.error(f"Error getting user by id {user_id}: {e}")
            return None

    @staticmethod
    async def get_user_by_username(username: str) -> Optional[AdminUser]:
        try:
            async with db.pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"SELECT {_USER_COLUMNS} FROM admin_users WHERE username = $1", username
                )
            return _to_user(row)
        except Exception as e:
            logger.error(f"Error getting user by username {username}: {e}")
            return None

    @staticmethod
    async def get_all_users() -> List[dict]:
        """Все администраторы с названиями ролей (без хэшей паролей)."""
        try:
            async with db.pool.acquire() as conn:
                rows = await conn.fetch('''
                    SELECT au.id, au.username, au.email, au.role_id, au.avatar_url,
                           au.is_active, au.last_login, au.created_at, au.updated_at,
                           COALESCE(r.name, 'Не назначена') AS role_name
                    FROM admin_users au
                    LEFT JOIN roles r ON au.role_id = r.id
                    ORDER BY au.created_at DESC
                ''')
            return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Error getting all users: {e}")
            return []

    @staticmethod
    async def create_user(user_data: AdminUserCreate) -> AdminUser:
        """Создать нового администратора"""
        async with db.pool.acquire() as conn:
            role_id = user_data.role_id
            if role_id is None:
                role_id = await conn.fetchval(
                    "SELECT id FROM roles WHERE is_default = TRUE ORDER BY id LIMIT 1"
                )
            row = await conn.fetchrow(
                f'''
                INSERT INTO admin_users (username, email, password_hash, role_id, avatar_url)
                VALUES ($1, $2, $3, $4, NULL)
                RETURNING {_USER_COLUMNS}
                ''',
                user_data.username, user_data.email or None,
                hash_password(user_data.password), role_id,
            )
        return _to_user(row)

    @staticmethod
    async def update_user(user_id: int, user_data: AdminUserUpdate) -> Optional[AdminUser]:
        """Обновить администратора (только переданные поля)."""
        try:
            fields, values = [], []

            def add(column, value):
                values.append(value)
                fields.append(f"{column} = ${len(values)}")

            if user_data.email is not None:
                add("email", user_data.email or None)
            if user_data.role_id is not None:
                add("role_id", user_data.role_id)
            if user_data.avatar_url is not None:
                add("avatar_url", user_data.avatar_url or None)
            if user_data.is_active is not None:
                add("is_active", user_data.is_active)
            if user_data.password:
                add("password_hash", hash_password(user_data.password))

            if not fields:
                return await AdminService.get_user_by_id(user_id)

            values.append(user_id)
            async with db.pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"UPDATE admin_users SET {', '.join(fields)}, updated_at = NOW() "
                    f"WHERE id = ${len(values)} RETURNING {_USER_COLUMNS}",
                    *values,
                )
            return _to_user(row)
        except Exception as e:
            logger.error(f"Error updating user {user_id}: {e}")
            return None

    @staticmethod
    async def delete_user(user_id: int) -> bool:
        try:
            async with db.pool.acquire() as conn:
                result = await conn.execute("DELETE FROM admin_users WHERE id = $1", user_id)
            return result == "DELETE 1"
        except Exception as e:
            logger.error(f"Error deleting user {user_id}: {e}")
            return False

    @staticmethod
    async def update_last_login(user_id: int) -> bool:
        try:
            async with db.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE admin_users SET last_login = NOW() WHERE id = $1", user_id
                )
            return True
        except Exception as e:
            logger.error(f"Error updating last login for user {user_id}: {e}")
            return False

    @staticmethod
    async def change_password(user_id: int, current_password: str, new_password: str) -> bool:
        try:
            async with db.pool.acquire() as conn:
                current_hash = await conn.fetchval(
                    "SELECT password_hash FROM admin_users WHERE id = $1", user_id
                )
                if not current_hash or not verify_password(current_password, current_hash):
                    return False
                await conn.execute(
                    "UPDATE admin_users SET password_hash = $1, updated_at = NOW() WHERE id = $2",
                    hash_password(new_password), user_id,
                )
            return True
        except Exception as e:
            logger.error(f"Error changing password for user {user_id}: {e}")
            return False
