"""提供 Agent 和 Skill 定义的查询、编辑与归档接口，并检查内置管理员身份。"""
from uuid import UUID
from fastapi import APIRouter, Query, Request
from sqlalchemy import func, or_, select
from app.api.deps import CTX, DB
from app.models.catalog import Agent, Skill
from app.schemas_catalog import AgentIn, AgentPatch, SkillIn, SkillPatch
from app.services import definition_catalog as definitions
from app.services.audit import audit

router = APIRouter(prefix='/admin', tags=['智能体与 Skill 管理'])


# 要求内置管理员身份，按组织、搜索和分页条件查询管理目录。
def listing(db, ctx, model, kind, page, page_size, q):
    definitions.require_admin(db, ctx, kind)
    query = select(model).where(model.org_id == ctx.org_id, model.deleted_at.is_(None))
    if q:
        escaped = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        query = query.where(or_(model.name.ilike(f'%{escaped}%', escape='\\'), model.key.ilike(f'%{escaped}%', escape='\\')))
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.scalars(query.order_by(model.created_at.desc(), model.id).offset((page-1)*page_size).limit(page_size))
    return {'items': [definitions.public(db, row) for row in items], 'total': count, 'page': page, 'page_size': page_size}


# 统一处理定义新增或更新，权限和预期版本校验交给目录服务。
def save(db, ctx, request, model, kind, body, ident=None):
    definitions.require_admin(db, ctx, kind)
    row = definitions.save(db, ctx, model, body, ident)
    audit(db, ctx, request, f'{kind}.definition.' + ('updated' if ident else 'created'), kind[:-1], row.id,
        {'key': row.key, 'version': row.version, 'fields': sorted(body.model_fields_set - {'expected_version'})})
    return definitions.public(db, row)


# 软归档定义并写入审计，不物理删除已有运行所引用的记录。
def archive(db, ctx, request, model, kind, ident, version):
    definitions.require_admin(db, ctx, kind)
    row = definitions.archive(db, ctx, model, ident, version)
    audit(db, ctx, request, f'{kind}.definition.archived', kind[:-1], row.id, {'key': row.key, 'version': row.version})
    return {'id': row.id, 'archived': True, 'version': row.version}


# 提供专家定义的管理列表，复用统一的组织与管理员检查。
@router.get('/agents')
def list_agents(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), q: str = Query('', max_length=100)):
    return listing(db, ctx, Agent, 'agents', page, page_size, q)


# 创建专家定义；执行器标识只能选择代码已注册的实现。
@router.post('/agents', status_code=201)
def create_agent(body: AgentIn, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Agent, 'agents', body)


# 读取本组织单个专家的可编辑定义，调用前验证管理员身份。
@router.get('/agents/{ident}')
def agent(ident: UUID, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'agents')
    return definitions.public(db, definitions.own(db, Agent, ctx.org_id, ident))


# 按预期版本更新专家定义，防止管理员相互覆盖修改。
@router.patch('/agents/{ident}')
def update_agent(ident: UUID, body: AgentPatch, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Agent, 'agents', body, ident)


# 软归档指定专家，保留定义和历史执行的可追溯性。
@router.delete('/agents/{ident}')
def delete_agent(ident: UUID, request: Request, db: DB, ctx: CTX, expected_version: int = Query(..., ge=1)):
    return archive(db, ctx, request, Agent, 'agents', ident, expected_version)


# 提供技能定义的管理列表，不与普通成员的可用技能目录混用。
@router.get('/skills')
def list_skills(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), q: str = Query('', max_length=100)):
    return listing(db, ctx, Skill, 'skills', page, page_size, q)


# 创建技能指令及能力声明，具体执行能力仍受服务端执行器限制。
@router.post('/skills', status_code=201)
def create_skill(body: SkillIn, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Skill, 'skills', body)


# 查询本组织单个技能的管理详情，返回前验证管理员权限。
@router.get('/skills/{ident}')
def skill(ident: UUID, db: DB, ctx: CTX):
    definitions.require_admin(db, ctx, 'skills')
    return definitions.public(db, definitions.own(db, Skill, ctx.org_id, ident))


# 按预期版本保存技能变更，后续运行加载新的修订。
@router.patch('/skills/{ident}')
def update_skill(ident: UUID, body: SkillPatch, request: Request, db: DB, ctx: CTX):
    return save(db, ctx, request, Skill, 'skills', body, ident)


# 软归档技能，避免破坏历史快照和已有定义关联。
@router.delete('/skills/{ident}')
def delete_skill(ident: UUID, request: Request, db: DB, ctx: CTX, expected_version: int = Query(..., ge=1)):
    return archive(db, ctx, request, Skill, 'skills', ident, expected_version)
