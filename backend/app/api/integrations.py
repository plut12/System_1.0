"""受控外部服务目录、个人授权和经过明确确认的外部操作。"""

import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import func, select, update

from app.api.deps import CTX, DB, require
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.core.validation import DatabaseText
from app.integrations import feishu, feishu_auth, github, registry, work_apps
from app.integrations.models import ModelCallError
from app.models.connectors import ConnectorBinding, ConnectorJob
from app.models.entities import Conversation, Membership, Message, ModelConfig, User
from app.models.integrations import (
    IntegrationAccount,
    IntegrationOperation,
    IntegrationPolicy,
)
from app.models.tasks import TaskRun
from app.models.workspaces import ProjectWorkspace
from app.services import definition_catalog, project_workspaces
from app.services import integration_access as access
from app.services.audit import audit
from app.services.authorization import fresh_actor
from app.services.integration_access import digest, now, seal, unseal

router = APIRouter(prefix='/integrations', tags=['工具与连接'])


class Body(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)


class Version(Body):
    revision: str = Field(min_length=1, max_length=100)


class Policy(Version):
    enabled: bool = Field(strict=True)
    approved_actions: list[str] = Field(max_length=64)
    member_ids: list[UUID] = Field(max_length=5000)
    model_ids: list[UUID] = Field(max_length=500)


class SendGrant(Body):
    connection_id: UUID
    scopes: list[str] = Field(min_length=1, max_length=2)


class Connect(Version):
    credential: SecretStr | None = Field(default=None, max_length=4096)
    personal_app: bool = Field(default=False, strict=True)
    send_grant: SendGrant | None = None


class Callback(Body):
    code: SecretStr = Field(min_length=1, max_length=2048)
    state: SecretStr = Field(min_length=16, max_length=256)


class Binding(Body):
    connection_id: UUID


class Selection(Binding):
    action: DatabaseText = Field(min_length=1, max_length=64)


class Read(Selection):
    resource: DatabaseText = Field(max_length=2048)


class Preview(Selection):
    target: DatabaseText = Field(min_length=1, max_length=2048)
    content: DatabaseText = Field(min_length=1, max_length=16000)
    client_request_id: UUID
    message_id: UUID


class Confirm(Body):
    digest: str = Field(pattern='^[0-9a-f]{64}$')


def actor(db, ctx, *, manage=False):
    current = fresh_actor(db, ctx, 'agents:use', shared=not manage)
    if manage:
        for kind in ('agents', 'skills'):
            definition_catalog.require_admin(db, current, kind)
    else:
        require(current, 'chat:use')
        # Retire expired, unused previews on the next successful interaction. Bound
        # task materials follow the task lifetime instead of the preview deadline.
        db.execute(
            update(IntegrationOperation)
            .where(
                IntegrationOperation.owner_id == current.member.id,
                IntegrationOperation.org_id == current.org_id,
                IntegrationOperation.status == 'ready',
                IntegrationOperation.run_id.is_(None),
                IntegrationOperation.expires_at <= now(),
            )
            .values(status='expired', ciphertext=None)
        )
    return current


def invoke(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except work_apps.AdapterError as exc:
        status, message = {
            'invalid': (422, '连接参数或资料地址无效，请检查后重试'),
            'denied': (403, '当前账号没有访问权限，请检查原系统的授权范围'),
            'expired': (409, '授权已失效，请重新连接'),
        }.get(exc.code, (502, '外部服务暂时不可用，请稍后重试'))
        fail(status, 'INTEGRATION_' + exc.code.upper(), message)


def directory(db, ctx, *, admin=False, unavailable=None, issues=None):
    services = work_apps.services(issues=issues) if admin else work_apps.services()
    if not services and unavailable is None:
        return []
    policies = {
        p.service: p for p in db.scalars(select(IntegrationPolicy).where(IntegrationPolicy.org_id == ctx.org_id))
    }
    accounts = {
        c.service: c
        for c in db.scalars(
            select(IntegrationAccount).where(
                IntegrationAccount.org_id == ctx.org_id, IntegrationAccount.owner_id == ctx.member.id
            )
        )
    }
    model_stamps = {}
    if not admin and policies:
        approved = {UUID(key) for policy in policies.values() for key in policy.models}
        if approved:
            model_stamps = {
                str(m.id): access.model_revision(m)
                for m in db.scalars(
                    select(ModelConfig).where(
                        ModelConfig.org_id == ctx.org_id,
                        ModelConfig.id.in_(approved),
                        ModelConfig.is_enabled,
                        ModelConfig.model_type == 'chat',
                    )
                )
            }
    items = []
    for key, service in services.items():
        policy, account = policies.get(key), accounts.get(key)
        if not admin and not access.visible(policy, service, ctx.member.id):
            continue
        rev = access.revision(service, policy)
        item = {k: service[k] for k in ('id', 'name', 'description', 'kind')}
        if service['kind'] == 'feishu':
            item['auth_mode'] = service['auth_mode']
            if service['auth_mode'] == feishu_auth.CLI:
                from app.integrations import lark_catalog, lark_runtime
                item['cli_ready'] = lark_runtime.available()
                item['cli_skills'] = [s for s in lark_catalog.skills() if admin or s['key'] in policy.actions]
            if admin:
                item['action_scopes'] = feishu.SCOPES
        item.update(
            revision=rev,
            actions=[a for a in service['actions'] if admin or a['key'] in policy.actions],
            connection=None,
        )
        if account and account.ciphertext:
            item['connection'] = {
                'id': account.binding,
                'account_label': account.label,
                'last_used_at': account.last_used_at,
                'status': 'connected' if access.active(account, rev) else 'expired',
            }
            if (not admin and service.get('auth_mode') == feishu_auth.CLI and access.active(account, rev)
                    and set(policy.actions) & {'lark-im', 'send_self'}):
                item['connection']['missing_send_scopes'] = feishu.missing_send_scopes(unseal(account))
        if admin:
            item.update(
                enabled=bool(policy and policy.enabled),
                approved_actions=policy.actions if policy else [],
                member_ids=policy.members if policy else [],
                model_ids=list(policy.models) if policy else [],
                stale=bool(policy and policy.manifest != service['revision']),
            )
        else:
            item['approved_model_ids'] = [
                key for key, stamp in policy.models.items() if model_stamps.get(key) == stamp
            ]
        items.append(item)
    if unavailable is not None:
        visible = {item['id'] for item in items}
        for key, saved in accounts.items():
            if saved.ciphertext and key not in visible:
                # Include only the owner's previous binding so it can be disconnected.
                unavailable.append(
                    {
                        'id': key,
                        'connection': {
                            'id': saved.binding,
                            'account_label': saved.label,
                            'last_used_at': saved.last_used_at,
                            'status': 'expired',
                        },
                    }
                )
    return items


def devices(db, ctx):
    if not {'chat:use', 'files:read'}.issubset(ctx.permissions):
        return []
    rows = db.execute(
        select(ProjectWorkspace, ConnectorBinding)
        .join(ConnectorBinding, ConnectorBinding.project_workspace_id == ProjectWorkspace.id)
        .where(
            ProjectWorkspace.org_id == ctx.org_id,
            ProjectWorkspace.owner_id == ctx.member.id,
            ProjectWorkspace.archived_at.is_(None),
            ConnectorBinding.org_id == ctx.org_id,
            ConnectorBinding.owner_id == ctx.member.id,
            ConnectorBinding.status == 'connected',
        )
    ).all()
    if not rows:
        return []
    # Use the same visibility checks as the device drawer, including revoked citations.
    from app.models.entities import FileAsset
    from app.models.workspaces import WorkspaceEntry

    counts = {
        (bid, state): n
        for bid, state, n in db.execute(
            select(ConnectorJob.binding_id, ConnectorJob.status, func.count())
            .join(WorkspaceEntry, WorkspaceEntry.id == ConnectorJob.entry_id)
            .join(FileAsset, FileAsset.id == ConnectorJob.file_id)
            .where(
                ConnectorJob.binding_id.in_([b.id for _, b in rows]),
                ConnectorJob.kind == 'write',
                WorkspaceEntry.removed_at.is_(None),
                project_workspaces.visible_file(),
            )
            .group_by(ConnectorJob.binding_id, ConnectorJob.status)
        )
    }
    result = []
    for space, binding in rows:
        state = {
            k: getattr(binding, k)
            for k in ('id', 'status', 'last_seen_at', 'last_sync_at', 'device_name', 'root_name', 'create_only')
        }
        state.update(
            online=bool(binding.last_seen_at and binding.last_seen_at >= now() - timedelta(seconds=60)),
            pending_writes=counts.get((binding.id, 'pending'), 0),
            conflicts=counts.get((binding.id, 'conflict'), 0),
        )
        result.append({'space': project_workspaces.space_data(space), 'binding': state})
    return result


@router.get('')
def catalog(db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    unavailable = []
    items = directory(db, ctx, unavailable=unavailable) if 'chat:use' in ctx.permissions else []
    return {'items': items, 'unavailable': unavailable, 'devices': devices(db, ctx)}


@router.get('/catalog')
def connector_catalog(db: DB, ctx: CTX, response: Response):
    response.headers['Cache-Control'] = 'private, no-store'
    data = catalog(db, ctx)
    return {**data, 'templates': registry.catalog_templates(data['items'])}


@router.get('/{key}/resources')
def resources(key: str, connection_id: UUID, db: DB, ctx: CTX, response: Response,
              page: int = Query(default=1, ge=1, le=100)):
    ctx = actor(db, ctx)
    if key != 'github':
        fail(404, 'INTEGRATION_RESOURCES', '该服务不支持仓库选择')
    service, account, _ = access.resolve(db, ctx, key, connection_id, 'list_open_prs', {'read'})
    if service['kind'] != 'github':
        fail(403, 'INTEGRATION_UNAVAILABLE', '当前服务未开放')
    credential = invoke(access.github_credential, db, service, account)
    def discover():
        with access.github_read(account):
            return github.resources(credential, page=page)

    result = invoke(discover)
    response.headers['Cache-Control'] = 'private, no-store'
    return result


def member_models(db, org):
    members = db.execute(
        select(Membership.id, Membership.display_name, User.display_name)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == org, Membership.status == 'active', User.is_active)
    ).all()
    models = db.scalars(
        select(ModelConfig).where(
            ModelConfig.org_id == org, ModelConfig.is_enabled, ModelConfig.model_type == 'chat'
        )
    ).all()
    return [{'id': ident, 'name': name or default} for ident, name, default in members], models


@router.get('/admin')
def admin_catalog(db: DB, ctx: CTX, response: Response):
    ctx = actor(db, ctx, manage=True)
    members, models = member_models(db, ctx.org_id)
    issues = []
    result = directory(db, ctx, admin=True, issues=issues)
    response.headers['Cache-Control'] = 'private, no-store'
    stamps = {str(m.id): access.model_revision(m) for m in models}
    for policy in db.scalars(select(IntegrationPolicy).where(IntegrationPolicy.org_id == ctx.org_id)):
        if any(stamps.get(ident) != stamp for ident, stamp in policy.models.items()):
            for item in result:
                if item['id'] == policy.service:
                    item['stale'] = True
    return {'items': result, 'members': members, 'models': [{'id': m.id, 'name': m.name} for m in models],
            'configuration_issues': issues}


@router.put('/{key}/policy')
def configure(key: str, body: Policy, request: Request, db: DB, ctx: CTX):
    ctx = actor(db, ctx, manage=True)
    service = work_apps.services().get(key)
    if not service:
        fail(404, 'INTEGRATION_MISSING', '未配置该服务')
    policy = access.policy_row(db, ctx.org_id, key)
    if body.revision != access.revision(service, policy):
        fail(409, 'INTEGRATION_CHANGED', '服务或授权范围已更新，请刷新后重新确认')
    members, models = member_models(db, ctx.org_id)
    allowed = {a['key'] for a in service['actions']}
    if (
        body.enabled
        and not body.approved_actions
        or (body.enabled and service['kind'] == 'github'
            and ('list_open_prs' not in body.approved_actions or not body.model_ids))
        or not set(body.approved_actions).issubset(allowed)
        or not set(body.member_ids).issubset({m['id'] for m in members})
        or not set(body.model_ids).issubset({m.id for m in models})
    ):
        fail(422, 'INTEGRATION_SCOPE', '请检查动作、成员和模型范围')
    if not policy:
        policy = IntegrationPolicy(org_id=ctx.org_id, service=key)
        db.add(policy)
    policy.enabled, policy.manifest, policy.version = body.enabled, service['revision'], uuid4()
    policy.actions = sorted(set(body.approved_actions))
    policy.members = sorted(set(map(str, body.member_ids)))
    policy.models = {str(m.id): access.model_revision(m) for m in models if m.id in body.model_ids}
    audit(
        db,
        ctx,
        request,
        'integration.policy',
        'integration',
        key,
        {
            'enabled': policy.enabled,
            'actions': policy.actions,
            'member_ids': policy.members,
            'model_ids': list(policy.models),
        },
    )
    return {'revision': access.revision(service, policy)}


def operation(ctx, service, rev, kind, nonce, ttl, *, action='', binding=None):
    return IntegrationOperation(
        id=uuid4(),
        org_id=ctx.org_id,
        owner_id=ctx.member.id,
        service=service,
        revision=rev,
        binding=binding,
        nonce=nonce,
        kind=kind,
        status='ready',
        action=action,
        digest='',
        expires_at=now() + timedelta(minutes=ttl),
    )


def persist_account(db, ctx, key, rev, identity, request):
    account = access.account_row(db, ctx.org_id, ctx.member.id, key)
    if not account:
        account = IntegrationAccount(id=uuid4(), org_id=ctx.org_id, owner_id=ctx.member.id, service=key)
        db.add(account)
    elif account.ciphertext:
        # Old selections can never be used under a replacement identity.
        db.execute(
            update(IntegrationOperation)
            .where(
                IntegrationOperation.org_id == ctx.org_id,
                IntegrationOperation.owner_id == ctx.member.id,
                IntegrationOperation.service == key,
                IntegrationOperation.binding == account.binding,
                IntegrationOperation.status == 'ready',
            )
            .values(status='expired', ciphertext=None)
        )
    account.binding, account.revision = uuid4(), rev
    account.label, account.last_used_at = identity['account_label'], None
    access.save_identity(account, identity)
    audit(db, ctx, request, 'integration.connected', 'integration', key)
    return {'id': key}


def device_challenge(op, data):
    return {
        'operation_id': op.id, 'stage': data['stage'], 'url': data['url'],
        'interval': data['interval'], 'status': 'ready',
    }


def save_challenge(op, data):
    data['next_poll'] = now().timestamp() + data['interval']
    if 'ttl' in data:
        op.expires_at = min(now() + timedelta(seconds=data.pop('ttl')), op.expires_at)
    seal(op, data)
    return device_challenge(op, data)


def cancel_cli_attempts(db, ctx):
    from app.integrations import lark_login

    for attempt in db.scalars(select(IntegrationOperation).where(
        IntegrationOperation.org_id == ctx.org_id, IntegrationOperation.owner_id == ctx.member.id,
        IntegrationOperation.service == 'feishu', IntegrationOperation.kind == 'oauth',
        IntegrationOperation.action == 'device', IntegrationOperation.status == 'ready',
    ).with_for_update()):
        data = unseal(attempt)
        if 'profile' in data:
            lark_login.cancel(data)


def cli_profile(account):
    from app.integrations import lark_runtime

    if account and account.service == 'feishu' and account.ciphertext:
        credential = unseal(account)['credential']
        if lark_runtime.is_profile(credential):
            return credential
    return None


@router.post('/{key}/connect')
def connect(key: str, body: Connect, request: Request, response: Response, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    response.headers['Cache-Control'] = 'private, no-store'
    service, policy, rev = access.lookup(db, ctx, key, body.revision)
    if body.personal_app != (service.get('auth_mode') in (feishu_auth.PERSONAL, feishu_auth.CLI)):
        fail(422, 'INTEGRATION_AUTH_MODE', '请核对飞书应用及授权方式后再继续')
    if body.send_grant:
        if (key != 'feishu' or service.get('auth_mode') != feishu_auth.CLI
                or not set(policy.actions) & {'lark-im', 'send_self'}):
            fail(403, 'INTEGRATION_DENIED', '当前未开放飞书消息发送')
        account = access.account_row(db, ctx.org_id, ctx.member.id, key)
        if not access.active(account, rev) or account.binding != body.send_grant.connection_id or not cli_profile(account):
            fail(409, 'INTEGRATION_CHANGED', '原飞书账号或应用已变化，请刷新')
        original = unseal(account)
        if sorted(body.send_grant.scopes) != sorted(feishu.missing_send_scopes(original)):
            fail(409, 'INTEGRATION_CHANGED', '所需权限已变化，请重新核对')
    if service['kind'] in {'feishu', 'github'}:
        if body.credential is not None:
            fail(422, 'INTEGRATION_OAUTH', '请通过服务方授权页面登录')
        verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        if key == 'feishu':
            cancel_cli_attempts(db, ctx)
        db.execute(
            update(IntegrationOperation)
            .where(
                IntegrationOperation.owner_id == ctx.member.id,
                IntegrationOperation.org_id == ctx.org_id,
                IntegrationOperation.service == key,
                IntegrationOperation.kind == 'oauth',
                IntegrationOperation.status == 'ready',
            )
            .values(status='expired', ciphertext=None)
        )
        op = operation(ctx, key, rev, 'oauth', digest(state), 10)
        op.digest = digest(str(ctx.session.id))
        db.add(op)
        if body.personal_app:
            op.action = 'device'
            account = access.account_row(db, ctx.org_id, ctx.member.id, key)
            if service.get('auth_mode') == feishu_auth.CLI:
                from app.integrations import lark_login
                if body.send_grant:
                    op.binding = body.send_grant.connection_id
                    challenge = invoke(lark_login.begin_send, policy.actions, original)
                    return save_challenge(op, {**challenge, 'original': digest(original)})
                return save_challenge(op, invoke(lark_login.begin, policy.actions, cli_profile(account)))
            app = unseal(account).get('feishu_app') if account and account.ciphertext else None
            challenge = (invoke(feishu_auth.begin_login, app, policy.actions)
                         if app else invoke(feishu_auth.begin_registration))
            return save_challenge(op, challenge)
        seal(op, {'verifier': verifier, 'session': str(ctx.session.id)})
        url = invoke(work_apps.authorize, service, state, verifier, actions=policy.actions)
        return {'url': url, 'operation_id': op.id}
    if not body.credential:
        fail(422, 'INTEGRATION_CREDENTIAL_REQUIRED', '请提供本人的服务授权')
    credential = body.credential.get_secret_value()
    identity = invoke(work_apps.connect, service, credential)
    return persist_account(db, ctx, key, rev, {**identity, 'credential': credential}, request)


@router.post('/callback')
def callback(body: Callback, request: Request, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    op = db.scalar(
        select(IntegrationOperation)
        .where(
            IntegrationOperation.org_id == ctx.org_id,
            IntegrationOperation.owner_id == ctx.member.id,
            IntegrationOperation.nonce == digest(body.state.get_secret_value()),
            IntegrationOperation.kind == 'oauth',
            IntegrationOperation.action == '',
            IntegrationOperation.status == 'ready',
        )
        .with_for_update()
    )
    if not op or op.expires_at <= now() or (info := unseal(op))['session'] != str(ctx.session.id):
        fail(409, 'INTEGRATION_CALLBACK_EXPIRED', '登录已失效或账号已变更，请从原窗口重新发起')
    # 原会话接受回调后即消费 state。保存点外保留失效状态，换码和账号写入失败时
    # 只回滚保存点内的变更。全程持有原有用户锁，避免旧回调覆盖新授权或撤销。
    op.status, op.ciphertext = 'expired', None
    try:
        with db.begin_nested():
            service, policy, rev = access.lookup(db, ctx, op.service, op.revision)
            identity = invoke(work_apps.exchange, service, body.code.get_secret_value(), info['verifier'],
                              actions=policy.actions)
            op.status = 'done'
            result = persist_account(db, ctx, op.service, rev, identity, request)
            result['operation_id'] = op.id
            return result
    except Exception:
        db.commit()
        raise


@router.post('/{key}/disconnect')
def disconnect(key: str, body: Binding, request: Request, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    account = access.account_row(db, ctx.org_id, ctx.member.id, key)
    if not account or account.binding != body.connection_id:
        fail(409, 'INTEGRATION_CHANGED', '账号已变更，请刷新')
    if key == 'feishu':
        from app.integrations import lark_login
        cancel_cli_attempts(db, ctx)
        if profile := cli_profile(account):
            invoke(lark_login.disconnect, profile)
    account.ciphertext, account.label, account.expires_at = None, '', now()
    db.execute(
        update(IntegrationOperation)
        .where(
            IntegrationOperation.owner_id == ctx.member.id,
            IntegrationOperation.org_id == ctx.org_id,
            IntegrationOperation.service == key,
            IntegrationOperation.status == 'ready',
        )
        .values(status='expired', ciphertext=None)
    )
    audit(db, ctx, request, 'integration.disconnected', 'integration', key)
    return {'id': key}


@router.post('/{key}/read')
def read_resource(key: str, body: Read, request: Request, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    service, account, _ = access.resolve(db, ctx, key, body.connection_id, body.action, {'read'})
    if not body.resource and not (service.get('auth_mode') == feishu_auth.CLI and body.action.startswith('lark-')):
        fail(422, 'INTEGRATION_SCOPE', '请指定读取范围')
    if service['kind'] == 'github':
        fail(422, 'INTEGRATION_SCOPE', '请在对话中选择 GitHub 仓库进行只读查询')
    resource = invoke(work_apps.normalize_resource, service, body.resource, body.action)
    try:
        identity = unseal(account)
        data = work_apps.read(service, identity['credential'], body.action, resource,
                              expected_subject=identity['subject'])
    except work_apps.AdapterError as exc:
        if exc.code == 'expired':
            account.expires_at = now()
            db.commit()
            fail(409, 'INTEGRATION_EXPIRED', '授权失效，请重新连接原账号')
        if exc.code == 'denied':
            fail(403, 'INTEGRATION_DENIED', '当前账号无权读取这份材料，请在原系统核对权限')
        fail(502, 'INTEGRATION_READ_FAILED', '读取失败，请核对文档类型或稍后重试')
    op = operation(
        ctx, key, account.revision, 'read', str(uuid4()), 60, action=body.action, binding=account.binding
    )
    op.digest = digest(data)
    seal(op, {**data, '_resource': resource})
    db.add(op)
    account.last_used_at = now()
    audit(
        db,
        ctx,
        request,
        'integration.read',
        'integration_operation',
        op.id,
        {'service': key, 'action': body.action},
    )
    return {'id': op.id, 'expires_at': op.expires_at, **data}


@router.get('/sources/{ident}')
def source_copy(ident: UUID, db: DB, ctx: CTX):
    """只显示实际提交时的材料。鉴权失败时不返回标题、位置或任何文本。"""
    ctx = actor(db, ctx)
    row = db.scalar(
        select(IntegrationOperation).where(
            IntegrationOperation.org_id == ctx.org_id,
            IntegrationOperation.owner_id == ctx.member.id,
            IntegrationOperation.id == ident,
            IntegrationOperation.kind == 'read',
        )
    )
    if not row or not row.run_id:
        fail(404, 'INTEGRATION_SOURCE', '本次任务材料不可用')
    task = db.scalar(
        select(TaskRun)
        .join(Conversation, Conversation.id == TaskRun.conversation_id)
        .where(
            TaskRun.id == row.run_id,
            TaskRun.org_id == ctx.org_id,
            TaskRun.owner_id == ctx.member.id,
            Conversation.archived_at.is_(None),
        )
    )
    if not task or task.request.get('_integration') != str(ident):
        fail(404, 'INTEGRATION_SOURCE', '本次任务材料不可用')
    access.guard(db, task)
    payload = unseal(row)
    return {k: payload[k] for k in ('title', 'source', 'text', 'truncated')}


def verify_message(db, ctx, ident):
    message = db.scalar(
        select(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Conversation.org_id == ctx.org_id,
            Conversation.owner_id == ctx.member.id,
            Conversation.archived_at.is_(None),
            Message.org_id == ctx.org_id,
            Message.id == ident,
            Message.role == 'assistant',
            Message.status == 'complete',
        )
    )
    from app.services.execution_policy import org_policy
    from app.services.knowledge_access import message_dependencies

    details = (message.run_details or {}) if message else {}
    if (
        not message
        or not message.content.strip()
        or message_dependencies(db, message)
        or any(
            details.get(k)
            for k in (
                'rag',
                '_ask_files',
                'file_sources',
                'knowledge_dependencies',
                'academic_project_id',
                'agent_run_id',
                'workspace_request',
            )
        )
        or (details.get('agent_key') and not details.get('integration'))
    ):
        fail(403, 'INTEGRATION_SOURCE', '仅支持本人未受限的普通回复或已获准的单资料任务')
    if details.get('task_run_id') or details.get('integration'):
        if org_policy(db, ctx.org_id)[1].restricted_external == 'deny':
            fail(403, 'EXECUTION_POLICY_DENIED', '组织策略禁止对外转交受限来源')
        task = db.get(TaskRun, ident)
        if (
            not task
            or task.owner_id != ctx.member.id
            or task.org_id != ctx.org_id
            or task.status != 'completed'
            or not task.request.get('_integration')
            or not details.get('integration')
        ):
            fail(403, 'INTEGRATION_SOURCE', '该任务来源不支持转交')
        try:
            access.validate(db, task, ctx.permissions)
        except ModelCallError:
            fail(403, 'INTEGRATION_SOURCE', '来源已过期或授权发生变化')


def operation_scope(ctx):
    return select(IntegrationOperation).where(
        IntegrationOperation.org_id == ctx.org_id,
        IntegrationOperation.owner_id == ctx.member.id,
        IntegrationOperation.kind == 'write',
    )


def require_send_scope(service, account, action):
    if (service.get('auth_mode') == feishu_auth.CLI and action == 'send_self'
            and feishu.missing_send_scopes(unseal(account))):
        fail(409, 'LARK_SEND_SCOPE_MISSING', '请在飞书连接器中补充发送权限后再确认，消息尚未发送')


@router.post('/{key}/preview')
def preview(key: str, body: Preview, request: Request, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    service, account, action = access.resolve(db, ctx, key, body.connection_id, body.action, {'create', 'send'})
    require_send_scope(service, account, body.action)
    verify_message(db, ctx, body.message_id)
    if service['kind'] == 'feishu':
        invoke(feishu.normalize_write, body.action, body.target, body.content)
    else:
        invoke(work_apps.validate_target, body.target)
    if not body.content.strip():
        fail(422, 'INTEGRATION_EMPTY', '请确认具体内容')
    payload = {
        'service': key,
        'action': body.action,
        'account_label': account.label,
        'target': body.target,
        'content': body.content,
        'audience': action['audience'],
        'effect': action['effect'],
        'message_id': str(body.message_id),
    }
    if service['kind'] == 'feishu':
        payload['connection_id'] = str(account.binding)
    fingerprint = digest([str(account.binding), account.revision, payload])
    prior = db.scalar(operation_scope(ctx).where(IntegrationOperation.nonce == str(body.client_request_id)))
    if prior:
        if prior.digest != fingerprint or prior.status != 'ready' or prior.expires_at <= now():
            fail(409, 'INTEGRATION_STALE', '预览已失效或内容已改变，请核对操作记录')
        op = prior
    else:
        op = operation(
            ctx,
            key,
            account.revision,
            'write',
            str(body.client_request_id),
            5,
            action=body.action,
            binding=account.binding,
        )
        op.digest = fingerprint
        seal(op, payload)
        db.add(op)
        audit(
            db,
            ctx,
            request,
            'integration.preview',
            'integration_operation',
            op.id,
            {'service': key, 'action': body.action},
        )
    return {**payload, 'id': op.id, 'digest': op.digest, 'expires_at': op.expires_at}


def receipt(op):
    status = op.status
    if op.expires_at <= now():
        status = {'ready': 'expired', 'pending': 'unknown'}.get(status, status)
    return {
        'id': op.id,
        'service': op.service,
        'action': op.action,
        'status': status,
        'receipt': op.receipt,
        'created_at': op.created_at,
    }


def own_operation(db, ctx, ident, *, lock=False):
    stmt = operation_scope(ctx).where(IntegrationOperation.id == ident)
    op = db.scalar((stmt.with_for_update() if lock else stmt).execution_options(populate_existing=True))
    if not op:
        fail(404, 'INTEGRATION_OPERATION_MISSING', '该操作不存在')
    return op


@router.get('/operations')
def history(db: DB, ctx: CTX):
    require(ctx, 'agents:use')
    return {
        'items': [
            receipt(op)
            for op in db.scalars(operation_scope(ctx).order_by(IntegrationOperation.created_at.desc()).limit(50))
        ]
    }


@router.get('/operations/{ident}')
def details(ident: UUID, db: DB, ctx: CTX, response: Response):
    require(ctx, 'agents:use')
    response.headers['Cache-Control'] = 'private, no-store'
    oauth = db.scalar(oauth_attempt(ctx, ident))
    if oauth:
        require(ctx, 'chat:use')
        return receipt(oauth)
    return receipt(own_operation(db, ctx, ident))


def oauth_attempt(ctx, ident):
    return select(IntegrationOperation).where(
        IntegrationOperation.id == ident, IntegrationOperation.kind == 'oauth',
        IntegrationOperation.org_id == ctx.org_id, IntegrationOperation.owner_id == ctx.member.id,
        IntegrationOperation.digest == digest(str(ctx.session.id)),
    )


@router.post('/operations/{ident}/feishu')
def advance_feishu(ident: UUID, request: Request, response: Response, db: DB, ctx: CTX):
    """由原会话推进个人应用授权。浏览器只持有操作号和面向用户的确认链接。"""
    ctx = actor(db, ctx)
    response.headers['Cache-Control'] = 'private, no-store'
    op = db.scalar(oauth_attempt(ctx, ident).where(
        IntegrationOperation.service == 'feishu', IntegrationOperation.action == 'device',
    ).with_for_update())
    if not op:
        fail(404, 'INTEGRATION_OPERATION_MISSING', '该授权请求不存在或登录已变更')
    if op.status != 'ready':
        return receipt(op)
    service, policy, rev = access.lookup(db, ctx, op.service, op.revision)
    if service.get('auth_mode') not in (feishu_auth.PERSONAL, feishu_auth.CLI):
        fail(409, 'INTEGRATION_CHANGED', '飞书授权方式已变化，请重新连接')
    data = unseal(op)
    if data['next_poll'] > now().timestamp():
        return device_challenge(op, data)
    try:
        if service['auth_mode'] == feishu_auth.CLI:
            from app.integrations import lark_login
            result = lark_login.poll(data, policy.actions)
        else:
            result = feishu_auth.poll(data, policy.actions)
    except work_apps.AdapterError as exc:
        if exc.code == 'unavailable':
            data['interval'] = min(60, data['interval'] + 2)
            return save_challenge(op, data)
        op.status, op.ciphertext = 'expired', None
        return {**receipt(op), 'reason': exc.code}
    if op.expires_at <= now():
        if service['auth_mode'] == feishu_auth.CLI:
            if 'stage' in result:
                lark_login.cancel(result)
            else:
                invoke(lark_login.disconnect, result['credential'])
        op.status, op.ciphertext = 'expired', None
        return receipt(op)
    if 'stage' in result:
        if data['stage'] != result['stage']:
            op.expires_at = op.created_at + timedelta(minutes=10)
        return save_challenge(op, result)
    op.status, op.ciphertext = 'done', None
    if service['auth_mode'] == feishu_auth.CLI:
        account = access.account_row(db, ctx.org_id, ctx.member.id, op.service)
        if op.binding and account:
            db.refresh(account, with_for_update=True)
        old = cli_profile(account)
        if op.binding:
            # Only a verified, same-app, same-subject supplement can keep the original
            # binding. Partial, unrelated or stale grants must not replace a working login.
            previous = unseal(account) if old and access.active(account, rev) else {}
            expected = set(previous.get('granted_scopes', [])) | set(feishu.SCOPES['send_self'])
            reason = None
            if (not previous or account.binding != op.binding or digest(previous) != data.get('original')
                    or result['credential'] != data['profile'] or old == result['credential']
                    or previous['subject'] != result['subject']):
                reason = 'account_changed'
            elif feishu.missing_send_scopes(result):
                reason = 'send_scope_missing'
            elif set(result.get('granted_scopes', [])) != expected:
                reason = 'scope_changed'
            if reason:
                op.status = 'expired'
                if data['profile'] != old:
                    lark_login.discard_staged(data['profile'])
                return {**receipt(op), 'reason': reason}
        try:
            if op.binding:
                access.save_identity(account, result)
                audit(db, ctx, request, 'integration.send_grant', 'integration', op.service)
            else:
                persist_account(db, ctx, op.service, rev, result, request)
            db.flush()
            response_body = receipt(op)
            db.commit()
        except Exception:
            lark_login.disconnect(result['credential'])
            raise
        if old and old != result['credential']:
            invoke(lark_login.disconnect, old)
        return response_body
    persist_account(db, ctx, op.service, rev, result, request)
    return receipt(op)


@router.post('/operations/{ident}/cancel')
def cancel_authorization(ident: UUID, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    op = db.scalar(oauth_attempt(ctx, ident).with_for_update())
    if not op:
        fail(404, 'INTEGRATION_OPERATION_MISSING', '该授权请求不存在或登录已变更')
    if op.status == 'ready':
        if op.service == 'feishu' and op.action == 'device':
            data = unseal(op)
            if 'profile' in data:
                from app.integrations import lark_login
                lark_login.cancel(data)
        op.status, op.ciphertext = 'cancelled', None
    return receipt(op)


@router.post('/operations/{ident}/confirm')
def confirm(ident: UUID, body: Confirm, request: Request, db: DB, ctx: CTX):
    ctx = actor(db, ctx)
    op = own_operation(db, ctx, ident, lock=True)
    if not secrets.compare_digest(body.digest, op.digest):
        fail(409, 'INTEGRATION_CHANGED', '内容已变化，请重新核对')
    if op.status != 'ready' or op.expires_at <= now():
        return receipt(op)
    service, account, _ = access.resolve(db, ctx, op.service, op.binding, op.action, {'create', 'send'})
    require_send_scope(service, account, op.action)
    payload = unseal(op)
    if op.revision != account.revision or op.digest != digest([str(account.binding), account.revision, payload]):
        fail(409, 'INTEGRATION_CHANGED', '服务、账号或内容已变化')
    verify_message(db, ctx, UUID(payload['message_id']))
    if db.scalar(
        operation_scope(ctx)
        .where(
            IntegrationOperation.digest == op.digest,
            IntegrationOperation.status.in_(['unknown', 'pending', 'done']),
        )
        .limit(1)
    ):
        fail(409, 'INTEGRATION_DUPLICATE', '该内容已经提交过，请先核对操作记录')
    # Commit the single-use claim before leaving the database. A crash cannot cause a resend.
    op.status, op.ciphertext, op.expires_at = 'pending', None, now() + timedelta(minutes=2)
    audit(
        db,
        ctx,
        request,
        'integration.approved',
        'integration_operation',
        op.id,
        {'service': op.service, 'action': op.action},
    )
    db.commit()
    set_memory_scope(db, ctx.org_id, ctx.member.id)
    ctx = actor(db, ctx)
    op = own_operation(db, ctx, ident, lock=True)
    service, account, _ = access.resolve(db, ctx, op.service, op.binding, op.action, {'create', 'send'})
    verify_message(db, ctx, UUID(payload['message_id']))
    if op.status != 'pending' or op.expires_at <= now():
        return receipt(op)
    try:
        identity = unseal(account)
        result = work_apps.write(
            service, identity['credential'], op.action, payload['target'], payload['content'], str(op.id),
            expected_subject=identity['subject'],
        )
        op.status, op.receipt = 'done', result['receipt']
    except work_apps.AdapterError as exc:
        # The Feishu adapter turns every uncertain outcome after dispatch into "unknown".
        # A failure before dispatch (including a different account) cannot have sent a message.
        if service['kind'] == 'feishu' and exc.code != 'unknown':
            op.status = 'blocked'
            if exc.code == 'expired':
                account.expires_at = now()
        else:
            op.status = 'unknown'
    account.last_used_at = now()
    audit(db, ctx, request, 'integration.outcome', 'integration_operation', op.id, {'status': op.status})
    return receipt(op)
