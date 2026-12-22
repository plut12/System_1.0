"""Task-scoped offline Python. This module never executes submitted scripts."""

import asyncio
import copy
import re
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.core.db import SessionFactory
from app.core.errors import fail
from app.core.secrets import decrypt_api_key, encrypt_api_key
from app.integrations.models import ModelCallError, ModelConnection
from app.models.entities import Conversation, FileAsset, Membership, ModelConfig
from app.models.tasks import CodePolicy, CodeScript, TaskJob, TaskAction, TaskSandboxAttempt, SandboxWork
from app.modules.agents import code_client, code_loop, task_files
from app.sandbox import code_contract as c
from app.services import execution_policy, task_runs as runs
from app.services.agent_runs import model_stamp, permissions

PERMISSIONS = {'execution:sandbox_code', 'files:read', 'files:write', 'chat:use', 'agents:use'}
LIMITS = dict(
    max_runs=8,
    max_seconds=240,
    step_seconds=60,
    expires_minutes=15,
    max_outputs=c.MAX_OUTPUTS,
    network='none',
    outputs=['csv', 'xlsx', 'txt', 'md', 'png'],
)
VISIBILITY = '仅本次目标及补充、文件别名、结构计数、脚本和受限错误码。文件原文、原始日志不发送给模型。'
OPEN = ('created', 'running', 'sealed', 'unknown')


def failure(code):
    return {
        'CODE_SCOPE': '代码任务的授权、模型或文件范围已变化，请核对后重新提交。',
        'CODE_EXPIRED': '本次编程授权已到期，请重新确认。',
        'CODE_INPUT_INVALID': '无法安全读取附件，请检查文件格式及内容。',
        'CODE_BUDGET': '本次计算或文件预算已用完。',
        'CODE_SNAPSHOT': '代码任务的版本或产物已不一致，不能继续执行。',
    }.get(code, '隔离执行未完成，请检查任务记录。')


def reject(code='CODE_SCOPE'):
    raise ModelCallError(code, failure(code))


def now(db):
    return db.scalar(select(func.clock_timestamp()))


def desktop_admin(db, org_id, owner_id):
    from app.models.entities import Role, MembershipRole
    s = get_settings()
    return str(org_id) == s.sandbox_code_desktop_org and owner_id is not None and bool(db.scalar(
        select(Role.id).join(MembershipRole, MembershipRole.role_id == Role.id).where(
            Role.id == UUID(s.sandbox_code_desktop_role), Role.org_id == org_id, Role.code == 'admin',
            Role.is_builtin.is_(True), MembershipRole.org_id == org_id, MembershipRole.membership_id == owner_id)))


def policy_for(db, org_id, allowed, owner_id=None):
    s = get_settings()
    if s.sandbox_code_emergency_stop or not PERMISSIONS.issubset(allowed) or not code_client.configured():
        reject()
    if code_client.desktop(s) and not desktop_admin(db, org_id, owner_id):
        reject()
    if not (s.sandbox_production or s.environment.strip().lower() in ('production', 'prod')):
        # The local runc profile is strictly reserved for disposable synthetic reviews.
        if not re.fullmatch(r'sandbox_review_[a-f0-9]{32}', make_url(s.database_url).database or ''):
            reject()
    # Both writers use exclusive locks on these keys. Keep the shared locks only
    # for the DB transaction, never for model calls, transfers or computation.
    for key in ('model-config:', 'code-policy:'):
        db.execute(text('select pg_advisory_xact_lock_shared(hashtext(:scope))'), {'scope': key + str(org_id)})
    cap = db.get(CodePolicy, org_id, populate_existing=True)
    org, policy = execution_policy.org_policy(db, org_id)
    if (
        not cap
        or not cap.enabled
        or not policy.allow_sandbox_compute
        or {'model', 'sandbox_compute', 'read', 'personal_artifact'} & set(policy.deny_effects)
        or 'model' in policy.ask_effects
    ):
        reject()
    model = db.get(ModelConfig, cap.model_config_id, populate_existing=True)
    if (
        not model
        or model.org_id != org_id
        or model.model_type != 'chat'
        or not model.is_enabled
        or (code_client.desktop(s) and (str(model.id) != s.sandbox_code_desktop_model
            or model.provider != 'ollama' or model.model_name != 'qwen3.5:9b'))
        or model.base_url.rstrip('/') not in {u.rstrip('/') for u in s.sandbox_code_model_urls}
    ):
        reject()
    return model, dict(
        policy=cap.revision,
        org_revision=org.execution_policy_revision,
        model_id=str(model.id),
        model_stamp=model_stamp(model),
        endpoint=c.sha(model.base_url.encode()),
        image=s.sandbox_code_image,
        ledger=s.sandbox_code_ledger_id,
        profile=c.digest(c.PROFILE),
        limits=LIMITS,
        visibility=VISIBILITY,
    )


def available(db, ctx):
    if not code_client.accepting():
        return False
    try:
        policy_for(db, ctx.org_id, ctx.permissions, ctx.member.id)
        return True
    except ModelCallError:
        return False


def scope(db, run, allowed):
    model, policy = policy_for(db, run.org_id, allowed, run.owner_id)
    member = db.get(Membership, run.owner_id)
    conversation = db.get(Conversation, run.conversation_id)
    if (
        model.id != run.model_config_id
        or model_stamp(model) != run.model_snapshot
        or not member
        or member.status != 'active'
        or member.execution_epoch != run.execution_epoch
        or not conversation
        or conversation.archived_at
        or conversation.project_workspace_id
        or conversation.permission_revision != run.permission_snapshot.get('conversation_permission_revision')
        or conversation.agent_key
        or conversation.skill_id
        or conversation.model_config_id != model.id
        or run.request.get('_selection')
        or run.request.get('history')
    ):
        reject()
    task_files.validate(db, run, allowed)
    return c.digest(
        dict(
            **policy,
            org=str(run.org_id),
            owner=str(run.owner_id),
            run=str(run.id),
            goal=run.request_digest,
            epoch=member.execution_epoch,
            authz=member.authz_version,
            inputs=run.request['attachments'],
            requirements=run.request['_code'],
            plan=run.state['plan_version'],
            clarification=run.state['_code'].get('answers', []),
        )
    )


def require_active(db, run, allowed):
    info = run.state['_code']
    grant = info.get('grant')
    if not grant or grant['scope'] != scope(db, run, allowed):
        reject()
    if now(db).timestamp() >= grant['expires']:
        reject('CODE_EXPIRED')


def action(db, run, name, summary, **args):
    pos = db.scalar(select(func.max(TaskAction.position)).where(TaskAction.run_id == run.id)) or 0
    row = TaskAction(
        id=uuid4(),
        run_id=run.id,
        org_id=run.org_id,
        owner_id=run.owner_id,
        name=name,
        kind='tool',
        position=pos + 1,
        arguments={'summary': summary, **args},
        status='pending',
        result={},
        authorization={},
    )
    db.add(row)
    return row


def card(db, run, task, row, allowed):
    state = copy.deepcopy(run.state)
    info = state['_code']
    args = {
        **LIMITS,
        'model': run.model_snapshot['name'],
        'model_visibility': VISIBILITY,
        'checks': run.request['_code'].get('checks', []),
        'inputs': [
            {k: item[k] for k in ('alias', 'name', 'size_bytes', 'sha256')} for item in run.request['attachments']
        ],
    }
    decisions = ['allow_code_task', 'allow_code_step', 'deny']
    if row.name == 'run_python':
        args.update({k: row.arguments[k] for k in ('version', 'sha256', 'outputs')})
        decisions = ['allow_once', 'deny']
    run.revision += 1
    row.authorization = {'effect': 'sandbox_code', 'decision': 'ask', 'scope': scope(db, run, allowed)}
    pending = dict(
        name=row.name,
        action_id=str(row.id),
        summary=row.arguments['summary'],
        arguments=args,
        allowed_decisions=decisions,
        authorization=row.authorization,
    )
    pending['confirmation_digest'] = c.digest(
        {
            'card': pending,
            'revision': run.revision,
            'snapshot': info['snapshot'],
            'script': row.arguments,
            'grant': info.get('grant'),
        }
    )
    state.update(pending=pending, pending_action_id=str(row.id))
    run.state, run.status, run.stage = state, 'waiting_tool', 'permission'
    task.status, task.lease_until, task.lease_token = 'waiting', None, None
    runs.event(db, run, 'permission', {'message': pending['summary']})


def initialize(db, run, task, ctx, mode, checks):
    s = get_settings()
    if not code_client.accepting():
        fail(409, 'CODE_SCOPE', '当前未开放自主编程')
    files = []
    for i, item in enumerate(run.request.get('attachments', []), 1):
        suffix = PurePosixPath(item['name']).suffix.lower()
        if (
            suffix not in ('.xlsx', '.csv', '.txt', '.md')
            or not c.SHA.fullmatch(item['sha256'] or '')
            or not 0 < item['size_bytes'] <= min(s.max_upload_bytes, c.FILE_LIMIT)
        ):
            fail(422, 'CODE_INPUT_INVALID', '仅支持带版本摘要的非空 XLSX、CSV、TXT、MD 附件，单份不超过 20 MiB')
        files.append({**item, 'alias': f'f{i:03d}{suffix}', 'sandbox_only': True})
    if not 1 <= len(files) <= 10 or sum(x['size_bytes'] for x in files) > c.INPUT_LIMIT:
        fail(422, 'CODE_INPUT_INVALID', '请选择 1 至 10 份附件，合计不超过 50 MiB')
    request = dict(run.request, attachments=files, _code={'mode': mode, 'protocol': 3, 'checks': checks})
    request.pop('require_attachment_reads', None)
    run.request = request
    run.state = {
        **run.state,
        'plan_version': 1,
        'tasks': [
            {
                'id': 'code',
                'title': '隔离探查、编程处理并校验交付文件',
                'acceptance': run.request['content'][:500],
                'status': 'pending',
            }
        ],
        '_code': dict(versions=[], runs=0, elapsed_ms=0, failures=0, snapshot=0, files=[], bytes=0, answers=[]),
    }
    prompt = '建议使用隔离 Python 处理所选文件' if mode == 'propose' else '授权本次离线编程任务'
    row = action(db, run, 'sandbox_code', prompt)
    try:
        card(db, run, task, row, ctx.permissions)
    except ModelCallError as e:
        fail(403, e.code, '请确认组织编程权限、沙箱服务和本会话已选择的获准模型')


def unresolved(db, run):
    if db.scalar(
        select(TaskSandboxAttempt.id)
        .where(TaskSandboxAttempt.run_id == run.id, TaskSandboxAttempt.phase.in_(OPEN))
        .limit(1)
    ):
        return True
    return (
        db.scalar(
            select(SandboxWork.id)
            .where(SandboxWork.run_id == run.id, SandboxWork.kind.in_(('stop', 'watch')))
            .limit(1)
        )
        is not None
    )


def public_status(db, run, data):
    info = run.state['_code']
    grant = info.get('grant', {})
    unknown = run.status in ('failed', 'cancelled') and unresolved(db, run)
    data['code'] = dict(
        mode=run.request['_code']['mode'],
        approval=grant.get('mode', 'pending'),
        checks=run.request['_code'].get('checks', []),
        runs=info['runs'],
        elapsed_ms=info['elapsed_ms'],
        max_runs=LIMITS['max_runs'],
        max_seconds=LIMITS['max_seconds'],
        versions=info['versions'],
        error=info.get('error') or None,
        unknown=unknown,
        expires_at=datetime.fromtimestamp(grant['expires'], UTC) if grant else None,
    )
    if unknown:
        data.update(can_retry=False, retry_mode=None, sandbox_reconcile=True)


def can_resume(run):
    info = run.state['_code']
    can_deliver = bool(info['files'] and not info.get('error'))
    can_run = (
        info['runs'] < LIMITS['max_runs']
        and run.rounds < 31
        and info['elapsed_ms'] + c.HARD_SECONDS * 1000 <= code_loop.MAX_COMPUTE_MS
    )
    return (
        run.status == 'failed'
        and run.rounds < 32
        and (can_deliver or can_run)
        and (not info.get('error') or info['error'] in code_loop.REPAIRABLE)
        and info['failures'] <= code_loop.MAX_REPAIRS
        and run.last_error_code
        not in {
            'TASK_ACCESS_REVOKED',
            'TASK_ATTACHMENT_UNAVAILABLE',
            'EXECUTION_REVOKED',
            'CODE_SNAPSHOT',
            'CODE_INPUT_INVALID',
            'TASK_MODEL_CHANGED',
            'CODE_BUDGET',
        }
        and get_settings().sandbox_code_accept_new
    )


def resume(db, run, task, ctx):
    if not code_client.accepting() or not can_resume(run) or unresolved(db, run):
        fail(409, 'CODE_SCOPE', '尚有未确认的执行结果或已达任务上限')
    state = copy.deepcopy(run.state)
    for key in ('pending', 'pending_action_id'):
        state.pop(key, None)
    state['_code'].pop('grant', None)
    state['_code'].pop('permitted', None)
    run.state, run.finished_at, run.last_error_code = state, None, None
    try:
        check_snapshot(db, run)
        card(db, run, task, action(db, run, 'sandbox_code', '重新批准后从有效快照继续'), ctx.permissions)
    except ModelCallError as e:
        fail(409, e.code, e.message)
    runs.sync_message(db, run)
    return run


def respond(db, run, ctx, body):
    task = db.scalar(select(TaskJob).where(TaskJob.run_id == run.id).with_for_update())
    state = copy.deepcopy(run.state)
    pending = state.pop('pending')
    info = state['_code']
    stamp = now(db)
    if run.status == 'waiting_input':
        text = body.text.strip() or str(body.answers.get('clarify', '')).strip()
        if body.decision != 'answer' or not text or len(text) > 2000:
            fail(422, 'TASK_RESPONSE_INVALID', '请在 2000 字内补充要求')
        info['answers'].append(text)
        info.pop('grant', None)
        run.state = state
        try:
            card(db, run, task, action(db, run, 'sandbox_code', '请确认补充要求后的编程范围'), ctx.permissions)
        except ModelCallError as e:
            fail(409, e.code, e.message)
        runs.sync_message(db, run)
        return run
    row = db.get(TaskAction, UUID(pending['action_id']))
    if (
        not row
        or row.run_id != run.id
        or row.status != 'pending'
        or row.name != pending['name']
        or body.decision not in pending['allowed_decisions']
    ):
        fail(409, 'TASK_CHECKPOINT_CHANGED', '当前授权操作无效')
    if body.decision == 'deny':
        row.status, row.finished_at = 'denied', stamp
        row.authorization = {**row.authorization, 'decision': 'deny'}
        return runs.cancel(db, ctx, run.id)
    try:
        digest = scope(db, run, ctx.permissions)
        if row.name == 'run_python':
            require_active(db, run, ctx.permissions)
    except ModelCallError as e:
        fail(409, e.code, e.message)
    expected = c.digest(
        {
            'card': {k: v for k, v in pending.items() if k != 'confirmation_digest'},
            'revision': run.revision,
            'snapshot': info['snapshot'],
            'script': row.arguments,
            'grant': info.get('grant'),
        }
    )
    if body.confirmation_digest != expected or row.authorization['scope'] != digest or not code_client.accepting():
        fail(409, 'TASK_CHECKPOINT_CHANGED', '代码、文件、策略或审批范围已改变')
    if row.name == 'sandbox_code':
        info['grant'] = dict(
            mode='task' if body.decision == 'allow_code_task' else 'step',
            id=str(uuid4()),
            scope=digest,
            expires=(stamp + timedelta(minutes=LIMITS['expires_minutes'])).timestamp(),
        )
        row.status, row.finished_at = 'completed', stamp
        state.pop('pending_action_id', None)
        state['approved_version'] = state['plan_version']
    else:
        info['permitted'] = str(row.id)
    row.authorization = {
        **row.authorization,
        'decision': body.decision,
        'confirmation_digest': expected,
        'approval_id': info['grant']['id'],
    }
    run.state, run.status, run.stage = state, 'queued', 'executing'
    run.revision += 1
    task.status, task.attempts, task.available_at = 'queued', 0, stamp
    runs.event(db, run, 'user_response', {'decision': body.decision, 'message': '已按确认范围授权'})
    runs.sync_message(db, run)
    return run


def script(db, run, version):
    record = db.scalar(
        select(CodeScript).where(
            CodeScript.org_id == run.org_id,
            CodeScript.owner_id == run.owner_id,
            CodeScript.run_id == run.id,
            CodeScript.version == version,
        )
    )
    if not record:
        reject('CODE_SNAPSHOT')
    source = decrypt_api_key(record.ciphertext, run.org_id, record.id)
    if c.sha(source.encode()) != record.sha256:
        reject('CODE_SNAPSHOT')
    return {'version': version, 'source': source, 'sha256': record.sha256}


def script_for_owner(db, run, ctx, version):
    if '_code' not in run.request or not 1 <= version <= len(run.state['_code']['versions']):
        fail(404, 'CODE_SCRIPT_MISSING', '脚本版本不存在')
    try:
        scope(db, run, permissions(db, run.org_id, ctx.member.id))
        return script(db, run, version)
    except (ModelCallError, ValueError):
        fail(403, 'CODE_SCOPE', '当前不能读取该版本')


def inputs(run):
    return [
        {'slot': x['alias'], 'size': x['size_bytes'], 'sha256': x['sha256']} for x in run.request['attachments']
    ]


def check_snapshot(db, run):
    info = run.state['_code']
    if not info['files']:
        return
    work = db.get(SandboxWork, UUID(info['attempt']), populate_existing=True)
    if (
        not work
        or work.run_id != run.id
        or work.owner_id != run.owner_id
        or work.org_id != run.org_id
        or work.kind not in ('ack', 'sweep')
        or work.upload != 'verified'
        or work.receipt.get('files') != info['files']
        or now(db).timestamp() >= work.receipt['retain_until']
    ):
        reject('CODE_SNAPSHOT')


def prior(run):
    info = run.state['_code']
    # A revision mounts only the last verified snapshot. Never truncate a file.
    remaining = c.INPUT_LIMIT - sum(x['size'] for x in inputs(run))
    files = []
    for i, item in enumerate(info['files'], 1):
        if item['size'] <= remaining:
            files.append({**item, 'alias': f'm{i:03d}' + PurePosixPath(item['slot']).suffix})
            remaining -= item['size']
    return files


def model_snapshot(db, run):
    check_snapshot(db, run)
    info = run.state['_code']
    code = {key: info.get(key) for key in ('runs', 'failures', 'elapsed_ms', 'error', 'error_line')}
    code.update(
        rounds=run.rounds,
        version=len(info['versions']),
        inputs=info['inputs'],
        checks=run.request['_code'].get('checks', []),
        revision_issue=info.get('revision_issue'),
        review_count=info.get('review_count', 0),
        allowed_outputs=LIMITS['outputs'],
        prior=[{'alias': i['alias'], 'metrics': i['metrics']} for i in prior(run)],
        outputs=[{'alias': i['slot'], 'metrics': i['metrics']} for i in info['files']],
    )
    if code['version']:
        code['script'] = script(db, run, code['version'])['source']
    model = db.get(ModelConfig, run.model_config_id)
    secret = decrypt_api_key(model.api_key_encrypted, model.org_id, model.id) if model.api_key_encrypted else ''
    return {
        'goal': '\n'.join([run.request['content'], *info['answers']]),
        'code': code,
        'connection': ModelConnection(
            model.provider,
            'chat',
            model.base_url,
            model.model_name,
            model.temperature,
            min(model.max_tokens, 8192),
            secret,
            context_window_tokens=model.context_window_tokens,
        ),
        'window': model.context_window_tokens,
    }


def next_step(job):
    with SessionFactory.begin() as db:
        run, task, _ = runs.locked(db, job)
        if task.execution_class != 'code_v3' or '_code' not in run.request:
            reject()
        run.status, run.stage = 'running', 'executing'
        state = copy.deepcopy(run.state)
        info = state['_code']
        if state.get('pending_action_id'):
            return 'execute', None
        if not info.get('inputs'):
            row = action(db, run, 'inspect_inputs', '在隔离环境中检查附件结构')
            state['pending_action_id'] = str(row.id)
            run.state = state
            return 'execute', None
        if run.rounds >= 32:
            reject('CODE_BUDGET')
        snapshot = model_snapshot(db, run)
        run.rounds += 1
        runs.event(
            db,
            run,
            'status',
            {
                'message': '正在根据校验结果修订脚本'
                if info.get('error')
                else '正在检查候选文件'
                if info['files']
                else '正在编写离线 Python 程序'
            },
        )
        return 'decide', snapshot


def apply(job, decision):
    with SessionFactory.begin() as db:
        run, task, allowed = runs.locked(db, job)
        state = copy.deepcopy(run.state)
        info = state['_code']
        snapshot = model_snapshot(db, run)
        snapshot['code']['rounds'] -= 1
        choice = code_loop.validate_decision(snapshot, {k: v for k, v in decision.items() if k != 'metrics'})
        if choice['action'] == 'ask':
            if len(info['answers']) >= 3:
                reject('CODE_BUDGET')
            state['pending'] = {
                'questions': [{'id': 'clarify', 'text': choice['question'], 'options': [], 'multiple': False}]
            }
            run.state, run.status, run.stage = state, 'waiting_input', 'clarifying'
            run.revision += 1
            task.status, task.lease_token, task.lease_until = 'waiting', None, None
            runs.event(db, run, 'status', {'message': '等待确认数据处理口径'})
            runs.sync_message(db, run)
            return 'wait'
        if choice['action'] == 'propose_delivery':
            return 'deliver'
        if choice['action'] == 'revise_outputs':
            info['revision_issue'] = choice['issue']
            info['review_count'] = info.get('review_count', 0) + 1
            run.state = state
            runs.event(db, run, 'status', {'message': '复核发现产物需要修正', 'issue': choice['issue']})
            return 'revise'
        info.pop('revision_issue', None)
        source = choice['source']
        version = code_loop.script_version(source, snapshot['code'].get('script'), len(info['versions']))
        if any(v['sha256'] == version['sha256'] for v in info['versions']):
            raise ModelCallError('TASK_NO_PROGRESS', '不能重复执行已尝试过的代码')
        ident = uuid4()
        db.add(
            CodeScript(
                id=ident,
                org_id=run.org_id,
                owner_id=run.owner_id,
                run_id=run.id,
                version=version['version'],
                sha256=version['sha256'],
                ciphertext=encrypt_api_key(source, run.org_id, ident),
            )
        )
        info['versions'].append(version)
        row = action(
            db,
            run,
            'run_python',
            f'执行 Python 第 {version["version"]} 版',
            version=version['version'],
            sha256=version['sha256'],
            outputs=choice['outputs'],
        )
        state['pending_action_id'] = str(row.id)
        run.state = state
        if info['grant']['mode'] == 'step':
            card(db, run, task, row, allowed)
            runs.sync_message(db, run)
            return 'wait'
        return 'execute'


def verify_batch(db, run, state):
    files = state['artifacts']
    if (
        not files
        or state['final_file_ids'] != [v['id'] for v in files]
        or len(files) != len(set(state['final_file_ids']))
    ):
        reject('CODE_SNAPSHOT')
    for ref in files:
        file = db.get(FileAsset, UUID(ref['id']))
        if (
            not file
            or file.owner_id != run.owner_id
            or file.org_id != run.org_id
            or file.status != 'ready'
            or file.sha256 != ref['sha256']
            or file.size_bytes != ref['size_bytes']
        ):
            reject('CODE_SNAPSHOT')


async def execute(job, *, yield_at=None):
    from app.modules.agents import code_transfer

    while True:
        kind, snapshot = await asyncio.to_thread(next_step, job)
        if kind == 'execute':
            await code_transfer.run_action(job)
            if yield_at and monotonic() >= yield_at:
                await asyncio.to_thread(runs.reschedule, job)
                return
            continue
        try:
            choice = await code_loop.decide(snapshot)
        finally:
            for i, metrics in enumerate(snapshot.get('_model_attempts', [])):
                await asyncio.to_thread(
                    runs.record_model_metrics,
                    job,
                    metrics,
                    'coordinator',
                    f'code:{snapshot["code"]["rounds"]}:{i}',
                )
        follow = await asyncio.to_thread(apply, job, choice)
        if follow == 'wait':
            return
        if follow == 'deliver':
            await asyncio.to_thread(code_transfer.publish, job, choice['outputs'])
            return
