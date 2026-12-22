"""结合组织策略、会话权限、资源授权和租约，判断执行动作是否需要用户确认。"""
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.entities import Conversation, Message, Organization

VERSION = 1
SOURCES = {'arxiv': 'export.arxiv.org', 'crossref': 'api.crossref.org',
           'wikipedia': 'en.wikipedia.org', 'github': 'api.github.com'}
EFFECTS = {'github_list_open_prs': 'read', 'github_get_pr_summary': 'read',
    'research_rate': 'read', 'project_budget': 'read', 'project_field_check': 'read',
    'lark_cli': 'read', 'lark_reference': 'read',
    'read_knowledge_excerpt': 'read', 'record_material_note': 'read', 'web_search': 'public_search', 'save_markdown': 'personal_artifact',
    'write_document_section': 'personal_artifact', 'assemble_document': 'personal_artifact',
    'export_document': 'personal_artifact', 'list_files': 'read', 'read_file': 'read',
    'load_skill': 'read', 'read_package_resource': 'read', 'execute_skill': 'model',
    'delegate': 'model', 'delegate_team': 'model', 'reflect': 'model', 'csv_statistics': 'sandbox_compute'}


class OrganizationPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    full_access_enabled: bool = True
    allow_skill_discovery: bool = True
    allow_sandbox_compute: bool = False
    allowed_sources: list[Literal['arxiv', 'crossref', 'wikipedia', 'github']] = Field(default_factory=lambda: list(SOURCES))
    ask_effects: list[Literal['public_search', 'personal_artifact', 'read', 'model', 'sandbox_compute']] = Field(default_factory=list)
    deny_effects: list[Literal['public_search', 'personal_artifact', 'read', 'model', 'sandbox_compute']] = Field(default_factory=list)
    restricted_external: Literal['ask', 'deny'] = 'ask'


# 重新读取组织当前的策略及修订号，并使用固定类型校验数据库中的策略内容。
def org_policy(db, org_id):
    org = db.scalar(select(Organization).where(Organization.id == org_id).execution_options(populate_existing=True))
    return org, OrganizationPolicy.model_validate(org.execution_policy)


# 结合组织开关与成员权限计算可选执行模式，并为不可用模式返回原因。
def choices(db, org_id, allowed):
    org, policy = org_policy(db, org_id)
    full = policy.full_access_enabled and 'execution:full_access' in allowed
    return {'allowed_modes': ['default', 'full_access'] if full else ['default'],
            'unavailable_reason': None if full else '组织未开放完全访问或当前角色未获授权',
            'org_policy_revision': org.execution_policy_revision}


def check_mode_choice(db, ctx, mode, acknowledged):
    options = choices(db, ctx.org_id, ctx.permissions)
    if mode not in options['allowed_modes']:
        fail(403, 'FULL_ACCESS_UNAVAILABLE', options['unavailable_reason'])
    if mode == 'full_access' and not acknowledged:
        fail(422, 'PERMISSION_ACK_REQUIRED', '开启完全访问需要明确确认当前授权范围')
    return options


# 校验客户端看到的权限修订号与会话一致，再固定本轮模式、组织版本和选择来源，保护历史执行语义。
def resolve_run_policy(db, ctx, conversation, expected_revision):
    if conversation is None:
        if expected_revision is not None:
            fail(422, 'PERMISSION_CONVERSATION_REQUIRED', '无会话运行不能携带会话权限版本')
        mode, revision, source = 'default', None, 'standalone_default'
    else:
        mode, revision, source = conversation.permission_mode, conversation.permission_revision, 'conversation'
        if expected_revision != revision and (expected_revision is not None or mode != 'default'):
            fail(409, 'PERMISSION_REVISION_CHANGED', '会话权限设置已改变，请刷新后提交')
    org, policy = org_policy(db, ctx.org_id)
    if 'model' in policy.deny_effects or 'model' in policy.ask_effects:
        fail(403, 'EXECUTION_POLICY_DENIED', '组织未允许自动模型执行，请联系管理员调整执行策略')
    if mode == 'full_access' and (not policy.full_access_enabled or 'execution:full_access' not in ctx.permissions):
        fail(403, 'FULL_ACCESS_UNAVAILABLE', '当前账号不能使用完全访问档位')
    return {'mode': mode, 'policy_version': VERSION, 'source': source,
            'conversation_permission_revision': revision, 'org_policy_revision': org.execution_policy_revision}


# 按运行保存的策略快照复核现有权限及组织上限，旧版运行按对应协议处理。
def check_run(db, run, allowed):
    snapshot = run.permission_snapshot
    _, policy = org_policy(db, run.org_id)
    if 'model' in policy.deny_effects or 'model' in policy.ask_effects:
        raise ModelCallError('EXECUTION_POLICY_DENIED', '组织已停止自动模型执行')
    if not snapshot:
        return  # 已有运行及其重试沿用原有审批规则。
    if snapshot.get('policy_version') != VERSION or snapshot.get('mode') not in {'default', 'full_access'}:
        raise ModelCallError('EXECUTION_POLICY_UNSUPPORTED', '执行权限协议版本不兼容，请更新执行器')
    if snapshot['mode'] == 'full_access' and ('execution:full_access' not in allowed or not policy.full_access_enabled):
        raise ModelCallError('EXECUTION_POLICY_DENIED', '完全访问能力已收紧或撤销')


# 将后台执行用的权限错误转换为 API 业务响应，供提交或恢复前检查。
def require_run(db, run, allowed):
    try:
        check_run(db, run, allowed)
    except ModelCallError as error:
        fail(403, error.code, error.message)


# 按稳定键序为参与授权判断的动作参数生成摘要，避免批准一个动作后替换其参数。
def arguments_digest(arguments):
    value = {key: value for key, value in arguments.items() if key not in {'summary', 'task_id'}}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def evaluate_action(db, run, name, arguments, action_id, *, state=None):
    """调用方必须先校验能力参数与当前资源访问权限。"""
    snapshot = run.permission_snapshot
    state = state if state is not None else getattr(run, 'state', {})
    effect = EFFECTS.get(name)
    digest = arguments_digest(arguments)
    org, policy = org_policy(db, run.org_id)
    scope = {'source': arguments.get('source', 'arxiv')} if effect == 'public_search' else {'kind': 'own_run'}
    feishu_search = name == 'web_search' and bool(getattr(run, 'request', {}).get('_lark_skill'))
    restricted = effect == 'public_search' and (feishu_search or bool(state.get('_restricted_context')))
    if feishu_search:
        scope.update(kind='feishu_search', date_window=arguments.get('_date_window'))
    if name in {'github_list_open_prs', 'github_get_pr_summary'}:
        scope = {'kind': 'connector_read', 'grant': run.request.get('_connector_grant')}
        restricted = True
    if name == 'lark_cli':
        risk = arguments.get('_risk')
        if risk in ('write', 'high-risk-write'):
            effect = 'connector_write'
        restricted = True
        scope = {'kind': 'feishu_cli', 'grant': run.request.get('_integration'),
                 'account_label': arguments.get('_account_label'), 'skill': run.request.get('_lark_skill'),
                 'risk': risk, 'effect': 'write' if effect == 'connector_write' else 'read'}
        if arguments.get('_resolved_skill'):
            scope['resolved_skill'] = arguments['_resolved_skill']
    decision, source, reason = 'allow', 'default_policy', 'ROUTINE_AUTHORIZED_OPERATION'
    if not effect:
        decision, source, reason = 'deny', 'org_policy', 'UNREGISTERED_EFFECT'
    elif effect in policy.deny_effects:
        decision, source, reason = 'deny', 'org_policy', 'ORGANIZATION_DENIED'
    elif name == 'lark_cli' and risk not in ('schema', 'help'):
        if policy.restricted_external == 'deny' or 'read' in policy.deny_effects:
            decision, source, reason = 'deny', 'org_policy', 'RESTRICTED_CONTEXT_EXTERNAL_DENIED'
        else:
            decision, reason = 'ask', 'FEISHU_CLI_CONFIRMATION'
    elif effect == 'sandbox_compute':
        if not policy.allow_sandbox_compute or {'read', 'personal_artifact'} & set(policy.deny_effects):
            decision, source, reason = 'deny', 'org_policy', 'SANDBOX_COMPUTE_DENIED'
        else:
            decision, reason = 'ask', 'SANDBOX_COMPUTE_CONFIRMATION'
            scope = {'kind': 'sandbox_compute', 'input_sha256': arguments.get('sha256')}
    elif effect == 'public_search' and scope['source'] not in policy.allowed_sources:
        decision, source, reason = 'deny', 'org_policy', 'SOURCE_NOT_ALLOWED'
    elif effect == 'public_search' and restricted and policy.restricted_external == 'deny':
        decision, source, reason = 'deny', 'org_policy', 'RESTRICTED_CONTEXT_EXTERNAL_DENIED'
    elif effect in policy.ask_effects or effect == 'public_search':
        decision, reason = 'ask', 'ORGANIZATION_CONFIRMATION' if effect in policy.ask_effects else 'PUBLIC_SEARCH_CONFIRMATION'
        if (effect not in policy.ask_effects and snapshot.get('mode') == 'full_access' and not restricted):
            decision, source, reason = 'allow', 'full_access_policy', 'AUTHORIZED_PUBLIC_SEARCH'
        if restricted and effect == 'public_search':
            reason = 'RESTRICTED_CONTEXT_CONFIRMATION'
    for grant in state.get('_permission_grants', []):
        if (decision != 'deny' and grant.get('org_policy_revision') == org.execution_policy_revision
                and grant.get('policy_version') == VERSION and grant.get('effect') == effect
                and grant.get('capability') == name and grant.get('expires_at', '') > datetime.now(UTC).isoformat()
                and grant.get('scope') == scope and grant.get('restricted') == restricted
                and grant.get('run_id') == str(run.id)
                and (grant.get('action_id') == str(action_id) and grant.get('arguments_sha256') == digest
                     or grant.get('action_id') is None and not restricted and effect != 'sandbox_compute')):
            decision, source, reason = 'allow', grant['source'], 'EXPLICIT_USER_APPROVAL'
            break
    return {'decision': decision, 'source': source, 'reason': reason, 'effect': effect, 'scope': scope, 'capability': name,
            'arguments_sha256': digest, 'action_id': str(action_id), 'policy_version': VERSION,
            'org_policy_revision': org.execution_policy_revision, 'restricted': restricted}


# 结合当前权限、运行策略、动作风险和已有批准记录决定允许或询问；旧运行沿用原审批规则。
def authorize_task(db, run, row, allowed, *, state=None):
    check_run(db, run, allowed)
    state = state if state is not None else run.state
    if not run.permission_snapshot:
        from app.modules.agents.loop_tools import needs_approval
        upper = evaluate_action(db, run, row.name if row.kind == 'tool' else row.kind, row.arguments, row.id, state=state)
        _, policy = org_policy(db, run.org_id)
        if upper['decision'] == 'deny':
            raise ModelCallError('EXECUTION_POLICY_DENIED', '组织策略禁止此操作')
        if upper['effect'] in policy.ask_effects or upper.get('restricted'):
            return upper
        ask = row.kind == 'tool' and needs_approval(row.name) and row.name not in state.get('grants', []) and state.get('approved_action_id') != str(row.id)
        return {'decision': 'ask' if ask else 'allow', 'source': 'legacy_v1', 'reason': 'LEGACY_APPROVAL'}
    result = evaluate_action(db, run, row.name if row.kind == 'tool' else row.kind, row.arguments, row.id, state=state)
    if result['decision'] == 'deny':
        raise ModelCallError('EXECUTION_POLICY_DENIED', '组织执行策略禁止当前动作：' + result['reason'])
    return result


# 将显式同意绑定到具体动作或限定范围，在运行状态中保存必要的参数摘要和有效期。
def grant_action(db, run, row, state, once):
    result = evaluate_action(db, run, row.name if row.kind == 'tool' else row.kind, row.arguments, row.id, state=state)
    if result['decision'] == 'deny':
        fail(403, 'EXECUTION_POLICY_DENIED', '当前策略禁止此操作，用户许可不能覆盖')
    if result['effect'] == 'sandbox_compute' and not once:
        fail(422, 'TASK_RESPONSE_INVALID', '隔离计算只支持仅允许这次或拒绝')
    feishu = row.name == 'lark_cli' or result['scope'].get('kind') == 'feishu_search'
    if feishu and not once:
        fail(422, 'TASK_RESPONSE_INVALID', '飞书命令与关联检索仅允许逐次确认')
    grant = {key: result[key] for key in ('effect', 'scope', 'capability', 'arguments_sha256', 'policy_version', 'org_policy_revision', 'restricted')}
    grant.update(run_id=str(run.id), action_id=str(row.id) if once or result['restricted'] else None,
                 expires_at=(datetime.now(UTC) + (timedelta(minutes=5) if feishu else timedelta(hours=24))).isoformat(),
                 source='user_once' if once or result['restricted'] else 'user_run')
    if result['effect'] == 'sandbox_compute':
        grant['approval_id'] = str(uuid4())
    state['_permission_grants'] = (state.get('_permission_grants', []) + [grant])[-128:]


# 对文稿专家的副作用先检查运行策略，再按影响类型决定能否继续执行。
def verify_agent(db, run, effect, allowed):
    check_run(db, run, allowed)
    name = 'save_markdown' if effect == 'personal_artifact' else 'delegate'
    result = evaluate_action(db, run, name, {}, run.id)
    if result['decision'] != 'allow':
        raise ModelCallError('EXECUTION_POLICY_DENIED', '组织策略要求额外确认或禁止此操作，请先调整策略再启动')
    return result


# 在专家启动前预检动作影响，将执行器错误转换为客户端可处理的阻塞原因。
def preflight_agent(db, run, effect, allowed):
    try:
        return verify_agent(db, run, effect, allowed)
    except ModelCallError as error:
        fail(403, error.code, error.message)


# 为普通聊天复用运行权限检查，使用当前成员的有效权限复核已固定的策略。
def check_chat(db, org_id, owner_id, snapshot, skill=None):
    from types import SimpleNamespace
    from app.services.agent_runs import permissions
    run = SimpleNamespace(org_id=org_id, owner_id=owner_id, permission_snapshot=snapshot or {})
    allowed = permissions(db, org_id, owner_id)
    check_run(db, run, allowed)
    if skill:
        from app.services.chat_skills import check_snapshot
        check_snapshot(db, org_id, skill, allowed)


# 在新的短事务里取得组织锁并设置成员范围，为已开始的聊天重新检查权限。
def check_chat_live(org_id, owner_id, snapshot, skill=None):
    from app.core.db import SessionFactory, set_memory_scope
    from app.services.authorization import organization_lock
    with SessionFactory.begin() as db:
        organization_lock(db, org_id, shared=True)
        set_memory_scope(db, org_id, owner_id)
        check_chat(db, org_id, owner_id, snapshot, skill)


# 检查会话中未结束的规划、专家或问答运行，活动期间禁止切换执行权限模式。
def assert_idle(db, ctx, conversation, *, operation='切换权限'):
    from app.models.tasks import TaskRun
    from app.models.agents import AgentRun
    task = db.scalar(select(TaskRun.id).where(TaskRun.conversation_id == conversation.id,
        TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id,
        TaskRun.status.in_(['queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool'])).limit(1))
    agent = db.scalar(select(AgentRun.id).where(AgentRun.conversation_id == conversation.id,
        AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id, AgentRun.status.in_(['queued', 'running'])).limit(1))
    streaming = db.scalar(select(Message.id).where(Message.conversation_id == conversation.id,
        Message.org_id == ctx.org_id, Message.status == 'streaming').limit(1))
    if task or agent or streaming:
        fail(409, 'EXECUTION_ACTIVE', '当前任务结束或停止后可' + operation)


# 锁定个人会话，确认无活动运行后核对修订号、可选模式和必要确认，再写入新的权限版本。
def update_mode(db, ctx, ident, body):
    from app.services.authorization import fresh_actor
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    conversation = db.scalar(select(Conversation).where(Conversation.id == ident, Conversation.org_id == ctx.org_id,
        Conversation.owner_id == ctx.member.id, Conversation.archived_at.is_(None)).with_for_update())
    if not conversation:
        fail(404, 'NOT_FOUND', '会话不存在')
    assert_idle(db, ctx, conversation)
    if conversation.permission_revision != body.expected_permission_revision:
        fail(409, 'PERMISSION_REVISION_CHANGED', '权限设置已改变，请刷新后重试')
    options = check_mode_choice(db, ctx, body.permission_mode, body.acknowledged)
    if conversation.permission_mode != body.permission_mode:
        conversation.permission_mode = body.permission_mode
        conversation.permission_revision += 1
    return conversation, options
