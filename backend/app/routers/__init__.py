"""业务路由汇总：专用补采闭环路由优先注册，通用资源路由按模块 key 分派。"""
from app.routers import resource, supplement

ROUTERS = [supplement.router, resource.router]
