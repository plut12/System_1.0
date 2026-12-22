"""按当前成员权限提供 Skill 目录和能力状态，并在独立调用入口报告支持情况。"""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import select
from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.models.capability_packages import CapabilityPackage

from app.modules.base import ExecutionScope
from app.modules.skills.contracts import SkillDefinition, SkillInvocation, SkillResult
from app.modules.skills.service import service
from app.modules.skills.discovery import AutoPreference, preference
from app.services import chat_skills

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


@router.get('/catalog')
def catalog(db: DB, ctx: CTX, q: str = Query('', max_length=100),
            mode: Literal['ask', 'plan'] | None = None,
            cursor: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100)):
    require(ctx, 'skills:use')
    term = q.strip().casefold()
    items = [item for item in chat_skills.choices(db, ctx) if (not mode or mode in item['usage_modes'])
             and (not term or any(term in item[key].casefold() for key in ('key', 'name', 'description')))]
    end = cursor + limit
    return {'items': items[cursor:end], 'next_cursor': end if end < len(items) else None}


def _catalog_entry(skill_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    entry = next(chat_skills.catalog_entries(db, ctx, skill_id), None)
    if not entry:
        fail(404, 'SKILL_NOT_FOUND', '技能不存在或不可用')
    return entry


@router.get('/{skill_id}')
def detail(skill_id: UUID, db: DB, ctx: CTX):
    row, release = _catalog_entry(skill_id, db, ctx)
    data = chat_skills.summary(row, release)
    if release:
        data['examples'] = release.snapshot.get('examples', [])
    else:
        package = db.get(CapabilityPackage, row.package_id) if row.package_id else None
        data['examples'] = chat_skills.examples(package, row.source_name) if package else []
    data['auto_enabled'] = preference(db, ctx, skill_id)
    return data


@router.get('/{skill_id}/icon')
def icon(skill_id: UUID, db: DB, ctx: CTX, release_id: UUID | None = None):
    """校验当前版本后才读取对应独立技能包，草稿修订不影响已发布图标。"""
    from app.modules.workbuddy.packages import avatar_path, avatar_png

    _, release = _catalog_entry(skill_id, db, ctx)
    if not release or (release_id and release.id != release_id):
        fail(404, 'SKILL_NOT_FOUND', '所选技能版本不可用')
    if release.package_id and release.snapshot.get('has_icon'):
        package = db.execute(select(CapabilityPackage.manifest, CapabilityPackage.archive_data).where(
            CapabilityPackage.org_id == ctx.org_id, CapabilityPackage.id == release.package_id,
            CapabilityPackage.kind == 'skill')).first()
        path = avatar_path(package.manifest) if package else None
        if path and (picture := avatar_png(package.archive_data, path)):
            return Response(picture, media_type='image/png', headers={
                'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
    fail(404, 'SKILL_ICON_NOT_FOUND', '技能没有可用图标')


@router.put('/{skill_id}/preference')
def update_preference(skill_id: UUID, body: AutoPreference, db: DB, ctx: CTX):
    require(ctx, 'skills:use')
    return {'auto_enabled': preference(db, ctx, skill_id, body.auto_enabled)}


# 为旧目录消费者保留原响应契约。
@router.get("", response_model=list[SkillDefinition])
async def list_skills(request: Request, ctx: CTX):
    return await service.list_available(scope(ctx, request))


# 委托技能服务处理独立调用；尚未接入的执行方式返回明确错误。
@router.post("/{skill_id}/invoke", response_model=SkillResult, responses={501: {"description": "技能执行尚未实现"}})
async def invoke(skill_id: UUID, body: SkillInvocation, request: Request, ctx: CTX):
    return await service.invoke(scope(ctx, request), skill_id, body)
