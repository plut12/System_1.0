"""按当前成员权限提供 Skill 目录和能力状态，并在独立调用入口报告支持情况。"""
from uuid import UUID

from fastapi import APIRouter, Request
from app.api.deps import CTX, require

from app.modules.base import ExecutionScope
from app.modules.skills.contracts import SkillDefinition, SkillInvocation, SkillResult
from app.modules.skills.service import service

router = APIRouter(prefix="/skills", tags=["Skill"])


# 将认证上下文转换为技能作用域，成员和权限由服务器确定。
def scope(ctx, request):
    require(ctx, 'skills:use')
    return ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request.state.request_id, frozenset(ctx.permissions))


# 返回技能能力状态及当前可用范围，区分目录访问与独立执行。
@router.get("/capabilities")
def capabilities(ctx: CTX):
    require(ctx, 'skills:use')
    return {'module': 'skill', 'available': True, 'status': 'available', 'contract_version': 'v1',
            'standalone_execution_available': False, 'conversation_execution_available': True}


# 在技能使用权限下读取本组织可见定义，不返回管理专用内容。
@router.get("", response_model=list[SkillDefinition])
async def list_skills(request: Request, ctx: CTX):
    return await service.list_available(scope(ctx, request))


# 委托技能服务处理独立调用；尚未接入的执行方式返回明确错误。
@router.post("/{skill_id}/invoke", response_model=SkillResult, responses={501: {"description": "技能执行尚未实现"}})
async def invoke(skill_id: UUID, body: SkillInvocation, request: Request, ctx: CTX):
    return await service.invoke(scope(ctx, request), skill_id, body)
