from .box_handlers import register as register_boxes
from .callback_handlers import register as register_callbacks
from .client_handlers import register as register_clients
from .media_handlers import register as register_media
from .miniapp_handlers import register as register_miniapp

def register_handlers(application):
    """Регистрация всех хэндлеров (коробки и мини-апп — первыми: у них узкие фильтры)"""
    register_media(application)
    register_miniapp(application)
    register_boxes(application)
    register_callbacks(application)
    register_clients(application)
