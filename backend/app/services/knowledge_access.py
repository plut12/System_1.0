"""统一知识库与文档的操作权限判断，为 API 查询和后台任务构造相同的访问范围。"""
from datetime import UTC, datetime
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import delete, func, select

from app.core.errors import fail
from app.core.validation import DatabaseText
from app.models.access import AccessGroup, AccessGroupMember, DocumentCap, KnowledgeGrant, KnowledgePolicyState
from app.models.entities import Membership, User
from app.models.knowledge import KnowledgeBase, KnowledgeDocument
from app.modules.base import ExtensionInput
from app.services.authorization import organization_lock

PROFILES = {
    'retriever_v1': ('kb.view', 'doc.retrieve'),
    'reader_v1': ('kb.view', 'doc.retrieve', 'doc.preview', 'doc.download', 'doc.export'),
    'editor_v1': ('kb.view', 'doc.retrieve', 'doc.preview', 'doc.download', 'doc.export', 'doc.create', 'doc.update', 'doc.remove'),
    'manager_v1': ('kb.view', 'doc.retrieve', 'doc.preview', 'doc.download', 'doc.export', 'doc.create', 'doc.update', 'doc.remove', 'kb.update', 'acl.manage'),
}
ACTIONS = PROFILES['manager_v1']


class Subject(ExtensionInput):
    subject_type: str = Field(pattern='^(member|group|organization)$')
    subject_id: UUID | None = None
    profile: str = Field(pattern='^(retriever_v1|reader_v1|editor_v1|manager_v1)$')
    expires_at: datetime | None = None

    # 检查主体类型与标识是否对应，并拒绝已过期的授权时间。
    @model_validator(mode='after')
    def valid_subject(self):
        if (self.subject_type == 'organization') != (self.subject_id is None):
            raise ValueError('授权对象与ID不匹配')
        if self.expires_at and (self.expires_at.tzinfo is None or self.expires_at <= datetime.now(UTC)):
            raise ValueError('到期时间必须是带时区的未来时间')
        return self


class AclInput(ExtensionInput):
    expected_acl_version: int = Field(ge=1)
    access_mode: str = Field(pattern='^(private|restricted|organization)$')
    grants: list[Subject] = Field(default_factory=list, max_length=1000)


class RestrictionInput(ExtensionInput):
    expected_acl_version: int = Field(ge=1)
    acl_mode: str = Field(pattern='^(inherit|restricted)$')
    grants: list[Subject] = Field(default_factory=list, max_length=1000)


class GroupPerson(ExtensionInput):
    membership_id: UUID
    expires_at: datetime | None = None

    # 检查项目组成员关系的有效期，拒绝提交已经过期的截止时间。
    @model_validator(mode='after')
    def valid_expiry(self):
        if self.expires_at and (self.expires_at.tzinfo is None or self.expires_at <= datetime.now(UTC)):
            raise ValueError('到期时间无效')
        return self


class GroupInput(ExtensionInput):
    name: DatabaseText = Field(min_length=1, max_length=100)
    description: DatabaseText = Field(default='', max_length=2000)
    status: str = Field(default='active', pattern='^(active|disabled)$')
    expected_version: int | None = Field(default=None, ge=1)
    members: list[GroupPerson] = Field(default_factory=list, max_length=1000)


# 构造知识库指定动作的 SQL 权限谓词，可在统计和分页前统一限定可见集合。
def kb_predicate(action='kb.view'):
    return func.kg_kb(KnowledgeBase.id, action)


# 构造文档级 SQL 权限谓词，同时应用知识库授权和文档自身的权限上限。
def doc_predicate(action='doc.retrieve'):
    return func.kg_doc(KnowledgeDocument.id, action)


# 先核对成员作用域，再通过数据库策略核验指定知识库上的动作，无权时拒绝操作。
def require_kb(db, scope, ident, action):
    from app.modules.rag.catalog import check_scope
    check_scope(db, scope)
    if not db.scalar(select(func.kg_kb(ident, action))):
        visible = db.scalar(select(func.kg_kb(ident, 'kb.view')))
        fail(403 if visible else 404, 'KNOWLEDGE_ACTION_FORBIDDEN' if visible else 'KNOWLEDGE_NOT_FOUND', '知识库不存在或没有此操作权限')


# 先核对身份范围，再在数据库内检查指定文档的实际操作权限。
def require_doc(db, scope, ident, action):
    from app.modules.rag.catalog import check_scope
    check_scope(db, scope)
    if not db.scalar(select(func.kg_doc(ident, action))):
        visible = db.scalar(select(func.kg_doc(ident, 'doc.retrieve')))
        fail(403 if visible else 404, 'KNOWLEDGE_ACTION_FORBIDDEN' if visible else 'KNOWLEDGE_DOCUMENT_NOT_FOUND', '文档不存在或没有此操作权限')


# 一次查询计算资源上所有已知操作的结果，只返回允许的动作名称。
def actions(db, ident, document=False):
    fn = func.kg_doc if document else func.kg_kb
    row = db.execute(select(*(fn(ident, a) for a in ACTIONS))).one()
    return [a for a, allowed in zip(ACTIONS, row) if allowed]


# 对整组文档依赖检查当前权限；没有依赖时直接通过，否则要求数据库确认全部可用。
def dependencies_allowed(db, dependencies, action=None):
    if dependencies == []:
        return True
    from sqlalchemy import literal
    from sqlalchemy.dialects.postgresql import JSONB
    return bool(db.scalar(select(func.kg_dependencies(literal(dependencies, type_=JSONB), action))))


# 读取组织知识策略版本及撤权代次，未建立状态行时以初始零值处理。
def state(db, org_id):
    row = db.get(KnowledgePolicyState, org_id)
    return {'version': row.version, 'epoch': row.epoch} if row else {'version': 0, 'epoch': 0}


def changed(db, scope, action, ident, details, *, reduction=True):
    """任何显式收紧都使旧执行代次失效，即使随后立即恢复授权。"""
    from app.modules.rag.catalog import record
    row = db.get(KnowledgePolicyState, scope.org_id)
    if not row:
        row = KnowledgePolicyState(org_id=scope.org_id, version=0, epoch=0)
        db.add(row)
    row.version += 1
    if reduction:
        row.epoch += 1
    record(db, scope, action, ident, details)


# 取得组织锁后丢弃会话中过时的 ORM 状态，并按当前身份重新检查授权管理权限。
def fresh(db, scope, permission='rag:share'):
    from app.modules.rag.catalog import check_scope
    organization_lock(db, scope.org_id)
    db.expire_all()
    check_scope(db, scope, permission)


# 将授权行转换为主体类型、主体标识、权限档位和有效期，供页面往返编辑。
def pack(row):
    return {'subject_type': 'organization' if row.is_org else 'member' if row.member_id else 'group',
            'subject_id': row.member_id or row.group_id, 'profile': row.profile, 'expires_at': row.expires_at}


# 核对知识库管理权并按知识库或文档范围列出当前授权，附带资源与组织策略版本。
def acl(db, scope, ident, document=False):
    row = db.get(KnowledgeDocument if document else KnowledgeBase, ident)
    if not row or row.org_id != scope.org_id:
        fail(404, 'KNOWLEDGE_NOT_FOUND', '资源不存在')
    kb_id = row.knowledge_base_id if document else row.id
    require_kb(db, scope, kb_id, 'acl.manage')
    model = DocumentCap if document else KnowledgeGrant
    query = select(model).where(model.org_id == scope.org_id,
        model.document_id == ident if document else model.kb_id == ident)
    return {'acl_version': row.acl_version, 'policy_version': state(db, scope.org_id)['version'], 'acl_mode' if document else 'access_mode': row.acl_mode if document else row.visibility,
            'grants': [pack(g) for g in db.scalars(query.order_by(model.created_at, model.id))]}


# 检查共享模式下各主体和档位是否合法，拒绝重复主体、跨组织成员或无效的授权组合。
def validate_grants(db, scope, grants, mode, document=False):
    seen = set()
    for grant in grants:
        key = (grant.subject_type, grant.subject_id)
        if key in seen:
            fail(422, 'KNOWLEDGE_ACL_INVALID', '授权对象不能重复')
        seen.add(key)
        if (document and (grant.subject_type == 'organization' or grant.profile == 'manager_v1')) or (
                grant.subject_type == 'organization' and (mode != 'organization' or grant.profile not in ('reader_v1','retriever_v1'))):
            fail(422, 'KNOWLEDGE_ACL_INVALID', '授权对象或权限包不符合范围规则')
        if grant.subject_type != 'organization':
            model = Membership if grant.subject_type == 'member' else AccessGroup
            target = db.get(model, grant.subject_id)
            if not target or target.org_id != scope.org_id or target.status != 'active':
                fail(404, 'KNOWLEDGE_SUBJECT_NOT_FOUND', '部分授权对象不存在或已停用')
    if (mode in ('private','inherit') and grants) or (mode == 'organization' and ('organization', None) not in seen):
        fail(422, 'KNOWLEDGE_ACL_INVALID', '共享模式与授权条目不匹配')


# 在锁内核对权限和版本后计算新旧授权差异。预览只返回影响；保存才替换规则，权限收紧时递增撤权代次使旧执行失效。
def save_acl(db, scope, ident, body, document=False, preview=False):
    fresh(db, scope)
    current = acl(db, scope, ident, document)
    if current['acl_version'] != body.expected_acl_version:
        fail(409, 'KNOWLEDGE_ACL_CHANGED', '权限已被修改，请刷新后重新预览')
    mode = body.acl_mode if document else body.access_mode
    validate_grants(db, scope, body.grants, mode, document)
    if not document:
        delegable = set(actions(db, ident))
        if any(not set(PROFILES[g.profile]).issubset(delegable) for g in body.grants):
            fail(403, 'KNOWLEDGE_GRANT_FORBIDDEN', '不能授予超出本人有效能力的资料权限')
    # 将规则按主体、档位和有效期转换为稳定顺序，以识别无实质变化的保存。
    def normalize(rows):
        return sorted((r['subject_type'], str(r['subject_id']), r['profile'], str(r['expires_at'])) for r in rows)
    mode_key = 'acl_mode' if document else 'access_mode'
    modified = current[mode_key] != mode or normalize(current['grants']) != normalize([g.model_dump() for g in body.grants])
    old_mode = current[mode_key]
    reduction = (old_mode == 'inherit' and mode == 'restricted') if document else old_mode != 'private' and grants_reduce(current['grants'], [g.model_dump() for g in body.grants])
    if document and old_mode == mode == 'restricted':
        reduction = grants_reduce(current['grants'], [g.model_dump() for g in body.grants])
    result = {'changed': modified, 'before': current, 'after': {mode_key: mode, 'grants': [g.model_dump(mode='json') for g in body.grants]},
              'execution_impact': '减少授权会使本组织旧知识执行失效，请在保存后新建任务' if modified and reduction else '不撤销已有执行'}
    if preview or not modified:
        return result
    row = db.get(KnowledgeDocument if document else KnowledgeBase, ident)
    kb_id = row.knowledge_base_id if document else row.id
    model = DocumentCap if document else KnowledgeGrant
    db.execute(delete(model).where(model.org_id == scope.org_id,
        model.document_id == ident if document else model.kb_id == ident))
    for grant in body.grants:
        values = dict(org_id=scope.org_id, kb_id=kb_id, profile=grant.profile, expires_at=grant.expires_at,
            member_id=grant.subject_id if grant.subject_type == 'member' else None,
            group_id=grant.subject_id if grant.subject_type == 'group' else None, is_org=grant.subject_type == 'organization')
        if document:
            values['document_id'] = ident
        db.add(model(**values))
    if document:
        row.acl_mode = mode
    else:
        row.visibility = mode
        row.revision += 1
    row.acl_version += 1
    changed(db, scope, 'knowledge.restriction.update' if document else 'knowledge.acl.update', ident, result['after'], reduction=reduction)
    db.flush()
    return acl(db, scope, ident, document)


# 组装项目组基本信息、修订号和成员关系，供管理界面维护授权主体。
def group_dict(db, row):
    return {'id': row.id, 'name': row.name, 'description': row.description, 'status': row.status, 'version': row.version,
        'members': [{'membership_id': m.membership_id, 'expires_at': m.expires_at} for m in db.scalars(
            select(AccessGroupMember).where(AccessGroupMember.org_id == row.org_id, AccessGroupMember.group_id == row.id))]}


# 在组织锁内校验组版本和成员归属，更新组及成员关系；停用或移除成员时处理授权收紧。
def save_group(db, scope, body, ident=None):
    fresh(db, scope, 'groups:manage')
    row = db.get(AccessGroup, ident) if ident else AccessGroup(org_id=scope.org_id)
    if not row or row.org_id != scope.org_id:
        fail(404, 'GROUP_NOT_FOUND', '项目组不存在')
    if ident and row.version != body.expected_version:
        fail(409, 'GROUP_CHANGED', '项目组已更新，请刷新')
    ids = [p.membership_id for p in body.members]
    if len(set(ids)) != len(ids):
        fail(422, 'GROUP_INVALID', '成员不能重复')
    actual = list(db.scalars(select(Membership.id).where(Membership.org_id == scope.org_id, Membership.id.in_(ids), Membership.status == 'active')))
    if len(actual) != len(ids):
        fail(404, 'GROUP_MEMBER_NOT_FOUND', '部分成员不存在或已停用')
    previous = group_dict(db, row) if ident else None
    row.name, row.description, row.status = body.name, body.description, body.status
    if ident:
        row.version += 1
        db.execute(delete(AccessGroupMember).where(AccessGroupMember.org_id == scope.org_id, AccessGroupMember.group_id == ident))
    db.add(row)
    db.flush()
    db.add_all([AccessGroupMember(org_id=scope.org_id, group_id=row.id, **p.model_dump()) for p in body.members])
    reduction = bool(previous and (previous['status'] == 'active' and row.status != 'active' or
        grants_reduce([dict(subject_type='member',subject_id=m['membership_id'],profile='reader_v1',expires_at=m['expires_at']) for m in previous['members']],
                      [dict(subject_type='member',subject_id=m.membership_id,profile='reader_v1',expires_at=m.expires_at) for m in body.members])))
    changed(db, scope, 'knowledge.group.update', row.id, {'member_count': len(ids), 'status': row.status}, reduction=reduction)
    db.flush()
    return group_dict(db, row)


# 只列本组织中可选的有效成员、活动项目组和支持的权限档位。
def subject_options(db, scope):
    from app.modules.rag.catalog import check_scope
    check_scope(db, scope, 'groups:manage' if 'groups:manage' in scope.permissions else 'rag:share')
    people = db.execute(select(Membership.id, User.display_name, User.username).join(User, Membership.user_id == User.id)
        .where(Membership.org_id == scope.org_id, Membership.status == 'active')).all()
    return {'members': [{'id': p.id, 'name': p.display_name, 'username': p.username} for p in people],
            'groups': [{'id': g.id, 'name': g.name} for g in db.scalars(select(AccessGroup).where(AccessGroup.org_id == scope.org_id, AccessGroup.status == 'active'))],
            'profiles': PROFILES}


# 从项目材料和关联文档提取其知识来源及版本，供读取与导出前统一检查。
def project_dependencies(db, project_id):
    from app.models.academic import WritingSource
    from app.models.entities import FileAsset
    result = []
    for source in db.scalars(select(WritingSource).where(WritingSource.project_id == project_id)):
        if source.knowledge_document_id:
            result.append({'document_id': str(source.knowledge_document_id),
                'document_version': source.document_version, 'usage': 'doc.preview'})
        elif source.file_id:
            file = db.get(FileAsset, source.file_id)
            if file:
                result.extend(file.knowledge_dependencies)
                if file.custodian_kb_id:
                    docs = list(db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.file_id == file.id,
                        KnowledgeDocument.knowledge_base_id == file.custodian_kb_id)))
                    result.extend({'document_id': str(d.id), 'document_version': d.active_version, 'usage': 'doc.preview'} for d in docs)
                    if not docs:
                        result.append({'unknown': True})
            else:
                result.append({'unknown': True})
    return result


# 从消息快照、报告和绑定项目汇集知识依赖，批量查询时可复用预取的项目与来源。
def message_dependencies(db, message, *, run_projects=None, project_sources=None):
    details = message.run_details or {}
    result = list(details.get('_knowledge_dependencies', []))
    report = details.get('rag') or {}
    result.extend({'document_id': c['document_id'], 'document_version': c['document_version'], 'usage': 'doc.retrieve'}
        for c in report.get('candidates', []))
    if report.get('evidence_count', 0) and not report.get('candidates'):
        result.append({'unknown': True})
    project_id = details.get('academic_project_id')
    if not project_id and details.get('agent_run_id'):
        from app.models.agents import AgentRun
        ident = UUID(details['agent_run_id'])
        if run_projects is None:
            run = db.get(AgentRun, ident)
            project_id = run.project_id if run else None
        else:
            project_id = run_projects.get(ident)
    if project_id:
        ident = UUID(str(project_id))
        if project_sources is None:
            result.extend(project_dependencies(db, ident))
        else:
            if ident not in project_sources:
                project_sources[ident] = project_dependencies(db, ident)
            result.extend(project_sources[ident])
    return result


def message_dependencies_many(db, messages: list) -> list[list]:
    """每批只查询一次对应运行，多个运行共用的学术项目也只读取一次。"""
    from app.models.agents import AgentRun
    ids = {UUID(m.run_details['agent_run_id']) for m in messages
           if (m.run_details or {}).get('agent_run_id') and not m.run_details.get('academic_project_id')}
    runs = dict(db.execute(select(AgentRun.id, AgentRun.project_id).where(AgentRun.id.in_(ids))).all()) if ids else {}
    projects = {}
    return [message_dependencies(db, m, run_projects=runs, project_sources=projects) for m in messages]


def dependencies_allowed_many(db, groups: list[list]) -> list[bool]:
    """用一次 SQL 往返核对整批消息，每条消息仍须满足其全部依赖。"""
    from sqlalchemy import literal
    from sqlalchemy.dialects.postgresql import JSONB
    indexes = [i for i, group in enumerate(groups) if group != []]
    allowed = [True] * len(groups)
    if indexes:
        row = db.execute(select(*(func.kg_dependencies(literal(groups[i], type_=JSONB), None)
                                  for i in indexes))).one()
        for i, value in zip(indexes, row, strict=True):
            allowed[i] = bool(value)
    return allowed


# 统一检查依赖集合，任一来源无权访问时阻止返回整份受保护结果。
def guard_dependencies(db, dependencies, action=None):
    if not dependencies_allowed(db, dependencies, action):
        fail(404, 'KNOWLEDGE_DEPENDENCY_UNAVAILABLE', '资料来源权限或版本已失效，请重新授权或重新准备资料')


# 在独立短事务中设置执行成员的组织范围，比较知识撤权代次并重新核对所需来源。
def check_run_sources(org_id, member_id, dependencies, epoch=None):
    from app.core.db import set_memory_scope
    from app.services.execution_access import ProbeSession
    from app.integrations.models import ModelCallError
    try:
        with ProbeSession.begin() as db:
            organization_lock(db, org_id, shared=True)
            set_memory_scope(db, org_id, member_id)
            if (epoch is not None and state(db, org_id)['epoch'] != epoch) or not dependencies_allowed(db, dependencies):
                raise ModelCallError('KNOWLEDGE_ACCESS_REVOKED', '资料来源权限或有效期已失效，本轮执行已停止')
    except ModelCallError:
        raise
    except Exception:
        raise ModelCallError('AUTHZ_CHECK_UNAVAILABLE', '无法复核知识授权，已停止执行') from None


# 比较旧主体的档位、动作集合与有效期，判断删除或更新规则是否缩小既有权限。
def grants_reduce(before, after):
    current = {(r['subject_type'], str(r['subject_id'])): r for r in after}
    for old in before:
        new = current.get((old['subject_type'], str(old['subject_id'])))
        if new is None or not set(PROFILES[old['profile']]).issubset(PROFILES[new['profile']]):
            return True
        if new['expires_at'] and (old['expires_at'] is None or new['expires_at'] < old['expires_at']):
            return True
    return False


# 切换到目标成员作用域计算实际操作与授权来源，完成后恢复调用者范围，供管理员解释权限。
def explain(db, scope, ident, membership_id, document=False):
    from app.core.db import set_memory_scope
    fresh(db, scope)
    config = acl(db, scope, ident, document)
    target = db.get(Membership, membership_id)
    if not target or target.org_id != scope.org_id:
        fail(404, 'KNOWLEDGE_SUBJECT_NOT_FOUND', '成员不存在')
    resource = db.get(KnowledgeDocument if document else KnowledgeBase, ident)
    kb_id = resource.knowledge_base_id if document else ident
    owner_id = db.get(KnowledgeBase, kb_id).owner_id
    try:
        set_memory_scope(db, scope.org_id, membership_id)
        allowed = actions(db, ident, document)
        rows = db.scalars(select(KnowledgeGrant).where(KnowledgeGrant.org_id == scope.org_id, KnowledgeGrant.kb_id == kb_id,
            func.kg_subject(KnowledgeGrant.member_id, KnowledgeGrant.group_id, KnowledgeGrant.is_org),
            KnowledgeGrant.expires_at.is_(None) | (KnowledgeGrant.expires_at > func.clock_timestamp())))
        sources = [pack(r) for r in rows]
        return {'membership_id': membership_id, 'effective_actions': allowed, 'sources': sources,
                'document_mode': config.get('acl_mode'), 'owner_retained': owner_id == membership_id}
    finally:
        set_memory_scope(db, scope.org_id, scope.member_id)
