"""按当前用户的权限返回已注册工具及其可用状态，供前端工具目录展示。

此接口仅供已认证用户查询目录，工具安装或执行不经由此路由。
"""
from fastapi import APIRouter

from app.api.deps import CTX, DB, require
from app.modules.tools.contracts import ToolDefinition
from app.modules.tools.service import catalog

router = APIRouter(prefix='/tools', tags=['Tool'])


# 按当前认证权限返回代码注册的工具目录，不接受任意脚本或动态入口。
@router.get('', response_model=list[ToolDefinition])
def list_tools(ctx: CTX, db: DB):
    from app.services.execution_policy import org_policy

    require(ctx, 'agents:use')
    _, policy = org_policy(db, ctx.org_id)
    items = catalog(ctx.permissions, sandbox_enabled=policy.allow_sandbox_compute and
                    not {'read', 'personal_artifact', 'sandbox_compute'}.intersection(policy.deny_effects))
    from app.modules.agents.code_tasks import available
    if available(db, ctx):
        items.append(ToolDefinition(key='sandbox_code', name='自主编程', category='数据处理',
            description='在批准范围内编写、运行和修正 Python，处理个人表格和文本附件。',
            icon='workflow', output_formats=['XLSX','CSV','PNG','MD','TXT'], available=True,
            invocation_mode='planner'))
    return items
