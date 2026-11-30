"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import course_payment, resource

# 专用路由必须先于通用 /api/{module} 注册，避免动态段抢先匹配。
ROUTERS = [course_payment, resource]
