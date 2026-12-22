"""Per-run GitHub read grants. Only the server resolves a binding and repository."""

from datetime import timedelta
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.core.db import SessionFactory
from app.core.errors import fail
from app.integrations import github, work_apps
from app.integrations.models import ModelCallError
from app.models.entities import ModelConfig
from app.models.integrations import IntegrationOperation
from app.services import integration_access as access
from app.services.execution_policy import org_policy


class ListPulls(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    page: int = Field(default=1, ge=1, le=100)


class PullSummary(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    number: int = Field(ge=1, le=2**31 - 1)


TOOLS = {
    'github_list_open_prs': (
        'list_open_prs',
        ListPulls,
        '按更新时间倒序查询选定仓库的开放 PR。page 从 1 开始，has_more 为真才有下一页。',
    ),
    'github_get_pr_summary': (
        'get_pr_summary',
        PullSummary,
        '按 PR 编号 number 查看选定仓库中一个开放 PR 的增删行数和变更文件数。',
    ),
}


def _scope(db, run, binding, actions, allowed, expected=None):
    service = work_apps.services().get('github')
    policy = access.policy_row(db, run.org_id, 'github')
    account = access.account_row(db, run.org_id, run.owner_id, 'github')
    model = db.get(ModelConfig, run.model_config_id)
    _, rules = org_policy(db, run.org_id)
    if (
        not {'agents:use', 'chat:use'}.issubset(allowed)
        or not access.visible(policy, service, run.owner_id)
        or service['kind'] != 'github'
        or not access.active(account, access.revision(service, policy))
        or account.binding != binding
        or expected is not None
        and account.revision != expected
        or 'list_open_prs' not in actions
        or not set(actions).issubset(policy.actions)
        or 'read' in rules.deny_effects
        or not model
        or model.org_id != run.org_id
        or not model.is_enabled
        or model.model_type != 'chat'
        or policy.models.get(str(model.id)) != access.model_revision(model)
    ):
        raise ModelCallError('INTEGRATION_REVOKED', '连接、动作或模型未获授权，请重新确认账号与仓库范围')
    profile = run.request.get('_expert')
    if profile and (
        not run.expert_release_id
        or profile.get('team_members')
        or profile.get('package', {}).get('expert_type') == 'team'
        or profile.get('package', {}).get('agents')
        or not all(access.tool_name(service, key) in profile.get('tool_keys', []) for key in actions)
    ):
        raise ModelCallError(
            'INTEGRATION_EXPERT',
            '需要已发布且获准全部所选动作的单个专家，或改用普通规划任务',
        )
    return service, account


def bind(db, ctx, run, selection):
    try:
        service, account = _scope(db, run, selection.binding_id, selection.actions, ctx.permissions)
        credential = access.github_credential(db, service, account)
        with access.github_read(account, repository_id=selection.resource_ids[0]):
            repo = github.verify_repository(credential, selection.resource_ids[0])
    except ModelCallError as exc:
        fail(409, exc.code, exc.message)
    except work_apps.AdapterError as exc:
        if exc.code in ('denied', 'expired'):
            fail(
                403,
                'INTEGRATION_REVOKED',
                '无法访问所选仓库，请重新核对账号与应用安装范围',
            )
        fail(
            502,
            'INTEGRATION_CHECK_FAILED',
            '暂时无法核对仓库权限，未提交任务，请稍后重试',
        )
    grant = IntegrationOperation(
        id=uuid4(),
        org_id=run.org_id,
        owner_id=run.owner_id,
        run_id=run.id,
        service='github',
        revision=account.revision,
        binding=account.binding,
        kind='connector_read',
        status='ready',
        action='repo:' + access.digest(repo['id']),
        nonce=access.digest(['connector_read', str(run.id)]),
        expires_at=access.now() + timedelta(hours=24),
        digest='',
    )
    scope = {
        'repository': repo,
        'actions': selection.actions,
        'model_id': str(run.model_config_id),
    }
    grant.digest = access.digest(scope)
    access.seal(grant, scope)
    db.add(grant)
    run.request['_connector_grant'] = str(grant.id)
    run.state['_restricted_context'] = True
    return {
        'mode': 'live',
        'service': 'github',
        'id': str(grant.id),
        'resource': repo['name'],
        'action': 'list_open_prs',
    }


def validate_grant(db, run, allowed):
    grant = db.scalar(
        select(IntegrationOperation)
        .where(
            IntegrationOperation.id == UUID(run.request['_connector_grant']),
            IntegrationOperation.org_id == run.org_id,
            IntegrationOperation.owner_id == run.owner_id,
            IntegrationOperation.run_id == run.id,
            IntegrationOperation.service == 'github',
            IntegrationOperation.kind == 'connector_read',
            IntegrationOperation.status == 'ready',
        )
        .execution_options(populate_existing=True)
    )
    # Completed answers are still guarded by live account, policy and model checks.
    if not grant or not grant.ciphertext or (run.status != 'completed' and grant.expires_at <= access.now()):
        raise ModelCallError('INTEGRATION_REVOKED', '本次仓库授权已失效，请重新选择')
    scope = access.unseal(grant)
    if grant.digest != access.digest(scope) or scope['model_id'] != str(run.model_config_id):
        raise ModelCallError('INTEGRATION_REVOKED', '仓库或模型发生变化，请重新确认')
    _scope(db, run, grant.binding, scope['actions'], allowed, grant.revision)
    return grant


def capabilities(grant):
    scope = access.unseal(grant)
    tools = [
        {
            'name': name,
            'description': description,
            'parameters': schema.model_json_schema(),
        }
        for name, (key, schema, description) in TOOLS.items()
        if key in scope['actions']
    ]
    return tools, {
        'service': 'github',
        'repository': scope['repository']['name'],
        'access': 'read',
    }


def arguments(db, run, name, values, allowed):
    if name not in TOOLS or not run.request.get('_connector_grant') or run.state.get('closing'):
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本轮只允许已选择的 GitHub 只读动作')
    key, schema, _ = TOOLS[name]
    scope = access.unseal(validate_grant(db, run, allowed))
    if key not in scope['actions']:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '本轮没有选择此 GitHub 动作')
    try:
        args = schema.model_validate(values).model_dump()
        if key == 'get_pr_summary' and args['number'] not in run.state.get('_github_pr_numbers', []):
            raise ModelCallError('TASK_TOOL_ARGUMENTS', '只能查询本轮列表中实际返回的开放 PR 编号')
        return args
    except ValidationError:
        raise ModelCallError('TASK_TOOL_ARGUMENTS', '仅可提供有效页码或 PR 编号，仓库由用户选定') from None


def execute(job, action_id):
    # Re-read the approved, persisted action. Never use model-supplied endpoints or repository names.
    from app.modules.agents.document_workspace import operation

    try:
        with SessionFactory.begin() as db:
            run, row = operation(db, job, action_id)
            grant = db.get(IntegrationOperation, UUID(run.request['_connector_grant']))
            account = access.account_row(db, run.org_id, run.owner_id, 'github')
            if account.binding != grant.binding or not access.active(account, grant.revision):
                raise ModelCallError('INTEGRATION_REVOKED', '账号绑定已失效')
            credential = access.github_credential(db, work_apps.services()['github'], account)
            repo = access.unseal(grant)['repository']
            name = row.name
            args = {k: v for k, v in row.arguments.items() if k not in {'summary', 'task_id'}}
            account.last_used_at = access.now()
        # Do not hold the worker lease row lock across the provider round trip.
        with access.github_read(account, repository_id=repo['id']):
            if github.verify_repository(credential, repo['id']) != repo:
                raise work_apps.AdapterError('denied')
        with access.github_read(account):
            if name == 'github_list_open_prs':
                result = github.list_open_prs(credential, repo, page=args['page'])
                result['page'] = args['page']
            elif name == 'github_get_pr_summary':
                result = github.get_pr_summary(credential, repo, number=args['number'])
            else:
                raise ModelCallError('TASK_ACCESS_REVOKED', '当前动作不可用')
        return {
            **result,
            'repository': repo['name'],
            'fetched_at': access.now().isoformat(),
        }
    except work_apps.AdapterError as exc:
        if exc.code == 'closed':
            raise ModelCallError(
                'GITHUB_PR_CLOSED', '这个 PR 在查询列表后已关闭，缺少变更规模。请保留其他结果并注明。'
            ) from None
        if exc.code in ('expired', 'denied'):
            raise ModelCallError('INTEGRATION_REVOKED', 'GitHub 授权已失效或无权访问所选资源') from None
        raise ModelCallError('INTEGRATION_CHECK_FAILED', 'GitHub 暂不可用，请稍后重试') from None
