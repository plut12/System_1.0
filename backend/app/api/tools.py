"""按当前用户的权限返回已注册工具及其可用状态，供前端工具目录展示。

此接口仅供已认证用户查询目录，工具安装或执行不经由此路由。
"""
from fastapi import APIRouter

from app.api.deps import CTX, require
from app.modules.tools.contracts import ToolDefinition
from app.modules.tools.service import catalog

router = APIRouter(prefix='/tools', tags=['Tool'])


# 按当前认证权限返回代码注册的工具目录，不接受任意脚本或动态入口。
@router.get('', response_model=list[ToolDefinition])
def list_tools(ctx: CTX):
    require(ctx, 'agents:use')
    return catalog(ctx.permissions)
