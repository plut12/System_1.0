"""提供个人能力库的查询、收藏与移除接口，重复收藏同一能力时复用已有记录。

个人收藏不改变管理员维护的共享定义。
"""
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.api.deps import CTX, DB, require
from app.core.errors import fail
from app.models.catalog import Agent, CapabilityLibrary, Skill
from app.services import chat_skills, definition_catalog as definitions
from app.services import skill_market
from app.services.audit import audit

router = APIRouter(prefix='/capability-library', tags=['个人能力库'])
Kind = Literal['agents', 'skills']


# 将个人快捷引用转换为安全响应，标明目标类型、定义 ID 和添加版本。
def public(row):
    return {'kind': 'agents' if row.agent_id else 'skills', 'definition_id': row.agent_id or row.skill_id,
            'added_version': row.added_version, 'created_at': row.created_at}


# 在组织及成员作用域读取个人能力库，按目标类型过滤并分页。
@router.get('')
def library(db: DB, ctx: CTX):
    if not {'agents:use', 'skills:use'} & ctx.permissions:
        fail(403, 'FORBIDDEN', '没有查看能力库的权限')
    rows = db.scalars(select(CapabilityLibrary).where(CapabilityLibrary.org_id == ctx.org_id,
        CapabilityLibrary.owner_id == ctx.member.id,
        CapabilityLibrary.agent_id.is_(None) | CapabilityLibrary.agent_id.in_(
            select(Agent.id).where(Agent.org_id == ctx.org_id, Agent.deleted_at.is_(None))
        ),
        CapabilityLibrary.skill_id.is_(None) | CapabilityLibrary.skill_id.in_(
            select(Skill.id).where(Skill.org_id == ctx.org_id, chat_skills.public_scope())
        )).order_by(CapabilityLibrary.created_at.desc(), CapabilityLibrary.id))
    return {'items': [public(row) for row in rows if ('agents:use' if row.agent_id else 'skills:use') in ctx.permissions]}


# 检查目标定义的可见性和使用权限，再幂等添加个人引用；不安装插件包。
@router.post('/{kind}/{definition_id}')
def add(kind: Kind, definition_id: UUID, request: Request, db: DB, ctx: CTX):
    return add_reference(kind, definition_id, request, db, ctx)


def add_reference(kind: Kind, definition_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, f'{kind}:use')
    model, field = (Agent, 'agent_id') if kind == 'agents' else (Skill, 'skill_id')
    row = definitions.own(db, model, ctx.org_id, definition_id)
    if not row.is_visible or not row.is_enabled or (kind == 'skills' and not chat_skills.is_public(db, row)):
        fail(409, 'CAPABILITY_UNAVAILABLE', '该能力已隐藏或停用，请刷新目录')
    if kind == 'agents' and not definitions.executable(row, definitions.linked(db, row), ctx.permissions):
        fail(409, 'AGENT_UNAVAILABLE', '该专家当前不可用')
    version = row.version
    if kind == 'skills':
        from app.services.skill_releases import find
        release = find(db, row, row.active_release_id)
        if row.uses_releases and (not release or release.revoked_at):
            fail(409, 'CAPABILITY_UNAVAILABLE', '该技能暂无可用发布版本')
        if not chat_skills.permissions(row, release).issubset(ctx.permissions):
            fail(403, 'FORBIDDEN', '没有使用此技能的权限')
        if release:
            version = release.definition_revision
    ident = db.execute(insert(CapabilityLibrary).values(id=uuid4(), org_id=ctx.org_id, owner_id=ctx.member.id,
        **{field: row.id}, added_version=version).on_conflict_do_nothing().returning(CapabilityLibrary.id)).scalar_one_or_none()
    saved = db.scalar(select(CapabilityLibrary).where(CapabilityLibrary.org_id == ctx.org_id,
        CapabilityLibrary.owner_id == ctx.member.id, getattr(CapabilityLibrary, field) == definition_id))
    if ident:
        if kind == 'skills':
            skill_market.count(db, ctx.org_id, definition_id, 'additions')
        audit(db, ctx, request, 'capability.added', kind, definition_id)
    return public(saved)


# 只移除当前成员的快捷引用，保留目标定义、历史会话和运行。
@router.delete('/{kind}/{definition_id}', status_code=204)
def remove(kind: Kind, definition_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, f'{kind}:use')
    field = CapabilityLibrary.agent_id if kind == 'agents' else CapabilityLibrary.skill_id
    result = db.execute(delete(CapabilityLibrary).where(CapabilityLibrary.org_id == ctx.org_id,
        CapabilityLibrary.owner_id == ctx.member.id, field == definition_id))
    if result.rowcount:
        audit(db, ctx, request, 'capability.removed', kind, definition_id)
