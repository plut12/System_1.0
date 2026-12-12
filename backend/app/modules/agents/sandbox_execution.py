"""Bind the fixed sandbox adapter to TaskRun authorization, receipts and publication."""
import asyncio
import io
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.connectors import ConnectorBinding
from app.models.entities import FileAsset
from app.models.tasks import TaskAction, TaskRun, TaskSandboxAttempt
from app.models.workspaces import WorkspaceEntry
from app.modules.agents import local_workspace_files, task_files, workspace_scope
from app.modules.agents.document_workspace import operation
from app.sandbox import contract as c

PERMISSIONS = {'files:read', 'files:write', 'execution:sandbox_run'}
MIME = 'text/csv; charset=utf-8'


def configured():
    settings = get_settings()
    url = urlsplit(settings.sandbox_runner_url)
    local = url.hostname in {'127.0.0.1', '::1'} and url.scheme == 'http'
    secure = url.scheme == 'https' and all((settings.sandbox_runner_ca, settings.sandbox_runner_client_cert,
                                           settings.sandbox_runner_client_key))
    return bool((local or secure) and not (url.username or url.password or url.query or url.fragment or url.path not in {'', '/'})
                and len(settings.sandbox_runner_token) >= 32 and c.IMAGE.fullmatch(settings.sandbox_runner_image))


def binding_id(db, workspace, *, lock=False):
    ident = workspace_scope.workspace_id(workspace)
    if not ident:
        return None
    query = select(ConnectorBinding).where(ConnectorBinding.project_workspace_id == ident,
                                           ConnectorBinding.status.in_(['pairing', 'connected']))
    binding = db.scalar(query.with_for_update() if lock else query)
    return str(binding.id) if binding and binding.status == 'connected' else None


def check_input(meta):
    if PurePosixPath(meta['name']).suffix.lower() != '.csv' or not 0 < meta['size_bytes'] <= c.INPUT_LIMIT:
        raise ModelCallError('SANDBOX_INPUT_INVALID', '请选择一份不超过 10 MiB 的非空 CSV')
    if not c.SHA.fullmatch(meta['sha256'] or ''):
        raise ModelCallError('SANDBOX_INPUT_INVALID', '所选 CSV 缺少版本摘要，请重新上传或同步')
    return meta


def bind(db, ctx, workspace, selection, attachments):
    from types import SimpleNamespace
    from app.services.execution_policy import org_policy

    if not configured() or not org_policy(db, ctx.org_id)[1].allow_sandbox_compute:
        fail(409, 'SANDBOX_UNAVAILABLE', '组织未启用 CSV 隔离执行或 Runner 配置不可用')
    workspace_id = workspace_scope.workspace_id(workspace)
    request = {'workspace': workspace, 'attachments': attachments}
    source = selection.get('source')
    try:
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
        if (not meta['sha256'] and meta.get('file_id') and 0 < meta['size_bytes'] <= c.INPUT_LIMIT
                and PurePosixPath(meta['name']).suffix.lower() == '.csv'):
            legacy = db.get(FileAsset, UUID(meta['file_id']))
            _, meta['sha256'] = task_files.read_verified_object(legacy.bucket, legacy.object_key, legacy.size_bytes, None)
            meta['_legacy_digest'] = True
        return {**check_input(meta), 'image': get_settings().sandbox_runner_image, 'profile': c.digest(c.PROFILE),
                'output_name': c.OUTPUT_NAME, 'tool_version': c.PROFILE['version'],
                'network': c.PROFILE['network'], 'timeout_seconds': c.HARD_SECONDS,
                '_device_binding': binding_id(db, workspace), 'delivery': 'project' if workspace_id else 'conversation'}
    except ModelCallError as error:
        fail(422, error.code, error.message)


def check_access(db, run, row):
    source = row.arguments
    if (not configured() or source['image'] != get_settings().sandbox_runner_image
            or source['profile'] != c.digest(c.PROFILE)):
        raise ModelCallError('SANDBOX_PROFILE_CHANGED', 'Runner 隔离配置已变化，请新建任务')
    if source['_device_binding'] != binding_id(db, run.request.get('workspace')):
        raise ModelCallError('SANDBOX_DELIVERY_CHANGED', '设备交付范围已变化，请重新选择来源')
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


def client():
    if not configured():
        raise ModelCallError('SANDBOX_UNAVAILABLE', 'Runner 未配置')
    settings = get_settings()
    verify = True
    if urlsplit(settings.sandbox_runner_url).scheme == 'https':
        verify = ssl.create_default_context(cafile=settings.sandbox_runner_ca)
        verify.load_cert_chain(settings.sandbox_runner_client_cert, settings.sandbox_runner_client_key)
    return httpx.AsyncClient(base_url=settings.sandbox_runner_url, trust_env=False, verify=verify,
        timeout=httpx.Timeout(5, connect=2), headers={'Authorization': 'Bearer ' + settings.sandbox_runner_token})


def scoped(job, action_id, attempt_id=None):
    with SessionFactory.begin() as db:
        run, row = operation(db, job, action_id)
        file = check_access(db, run, row)
        if not file:
            raise ModelCallError('SANDBOX_INPUT_INVALID', '设备原件未同步')
        if attempt_id is not None:
            attempt = db.get(TaskSandboxAttempt, attempt_id)
            if not attempt or attempt.phase not in {'created', 'running', 'sealed'} or attempt.lease_token != job['lease_token']:
                raise ModelCallError('TASK_LEASE_LOST', '沙箱执行代次已失效')
            return
        previous = db.scalar(select(TaskSandboxAttempt).where(TaskSandboxAttempt.action_id == row.id)
                             .order_by(TaskSandboxAttempt.generation.desc()).limit(1))
        if previous and previous.phase not in {'stopped', 'failed'}:
            raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '需先核查上一次沙箱执行')
        generation = previous.generation + 1 if previous else 1
        manifest = {'org_id': str(run.org_id), 'owner_id': str(run.owner_id), 'run_id': str(run.id),
                    'action_id': str(row.id), 'generation': generation, 'input_sha256': row.arguments['sha256'],
                    'input_size': file.size_bytes, 'image': row.arguments['image'], 'profile': row.arguments['profile'],
                    'arguments_sha256': row.authorization['arguments_sha256'], 'authorization_sha256': c.digest(row.authorization),
                    'delivery_sha256': c.digest({'workspace': run.request.get('workspace'), 'device': row.arguments['_device_binding']})}
        ident = uuid4()
        db.add(TaskSandboxAttempt(id=ident, org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
            action_id=row.id, generation=generation, lease_token=job['lease_token'], manifest=manifest,
            deadline=datetime.now(UTC) + timedelta(minutes=2)))
        return ident, manifest, (file.bucket, file.object_key, file.size_bytes, row.arguments['sha256'])


def checkpoint(job, action_id, ident, phase, receipt=None):
    with SessionFactory.begin() as db:
        operation(db, job, action_id)
        attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
        if not attempt or attempt.lease_token != job['lease_token'] or attempt.phase not in {'created', 'running', 'sealed'}:
            raise ModelCallError('TASK_LEASE_LOST', '沙箱执行代次已失效')
        attempt.phase = phase
        if receipt:
            attempt.result = receipt


def object_key(attempt):
    return f'tasks/{attempt.org_id}/{attempt.owner_id}/{attempt.run_id}/{attempt.action_id}/sandbox-{attempt.id}.csv'


async def response(http, method, path, *, retries=2, **kwargs):
    for index in range(retries):
        try:
            result = await http.request(method, path, **kwargs)
            if result.status_code < 500:
                return result
        except httpx.RequestError:
            pass
        if index + 1 < retries:
            await asyncio.sleep(.25)
    raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', 'Runner 响应未确认，请核对原尝试')


async def stop(http, path):
    for _ in range(12):
        result = await response(http, 'POST', path + '/cancel', retries=1)
        if result.status_code == 404:
            return False
        if result.is_success and result.json().get('cleaned') and result.json()['phase'] == 'stopped':
            return True
        await asyncio.sleep(.25)
    return False


def discard(org, owner, ident, *, stopped):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
        if not attempt or attempt.phase == 'published':
            return
        attempt.phase = 'unknown'
        key = object_key(attempt) if stopped and not db.get(FileAsset, attempt.action_id) else None
    if key:
        object_storage().remove_object(get_settings().minio_bucket, key)
    if stopped:
        with SessionFactory.begin() as db:
            set_memory_scope(db, org, owner)
            attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
            if attempt and attempt.phase == 'unknown':
                attempt.phase = 'stopped'


async def execute(job, action):
    action_id = UUID(str(action['id']))
    ident, manifest, input_meta = await asyncio.to_thread(scoped, job, action_id)
    path = f'/attempts/{ident}'
    sent = False
    async with client() as http:
        try:
            raw, _ = await asyncio.to_thread(task_files.read_verified_object, *input_meta)
            await asyncio.to_thread(scoped, job, action_id, ident)
            sent = True
            for method, suffix, payload in [('PUT', '', {'json': manifest}), ('PUT', '/input', {'content': raw})]:
                res = await response(http, method, path + suffix, **payload)
                if not suffix and res.status_code == 429:
                    sent = False  # The Runner explicitly declined to create this attempt.
                    raise ModelCallError('SANDBOX_BUSY', 'Runner 正忙，稍后继续')
                if not res.is_success:
                    raise ModelCallError('SANDBOX_UNAVAILABLE', 'Runner 拒绝执行清单或输入')
            await asyncio.to_thread(checkpoint, job, action_id, ident, 'running')
            await asyncio.to_thread(scoped, job, action_id, ident)
            result = await response(http, 'POST', path + '/start')
            if result.status_code == 429:
                raise ModelCallError('SANDBOX_BUSY', 'Runner 正忙，稍后继续')
            if not result.is_success:
                raise ModelCallError('SANDBOX_UNAVAILABLE', 'Runner 无法启动计算')
            while result.json()['phase'] in {'running', 'stopping'}:
                await asyncio.sleep(.5)
                await asyncio.to_thread(scoped, job, action_id, ident)
                result = await response(http, 'POST', path + '/renew')
                if not result.is_success:
                    raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '执行许可续期结果未确认')
            status = result.json()
            if status['phase'] != 'sealed' or not status['cleaned']:
                code = status.get('error')
                known = {'SANDBOX_DEADLINE', 'SANDBOX_INVALID_RESULT', 'SANDBOX_ISOLATION_UNAVAILABLE'}
                raise ModelCallError(code if code in known else 'SANDBOX_OUTCOME_UNKNOWN', 'Runner 未封存可用产物')
            if status['manifest_sha256'] != c.digest(manifest):
                raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', 'Runner 的清单摘要不一致')
            await asyncio.to_thread(scoped, job, action_id, ident)
            async with http.stream('GET', path + '/result') as blob:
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
            await asyncio.to_thread(checkpoint, job, action_id, ident, 'sealed', receipt)
            key = f"tasks/{job['org_id']}/{job['owner_id']}/{job['run_id']}/{action_id}/sandbox-{ident}.csv"
            await asyncio.to_thread(object_storage().put_object, get_settings().minio_bucket, key, io.BytesIO(data), len(data), content_type=MIME)
            return {'_sandbox_attempt': str(ident), **receipt}
        except BaseException as error:
            cleaned = False
            try:
                cleaned = not sent or await stop(http, path)
                await asyncio.to_thread(discard, job['org_id'], job['owner_id'], ident, stopped=cleaned)
            except (ModelCallError, OSError):
                cleaned = False
            if isinstance(error, ModelCallError) and error.code == 'SANDBOX_BUSY' and not cleaned:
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


def publish(db, run, row, job, result):
    ident = UUID(result['_sandbox_attempt'])
    attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
    receipt = {key: result[key] for key in ('sha256', 'size_bytes', 'columns')}
    if (not attempt or attempt.org_id != run.org_id or attempt.owner_id != run.owner_id or attempt.action_id != row.id
            or attempt.lease_token != job['lease_token'] or attempt.phase != 'sealed' or attempt.result != receipt):
        raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '产物回执或执行代次已变化')
    workspace = run.request.get('workspace')
    if workspace_id := workspace_scope.workspace_id(workspace):
        from app.services.project_workspaces import lock_space

        lock_space(db, run.org_id, run.owner_id, workspace_id, active=True)
        if row.arguments['_device_binding'] != binding_id(db, workspace, lock=True):
            raise ModelCallError('SANDBOX_DELIVERY_CHANGED', '项目绑定的设备交付范围已变化')
    file = FileAsset(id=row.id, org_id=run.org_id, owner_id=run.owner_id, name=c.OUTPUT_NAME,
        bucket=get_settings().minio_bucket, object_key=object_key(attempt), content_type=MIME,
        sha256=receipt['sha256'], size_bytes=receipt['size_bytes'], status='ready')
    db.add(file)
    db.flush()
    attempt.phase = 'published'
    return {'file': {'id': str(file.id), 'status': file.status, 'name': file.name, **receipt},
            'sandbox': {'attempt_id': str(ident), 'generation': attempt.generation, 'input_sha256': attempt.manifest['input_sha256'],
                        'manifest_sha256': c.digest(attempt.manifest), 'result_sha256': receipt['sha256']}}


def committed(job, ident):
    with SessionFactory.begin() as db:
        set_memory_scope(db, job['org_id'], job['owner_id'])
        attempt = db.get(TaskSandboxAttempt, UUID(ident))
        return bool(attempt and attempt.phase == 'published' and attempt.run_id == job['run_id'])


def ack_checkpoint(org, owner, ident, digest):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        attempt = db.get(TaskSandboxAttempt, UUID(str(ident)), with_for_update=True)
        if attempt and attempt.phase == 'published' and attempt.result.get('sha256') == digest:
            attempt.result = {**attempt.result, '_acknowledged': True}


async def ack_committed(job, result):
    if not await asyncio.to_thread(committed, job, result['_sandbox_attempt']):
        return
    try:
        async with client() as http:
            reply = await response(http, 'POST', f"/attempts/{result['_sandbox_attempt']}/ack",
                                   headers={'X-Result-SHA256': result['sha256']}, retries=1)
            if reply.is_success:
                await asyncio.to_thread(ack_checkpoint, job['org_id'], job['owner_id'], result['_sandbox_attempt'], result['sha256'])
    except ModelCallError:
        pass  # Sealed results also expire on the Runner independently of the business commit.


async def reconcile(org, owner, run_id):
    from app.services import task_runs

    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = task_runs.own(db, org, owner, run_id)
        if run.status not in {'failed', 'cancelled'} or run.request.get('_selection', {}).get('action') != c.TOOL:
            fail(409, 'SANDBOX_RECONCILIATION_UNAVAILABLE', '仅能核查已停止的 CSV 统计任务')
        attempt_ids = list(db.scalars(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.run_id == run_id,
            TaskSandboxAttempt.phase.in_(['created', 'running', 'sealed', 'unknown'])).limit(4)))
    try:
        async with client() as http:
            for ident in attempt_ids:
                if not await stop(http, f'/attempts/{ident}'):
                    fail(409, 'SANDBOX_OUTCOME_UNKNOWN', 'Runner 尚未确认原尝试已停止并回收')
                await asyncio.to_thread(discard, org, owner, ident, stopped=True)
    except ModelCallError as error:
        fail(409, error.code, error.message)
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = task_runs.own(db, org, owner, run_id, True)
        if run.status not in {'failed', 'cancelled'}:
            fail(409, 'TASK_CHECKPOINT_CHANGED', '任务状态已变化，请刷新')
        for action in db.scalars(select(TaskAction).where(TaskAction.run_id == run.id, TaskAction.name == c.TOOL)):
            active = db.scalar(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.action_id == action.id,
                TaskSandboxAttempt.phase.in_(['created', 'running', 'sealed', 'unknown'])).limit(1))
            if active or db.get(FileAsset, action.id):
                fail(409, 'SANDBOX_OUTCOME_UNKNOWN', '执行结果仍须核查')
            if action.result.get('external_outcome'):
                action.result = {key: value for key, value in action.result.items() if key != 'external_outcome'}
        task_runs.event(db, run, 'sandbox_reconciled', {'message': 'Runner 已确认原执行停止，未发现正式交付'})
        run.revision += 1
        return task_runs.public(db, run)


def due(engine):
    table = TaskSandboxAttempt
    with engine.connect() as conn:
        return conn.execute(select(table.id, table.org_id, table.owner_id, table.run_id, table.phase).where(
            table.deadline <= datetime.now(UTC), table.phase.in_(['created', 'running', 'sealed', 'unknown', 'published']))
            .order_by(table.deadline, table.id).limit(8)).all()


def cleanup_state(org, owner, run_id, ident):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = db.get(TaskRun, run_id)
        attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
        if not run or not attempt or run.status not in {'completed', 'failed', 'cancelled'}:
            return None
        attempt.deadline = datetime.now(UTC) + timedelta(minutes=2)
        return attempt.result.copy()


async def clean_attempts(engine):
    from fastapi import HTTPException

    if not configured():
        return False
    for ident, org, owner, run_id, phase in await asyncio.to_thread(due, engine):
        receipt = await asyncio.to_thread(cleanup_state, org, owner, run_id, ident)
        if receipt is None:
            continue
        if phase == 'published':
            await ack_committed({'org_id': org, 'owner_id': owner, 'run_id': run_id},
                                {'_sandbox_attempt': str(ident), 'sha256': receipt['sha256']})
        else:
            try:
                await reconcile(org, owner, run_id)
            except HTTPException:
                continue
    return False
