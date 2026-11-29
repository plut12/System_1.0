"""提供项目组管理、知识库授权预览与保存、文档权限限制及权限解释接口。"""
from uuid import UUID
from fastapi import APIRouter, Depends, Request
from typing import Annotated
from sqlalchemy import select

from app.api.deps import CTX
from app.modules.base import ExecutionScope
from app.models.access import AccessGroup
from app.modules.rag.catalog import scoped, check_scope
from app.services import knowledge_access as access

router = APIRouter(prefix='/rag/access', tags=['知识权限'])


# 从认证上下文构建当前请求的知识权限范围，不接受客户端指定执行身份。
def access_scope(ctx: CTX, request: Request):
    return ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request.state.request_id, frozenset(ctx.permissions), ctx.session.id)


SCOPE = Annotated[ExecutionScope, Depends(access_scope)]


# 返回授权表单可选择的本组织成员、项目组及权限档位。
@router.get('/options')
def options(scope: SCOPE):
    with scoped(scope) as db:
        return access.subject_options(db, scope)


# 校验项目组管理权限后，列出当前组织的项目组及其成员。
@router.get('/groups')
def groups(scope: SCOPE):
    with scoped(scope) as db:
        check_scope(db, scope, 'groups:manage')
        return {'items': [access.group_dict(db, g) for g in db.scalars(select(AccessGroup).where(
            AccessGroup.org_id == scope.org_id).order_by(AccessGroup.name))]}


# 在当前组织作用域内创建项目组，成员选择由服务层核验。
@router.post('/groups', status_code=201)
def create_group(body: access.GroupInput, scope: SCOPE):
    with scoped(scope) as db:
        return access.save_group(db, scope, body)


# 按提交的版本修改指定项目组及其成员，避免覆盖并发修改。
@router.patch('/groups/{ident}')
def edit_group(ident: UUID, body: access.GroupInput, scope: SCOPE):
    with scoped(scope) as db:
        return access.save_group(db, scope, body, ident)


# 读取指定知识库当前的共享规则与修订版本。
@router.get('/knowledge-bases/{ident}/acl')
def acl(ident: UUID, scope: SCOPE):
    with scoped(scope) as db:
        return access.acl(db, scope, ident)


# 校验拟提交的知识库授权，仅计算预览结果供确认。
@router.post('/knowledge-bases/{ident}/acl/preview')
def preview(ident: UUID, body: access.AclInput, scope: SCOPE):
    with scoped(scope) as db:
        return access.save_acl(db, scope, ident, body, preview=True)


# 在当前授权范围内提交知识库共享规则，并检查预期版本。
@router.put('/knowledge-bases/{ident}/acl')
def save(ident: UUID, body: access.AclInput, scope: SCOPE):
    with scoped(scope) as db:
        return access.save_acl(db, scope, ident, body)


# 读取指定文档的权限上限，供管理页展示文档级限制。
@router.get('/documents/{ident}/restriction')
def restriction(ident: UUID, scope: SCOPE):
    with scoped(scope) as db:
        return access.acl(db, scope, ident, True)


# 保存文档级访问上限，并按变更范围处理权限收紧。
@router.put('/documents/{ident}/restriction')
def save_restriction(ident: UUID, body: access.RestrictionInput, scope: SCOPE):
    with scoped(scope) as db:
        return access.save_acl(db, scope, ident, body, True)


# 按知识库、目标成员和可选文档解释各项操作的实际权限。
@router.get('/knowledge-bases/{ident}/acl/explain')
def explain(ident: UUID, membership_id: UUID, scope: SCOPE):
    with scoped(scope) as db:
        return access.explain(db, scope, ident, membership_id)
