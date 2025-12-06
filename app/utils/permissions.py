import logging
from fastapi import HTTPException, Request
from typing import List, Callable
from app.services.role_service import RoleService

logger = logging.getLogger(__name__)

class PermissionChecker:
    """Middleware для проверки разрешений"""
    
    # Константы для названий ролей
    SUPER_ADMIN_ROLE = "Супер-администратор"
    ADMIN_ROLE = "Администратор"
    MANAGER_ROLE = "Менеджер"
    VIEWER_ROLE = "Наблюдатель"
    
    # Маппинг URL -> разрешения
    PERMISSION_MAP = {
        # Заказы
        "/admin/orders": "orders.view",
        "/admin/api/orders": "orders.view",
        "/admin/orders/new": "orders.create",
        "/admin/orders/{order_id}/edit": "orders.edit",
        "/admin/api/orders/create": "orders.create",
        "/admin/api/orders/{order_id}": "orders.edit",
        "/admin/api/orders/{order_id}/delete": "orders.delete",
        "/admin/api/orders/bulk-update-status": "orders.edit",
        "/admin/api/orders/bulk-delete": "orders.delete",
        
        # Участники
        "/admin/participants": "participants.view",
        "/admin/api/participants": "participants.view",
        "/admin/api/participants/{order_id}/{username}/paid": "participants.edit",
        
        # Адреса
        "/admin/addresses": "addresses.view",
        "/admin/api/addresses": "addresses.view",
        "/admin/api/addresses/export/xlsx": "addresses.export",
        
        # Отчеты
        "/admin/reports": "reports.view",
        "/admin/api/reports/analytics": "reports.view",
        "/admin/api/reports/export/{report_type}": "reports.export",
        "/admin/api/stats": "reports.view",
        
        # Рассылки
        "/admin/broadcast": "broadcast.send",
        "/admin/api/broadcast/unpaid": "broadcast.send",
        "/admin/api/broadcast/reminder": "broadcast.send",
        "/admin/api/broadcast/all": "broadcast.send",
        
        # Администраторы
        "/admin/admin-users": "admin_users.view",
        "/admin/admin-users/new": "admin_users.create",
        "/admin/admin-users/{user_id}/edit": "admin_users.edit",
        "/admin/api/admin/users": "admin_users.view",
        "/admin/api/admin/users/{user_id}": "admin_users.edit",
        "/admin/api/admin/users/{user_id}/delete": "admin_users.delete",
        
        # Настройки
        "/admin/settings": "settings.view",
        "/admin/api/settings": "settings.view",
    }
    
    @staticmethod
    def get_required_permission(request: Request) -> str:
        """Получить требуемое разрешение для текущего запроса"""
        path = request.url.path
        
        # Проверяем точное совпадение
        if path in PermissionChecker.PERMISSION_MAP:
            return PermissionChecker.PERMISSION_MAP[path]
        
        # Проверяем совпадение с параметрами
        for pattern, permission in PermissionChecker.PERMISSION_MAP.items():
            if "{" in pattern and "}" in pattern:
                # Простая проверка паттерна с параметрами
                pattern_parts = pattern.split("/")
                path_parts = path.split("/")
                
                if len(pattern_parts) == len(path_parts):
                    match = True
                    for i in range(len(pattern_parts)):
                        if pattern_parts[i].startswith("{") and pattern_parts[i].endswith("}"):
                            continue
                        if pattern_parts[i] != path_parts[i]:
                            match = False
                            break
                    
                    if match:
                        return permission
        
        # Разрешение по умолчанию для защищенных эндпоинтов
        if path and path != "/admin/login" and path != "/admin/logout":
            return "admin_access"
        
        return None
    
    @staticmethod
    async def check_permission(request: Request, current_admin: dict) -> bool:
        """Проверить разрешение для текущего пользователя"""
        try:
            # Супер-админы имеют все права
            if current_admin.get("role") == PermissionChecker.SUPER_ADMIN_ROLE:
                return True
            
            required_permission = PermissionChecker.get_required_permission(request)
            
            # Если разрешение не требуется
            if not required_permission:
                return True
            
            # Получаем разрешения пользователя
            user_permissions = current_admin.get("permissions", [])
            
            # Проверяем разрешение
            return RoleService.check_permission(user_permissions, required_permission)
            
        except Exception as e:
            logger.error(f"Error checking permission: {e}")
            return False
    
    @staticmethod
    async def require_permission(request: Request, current_admin: dict):
        """Проверить разрешение и выбросить исключение если нет доступа"""
        has_permission = await PermissionChecker.check_permission(request, current_admin)
        
        if not has_permission:
            raise HTTPException(
                status_code=403, 
                detail="Недостаточно прав для выполнения этого действия"
            )
        
        return current_admin

# Декораторы для проверки разрешений
def require_permission(permission: str):
    """Декоратор для проверки конкретного разрешения"""
    def decorator(func):
        async def wrapper(*args, **kwargs):
            request = None
            current_admin = None
            
            # Ищем request и current_admin в аргументах
            for arg in args:
                if isinstance(arg, Request):
                    request = arg
                elif isinstance(arg, dict) and "user_id" in arg:
                    current_admin = arg
            
            for key, value in kwargs.items():
                if isinstance(value, Request):
                    request = value
                elif isinstance(value, dict) and "user_id" in value:
                    current_admin = value
            
            if not request or not current_admin:
                raise HTTPException(status_code=500, detail="Permission check failed")
            
            # Супер-админы имеют все права
            if current_admin.get("role") == PermissionChecker.SUPER_ADMIN_ROLE:
                return await func(*args, **kwargs)
            
            user_permissions = current_admin.get("permissions", [])
            
            if not RoleService.check_permission(user_permissions, permission):
                raise HTTPException(
                    status_code=403, 
                    detail=f"Недостаточно прав: {permission}"
                )
            
            return await func(*args, **kwargs)
        
        return wrapper
    return decorator
