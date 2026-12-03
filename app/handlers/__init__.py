from .box_handlers import register as register_boxes
from .callback_handlers import register as register_callbacks
from .client_handlers import register as register_clients

def register_handlers(application):
    """Регистрация всех хэндлеров (коробки — первыми: у них узкие фильтры)"""
    register_boxes(application)
    register_callbacks(application)
    register_clients(application)
