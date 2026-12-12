"""私有 Agent 运行、幂等、检查点、持久事件和产物事务。"""
import hashlib
import io
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.integrations.document_export import MIMES, export_ready, render
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.agents import AgentArtifact, AgentEvent, AgentJob, AgentRun, AgentStep
# 独立后台进程写入 AgentRun 前，先注册其外键引用的项目表。
from app.models.academic import WritingProject
from app.models.catalog import Agent
from app.models.entities import AuditLog, Conversation, Message, FileAsset, Membership, MembershipRole, ModelConfig, RolePermission, User
from app.modules.agents.manuscript.contracts import LABELS, STEPS, Manuscript, ManuscriptRequest, markdown
from app.modules.agents.manuscript.pipeline import prompt
from app.services.context_builder import estimate, input_budget
from app.services import definition_catalog as definitions
from app.services import message_feedback
from app.services import execution_policy
from app.services.authorization import fresh_actor, organization_lock
from app.services import execution_access as access
from app.modules.agents.registry import stage_label

NEEDED = {'agents:use', 'skills:use', 'files:read', 'files:write'}
TERMINAL = {'completed', 'failed', 'cancelled'}
ERRORS = {
    'WORKSPACE_ARCHIVED': '任务启动时的项目工作空间已归档。恢复该空间后可重试。',
    'TASK_FILE_UNAVAILABLE': '本次使用的项目文件已不可访问，请重新选择材料。',
    'EXECUTION_POLICY_DENIED': '当前执行能力或组织策略已收紧，请检查权限后再启动；原有结果已保留。',
    'EXECUTION_POLICY_UNSUPPORTED': '执行权限协议不兼容，请更新执行器。',
    **access.MESSAGES,
    'AGENT_RETIRED': '此专家已下线，可查看已有记录',
    'AGENT_DEFINITION_DISABLED': '智能体已停用或归档，请联系管理员',
    'AGENT_SKILL_DISABLED': '关联 Skill 已停用、归档或使用权限已失效，请联系管理员',
    'AGENT_CANCELLED': '任务已停止', 'AGENT_ACCESS_REVOKED': '账号或执行权限已失效',
    'AGENT_MODEL_CHANGED': '所选模型配置已修改或停用，请新建任务选择当前配置',
    'AGENT_RUN_TIMEOUT': '任务超过执行时限，可显式重试并继续已完成步骤',
    'AGENT_MODEL_TIMEOUT': '当前写作步骤等待模型超时，可重试并继续已完成步骤',
    'AGENT_INVALID_OUTPUT': '模型输出经校验与纠正仍未通过，请展开运行流程查看字段诊断，可重试未完成步骤',
    'AGENT_SKILL_PACKAGE_INVALID': '阶段 Skill 包配置不完整，请联系管理员',
    'AGENT_OUTPUT_TRUNCATED': '模型输出未完整结束，请缩小本阶段的材料或篇幅；调整阶段输出额度后需新建执行',
    'AGENT_RESPONSE_INCOMPLETE': '模型响应在完成前中断，已有阶段检查点保留；请检查模型连接后重试未完成步骤',
    'AGENT_CONTEXT_TOO_LARGE': '材料或文稿超过模型输入预算，请减少材料和篇幅',
    'MODEL_RESPONSE_TOO_LARGE': '模型响应超过大小上限，请缩小材料或输出要求后新建执行；旧记录未保存触发限制的具体计数',
    'MODEL_STREAM_TOTAL_TOO_LARGE': '模型响应累计传输量超过上限（包含思考内容与流式协议开销），请缩小材料或输出要求',
    'MODEL_STREAM_LINE_TOO_LARGE': '模型流式响应单行超过上限，请检查服务端流式协议或缩小输出',
    'MODEL_STREAM_EVENT_TOO_LARGE': '模型流式响应单个事件超过上限，请检查服务端流式协议或缩小输出',
    'MODEL_CONTENT_TOO_LARGE': '模型有效正文超过字符上限，请缩短篇幅或分节生成',
    'DOCUMENT_FONT_MISSING': 'PDF 中文字体未配置', 'DOCUMENT_FONT_INVALID': 'PDF 字体不可用',
    'DOCUMENT_GLYPH_MISSING': '文稿含当前 PDF 字体不支持的字符',
    'AGENT_STORAGE_FAILED': '导出文件保存失败，可重试已保存终稿的排版步骤',
    'AGENT_WORKER_LOST': '任务执行进程多次中断，请重试', 'AGENT_FAILED': '任务未能完成，请重试或更换模型',
    'ACADEMIC_INPUT_CHANGED': '项目输入已改变，请基于当前项目重新创建任务',
    'ACADEMIC_ATTACHMENT_PARSE_FAILED': '有指定附件无法读取，请排除或替换后重新准备提纲。',
    'ACADEMIC_SOURCE_CHANGED': '材料原件或知识文档版本已改变，请重新选择并准备提纲',
    'ACADEMIC_SOURCE_TOO_LARGE': '资料文本超过处理范围，请拆分资料后重新添加',
    'ACADEMIC_EVIDENCE_INVALID': '模型给出的引用无法在原文中定位，未保存该证据，请重试',
    'ACADEMIC_EVIDENCE_REQUIRED': '尚未提取到可定位的文献证据，请检查材料与综述范围',
    'ACADEMIC_OUTLINE_INVALID': '模型未按模板生成完整提纲，请重试',
    'ACADEMIC_SECTION_INVALID': '章节结构或标识未通过校验，请重试',
    'ACADEMIC_CITATION_INVALID': '正文引用与证据记录不一致，请核对引用',
    'ACADEMIC_DOCUMENT_INCOMPLETE': '正文尚未完整生成，已保留章节检查点',
    'ACADEMIC_REVIEW_INVALID': '审校意见引用了不可用章节或证据，请重试',
    'ACADEMIC_ACCEPTANCE_REQUIRED': '请先核对并接受当前完整文档版本',
    'ACADEMIC_SECTION_LOCKED': '章节已锁定，请先解锁后再修改',
}


# 冻结模型名称、协议与参数等可比较配置，不在运行快照保存 API Key。
def model_stamp(model):
    return {'name': model.name, 'model_name': model.model_name, 'provider': model.provider,
        'updated_at': model.updated_at.timestamp(), 'max_tokens': model.max_tokens,
        'temperature': model.temperature, 'context_window_tokens': model.context_window_tokens}


# 实时查询仍启用的账号和成员权限，用于 Worker 执行中复核授权撤销。
def permissions(db, org, owner):
    member = db.get(Membership, owner)
    user = db.get(User, member.user_id) if member else None
    if not member or member.org_id != org or member.status != 'active' or not user or not user.is_active:
        return set()
    return set(db.scalars(select(RolePermission.permission_code).join(MembershipRole,
        (RolePermission.org_id == MembershipRole.org_id) & (RolePermission.role_id == MembershipRole.role_id)).where(
            MembershipRole.org_id == org, MembershipRole.membership_id == owner)))


# 在运行行锁保护下递增事件序号并持久化事件，保证恢复时顺序可追踪。
def event(db, run, kind, data):
    # 调用方持有 run 行锁；sequence 与正文/终态在同一事务提交。
    run.event_sequence += 1
    db.add(AgentEvent(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
        sequence=run.event_sequence, type=kind, data=data))


# 按组织及成员加载运行，修改路径可请求行锁，跨成员记录返回不存在。
def own(db, org, owner, run_id, lock=False):
    query = select(AgentRun).where(AgentRun.id == run_id, AgentRun.org_id == org, AgentRun.owner_id == owner)
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        fail(404, 'AGENT_RUN_NOT_FOUND', '任务不存在或无权访问')
    if row.project_id:
        from app.services.knowledge_access import guard_dependencies, project_dependencies
        guard_dependencies(db, project_dependencies(db, row.project_id))
    return row


# 校验执行权限、定义和模型后建立运行、任务及阶段记录，冻结请求摘要与定义快照。
# 同成员活动任务受部分唯一索引约束，重复请求号必须保持相同标准化输入。
def create(db, ctx, body: ManuscriptRequest):
    from app.modules.agents import workspace_scope
    from app.services.project_workspaces import snapshot_for_conversation
    ctx = fresh_actor(db, ctx, 'agents:use', shared=True)
    access.retire_revoked(db, ctx.org_id, ctx.member.id, ctx.member.execution_epoch)
    values = body.model_dump(mode='json')
    if body.expected_permission_revision is None:
        values.pop('expected_permission_revision', None)
    if body.expected_workspace_revision is None:
        values.pop('expected_workspace_revision', None)
    if not body.workspace_file_ids:
        values.pop('workspace_file_ids', None)
    digest = hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    # 串行化同一成员提交，并使用数据库唯一约束作最后防线。
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    previous = db.scalar(select(AgentRun).where(AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id,
        AgentRun.client_request_id == body.client_request_id))
    if previous:
        if previous.request_digest != digest:
            fail(409, 'AGENT_REQUEST_CONFLICT', '相同请求编号不能提交不同写作要求')
        validate_manuscript_sources(db, previous, ctx.permissions)
        return previous
    conversation = None
    workspace = None
    if body.conversation_id:
        if 'chat:use' not in permissions(db, ctx.org_id, ctx.member.id):
            fail(403, 'FORBIDDEN', '会话写作需要对话权限')
        conversation = db.scalar(select(Conversation).where(Conversation.id == body.conversation_id,
            Conversation.org_id == ctx.org_id, Conversation.owner_id == ctx.member.id,
            Conversation.archived_at.is_(None)))
        if not conversation or not conversation.agent_key:
            fail(404, 'AGENT_CONVERSATION_NOT_FOUND', '文稿 Agent 会话不存在或无权访问')
        workspace = snapshot_for_conversation(db, conversation, body.expected_workspace_revision)
        if 'agent_key' in body.model_fields_set and body.agent_key != conversation.agent_key:
            fail(422, 'AGENT_CONVERSATION_MISMATCH', '所选智能体与会话不匹配')
    definition = definitions.by_key(db, ctx.org_id, conversation.agent_key if conversation else body.agent_key)
    profile = definitions.snapshot(db, definition, permissions(db, ctx.org_id, ctx.member.id))
    if profile['executor_key'] != 'manuscript':
        fail(422, 'ACADEMIC_WORKSPACE_REQUIRED', '请在学术创作工作台选择模板并创建项目')
    if db.scalar(select(AgentRun.id).where(AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id,
            AgentRun.status.in_(['queued', 'running']))):
        fail(409, 'AGENT_ALREADY_RUNNING', '你已有一个待执行或执行中的文稿任务，请先等待或停止')
    model = db.get(ModelConfig, body.model_config_id)
    if not model or model.org_id != ctx.org_id or model.model_type != 'chat' or not model.is_enabled:
        fail(422, 'AGENT_MODEL_UNAVAILABLE', '请选择本组织已启用的对话模型')
    if not export_ready():
        fail(503, 'DOCUMENT_FONT_MISSING', 'PDF 中文字体不可用，请配置后再生成')
    brief = {k: v for k, v in values.items() if k not in ('model_config_id', 'client_request_id', 'conversation_id', 'agent_key',
                                                           'workspace_file_ids', 'expected_workspace_revision')}
    previous_sources = []
    if conversation:
        previous_doc = db.scalar(select(AgentRun).where(AgentRun.org_id == ctx.org_id,
            AgentRun.owner_id == ctx.member.id, AgentRun.conversation_id == conversation.id,
            AgentRun.status == 'completed').order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(1))
        if previous_doc:
            validate_manuscript_sources(db, previous_doc, ctx.permissions)
            previous_sources = (previous_doc.workspace_snapshot or {}).get('sources', [])
            reference = '上一轮终稿（本轮修订依据）：\n' + markdown(Manuscript.model_validate(previous_doc.document))
            brief['previous_manuscript'] = reference
            if len(brief['reference_text']) + len(reference) > 12000:
                fail(422, 'AGENT_CONTEXT_TOO_LARGE', '上一轮终稿与材料超过12000字符，请新建会话并提供精简材料')
    materials = workspace_scope.manuscript_excerpts(db, ctx, workspace, body.workspace_file_ids, brief)
    if materials or previous_sources:
        selected_entries = {row['entry_id'] for row in materials}
        carried = [source for source in previous_sources if source['entry_id'] not in selected_entries]
        workspace = {**workspace, 'sources': [*materials, *carried]}
    _, budget = input_budget(model.provider, model.context_window_tokens, model.max_tokens)
    if estimate(prompt('planning', brief, definition=profile)) > budget:
        fail(422, 'AGENT_CONTEXT_TOO_LARGE', ERRORS['AGENT_CONTEXT_TOO_LARGE'])
    permission_snapshot = execution_policy.resolve_run_policy(db, ctx, conversation, body.expected_permission_revision)
    run = AgentRun(id=uuid4(), org_id=ctx.org_id, owner_id=ctx.member.id, client_request_id=body.client_request_id,
        permission_snapshot=permission_snapshot, workspace_snapshot=workspace,
        execution_epoch=ctx.member.execution_epoch,
        request_digest=digest, model_config_id=model.id, model_snapshot=model_stamp(model), brief=brief,
        title=body.title, conversation_id=body.conversation_id, agent_id=definition.id, agent_key=definition.key,
        agent_version=definition.version, definition_snapshot=profile)
    for effect in ('model', 'personal_artifact'):
        execution_policy.preflight_agent(db, run, effect, ctx.permissions)
    if conversation:
        now, user_id = datetime.now(UTC), uuid4()
        db.add(Message(id=user_id, org_id=ctx.org_id, conversation_id=conversation.id, role='user',
            content=body.requirements, created_at=now, client_request_id=body.client_request_id,
            run_details={'agent_key': run.agent_key, 'agent_run_id': str(run.id)}))
        db.flush()
        db.add(Message(id=run.id, org_id=ctx.org_id, conversation_id=conversation.id, role='assistant',
            content='', status='streaming', reply_to_id=user_id, created_at=now + timedelta(microseconds=1),
            run_details={'agent_key': run.agent_key, 'agent_run_id': str(run.id), 'model_label': model.name}))
        conversation.model_config_id, conversation.updated_at = model.id, now
        if conversation.title == '新会话':
            conversation.title = body.title[:120]
    db.add(run)
    db.flush()
    db.add(AgentJob(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id))
    for index, name in enumerate(STEPS):
        db.add(AgentStep(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, name=name, position=index))
    event(db, run, 'status', {'stage': 'queued', 'message': '任务已保存，等待执行'})
    return run


# 把 Agent 最新运行结果同步到绑定会话的助手消息，保留运行标识和实际状态。
def sync_message(db, run):
    """只把通过校验的检查点发布到绑定的个人会话。"""
    if run.project_id:
        from app.modules.academic.conversations import sync_message as sync_academic
        sync_academic(db, run)
        return
    if not run.conversation_id:
        return
    message = db.get(Message, run.id)
    if not message or message.org_id != run.org_id or message.conversation_id != run.conversation_id:
        raise ModelCallError('AGENT_FAILED', '会话消息关联已失效')
    doc = run.document or run.draft
    message.content = markdown(Manuscript.model_validate(doc)) if doc else ''
    next_status = {'completed': 'complete', 'failed': 'failed', 'cancelled': 'cancelled'}.get(run.status, 'streaming')
    if next_status == 'streaming' and message.status != 'streaming':
        message_feedback.clear(message)
    message.status = next_status
    message.run_details = {'agent_key': run.agent_key, 'agent_run_id': str(run.id), 'model_label': run.model_snapshot['name'],
        'permission_snapshot': run.permission_snapshot or {'mode': 'legacy', 'policy_version': 0},
        'stage': run.stage, 'error_code': run.last_error_code}
    conversation = db.get(Conversation, run.conversation_id)
    if conversation:
        conversation.updated_at = datetime.now(UTC)


# 生成成员可见的运行响应，可按需附加步骤和鉴权产物元数据。
def retry_configuration_issue(db, row):
    """输入或模型变化后旧检查点已不适用，重新入队前即应拒绝。"""
    if row.agent_id and definitions.retired_builtin(db.get(Agent, row.agent_id)):
        return 'AGENT_RETIRED'
    if row.project_id:
        project = db.get(WritingProject, row.project_id)
        if not project or project.revision != row.brief.get('project_revision'):
            return 'ACADEMIC_INPUT_CHANGED'
    model = db.get(ModelConfig, row.model_config_id)
    if not model or not model.is_enabled or model.model_type != 'chat' or model_stamp(model) != row.model_snapshot:
        return 'AGENT_MODEL_CHANGED'
    return None


def response_diagnostics(value):
    """只公开本地测得的响应限制计数，过滤未知字段和任意字符串。"""
    if not isinstance(value, dict):
        return {}
    allowed = {'limit', 'received_bytes', 'line_bytes', 'event_bytes', 'content_characters',
        'reasoning_characters', 'received_packets', 'max_output_tokens'}
    result = {key: number for key, number in value.items() if key in allowed and type(number) is int and number >= 0}
    if value.get('limit_kind') in {'transport_bytes', 'line_bytes', 'event_bytes', 'content_characters'}:
        result['limit_kind'] = value['limit_kind']
    return result


def validate_manuscript_sources(db, row, allowed):
    from app.modules.agents import workspace_scope
    workspace = row.workspace_snapshot or {}
    try:
        workspace_scope.validate_sources(db, row.org_id, row.owner_id, workspace, workspace.get('sources', []), allowed)
    except ModelCallError as exc:
        fail(409, exc.code, exc.message)


# 组装用户可见的运行状态、阶段、产物与恢复提示；返回学术或知识内容前重新核对依赖权限。
def public(db, row, detail=True):
    if row.project_id:
        from app.services.knowledge_access import guard_dependencies, project_dependencies
        guard_dependencies(db, project_dependencies(db, row.project_id))
    data = {'run_id': row.id, 'title': row.title, 'agent_key': row.agent_key, 'agent_version': row.agent_version,
        'permission_snapshot': row.permission_snapshot or {'mode': 'legacy', 'policy_version': 0},
        'agent_id': row.agent_id, 'agent_name': row.definition_snapshot.get('name', '文稿生成'),
        'harness_version': row.definition_snapshot.get('harness', {}).get('version'),
        'status': row.status, 'stage': row.stage, 'stage_label': stage_label(row.stage), 'project_id': row.project_id,
        'created_at': row.created_at, 'started_at': row.started_at, 'finished_at': row.finished_at,
        'event_sequence': row.event_sequence, 'model_name': row.model_snapshot['name'],
        'model_config_id': row.model_config_id, 'conversation_id': row.conversation_id,
        'error_code': row.last_error_code, 'error_message': ERRORS.get(row.last_error_code, '模型或服务调用未完成，请重试') if row.last_error_code else None}
    if detail:
        workspace = row.workspace_snapshot or {}
        if workspace.get('sources'):
            from app.modules.agents import workspace_scope
            try:
                workspace_scope.validate_sources(db, row.org_id, row.owner_id, workspace, workspace['sources'],
                    permissions(db, row.org_id, row.owner_id))
            except ModelCallError:
                data.update(brief={}, outline=None, review=[], document=None, document_markdown='', steps=[], artifacts=[],
                            can_retry=False, restart_required=True, error_message='工作空间材料已不可用，请重新选择资料')
                return data
            data['workspace_sources'] = workspace['sources']
        message = db.get(Message, row.id) if row.conversation_id else None
        data.update(message_id=message.id if message else None, **message_feedback.snapshot(message))
        steps = list(db.scalars(select(AgentStep).where(AgentStep.run_id == row.id).order_by(AgentStep.position)))
        artifacts = db.execute(select(AgentArtifact, FileAsset).join(FileAsset, FileAsset.id == AgentArtifact.file_id).where(AgentArtifact.run_id == row.id))
        doc = row.document or row.draft
        visible_brief = ({k: row.brief.get(k) for k in ('command', 'title', 'target_length', 'section_id')}
                         if row.project_id else {k: v for k, v in row.brief.items() if k != 'previous_manuscript'})
        data.update(brief=visible_brief, outline=row.outline, review=row.review or [],
            document=doc, document_markdown=markdown(Manuscript.model_validate(doc)) if doc else '',
            steps=[{'name': s.name, 'label': stage_label(s.name), 'status': s.status, 'details': s.details,
                'started_at': s.started_at, 'finished_at': s.finished_at} for s in steps],
            artifacts=[{'format': a.format, 'file_id': f.id, 'name': f.name, 'size_bytes': f.size_bytes,
                'sha256': f.sha256, 'available': f.status == 'ready'} for a, f in artifacts])
        current_step = next((step for step in steps if step.name == row.stage), None)
        if current_step and row.last_error_code == 'ACADEMIC_ATTACHMENT_PARSE_FAILED':
            files = (current_step.details.get('failure') or {}).get('unreadable_files', [])
            if files:
                data['error_message'] = '；'.join(f"{item['title']}：{item['reason']}" for item in files)
        data['error_diagnostics'] = response_diagnostics((current_step.details or {}).get('failure')) if current_step else {}
    member = db.get(Membership, row.owner_id)
    revoked = row.status != 'completed' and member and member.execution_epoch != row.execution_epoch
    if revoked:
        data.update(status='failed', error_code='EXECUTION_REVOKED', error_message=access.MESSAGES['EXECUTION_REVOKED'])
    data['can_retry'] = data['status'] in ('failed', 'cancelled') and data['error_code'] != 'EXECUTION_REVOKED'
    data.update(retry_blocked_code=None, retry_blocked_reason=None, restart_required=False)
    if data['can_retry'] and db.scalar(select(AgentStep.id).where(AgentStep.run_id == row.id,
            AgentStep.details['external_outcome'].astext == 'external_outcome_unknown').limit(1)):
        data['can_retry'] = False
        data.update(retry_blocked_code='EXTERNAL_OUTCOME_UNKNOWN', retry_blocked_reason='请先核对外部执行结果，再创建明确的恢复任务')
    if data['can_retry']:
        issue = retry_configuration_issue(db, row)
        if issue:
            data.update(can_retry=False, retry_blocked_code=issue, retry_blocked_reason=ERRORS[issue], restart_required=issue != 'AGENT_RETIRED')
    return data


# 在成员锁内复核失败运行，保留已完成检查点并重置待继续的任务和消息状态。
def retry(db, ctx, run_id):
    from app.modules.agents import workspace_scope
    ctx = fresh_actor(db, ctx, 'agents:use', shared=True)
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    previous = own(db, ctx.org_id, ctx.member.id, run_id)
    workspace_scope.active(db, previous.org_id, previous.owner_id, previous.workspace_snapshot, retry=True)
    row = own(db, ctx.org_id, ctx.member.id, run_id, lock=True)
    execution_policy.require_run(db, row, ctx.permissions)
    access.assert_epoch(db, ctx, row)
    if row.status not in ('failed', 'cancelled'):
        fail(409, 'AGENT_RETRY_STATE', '仅可重试失败或已停止的任务')
    issue = retry_configuration_issue(db, row)
    if issue:
        fail(409, issue, ERRORS[issue])
    if db.scalar(select(AgentStep.id).where(AgentStep.run_id == row.id,
            AgentStep.details['external_outcome'].astext == 'external_outcome_unknown').limit(1)):
        fail(409, 'EXTERNAL_OUTCOME_UNKNOWN', '请先核对外部执行结果，再新建明确的恢复任务')
    if row.definition_snapshot:
        try:
            definitions.check_snapshot(db, row.org_id, row.definition_snapshot, permissions(db, row.org_id, row.owner_id))
        except ModelCallError as exc:
            fail(409, exc.code, exc.message)
    else:
        definition = definitions.by_key(db, row.org_id, row.agent_key)
        row.definition_snapshot = definitions.snapshot(db, definition, permissions(db, row.org_id, row.owner_id))
        row.agent_id = definition.id
    active = db.scalar(select(AgentRun.id).where(AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id,
        AgentRun.status.in_(['queued', 'running'])))
    if active:
        fail(409, 'AGENT_ALREADY_RUNNING', '请先完成或停止当前任务')
    job = db.scalar(select(AgentJob).where(AgentJob.run_id == row.id).with_for_update())
    now = db.scalar(select(func.clock_timestamp()))
    if job.status == 'running' and job.lease_until and job.lease_until > now:
        fail(409, 'AGENT_STOPPING', '原执行进程正在停止，请稍后重试')
    row.status, row.stage, row.cancel_requested, row.last_error_code, row.finished_at = 'queued', 'queued', False, None, None
    job.status, job.attempts, job.last_error_code = 'queued', 0, None
    job.lease_token, job.lease_until, job.available_at = None, None, now
    event(db, row, 'status', {'stage': 'queued', 'message': '已重新排队，将继续未完成步骤'})
    sync_message(db, row)
    return row


# 持久记录取消意图；排队任务立即终止，运行中任务交由租约持有者在检查点收尾。
def cancel(db, ctx, run_id):
    organization_lock(db, ctx.org_id, shared=True)
    row = own(db, ctx.org_id, ctx.member.id, run_id, lock=True)
    if row.status in TERMINAL:
        return row
    row.cancel_requested = True
    if row.status == 'queued':
        row.status, row.finished_at, row.last_error_code = 'cancelled', datetime.now(UTC), 'AGENT_CANCELLED'
        event(db, row, 'cancelled', {'message': '任务已停止'})
        job = db.scalar(select(AgentJob).where(AgentJob.run_id == row.id).with_for_update())
        job.status, job.lease_until = 'cancelled', None
        sync_message(db, row)
    else:
        event(db, row, 'status', {'stage': row.stage, 'message': '正在停止任务'})
    return row


# 恢复成员 RLS 后锁定运行和任务，验证租约令牌、取消标志、会话及实时权限。
# require_access=False 仅用于受控收尾，不代表跳过租约所有权验证。
def locked(db, job, require_access=True):
    organization_lock(db, job['org_id'], shared=True)
    set_memory_scope(db, job['org_id'], job['owner_id'])
    run = db.scalar(select(AgentRun).where(AgentRun.id == job['run_id']).with_for_update())
    task = db.scalar(select(AgentJob).where(AgentJob.id == job['id']).with_for_update())
    verify_lease_owner(run, task, job)
    if require_access:
        verify_running_access(db, run, task, db.scalar(select(func.clock_timestamp())))
    return run, task


def verify_lease_owner(run, task, job):
    if not run or not task or task.run_id != run.id or task.lease_token != job['lease_token'] or task.status != 'running':
        raise ModelCallError('AGENT_LEASE_LOST', '运行所有权已改变')


def verify_lease_deadline(deadline, now):
    if deadline is None or deadline <= now:
        raise ModelCallError('AGENT_LEASE_LOST', '任务租约已经过期，请复核后显式重试')


def verify_running_access(db, run, task, now):
    """检查最新授权与租约期限。所有调用者已持有本组织共享锁。"""
    allowed = permissions(db, run.org_id, run.owner_id)
    from app.modules.agents import workspace_scope
    workspace = getattr(run, 'workspace_snapshot', None) or {}
    workspace_scope.active(db, run.org_id, run.owner_id, workspace)
    workspace_scope.validate_sources(db, run.org_id, run.owner_id, workspace, workspace.get('sources', []), allowed)
    execution_policy.check_run(db, run, allowed)
    verify_lease_deadline(task.lease_until, now)
    access.boundary(db, run.org_id, run.owner_id, run.execution_epoch)
    if run.cancel_requested or run.status == 'cancelled':
        raise ModelCallError('AGENT_CANCELLED', ERRORS['AGENT_CANCELLED'])
    if not NEEDED.issubset(allowed):
        raise ModelCallError('AGENT_ACCESS_REVOKED', ERRORS['AGENT_ACCESS_REVOKED'])
    if run.project_id:
        from app.services.knowledge_access import project_dependencies, dependencies_allowed, state
        deps = project_dependencies(db, run.project_id)
        action = 'doc.export' if run.brief.get('command') == 'export' else None
        epoch_changed = deps and run.brief.get('knowledge_epoch', 0) != state(db, run.org_id)['epoch']
        if epoch_changed or not dependencies_allowed(db, deps, action):
            raise ModelCallError('KNOWLEDGE_ACCESS_REVOKED', '项目资料授权已失效')
    if run.definition_snapshot:
        definitions.check_snapshot(db, run.org_id, run.definition_snapshot, allowed)
    if run.conversation_id:
        conv = db.get(Conversation, run.conversation_id)
        if not conv or conv.archived_at or 'chat:use' not in allowed:
            raise ModelCallError('AGENT_ACCESS_REVOKED', ERRORS['AGENT_ACCESS_REVOKED'])


@contextmanager
def running_transaction(job, *, require_access=True):
    """在同一持锁事务内提交有效租约的操作，等待其他业务行锁也计入租约期限。"""
    with SessionFactory.begin() as db:
        run, task = locked(db, job, require_access=require_access)
        if not require_access:
            verify_lease_deadline(task.lease_until, db.scalar(select(func.clock_timestamp())))
        deadline = task.lease_until  # 完成发布会清空该字段，仍须核对进入事务时的真实期限。
        yield db, run, task
        db.flush()
        verify_lease_deadline(deadline, db.scalar(select(func.clock_timestamp())))


def renew_lease(db, job):
    """每次心跳都复核权限；检查点或发布事务持行锁时保留现有有效租约。"""
    organization_lock(db, job['org_id'], shared=True)
    set_memory_scope(db, job['org_id'], job['owner_id'])
    row = db.execute(select(AgentRun, AgentJob)
                     .join(AgentJob, AgentJob.run_id == AgentRun.id)
                     .where(AgentRun.id == job['run_id'], AgentJob.id == job['id'])).one_or_none()
    if row is None:
        raise ModelCallError('AGENT_LEASE_LOST', '运行所有权已改变')
    run, task = row
    if task.lease_token == job['lease_token'] and task.status == 'succeeded' and run.status == 'completed':
        return  # 发布已提交，执行线程可能仍在清理暂存文件。
    verify_lease_owner(run, task, job)
    verify_running_access(db, run, task, db.scalar(select(func.clock_timestamp())))
    now = db.scalar(select(func.clock_timestamp()))
    verify_lease_deadline(task.lease_until, now)
    if task.lease_until - now > timedelta(seconds=30):
        return
    # 临近续期才锁任务行，不与执行线程争抢运行行。下次心跳会重查；
    # 正在写入的任务仍受原到期时间约束，不把跳过的续期视为延期成功。
    task = db.scalar(select(AgentJob).where(AgentJob.id == job['id'])
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if task is None:
        return
    verify_lease_owner(run, task, job)
    now = db.scalar(select(func.clock_timestamp()))
    verify_lease_deadline(task.lease_until, now)
    task.lease_until = now + timedelta(seconds=60)


# 在短事务中取得可执行快照，补齐旧 Skill 包信息并拒绝运行期间发生变化的模型配置。
def snapshot(job):
    from app.modules.skills.runtime import freeze_runtime
    from app.core.secrets import decrypt_api_key
    from app.integrations.models import ModelConnection
    with running_transaction(job) as (db, run, task):
        if not run.definition_snapshot:
            definition = definitions.by_key(db, run.org_id, run.agent_key)
            run.definition_snapshot = definitions.snapshot(db, definition, permissions(db, run.org_id, run.owner_id))
        run.definition_snapshot = freeze_runtime(run.definition_snapshot)
        model = db.get(ModelConfig, run.model_config_id)
        if not model or not model.is_enabled or model.model_type != 'chat' or model_stamp(model) != run.model_snapshot:
            raise ModelCallError('AGENT_MODEL_CHANGED', ERRORS['AGENT_MODEL_CHANGED'])
        connection = ModelConnection(model.provider, 'chat', model.base_url, model.model_name, model.temperature,
            model.max_tokens, decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else '',
            context_window_tokens=model.context_window_tokens)
        return {'brief': run.brief, 'outline': run.outline, 'draft': run.draft, 'document': run.document, 'project_id': run.project_id,
            'connection': connection, 'window': model.context_window_tokens, 'definition': run.definition_snapshot}


# 读取租约关联的运行，根据是否属于学术项目选择相应的总体超时预算。
def timeout_budget(job):
    with running_transaction(job) as (db, run, _):
        settings = get_settings()
        return settings.academic_run_timeout_seconds if run.project_id else settings.agent_run_timeout_seconds


# 确认任务租约仍有效后进入指定阶段，更新开始时间并发出真实状态事件。
def start_step(job, name):
    with running_transaction(job) as (db, run, task):
        decision = execution_policy.verify_agent(db, run, 'personal_artifact' if name == 'exporting' else 'model', permissions(db, run.org_id, run.owner_id))
        run.status, run.stage = 'running', name
        run.started_at = run.started_at or datetime.now(UTC)
        step = db.scalar(select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.name == name))
        step.status, step.started_at, step.finished_at = 'running', datetime.now(UTC), None
        step.details = {**(step.details or {}), 'authorization': decision}
        event(db, run, 'status', {'stage': name, 'message': stage_label(name)})


# 在租约与授权复核后记录已接收字符数，只报告真实进度，不生成虚构百分比。
def progress(job, name, characters):
    with running_transaction(job) as (db, run, task):
        event(db, run, 'status', {'stage': name, 'received_characters': characters,
            'message': f'{stage_label(name)}：已接收 {characters} 字符'})


# 持久化 Harness 阶段校验与纠正元数据，控制字段范围并同步阶段观察状态。
def trace(job, name, data):
    """将不含正文且大小受限的生命周期信息写入已有的私有步骤表和事件表。"""
    with running_transaction(job) as (db, run, task):
        step = db.scalar(select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.name == name))
        record = {key: value for key, value in data.items() if key in {
            'phase', 'message', 'harness_version', 'attempt', 'repairs', 'output_mode', 'issues',
            'normalizations', 'received_characters', 'skill'}}
        for key in ('max_output_tokens', 'error_code'):
            if key in data:
                record[key] = data[key]
        if isinstance(data.get('diagnostics'), dict):
            record['diagnostics'] = response_diagnostics(data['diagnostics'])
        record['at'] = datetime.now(UTC).isoformat()
        details = dict(step.details)
        details['history'] = [*details.get('history', []), record][-32:]
        details['message'] = record.get('message', '')
        if 'skill' in record:
            details['skill'] = record['skill']
        step.details = details
        event(db, run, 'status', {'stage': name, **record})


# 校验所有权后保存当前阶段结构化结果和诊断，供失败后恢复使用。
def checkpoint(job, name, value, metrics):
    with running_transaction(job) as (db, run, task):
        key = {'planning': 'outline', 'drafting': 'draft', 'reviewing': 'document'}[name]
        setattr(run, key, value['document'] if name == 'reviewing' else value)
        if name == 'reviewing':
            run.review = value['notes']
            from app.integrations.document_export import text_parts
            count = sum(len(t) for t in text_parts(Manuscript.model_validate(run.document)))
            target = run.brief.get('target_length', 1800)
            if count < target * .5 or count > target * 1.8:
                run.review = run.review + [f'终稿约{count}字符，与期望{target}字存在较大差异，请按实际用途复核篇幅。']
        step = db.scalar(select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.name == name))
        step.status, step.finished_at, step.details = 'completed', datetime.now(UTC), {**step.details, **metrics}
        event(db, run, 'status', {'stage': name, 'message': LABELS[name] + '完成'})
        sync_message(db, run)
        if name in ('drafting', 'reviewing'):
            doc = run.document if name == 'reviewing' else run.draft
            event(db, run, 'delta', {'text': markdown(Manuscript.model_validate(doc)), 'replace': True})


# 在最终授权及取消复核下发布私有产物、关联文件并提交完成事件和会话消息。
def publish(job, doc):
    from app.modules.agents import workspace_scope
    with running_transaction(job) as (db, run, _):
        execution_policy.verify_agent(db, run, 'personal_artifact', permissions(db, run.org_id, run.owner_id))
    import re
    files = render(Manuscript.model_validate(doc))
    storage, bucket, uploaded = object_storage(), get_settings().minio_bucket, []
    try:
        for fmt, content in files.items():
            with running_transaction(job) as (db, run, _):
                execution_policy.verify_agent(db, run, 'personal_artifact', permissions(db, run.org_id, run.owner_id))
            key = f'agent/{job["org_id"]}/{job["owner_id"]}/{job["run_id"]}/{job["lease_token"]}/{uuid4().hex}.{fmt}'
            storage.put_object(bucket, key, io.BytesIO(content), len(content), content_type=MIMES[fmt])
            uploaded.append((fmt, key, content))
        with running_transaction(job) as (db, run, task):
            decision = execution_policy.verify_agent(db, run, 'personal_artifact', permissions(db, run.org_id, run.owner_id))
            for fmt, key, content in uploaded:
                filename = re.sub(r'[<>:"/\\|?*\r\n\x00-\x1f]', ' ', run.title).strip(' .')[:100] or '文稿'
                file = FileAsset(org_id=run.org_id, owner_id=run.owner_id, name=filename + '.' + fmt,
                    bucket=bucket, object_key=key, size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(), content_type=MIMES[fmt], status='ready')
                db.add(file)
                db.flush()
                db.add(AgentArtifact(org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, file_id=file.id, format=fmt))
                workspace_scope.publish(db, run, run.workspace_snapshot, file, f'manuscript:{run.id}:{fmt}')
            step = db.scalar(select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.name == 'exporting'))
            step.status, step.finished_at = 'completed', datetime.now(UTC)
            step.details = {'formats': list(files), 'total_bytes': sum(map(len, files.values())), 'authorization': decision}
            run.status, run.stage, run.finished_at, run.last_error_code = 'completed', 'completed', datetime.now(UTC), None
            sync_message(db, run)
            task.status, task.lease_until = 'succeeded', None
            event(db, run, 'completed', {'message': 'DOCX 和 PDF 已生成', 'formats': list(files)})
            member = db.get(Membership, run.owner_id)
            db.add(AuditLog(org_id=run.org_id, actor_id=member.user_id, action='agent.run.completed', resource_type='agent_run',
                resource_id=str(run.id), request_id=str(run.id), details=step.details))
    except Exception as exc:
        # 数据库提交应答丢失时，确认引用状态后再补偿本租约上传的对象。
        try:
            with SessionFactory.begin() as db:
                set_memory_scope(db, job['org_id'], job['owner_id'])
                retained = set(db.scalars(select(FileAsset.object_key).where(FileAsset.org_id == job['org_id'],
                    FileAsset.owner_id == job['owner_id'], FileAsset.object_key.in_([key for _, key, _ in uploaded]))))
        except Exception:
            raise exc
        for _, key, _ in uploaded:
            if key in retained:
                continue
            try:
                storage.remove_object(bucket, key)
            except Exception:
                pass
        if isinstance(exc, ModelCallError):
            raise
        raise ModelCallError('AGENT_STORAGE_FAILED', ERRORS['AGENT_STORAGE_FAILED']) from None


# 持久化取消或安全失败终态，保留前序检查点并同步任务、步骤和会话状态。
def finish_error(job, code, diagnostics=None):
    try:
        with running_transaction(job, require_access=False) as (db, run, task):
            if run.status == 'completed':
                return
            status = 'cancelled' if code != 'EXECUTION_REVOKED' and (code == 'AGENT_CANCELLED' or run.cancel_requested) else 'failed'
            run.status, run.finished_at, run.last_error_code = status, datetime.now(UTC), code
            sync_message(db, run)
            task.status, task.lease_until, task.last_error_code = status, None, code
            step = db.scalar(select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.name == run.stage))
            if step and step.status != 'completed':
                step.status, step.finished_at = status, datetime.now(UTC)
                if diagnostics:
                    step.details = {**step.details, 'failure': diagnostics}
                if code in {'EXECUTION_REVOKED', 'AUTHZ_CHECK_UNAVAILABLE', 'EXECUTION_RECOVERY_REQUIRED'}:
                    step.details = {**step.details, 'external_outcome': 'external_outcome_unknown'}
            event(db, run, status, {'error_code': code, 'message': ERRORS.get(code, '模型或服务调用未完成，请重试')})
            member = db.get(Membership, run.owner_id)
            db.add(AuditLog(org_id=run.org_id, actor_id=member.user_id if member else None, action='agent.run.' + status,
                resource_type='agent_run', resource_id=str(run.id), request_id=str(run.id), details={'error_code': code, 'stage': run.stage}))
    except ModelCallError as exc:
        # 租约已经过期或已被接管。即使刚才仍持有 token，也只能由接管者提交恢复终态。
        if exc.code != 'AGENT_LEASE_LOST':
            raise
