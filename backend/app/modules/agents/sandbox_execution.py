"""Bind the fixed sandbox adapter to TaskRun authorization, receipts and publication."""
import asyncio
import io
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select, func

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.connectors import ConnectorBinding, ConnectorJob, ConnectorNode
from app.models.entities import FileAsset
from app.models.tasks import TaskAction, TaskRun, TaskSandboxAttempt, TaskJob, SandboxWork
from app.models.workspaces import WorkspaceEntry, ProjectWorkspace
from app.modules.agents import local_workspace_files, task_files, workspace_scope
from app.modules.agents.document_workspace import operation
from app.sandbox import contract as c
from app.sandbox.credentials import require_private_file, service_token

PERMISSIONS = {'files:read', 'files:write', 'execution:sandbox_run'}
MIME = 'text/csv; charset=utf-8'


def production(settings):
    return settings.sandbox_production or settings.environment.strip().lower() in {'production', 'prod'}


def accepting():
    settings = get_settings()
    if settings.sandbox_accept_new is None:
        return not production(settings)
    return settings.sandbox_accept_new


def connection_token(settings):
    strict = production(settings)
    address = settings.sandbox_runner_url
    url = urlsplit(address)
    local = not strict and url.hostname in {'127.0.0.1', '::1'} and url.scheme == 'http'
    tls_paths = (settings.sandbox_runner_ca, settings.sandbox_runner_client_cert, settings.sandbox_runner_client_key)
    secure = url.scheme == 'https' and all(tls_paths)
    if (not (local or secure) or not url.hostname or url.port == 0 or url.username is not None
            or url.password is not None or url.query or url.fragment or url.path not in {'', '/'}
            or '\\' in address or not address.isascii() or not address.isprintable() or ' ' in address
            or not c.IMAGE.fullmatch(settings.sandbox_runner_image)):
        raise ValueError('Invalid Runner endpoint or image')
    if strict:
        if not all(Path(p).is_absolute() and Path(p).is_file() for p in tls_paths):
            raise ValueError('Runner TLS files unavailable')
        require_private_file(settings.sandbox_runner_client_key)
    if strict or settings.sandbox_runner_ledger_id:
        if str(UUID(settings.sandbox_runner_ledger_id)) != settings.sandbox_runner_ledger_id:
            raise ValueError('Invalid Runner ledger')
    return service_token(settings.sandbox_runner_token, settings.sandbox_runner_token_file, production=strict)


def configured():
    settings = get_settings()
    try:
        connection_token(settings)
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def check_scope(workspace_id, from_device, mode):
    config = get_settings()
    if (mode not in {'server_only', 'create_only'}
            or workspace_id and not config.sandbox_allow_projects
            or (from_device or mode == 'create_only') and (not workspace_id or not config.sandbox_allow_devices)):
        raise ModelCallError('SANDBOX_SCOPE_DISABLED', '当前服务未开放所选项目或设备范围，请改用个人附件与服务器交付')


def check_input(meta, *, preparing=False):
    if (PurePosixPath(meta['name']).suffix.lower() != '.csv'
            or not 0 < meta['size_bytes'] <= min(c.INPUT_LIMIT, get_settings().max_upload_bytes)):
        raise ModelCallError('SANDBOX_INPUT_INVALID', '请选择一份不超过 10 MiB 及平台上传上限的非空 CSV')
    if not preparing and not c.SHA.fullmatch(meta['sha256'] or ''):
        raise ModelCallError('SANDBOX_INPUT_INVALID', '所选 CSV 缺少版本摘要，请重新上传或同步')
    return meta


def bind(db, ctx, workspace, selection, attachments):
    from types import SimpleNamespace
    from app.services.execution_policy import org_policy
    from app.services.connector_transfers import sandbox_target

    if not accepting() or not configured() or not org_policy(db, ctx.org_id)[1].allow_sandbox_compute:
        fail(409, 'SANDBOX_UNAVAILABLE', '组织未启用 CSV 隔离执行或 Runner 配置不可用')
    workspace_id = workspace_scope.workspace_id(workspace)
    request = {'workspace': workspace, 'attachments': attachments}
    source = selection.get('source')
    mode = selection.get('delivery_mode', 'server_only')
    kind = source['kind'] if source else 'attachment'
    try:
        check_scope(workspace_id, kind == 'local_node', mode)
        project = db.get(ProjectWorkspace, workspace_id) if workspace_id else None
        target = sandbox_target(db, workspace_id) if workspace_id and (kind == 'local_node' or mode == 'create_only') else None
        if mode == 'create_only' and not (target and target['create_only']):
            fail(409, 'CONNECTOR_UPGRADE_REQUIRED', '设备未连接或不支持仅新建，请选择仅服务器')
        if kind == 'local_node' and not target:
            fail(409, 'SANDBOX_INPUT_INVALID', '请先连接来源设备')
        if source and source['kind'] == 'local_node':
            run = SimpleNamespace(org_id=ctx.org_id, owner_id=ctx.member.id, request=request)
            _, node = local_workspace_files.checked_node(db, run, {'local_node_id': source['node_id'], 'sha256': source['sha256']})
            meta = {'name': PurePosixPath(node['relative_path']).name, 'size_bytes': node['size_bytes'],
                    'sha256': node['sha256'], 'local_node_id': source['node_id']}
        elif source:
            entry = db.get(WorkspaceEntry, UUID(source['entry_id']))
            file = db.get(FileAsset, entry.file_id) if entry and entry.project_workspace_id == workspace_id else None
            workspace_scope.permitted_file(db, ctx.org_id, ctx.member.id, request, file,
                                           expected_entry=source['entry_id'])
            meta = {'name': file.name, 'size_bytes': file.size_bytes, 'sha256': file.sha256,
                    'file_id': str(file.id), '_entry_id': source['entry_id']}
        else:
            item, = attachments
            meta = {key: item[key] for key in ('name', 'size_bytes', 'sha256')} | {'file_id': item['id']}
        legacy = bool(not meta['sha256'] and meta.get('file_id'))
        check_input(meta, preparing=legacy)
        return {**meta, 'protocol': 2, 'source_kind': kind, 'image': get_settings().sandbox_runner_image,
                'profile': c.digest(c.PROFILE), 'tool_version': c.PROFILE['version'],
                'network': c.PROFILE['network'], 'timeout_seconds': c.HARD_SECONDS, 'output_name': c.OUTPUT_NAME,
                'memory_mib': c.PROFILE['memory'] // 1048576, 'cpu_cores': c.PROFILE['nano_cpus'] / 1e9,
                'pids': c.PROFILE['pids'], 'delivery_mode': mode, 'project_name': project.name if project else None,
                '_workspace_id': str(workspace_id) if workspace_id else None,
                '_device_binding': target['id'] if target else None, 'device_name': target['name'] if target else None,
                '_legacy_digest': legacy, 'delivery': 'project' if workspace_id else 'conversation'}
    except ModelCallError as error:
        fail(422, error.code, error.message)


def check_access(db, run, row, *, preparing=False):
    from app.services.connector_transfers import sandbox_target

    source = row.arguments
    if (source.get('protocol') != 2 or not run.permission_snapshot or not configured()
            or source['image'] != get_settings().sandbox_runner_image or source['profile'] != c.digest(c.PROFILE)):
        raise ModelCallError('SANDBOX_PROFILE_CHANGED', 'Runner 隔离配置已变化，请新建任务')
    check_input(source, preparing=preparing)
    workspace = workspace_scope.workspace_id(run.request.get('workspace'))
    check_scope(workspace, source['source_kind'] == 'local_node', source['delivery_mode'])
    if (str(workspace) if workspace else None) != source['_workspace_id']:
        raise ModelCallError('SANDBOX_DELIVERY_CHANGED', '项目范围已变化，请重新选择来源')
    if workspace:
        project = db.get(ProjectWorkspace, workspace, populate_existing=True)
        if not project or project.archived_at or project.name != source['project_name']:
            raise ModelCallError('SANDBOX_DELIVERY_CHANGED', '项目名称或状态已变化，请重新选择来源')
    if source['_device_binding']:
        target = sandbox_target(db, workspace)
        if not target or (target['id'], target['name']) != (source['_device_binding'], source['device_name']):
            raise ModelCallError('SANDBOX_DELIVERY_CHANGED', '设备范围已变化，请重新选择来源')
    pinned = row.result.get('_local_input')
    if source.get('local_node_id'):
        _, node = local_workspace_files.checked_node(db, run, source)
        if node['size_bytes'] != source['size_bytes']:
            raise ModelCallError('SANDBOX_INPUT_INVALID', '本地 CSV 的版本已变化')
        if not pinned:
            return None
    file = db.get(FileAsset, UUID(pinned['file_id'] if pinned else source['file_id']), populate_existing=True)
    workspace_scope.permitted_file(db, run.org_id, run.owner_id, run.request, file,
        expected_entry=pinned['_workspace_entry_id'] if pinned else source.get('_entry_id'),
        frozen_source_sha=source['sha256'] if pinned else None)
    if (file.sha256 != source['sha256'] and not (file.sha256 is None and source.get('_legacy_digest'))
            or file.size_bytes != source['size_bytes']):
        raise ModelCallError('SANDBOX_INPUT_INVALID', 'CSV 原件版本已变化')
    return file


def prepare_digest(job):
    """Resolve legacy objects between two short, separately authorized transactions."""
    from types import SimpleNamespace
    from app.services import task_runs

    def scope(db):
        run, _, allowed = task_runs.locked(db, job)
        meta = run.request['_sandbox_input']
        if not PERMISSIONS <= allowed or not meta.get('_legacy_digest') or run.state.get('pending_action_id'):
            raise ModelCallError('TASK_ACCESS_REVOKED', '历史文件不可用于本次计算')
        from app.services.execution_policy import org_policy
        policy = org_policy(db, run.org_id)[1]
        if not policy.allow_sandbox_compute or {'read', 'personal_artifact', 'sandbox_compute'} & set(policy.deny_effects):
            raise ModelCallError('EXECUTION_POLICY_DENIED', '组织未允许本次计算')
        file = check_access(db, run, SimpleNamespace(arguments=meta, result={}), preparing=True)
        return run, (file.id, file.bucket, file.object_key, file.size_bytes, meta['name'])

    with SessionFactory.begin() as db:
        _, frozen = scope(db)
    _, digest = task_files.read_verified_object(*frozen[1:4], None)
    with SessionFactory.begin() as db:
        run, current = scope(db)
        if current != frozen:
            raise ModelCallError('SANDBOX_INPUT_INVALID', '历史文件已更换，请重新选择')
        run.request = {**run.request, '_sandbox_input': {**run.request['_sandbox_input'], 'sha256': digest}}


def confirmation(run, action, decision):
    return c.digest({'org': str(run.org_id), 'owner': str(run.owner_id), 'run': str(run.id),
                     'action': str(action.id), 'epoch': run.execution_epoch, 'policy': decision['org_policy_revision'],
                     'version': decision['policy_version'], 'scope': decision['arguments_sha256'],
                     'workspace': run.request.get('workspace')})


def pending_card(run, row):
    return {'allowed_decisions': ['allow_once', 'deny'],
            'confirmation_digest': confirmation(run, row, row.authorization)}


def public_status(db, run, attempt):
    work = db.get(SandboxWork, attempt.id)
    meta = run.request['_sandbox_input']
    if work and work.kind in {'ack', 'done'}:
        status = 'cleaned'
    elif attempt.phase == 'unknown' or (work and work.last_error):
        status = 'unknown'
    else:
        status = 'pending'
    data = {'attempt_id': str(attempt.id), 'generation': attempt.generation, 'phase': attempt.phase,
            'cleanup_status': status, 'delivery_status': 'server_only', 'device_name': meta.get('device_name')}
    if attempt.phase == 'published' and meta.get('delivery_mode') == 'create_only':
        delivery = db.scalar(select(ConnectorJob).where(ConnectorJob.org_id == run.org_id,
            ConnectorJob.owner_id == run.owner_id, ConnectorJob.binding_id == UUID(meta['_device_binding']),
            ConnectorJob.file_id == attempt.action_id, ConnectorJob.kind == 'write', ConnectorJob.delivery_mode == 'create_only'))
        if delivery:
            from app.services.connector_transfers import can_retry_delivery
            data.update(delivery_job_id=str(delivery.id), can_retry_delivery=can_retry_delivery(db, delivery))
            data.update(delivery_status='failed' if delivery.error_code == 'CONNECTOR_UPGRADE_REQUIRED'
                        or delivery.status == 'cancelled' else delivery.status,
                        error_code=delivery.error_code, actual_path=delivery.actual_path)
        else:
            data.update(delivery_status='failed')
    return data


def client():
    settings = get_settings()
    try:
        token = connection_token(settings)
        verify = True
        if urlsplit(settings.sandbox_runner_url).scheme == 'https':
            verify = ssl.create_default_context(cafile=settings.sandbox_runner_ca)
            verify.load_cert_chain(settings.sandbox_runner_client_cert, settings.sandbox_runner_client_key)
    except (ValueError, OSError, RuntimeError):
        raise ModelCallError('SANDBOX_UNAVAILABLE', 'Runner 认证配置不可用') from None
    return httpx.AsyncClient(base_url=settings.sandbox_runner_url, trust_env=False, verify=verify,
        timeout=httpx.Timeout(5, connect=2), headers={'Authorization': 'Bearer ' + token})


def current_grant(run, row, now):
    for grant in reversed(run.state.get('_permission_grants', [])):
        if (grant.get('approval_id') and grant.get('run_id') == str(run.id)
                and grant.get('action_id') == str(row.id) and grant.get('effect') == 'sandbox_compute'
                and grant.get('arguments_sha256') == row.authorization['arguments_sha256']
                and grant.get('org_policy_revision') == row.authorization['org_policy_revision']
                and datetime.fromisoformat(grant['expires_at']) > now):
            return grant
    raise ModelCallError('TASK_APPROVAL_REQUIRED', '隔离计算许可已失效，请重新批准')


def scoped(job, action_id, attempt_id=None, *, ledger=None, stage=None, receipt=None):
    with SessionFactory.begin() as db:
        run, row = operation(db, job, action_id)
        file = check_access(db, run, row)
        if not file:
            raise ModelCallError('SANDBOX_INPUT_INVALID', '设备原件未同步')
        now = db.scalar(select(func.clock_timestamp()))
        grant = current_grant(run, row, now)
        if attempt_id is not None:
            attempt = db.get(TaskSandboxAttempt, attempt_id, with_for_update=True)
            work = db.get(SandboxWork, attempt_id, with_for_update=True)
            if (not attempt or not work or work.kind != 'watch' or attempt.action_id != action_id
                    or attempt.phase not in {'created', 'running', 'sealed'} or attempt.lease_token != job['lease_token']
                    or work.manifest != attempt.manifest or attempt.manifest['approval_id'] != grant['approval_id']):
                raise ModelCallError('TASK_LEASE_LOST', '沙箱执行代次已失效')
            if stage in {'start', 'renew'}:
                task = db.get(TaskJob, job['id'])
                now = db.scalar(select(func.clock_timestamp()))
                deadline = min(task.lease_until, datetime.fromisoformat(grant['expires_at']),
                               now + timedelta(seconds=c.LEASE_SECONDS))
                if deadline <= now:
                    raise ModelCallError('TASK_LEASE_LOST', '执行许可已到期')
                work.seq += 1
                attempt.phase = 'running'
                return {'seq': work.seq, 'generation': attempt.generation, 'ledger_id': attempt.manifest['ledger_id'],
                        'manifest_sha256': c.digest(work.manifest), 'not_after': deadline.timestamp()}
            if stage == 'upload':
                if attempt.phase != 'running' or work.upload != 'none':
                    raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '上传状态已改变')
                attempt.phase, attempt.result = 'sealed', receipt
                work.upload, work.receipt = 'uploading', {**receipt, 'bucket': get_settings().minio_bucket}
            return
        if not accepting():
            raise ModelCallError('SANDBOX_UNAVAILABLE', '沙箱已暂停新尝试，现有结果仍可下载')
        previous = db.scalar(select(TaskSandboxAttempt).where(TaskSandboxAttempt.action_id == row.id)
                             .order_by(TaskSandboxAttempt.generation.desc()).limit(1))
        if previous and previous.phase not in {'stopped', 'failed'}:
            raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '需先核查上一次沙箱执行')
        generation = previous.generation + 1 if previous else 1
        manifest = {'protocol': 2, 'ledger_id': ledger, 'create_before': int(now.timestamp()) + c.CREATE_WINDOW,
                    'approval_id': grant['approval_id'], 'org_id': str(run.org_id), 'owner_id': str(run.owner_id),
                    'run_id': str(run.id), 'action_id': str(row.id), 'generation': generation,
                    'input_sha256': row.arguments['sha256'], 'input_size': file.size_bytes,
                    'image': row.arguments['image'], 'profile': row.arguments['profile'],
                    'arguments_sha256': row.authorization['arguments_sha256'], 'authorization_sha256': c.digest(grant),
                    'delivery_sha256': c.digest({'workspace': run.request.get('workspace'),
                        'device': row.arguments['_device_binding'], 'mode': row.arguments['delivery_mode']})}
        ident = uuid4()
        coords = dict(id=ident, org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, action_id=row.id, manifest=manifest)
        db.add(TaskSandboxAttempt(**coords, generation=generation, lease_token=job['lease_token'],
                                 deadline=now + timedelta(minutes=2)))
        db.add(SandboxWork(**coords, due_at=now + timedelta(seconds=60)))
        return ident, manifest, (file.bucket, file.object_key, file.size_bytes, row.arguments['sha256'])


def object_key(attempt):
    return f'tasks/{attempt.org_id}/{attempt.owner_id}/{attempt.run_id}/{attempt.action_id}/sandbox-{attempt.id}.csv'


async def response(http, method, path, *, retries=2, before_send=None, **kwargs):
    for index in range(retries):
        if before_send:
            await before_send()
        try:
            result = await http.request(method, path, **kwargs)
            if result.status_code < 500:
                return result
        except httpx.RequestError:
            pass
        if index + 1 < retries:
            await asyncio.sleep(.25)
    raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', 'Runner 响应未确认，请核对原尝试')


def database_time():
    with SessionFactory.begin() as db:
        return db.scalar(select(func.clock_timestamp())).timestamp()


async def negotiate(http):
    settings = get_settings()
    failure = 'invalid_health'
    for sample in range(2):
        before = await asyncio.to_thread(database_time)
        result = await response(http, 'GET', '/health', retries=1)
        after = await asyncio.to_thread(database_time)
        if not result.is_success:
            failure = 'authentication_failed' if result.status_code in (401, 403) else 'health_unavailable'
            break
        try:
            info = result.json()
            ledger = str(UUID(info['ledger_id']))
            if info['protocol'] != c.PROTOCOL or info['profile'] != c.digest(c.PROFILE):
                failure = 'protocol_or_profile_mismatch'
            elif production(settings) and info.get('production') is not True:
                failure = 'production_required'
            elif settings.sandbox_runner_ledger_id and ledger != settings.sandbox_runner_ledger_id:
                failure = 'ledger_mismatch'
            elif info['image'] != settings.sandbox_runner_image:
                failure = 'image_mismatch'
            elif (before <= after and abs(info['server_time'] - before) <= c.CLOCK_MARGIN
                  and abs(info['server_time'] - after) <= c.CLOCK_MARGIN):
                return ledger
            else:
                failure = 'clock_unverified'
                # A slow initial mTLS connection can consume the clock budget.
                # Resample only an indeterminate round trip, before sending any task data.
                if sample == 0 and after - before > c.CLOCK_MARGIN:
                    continue
        except (ValueError, KeyError, TypeError, AttributeError):
            failure = 'invalid_health'
        break
    raise ModelCallError('SANDBOX_UNAVAILABLE', '执行器版本、配置或时钟未通过校验',
                         details={'runner_check': failure})


def matches(status, manifest):
    return (status.get('manifest_sha256') == c.digest(manifest)
            and status.get('ledger_id') == manifest.get('ledger_id')
            and status.get('generation') == manifest['generation'] and status.get('protocol') == 2)


async def recovery_ledger(http, manifest):
    if manifest.get('protocol') == 2:
        return manifest['ledger_id']
    settings = get_settings()
    if not production(settings):
        return None
    # v1 has no recorded ledger. Require the operator's pin and verify the target
    # before any side effect, without requiring an obsolete image or a good clock.
    reply = await response(http, 'GET', '/health', retries=1)
    health = reply.json() if reply.is_success else {}
    pin = settings.sandbox_runner_ledger_id
    if (not pin or health.get('protocol') != c.PROTOCOL or health.get('production') is not True
            or health.get('ledger_id') != pin):
        raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '历史账本身份未确认')
    return pin


async def stop(http, path, manifest):
    legacy = manifest.get('protocol') != 2
    ledger = await recovery_ledger(http, manifest)
    request = {} if legacy else {'json': manifest}
    if legacy and ledger:
        request['headers'] = {'X-Ledger-Id': ledger, 'X-Manifest-SHA256': c.digest(manifest)}
    for _ in range(12):
        reply = await response(http, 'POST', path + '/cancel', retries=1, **request)
        if not reply.is_success:
            return None
        status = reply.json()
        if legacy:
            if (status.get('phase') == 'stopped' and status.get('cleaned')
                    and (not ledger or status.get('ledger_id') == ledger)
                    and status.get('manifest_sha256') == c.digest(manifest)):
                return status
        elif (matches(status, manifest) and status.get('closed') and status.get('cleaned')
              and status.get('phase') not in {'running', 'stopping', 'unknown'}):
            return status
        await asyncio.sleep(.25)
    return None


def upload(job, ident, data, receipt):
    """The synchronous writer owns completion even if its asyncio caller disappears."""
    bucket = get_settings().minio_bucket
    with SessionFactory.begin() as db:
        set_memory_scope(db, job['org_id'], job['owner_id'])
        work = db.get(SandboxWork, ident, with_for_update=True)
        permitted = bool(work and work.kind == 'watch' and work.upload == 'uploading')
        if not permitted and work and work.upload == 'uploading':
            # This thread is the sole writer. Cancellation beat the first PUT.
            work.upload = 'none'
            if work.kind == 'sweep' and work.closure.get('cleaned'):
                work.kind = 'done'
        if permitted:
            key = object_key(work)
    if not permitted:
        raise ModelCallError('TASK_LEASE_LOST', '本次上传已停止')
    version, verified, written = None, False, None
    try:
        written = object_storage().put_object(bucket, key, io.BytesIO(data), len(data), content_type=MIME)
        version = written.version_id
        task_files.read_verified_object(bucket, key, len(data), receipt['sha256'])
        verified = True
    finally:
        with SessionFactory.begin() as db:
            set_memory_scope(db, job['org_id'], job['owner_id'])
            work = db.get(SandboxWork, ident, with_for_update=True)
            if work and work.kind != 'ack' and work.upload != 'published':
                work.receipt = {**work.receipt, 'version': version, 'put_completed': written is not None}
                work.upload = 'verified' if verified else 'uncertain'
                if work.kind != 'watch':
                    work.kind = 'sweep' if work.closure else 'stop'
                    work.due_at = db.scalar(select(func.clock_timestamp()))


async def execute(job, action):
    action_id = UUID(str(action['id']))
    async with client() as http:
        ledger = await negotiate(http)
        ident, manifest, input_meta = await asyncio.to_thread(scoped, job, action_id, ledger=ledger)
        path = f'/attempts/{ident}'
        sent = False
        try:
            raw, _ = await asyncio.to_thread(task_files.read_verified_object, *input_meta)
            async def authorize_transfer():
                await asyncio.to_thread(scoped, job, action_id, ident)

            sent = True
            for method, suffix, payload in [('PUT', '', {'json': manifest}), ('PUT', '/input', {'content': raw})]:
                res = await response(http, method, path + suffix, before_send=authorize_transfer, **payload)
                if res.status_code == 429:
                    raise ModelCallError('SANDBOX_BUSY', 'Runner 正忙，稍后继续')
                if not res.is_success or not matches(res.json(), manifest):
                    raise ModelCallError('SANDBOX_UNAVAILABLE', 'Runner 拒绝执行清单或输入')
            stage = 'start'
            while True:
                permit = await asyncio.to_thread(scoped, job, action_id, ident, stage=stage)
                result = await response(http, 'POST', path + '/' + stage, json=permit, before_send=authorize_transfer)
                if result.status_code == 429 and stage == 'start':
                    raise ModelCallError('SANDBOX_BUSY', 'Runner 正忙，稍后继续')
                if not result.is_success or not matches(result.json(), manifest):
                    raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '执行许可或账本未确认')
                status = result.json()
                if status['phase'] != 'running':
                    break
                await asyncio.sleep(.5)
                stage = 'renew'
            if (status['phase'] != 'sealed' or not status['cleaned'] or not status.get('profile_verified')
                    or status.get('result_state') != 'sealed'):
                code = status.get('error')
                known = {'SANDBOX_DEADLINE', 'SANDBOX_INVALID_RESULT', 'SANDBOX_ISOLATION_UNAVAILABLE'}
                raise ModelCallError(code if code in known else 'SANDBOX_OUTCOME_UNKNOWN', 'Runner 未封存可用产物')
            await asyncio.to_thread(scoped, job, action_id, ident)
            async with http.stream('GET', path + '/result') as blob:
                if (blob.headers.get('X-Ledger-Id') != ledger or blob.headers.get('X-Manifest-SHA256') != c.digest(manifest)
                        or blob.headers.get('content-encoding', 'identity') != 'identity'):
                    raise ModelCallError('SANDBOX_INVALID_RESULT', '结果所属清单不匹配')
                digest = blob.headers.get('X-Result-SHA256')
                data = bytearray()
                async for chunk in blob.aiter_bytes():
                    if len(data) + len(chunk) > c.OUTPUT_LIMIT:
                        raise ModelCallError('SANDBOX_INVALID_RESULT', 'CSV 产物超过尺寸限制')
                    data.extend(chunk)
                if not blob.is_success or status['result'] != {'size': len(data), 'sha256': digest} or c.sha(data) != digest:
                    raise ModelCallError('SANDBOX_INVALID_RESULT', 'Runner 回执与产物字节不一致')
            try:
                columns = c.validate_result(data)
            except (ValueError, UnicodeError) as error:
                raise ModelCallError('SANDBOX_INVALID_RESULT', 'CSV 结果未通过格式校验') from error
            receipt = {'sha256': digest, 'size_bytes': len(data), 'columns': columns}
            await asyncio.to_thread(scoped, job, action_id, ident, stage='upload', receipt=receipt)
            await asyncio.to_thread(upload, job, ident, data, receipt)
            return {'_sandbox_attempt': str(ident), **receipt}
        except BaseException as error:
            closure = None
            try:
                closure = await stop(http, path, manifest) if sent else {'phase': 'never_sent', 'cleaned': True}
            except (ModelCallError, ValueError, OSError):
                pass
            await asyncio.to_thread(discard, job['org_id'], job['owner_id'], ident, closure=closure)
            if isinstance(error, ModelCallError) and error.code == 'SANDBOX_BUSY' and not closure:
                raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '未确认 Runner 是否回收原尝试') from error
            raise


def delay_busy(job, action_id):
    from app.models.tasks import TaskJob
    from app.services.task_runs import event
    from sqlalchemy import func

    with SessionFactory.begin() as db:
        run, action = operation(db, job, action_id)
        waits = action.result.get('_capacity_waits', 0)
        if waits >= 6:
            return False
        task = db.get(TaskJob, job['id'])
        action.status = 'pending'
        action.result = {**action.result, '_capacity_waits': waits + 1}
        run.status, task.status = 'queued', 'queued'
        task.available_at = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=5)
        task.attempts, task.lease_token, task.lease_until = 0, None, None
        if waits == 0:
            event(db, run, 'status', {'message': 'Runner 容量暂满，任务已排队'})
        return True


def lock_source(db, run, row):
    from app.services.project_workspaces import lock_space
    source = row.arguments
    workspace = workspace_scope.workspace_id(run.request.get('workspace'))
    if workspace:
        lock_space(db, run.org_id, run.owner_id, workspace, active=True)
    pinned = row.result.get('_local_input') or {}
    entry_id = pinned.get('_workspace_entry_id') or source.get('_entry_id')
    if entry_id:
        entry = db.get(WorkspaceEntry, UUID(entry_id), with_for_update=True, populate_existing=True)
        if not entry or entry.removed_at or entry.project_workspace_id != workspace:
            raise ModelCallError('TASK_FILE_UNAVAILABLE', '项目来源已被移除，无法发布本次结果')
    if source.get('_device_binding'):
        binding = db.get(ConnectorBinding, UUID(source['_device_binding']), with_for_update=True, populate_existing=True)
        if not binding or binding.status != 'connected' or binding.project_workspace_id != workspace:
            raise ModelCallError('SANDBOX_DELIVERY_CHANGED', '设备绑定已更换')
    if source.get('local_node_id'):
        node = db.get(ConnectorNode, UUID(source['local_node_id']), with_for_update=True, populate_existing=True)
        if not node or not node.present or str(node.binding_id) != source['_device_binding']:
            raise ModelCallError('TASK_FILE_UNAVAILABLE', '设备来源已失效')
    file_id = pinned.get('file_id') or source.get('file_id')
    if not file_id or not db.get(FileAsset, UUID(file_id), with_for_update=True, populate_existing=True):
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '所选文件已不可用')


def publish(db, run, row, job, result):
    ident = UUID(result['_sandbox_attempt'])
    row = db.get(TaskAction, row.id, with_for_update=True, populate_existing=True)
    attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
    work = db.get(SandboxWork, ident, with_for_update=True)
    receipt = {key: result[key] for key in ('sha256', 'size_bytes', 'columns')}
    if (not attempt or attempt.org_id != run.org_id or attempt.owner_id != run.owner_id or attempt.action_id != row.id
            or attempt.run_id != run.id or attempt.lease_token != job['lease_token'] or attempt.phase != 'sealed'
            or attempt.result != receipt or not work or work.kind != 'watch' or work.upload != 'verified'
            or work.manifest != attempt.manifest or work.receipt.get('bucket') != get_settings().minio_bucket
            or any(work.receipt.get(k) != v for k, v in receipt.items())):
        raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '产物回执或执行代次已变化')
    lock_source(db, run, row)
    # Re-read after acquiring locks shared with removal, archive, rebind and version updates.
    operation(db, job, row.id)
    grant = current_grant(run, row, db.scalar(select(func.clock_timestamp())))
    if grant['approval_id'] != attempt.manifest['approval_id'] or c.digest(grant) != attempt.manifest['authorization_sha256']:
        raise ModelCallError('TASK_APPROVAL_REQUIRED', '原批准已失效')
    work.kind, work.upload, work.due_at = 'ack', 'published', db.scalar(select(func.clock_timestamp()))
    file = FileAsset(id=row.id, org_id=run.org_id, owner_id=run.owner_id, name=c.OUTPUT_NAME,
        bucket=get_settings().minio_bucket, object_key=object_key(attempt), content_type=MIME,
        sha256=receipt['sha256'], size_bytes=receipt['size_bytes'], status='ready')
    db.add(file)
    db.flush()
    attempt.phase = 'published'
    return {'file': {'id': str(file.id), 'status': file.status, 'name': file.name, **receipt},
            'sandbox': {'attempt_id': str(ident), 'generation': attempt.generation, 'input_sha256': attempt.manifest['input_sha256'],
                        'manifest_sha256': c.digest(attempt.manifest), 'result_sha256': receipt['sha256']}}


def discard(org, owner, ident, *, closure):
    """Make publication impossible before authorizing any deletion of staged bytes."""
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
        work = db.get(SandboxWork, ident, with_for_update=True)
        if not work or work.kind in {'done', 'ack', 'sweep'} or (attempt and attempt.phase == 'published'):
            return
        if db.scalar(select(FileAsset.id).where(FileAsset.object_key == object_key(work)).limit(1)):
            work.last_error = 'PUBLISHED_REFERENCE_CONFLICT'
            return
        if attempt:
            attempt.phase = 'stopped' if closure else 'unknown'
        work.kind = 'stop'
        if closure:
            work.closure = {key: closure.get(key) for key in ('phase','ledger_id','manifest_sha256','closed_at','cleaned','result_state')}
            work.kind = 'done' if work.upload == 'none' else 'sweep'
        work.due_at = db.scalar(select(func.clock_timestamp()))


def published_receipt(org, owner, ident):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        work = db.get(SandboxWork, ident)
        if not work or work.kind != 'ack':
            return None
        attempt = db.get(TaskSandboxAttempt, ident)
        file = db.get(FileAsset, work.action_id)
        if (not file or file.org_id != org or file.owner_id != owner or file.object_key != object_key(work)
                or file.sha256 != work.receipt.get('sha256') or file.size_bytes != work.receipt.get('size_bytes')
                or (attempt and (attempt.phase != 'published' or attempt.manifest != work.manifest))):
            return None
        return work.manifest, file.sha256


def ack_checkpoint(org, owner, ident, digest, ledger):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
        work = db.get(SandboxWork, ident, with_for_update=True)
        if work and work.kind == 'ack' and work.receipt.get('sha256') == digest:
            work.kind, work.last_error = 'done', None
            work.closure = {'acknowledged': True, 'manifest_sha256': c.digest(work.manifest),
                            'ledger_id': ledger, 'result_sha256': digest}
            if attempt and attempt.phase == 'published':
                attempt.result = {**attempt.result, '_acknowledged': True}


async def ack_committed(job, result):
    org, owner, ident = job['org_id'], job['owner_id'], UUID(str(result['_sandbox_attempt']))
    verified = await asyncio.to_thread(published_receipt, org, owner, ident)
    if not verified:
        return False
    manifest, digest = verified
    headers = {'X-Result-SHA256': digest}
    try:
        async with client() as http:
            ledger = await recovery_ledger(http, manifest)
            if ledger:
                headers.update({'X-Ledger-Id': ledger, 'X-Manifest-SHA256': c.digest(manifest)})
            reply = await response(http, 'POST', f'/attempts/{ident}/ack', headers=headers, retries=1)
            if (reply.is_success and reply.json().get('acknowledged')
                    and (not ledger or (
                        reply.json().get('ledger_id') == ledger
                        and reply.json().get('manifest_sha256') == c.digest(manifest)))):
                await asyncio.to_thread(ack_checkpoint, org, owner, ident, digest, ledger)
                return True
    except (ModelCallError, ValueError):
        pass  # A durable ACK intent remains until the server confirms the digest.
    return False


def unlock_reconciled(db, run):
    """Only the current, stopped generation may release the original retry barrier."""
    from app.services import task_runs
    db.scalar(select(TaskJob).where(TaskJob.run_id == run.id).with_for_update())
    for action in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.name == c.TOOL).with_for_update()):
        attempts = list(db.scalars(select(TaskSandboxAttempt).where(TaskSandboxAttempt.action_id == action.id)
                                    .order_by(TaskSandboxAttempt.generation).with_for_update()))
        if db.get(FileAsset, action.id) or any(a.phase not in {'stopped', 'failed'} for a in attempts):
            return False
        if action.result.get('external_outcome'):
            if not attempts:
                return False
            work = db.get(SandboxWork, attempts[-1].id)
            if not work or not work.closure.get('cleaned'):
                return False
            action.result = {key: value for key, value in action.result.items() if key != 'external_outcome'}
            task_runs.event(db, run, 'sandbox_reconciled', {'attempt_id': str(work.id),
                'generation': attempts[-1].generation, 'message': '已确认原尝试关闭并回收，未发布正式文件'})
            run.revision += 1
    return True


async def reconcile(org, owner, run_id):
    from app.services import task_runs

    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = task_runs.own(db, org, owner, run_id)
        if run.status not in {'failed', 'cancelled'} or run.request.get('_selection', {}).get('action') != c.TOOL:
            fail(409, 'SANDBOX_RECONCILIATION_UNAVAILABLE', '仅能核查已停止的 CSV 统计任务')
        attempts = list(db.scalars(select(TaskSandboxAttempt).where(TaskSandboxAttempt.run_id == run_id,
            TaskSandboxAttempt.phase.in_(['created', 'running', 'sealed', 'unknown'])).limit(4)))
    try:
        async with client() as http:
            for attempt in attempts:
                closure = await stop(http, f'/attempts/{attempt.id}', attempt.manifest)
                if not closure:
                    fail(409, 'SANDBOX_OUTCOME_UNKNOWN', 'Runner 尚未确认原尝试已停止并回收')
                await asyncio.to_thread(discard, org, owner, attempt.id, closure=closure)
    except ModelCallError as error:
        fail(409, error.code, error.message)
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = task_runs.own(db, org, owner, run_id, True)
        if run.status not in {'failed', 'cancelled'}:
            fail(409, 'TASK_CHECKPOINT_CHANGED', '任务状态已变化，请刷新')
        if not unlock_reconciled(db, run):
            fail(409, 'SANDBOX_OUTCOME_UNKNOWN', '执行结果仍须核查')
        return task_runs.public(db, run)


def due(engine):
    with engine.connect() as conn:
        if get_settings().sandbox_code_url:
            conn.scalar(select(func.set_config('app.code_protocol', '3', True)))
        return conn.execute(select(SandboxWork.id, SandboxWork.org_id, SandboxWork.owner_id).where(
            SandboxWork.kind != 'done', SandboxWork.due_at <= func.now())
            .order_by(SandboxWork.due_at, SandboxWork.id).limit(12)).all()


def reserve(org, owner, ident):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        work = db.scalar(select(SandboxWork).where(SandboxWork.id == ident,
            SandboxWork.due_at <= func.now(), SandboxWork.kind != 'done').with_for_update(skip_locked=True))
        if not work:
            return None
        now = db.scalar(select(func.clock_timestamp()))
        if work.kind == 'watch':
            task = db.scalar(select(TaskJob).where(TaskJob.run_id == work.run_id))
            attempt = db.get(TaskSandboxAttempt, ident)
            if (task and attempt and task.status == 'running' and task.lease_until and task.lease_until > now
                    and task.lease_token == attempt.lease_token and attempt.phase != 'unknown'):
                work.due_at = task.lease_until
                return None
            if attempt and attempt.phase == 'published':
                work.kind, work.upload, work.receipt = 'ack', 'published', attempt.result
            else:
                work.kind = 'stop'
        work.retries += 1
        work.due_at = now + timedelta(seconds=min(300, 2 ** min(work.retries, 9)))
        return work


def sweep(org, owner, ident):
    from minio.error import S3Error

    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
        work = db.get(SandboxWork, ident, with_for_update=True)
        if (not work or work.kind != 'sweep' or not work.closure.get('cleaned')
                or work.upload == 'published' or attempt and attempt.phase not in {'stopped', 'failed'}):
            return False
        key = object_key(work)
        bucket = work.receipt.get('bucket', get_settings().minio_bucket)
        if (bucket != get_settings().minio_bucket or db.scalar(select(FileAsset.id).where(
                FileAsset.bucket == bucket, FileAsset.object_key == key).limit(1))):
            return False
        receipt = work.receipt.copy()
        upload_state = work.upload
    storage = object_storage()
    try:
        stat = storage.stat_object(bucket, key)
        version = receipt.get('version')
        if version and version != stat.version_id:
            return False
        if not receipt.get('sha256') or receipt.get('size_bytes') != stat.size:
            return False
        task_files.read_verified_object(bucket, key, receipt['size_bytes'], receipt['sha256'])
        storage.remove_object(bucket, key, version_id=stat.version_id)
    except S3Error as error:
        if error.code not in {'NoSuchKey', 'NoSuchObject', 'NotFound'}:
            raise
    else:
        # Even successful DELETE needs a later absence check.
        return True
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        work = db.get(SandboxWork, ident, with_for_update=True)
        if not work or work.kind != 'sweep' or work.upload != upload_state or work.receipt != receipt:
            return False
        if work.upload in {'uncertain', 'uploading'} and not receipt.get('put_completed'):
            # No proof of completion. Keep the intent until the writer has finished.
            # A lost writer cannot create a visible file. Recheck its exclusive key
            # periodically, even when the parent TaskRun has already been deleted.
            work.due_at = db.scalar(select(func.clock_timestamp())) + timedelta(minutes=5)
            work.last_error = 'UPLOAD_OUTCOME_UNKNOWN'
            return True
        work.kind, work.upload, work.last_error = 'done', 'cleaned', None
    return True


def finish_recovery(org, owner, run_id):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = db.get(TaskRun, run_id, with_for_update=True)
        if run and run.status in {'failed', 'cancelled'}:
            unlock_reconciled(db, run)


def record_failure(org, owner, ident):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        work = db.get(SandboxWork, ident, with_for_update=True)
        if work and work.kind != 'done':
            work.last_error = 'SANDBOX_' + work.kind.upper() + '_PENDING'


async def clean_attempts(engine):
    for ident, org, owner in await asyncio.to_thread(due, engine):
        work = await asyncio.to_thread(reserve, org, owner, ident)
        if not work:
            continue
        try:
            if work.manifest.get('protocol') == 3:
                from app.modules.agents.code_transfer import reconcile_work
                if await reconcile_work(work):
                    continue
            elif work.kind == 'sweep':
                if await asyncio.to_thread(sweep, org, owner, ident):
                    continue
            elif work.kind == 'ack':
                if await ack_committed({'org_id': org, 'owner_id': owner}, {'_sandbox_attempt': str(ident)}):
                    continue
            elif work.kind == 'stop':
                async with client() as http:
                    closure = await stop(http, f'/attempts/{ident}', work.manifest)
                if closure:
                    await asyncio.to_thread(discard, org, owner, ident, closure=closure)
                    await asyncio.to_thread(finish_recovery, org, owner, work.run_id)
                    continue
        except Exception:
            # The next due time was committed before I/O. Do not expose a storage
            # or transport error containing paths or authentication material.
            pass
        await asyncio.to_thread(record_failure, org, owner, ident)
    return False
