"""Offline programming: authorization at each transfer, durable receipts and batch publication."""

import asyncio
import copy
import io
from datetime import timedelta
from time import monotonic
from uuid import UUID, uuid4

from minio.error import S3Error
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.entities import FileAsset
from app.models.tasks import TaskAction, TaskSandboxAttempt, SandboxWork
from app.modules.agents import code_client, code_loop, code_tasks as ct, task_files
from app.sandbox import code_contract as c
from app.services import task_runs as runs

MIME = {
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'csv': 'text/csv; charset=utf-8',
    'txt': 'text/plain; charset=utf-8',
    'md': 'text/markdown; charset=utf-8',
    'png': 'image/png',
}
TTL = timedelta(hours=24)


def mime(slot):
    return MIME[slot.rsplit('.', 1)[1]]


def object_key(work, slot):
    if not c.OUTPUT_SLOT.fullmatch(slot) or slot not in work.manifest['outputs']:
        ct.reject('CODE_SNAPSHOT')
    return f'code-v3/{work.org_id}/{work.owner_id}/{work.run_id}/{work.id}/{slot}'


def source_files(db, run, *, lock=False):
    result = {}
    for ref in sorted(run.request['attachments'], key=lambda f: f['id']):
        obj = db.get(FileAsset, UUID(ref['id']), populate_existing=True, with_for_update=True if lock else None)
        if (
            not task_files.eligible(obj, run.org_id, run.owner_id)
            or obj.sha256 != ref['sha256']
            or obj.size_bytes != ref['size_bytes']
            or obj.bucket != get_settings().minio_bucket
        ):
            ct.reject('CODE_SCOPE')
        result[ref['alias']] = obj.bucket, obj.object_key, obj.size_bytes, obj.sha256
    return result


def prepare(job):
    with SessionFactory.begin() as db:
        run, task, _ = runs.locked(db, job)
        state = copy.deepcopy(run.state)
        info = state['_code']
        row = db.get(TaskAction, UUID(state['pending_action_id']), with_for_update=True)
        if (
            not row
            or row.run_id != run.id
            or row.status != 'pending'
            or row.name not in ('inspect_inputs', 'run_python')
            or ct.unresolved(db, run)
            or task.execution_class != 'code_v3'
        ):
            ct.reject('CODE_SNAPSHOT')
        stamp, ident = ct.now(db), uuid4()
        grant = info['grant']
        ct.check_snapshot(db, run)
        files = source_files(db, run)
        blobs = ct.inputs(run)
        source = None
        if row.name == 'run_python':
            if grant['mode'] == 'step' and (
                info.get('permitted') != str(row.id) or row.authorization.get('decision') != 'allow_once'
            ):
                ct.reject()
            if info['runs'] >= ct.LIMITS['max_runs'] or info['failures'] > code_loop.MAX_REPAIRS:
                ct.reject('CODE_BUDGET')
            info['runs'] += 1
            info.pop('permitted', None)
            script = ct.script(db, run, row.arguments['version'])
            if script['sha256'] != row.arguments['sha256'] or script['version'] != len(info['versions']):
                ct.reject('CODE_SNAPSHOT')
            source = script['source'].encode()
            for ref in ct.prior(run):
                files[ref['alias']] = ref['bucket'], ref['key'], ref['size'], ref['sha256']
                blobs.append(dict(slot=ref['alias'], size=ref['size'], sha256=ref['sha256']))
            blobs.append(dict(slot='main.py', size=len(source), sha256=script['sha256']))
        # Reserve a full step before leaving the transaction. A lost worker never refunds it.
        if info['elapsed_ms'] + 1000 * c.HARD_SECONDS > code_loop.MAX_COMPUTE_MS:
            ct.reject('CODE_BUDGET')
        info['elapsed_ms'] += 1000 * c.HARD_SECONDS
        s = get_settings()
        args = dict(
            protocol=3,
            ledger_id=s.sandbox_code_ledger_id,
            org_id=run.org_id,
            owner_id=run.owner_id,
            run_id=run.id,
            action_id=row.id,
            attempt_id=ident,
            generation=1,
            approval_id=grant['id'],
            authorization_sha256=c.digest(
                {
                    'grant': grant,
                    'action': str(row.id),
                    'args': row.arguments,
                    'blobs': blobs,
                    'snapshot': info['snapshot'],
                    'decision': row.authorization,
                }
            ),
            image=s.sandbox_code_image,
            profile=c.digest(c.PROFILE),
            create_before=int(stamp.timestamp()) + c.CREATE_WINDOW,
            snapshot=info['snapshot'],
            operation='python' if source else 'inspect',
            blobs=blobs,
            outputs=row.arguments.get('outputs', []),
        )
        manifest = c.Manifest(**args).model_dump(mode='json')
        common = dict(
            id=ident, org_id=run.org_id, owner_id=run.owner_id, run_id=run.id, action_id=row.id, manifest=manifest
        )
        db.add(
            TaskSandboxAttempt(
                **common,
                generation=1,
                lease_token=job['lease_token'],
                phase='created',
                deadline=stamp + timedelta(seconds=c.CREATE_WINDOW + c.HARD_SECONDS),
            )
        )
        db.add(SandboxWork(**common, due_at=task.lease_until))
        row.status = 'running'
        row.authorization = {
            **row.authorization,
            'effect': 'sandbox_code',
            'approval_id': grant['id'],
            'decision': row.authorization.get('decision', 'scoped'),
            'manifest_sha256': c.digest(manifest),
        }
        run.state = state
        runs.event(
            db,
            run,
            'action_started',
            {'action_id': str(row.id), 'name': row.name, 'message': row.arguments['summary']},
        )
        return ident, manifest, files, source


def locked(db, job, ident):
    run, task, _ = runs.locked(db, job)
    attempt = db.get(TaskSandboxAttempt, ident, with_for_update=True)
    work = db.get(SandboxWork, ident, with_for_update=True)
    if (
        not attempt
        or not work
        or work.kind != 'watch'
        or attempt.run_id != run.id
        or attempt.phase not in ('created', 'running', 'sealed')
        or attempt.manifest != work.manifest
        or attempt.lease_token != task.lease_token
        or str(attempt.action_id) != run.state.get('pending_action_id')
        or attempt.manifest['approval_id'] != run.state['_code']['grant']['id']
        or attempt.manifest['snapshot'] != run.state['_code']['snapshot']
    ):
        ct.reject('CODE_SNAPSHOT')
    return run, task, attempt, work


def authorize(job, ident):
    with SessionFactory.begin() as db:
        run, task, attempt, work = locked(db, job, ident)
        ct.check_snapshot(db, run)
        stamp = ct.now(db).timestamp()
        cutoff = min(
            task.lease_until.timestamp(), run.state['_code']['grant']['expires'], attempt.deadline.timestamp()
        )
        if cutoff <= stamp + c.LEASE_SECONDS:
            raise ModelCallError(
                'AUTHZ_CHECK_UNAVAILABLE' if task.lease_until.timestamp() == cutoff else 'CODE_EXPIRED',
                '剩余许可时间不足',
            )
        if attempt.phase == 'created':
            attempt.phase = 'running'
        work.seq += 1
        return stamp


def stage(job, ident, receipt):
    with SessionFactory.begin() as db:
        run, _, attempt, work = locked(db, job, ident)
        c.validate_receipt(attempt.manifest, receipt)
        if (
            attempt.phase != 'running'
            or work.upload != 'none'
            or run.state['_code']['bytes'] + sum(i['size'] for i in receipt['files']) > 256 * c.MIB
        ):
            ct.reject('CODE_BUDGET')
        attempt.phase, attempt.result = 'sealed', receipt
        refs = [
            {**f, 'bucket': get_settings().minio_bucket, 'key': object_key(work, f['slot'])}
            for f in receipt['files']
        ]
        work.upload, work.receipt = 'uploading', dict(sha256=receipt['sha256'], files=refs)
        return refs


def read_file(spec):
    return task_files.read_verified_object(*spec)[0]


def verify_file(item):
    read_file((item['bucket'], item['key'], item['size'], item['sha256']))


def stage_file(job, ident, ref, raw):
    if len(raw) != ref['size'] or c.sha(raw) != ref['sha256']:
        ct.reject('CODE_SNAPSHOT')
    with SessionFactory.begin() as db:
        _, _, attempt, work = locked(db, job, ident)
        if (
            attempt.phase != 'sealed'
            or work.upload != 'uploading'
            or ref not in work.receipt['files']
            or work.receipt.get('writing')
            or ref['slot'] in work.receipt.get('written', {})
        ):
            ct.reject('CODE_SNAPSHOT')
        work.receipt = {**work.receipt, 'writing': ref['slot']}
    result = object_storage().put_object(
        ref['bucket'], ref['key'], io.BytesIO(raw), len(raw), content_type=mime(ref['slot'])
    )
    # A cancelled coroutine's thread can still finish the PUT. Record its outcome
    # without requiring a live lease. This never advances the attempt or publishes it.
    with SessionFactory.begin() as db:
        set_memory_scope(db, job['org_id'], job['owner_id'])
        work = db.get(SandboxWork, ident, with_for_update=True)
        if not work or work.receipt.get('writing') != ref['slot'] or ref not in work.receipt['files']:
            ct.reject('CODE_SNAPSHOT')
        written = {**work.receipt.get('written', {}), ref['slot']: result.version_id}
        work.receipt = {**work.receipt, 'writing': None, 'written': written}
    verify_file(ref)


def meets_requirements(run, refs):
    checks = run.request['_code'].get('checks', [])
    if not checks:
        return True
    actual = {item['slot']: item['metrics'] for item in refs}
    return len(checks) == len(actual) == len(refs) and all(
        check['name'] in actual
        and all(key not in check or actual[check['name']].get(key) == check[key] for key in ('rows', 'columns'))
        for check in checks
    )


def checkpoint(job, ident, status, elapsed):
    with SessionFactory.begin() as db:
        run, _, attempt, work = locked(db, job, ident)
        row = db.get(TaskAction, attempt.action_id, with_for_update=True)
        if row.status != 'running' or row.authorization['manifest_sha256'] != c.digest(attempt.manifest):
            ct.reject('CODE_SNAPSHOT')
        stamp = ct.now(db)
        state = copy.deepcopy(run.state)
        info = state['_code']
        info['elapsed_ms'] -= max(0, c.HARD_SECONDS * 1000 - elapsed)
        state.pop('pending_action_id', None)
        if status['phase'] == 'sealed':
            result = c.validate_receipt(attempt.manifest, status['result'])
            if (
                result != attempt.result
                or work.upload != 'uploading'
                or work.receipt['sha256'] != result['sha256']
            ):
                ct.reject('CODE_SNAPSHOT')
            refs = work.receipt['files']
            if work.receipt.get('writing') or set(work.receipt.get('written', {})) != {f['slot'] for f in refs}:
                ct.reject('CODE_SNAPSHOT')
            source_files(db, run, lock=True)
            runs.locked(db, job)
            info['inputs'] = [
                dict(alias=f['slot'], metrics=f['metrics']) for f in result['inputs'] if f['slot'].startswith('f')
            ]
            accepted = row.name != 'run_python' or meets_requirements(run, refs)
            info.update(
                failures=0 if accepted else info['failures'] + 1,
                error=None if accepted else 'CODE_EXPECTATION_MISMATCH',
                error_line=None,
            )
            if row.name == 'run_python':
                info.update(files=refs, snapshot=info['snapshot'] + 1, attempt=str(ident))
                info['bytes'] += sum(x['size'] for x in refs)
            # 'published' records the private checkpoint. Only publish() creates FileAssets.
            attempt.phase = 'published'
            work.kind, work.upload, work.due_at = 'ack', 'verified', stamp
            work.receipt = {**work.receipt, 'retain_until': (stamp + TTL).timestamp()}
            row.status = 'completed' if accepted else 'failed'
            row.result = {
                'snapshot': info['snapshot'],
                'count': len(refs),
                'verified': accepted,
                'code': info['error'],
                'inspected': [{k: f[k] for k in ('slot', 'metrics')} for f in refs],
            }
        else:
            # execute() has already verified the Runner identity. A terminal failure
            # receipt proves cleanup. Do not issue a second Docker cleanup while
            # advancing to the repair turn. Lost or incomplete receipts still stop.
            if (
                status.get('phase') != 'failed'
                or status.get('cleaned') is not True
                or status.get('closed') is not True
                or status.get('result_state') != 'none'
                or status.get('protocol') != 3
                or status.get('ledger_id') != attempt.manifest['ledger_id']
                or status.get('generation') != attempt.generation
                or status.get('manifest_sha256') != c.digest(attempt.manifest)
            ):
                raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '执行失败后的清理状态待核对')
            error = status.get('error')
            if error not in code_loop.REPAIRABLE and error not in ('CODE_INPUT_INVALID', 'SANDBOX_DEADLINE'):
                error = 'SANDBOX_ISOLATION_UNAVAILABLE'
            line = status.get('error_line')
            line = line if type(line) is int and 0 < line <= c.SCRIPT_LIMIT else None
            info.update(failures=info['failures'] + 1, error=error, error_line=line)
            row.status, row.result = 'failed', {'code': error, 'error_line': line}
            attempt.phase = 'failed'
            work.kind, work.due_at = 'done', stamp
            work.closure = {
                'closed': True,
                'cleaned': True,
                'phase': 'failed',
                'manifest_sha256': status['manifest_sha256'],
            }
        row.finished_at = stamp
        run.state = state
        runs.event(
            db,
            run,
            'action_finished',
            dict(
                action_id=str(row.id),
                name=row.name,
                status=row.status,
                execution_ms=elapsed,
                message=(
                    '已通过文件校验'
                    if row.status == 'completed'
                    else '文件名或表格行列数未达到交付要求'
                    if info['error'] == 'CODE_EXPECTATION_MISMATCH'
                    else '程序执行失败，核对错误类型'
                ),
            ),
        )
        return work


async def run_action(job):
    ident, manifest, sources, source = await asyncio.to_thread(prepare, job)

    async def check():
        return await asyncio.to_thread(authorize, job, ident)

    blobs = {}
    for slot, spec in sources.items():
        await check()
        blobs[slot] = await asyncio.to_thread(read_file, spec)
    if source:
        blobs['main.py'] = source
    start = monotonic()
    status, data = await code_client.execute(manifest, blobs, check)
    elapsed = max(1, int((monotonic() - start) * 1000))
    if status['phase'] == 'sealed':
        refs = await asyncio.to_thread(stage, job, ident, status['result'])
        for ref in refs:
            await check()
            await asyncio.to_thread(stage_file, job, ident, ref, data[ref['slot']])
    elif status['phase'] != 'failed' or not status.get('cleaned'):
        raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '等待核对程序退出状态')
    work = await asyncio.to_thread(checkpoint, job, ident, status, elapsed)
    if work.kind == 'ack':
        try:
            await reconcile_work(work)
        except (ModelCallError, OSError):
            pass  # Persistent ACK records are retried in the cleanup lane.
    if status['phase'] == 'failed':
        err = status.get('error')
        if manifest['operation'] == 'inspect':
            ct.reject('CODE_INPUT_INVALID')
        if err not in code_loop.REPAIRABLE:
            raise ModelCallError(
                'SANDBOX_DEADLINE' if err == 'SANDBOX_DEADLINE' else 'SANDBOX_ISOLATION_UNAVAILABLE',
                '执行环境不可用或已超时',
            )


def publish(job, names):
    with SessionFactory.begin() as db:
        run, _, _ = runs.locked(db, job)
        info = run.state['_code']
        candidates = {r['slot']: r for r in info['files']}
        if (
            info.get('error')
            or not names
            or len(set(names)) != len(names)
            or not set(names) <= candidates.keys()
            or ct.unresolved(db, run)
        ):
            ct.reject('CODE_SNAPSHOT')
        refs = [candidates[name] for name in names]
        if not meets_requirements(run, refs):
            ct.reject('CODE_SNAPSHOT')
        ident = UUID(info['attempt'])
    # No database locks held during object-store reads.
    for item in refs:
        verify_file(item)
    with SessionFactory.begin() as db:
        run, task, _ = runs.locked(db, job)
        source_files(db, run, lock=True)
        state = copy.deepcopy(run.state)
        info = state['_code']
        work = db.get(SandboxWork, ident, with_for_update=True)
        runs.locked(db, job)
        if (
            not meets_requirements(run, refs)
            or info.get('attempt') != str(ident)
            or info.get('error')
            or not work
            or work.run_id != run.id
            or work.kind not in ('ack', 'sweep')
            or work.upload != 'verified'
            or ct.now(db).timestamp() >= work.receipt['retain_until']
            or work.receipt['files'] != info['files']
            or any(f not in info['files'] or object_key(work, f['slot']) != f['key'] for f in refs)
        ):
            ct.reject('CODE_SNAPSHOT')
        row = ct.action(db, run, 'propose_delivery', '核验文件并登记本次交付', outputs=names)
        row.status, row.finished_at = 'completed', ct.now(db)
        row.authorization = {
            'effect': 'personal_artifact',
            'decision': 'scoped',
            'approval_id': info['grant']['id'],
        }
        artifacts = []
        for ref in refs:
            item = FileAsset(
                id=uuid4(),
                org_id=run.org_id,
                owner_id=run.owner_id,
                name=ref['slot'],
                bucket=ref['bucket'],
                object_key=ref['key'],
                content_type=mime(ref['slot']),
                size_bytes=ref['size'],
                sha256=ref['sha256'],
                status='ready',
            )
            db.add(item)
            artifacts.append(
                dict(
                    id=str(item.id),
                    name=item.name,
                    status='ready',
                    size_bytes=item.size_bytes,
                    sha256=item.sha256,
                    content_type=item.content_type,
                )
            )
        row.result = {'files': artifacts, 'snapshot': info['snapshot']}
        state.update(artifacts=artifacts, final_file_ids=[f['id'] for f in artifacts])
        for step in state['tasks']:
            step['status'] = 'completed'
        work.receipt = {**work.receipt, 'published_slots': names}
        work.upload = 'published'
        if work.kind == 'sweep':
            work.due_at = ct.now(db)
        db.flush()
        summary = f'已完成 {info["runs"]} 次隔离计算，交付 {len(artifacts)} 个文件。已核对文件格式和完整性，业务口径请结合原件复核。'
        runs.publish_completion(db, run, task, state, summary, '已完成个人文件交付')


def close_work(work, ack):
    with SessionFactory.begin() as db:
        set_memory_scope(db, work.org_id, work.owner_id)
        attempt = db.get(TaskSandboxAttempt, work.id, with_for_update=True)
        row = db.get(SandboxWork, work.id, with_for_update=True)
        if not row or row.kind != work.kind or row.manifest != work.manifest:
            return
        stamp = ct.now(db)
        if ack:
            row.closure = {'acknowledged': True}
            if attempt:
                attempt.result = {**attempt.result, '_acknowledged': True}
            seconds = max(0, row.receipt['retain_until'] - stamp.timestamp()) if row.upload == 'verified' else 0
            row.due_at = stamp + timedelta(seconds=seconds)
        else:
            if attempt and attempt.phase in ct.OPEN:
                attempt.phase = 'stopped'
            row.closure = {'stopped': True, 'cleaned': True}
            row.due_at = stamp + timedelta(minutes=3)
            action = db.get(TaskAction, row.action_id)
            if action and action.result.get('external_outcome') == 'external_outcome_unknown':
                action.result = {**action.result, 'external_outcome': 'closed'}
        row.kind = 'sweep' if row.receipt.get('files') else 'done'
        row.last_error = None


def sweep(work):
    with SessionFactory.begin() as db:
        set_memory_scope(db, work.org_id, work.owner_id)
        record = db.get(SandboxWork, work.id, with_for_update=True)
        if not record or record.kind != 'sweep' or record.manifest != work.manifest:
            return False
        if record.receipt.get('writing'):
            record.upload, record.last_error = 'uncertain', 'UPLOAD_OUTCOME_UNKNOWN'
            record.due_at = ct.now(db) + timedelta(minutes=5)
            return True
        pending = []
        for f in record.receipt['files']:
            if f['slot'] in record.receipt.get('published_slots', []):
                continue
            if (
                object_key(record, f['slot']) != f['key']
                or f['bucket'] != get_settings().minio_bucket
                or db.scalar(select(FileAsset.id).where(FileAsset.object_key == f['key']))
            ):
                ct.reject('CODE_SNAPSHOT')
            pending.append((f, record.receipt.get('written', {}).get(f['slot'])))
        # Once claimed, publication and snapshot reuse must fail even if the deletion is delayed.
        if pending:
            record.upload = 'uncertain'
    removed = False
    for f, version in pending:
        storage = object_storage()
        try:
            stat = storage.stat_object(f['bucket'], f['key'])
            if stat.size != f['size'] or version and stat.version_id != version:
                return False
            verify_file(f)
            storage.remove_object(f['bucket'], f['key'], version_id=stat.version_id)
            removed = True
        except S3Error as e:
            if e.code not in ('NoSuchKey', 'NoSuchObject', 'NotFound'):
                raise
    with SessionFactory.begin() as db:
        set_memory_scope(db, work.org_id, work.owner_id)
        record = db.get(SandboxWork, work.id, with_for_update=True)
        if record and record.kind == 'sweep':
            if removed:
                record.due_at = ct.now(db) + timedelta(seconds=30)
                return True
            record.kind, record.last_error = 'done', None
            record.upload = 'published' if record.receipt.get('published_slots') else 'cleaned'
    return True


async def reconcile_work(work):
    if work.manifest.get('protocol') != 3:
        return False
    if work.kind == 'sweep':
        return await asyncio.to_thread(sweep, work)
    ack = work.kind == 'ack'
    if ack:
        if not await code_client.acknowledge(work.manifest, work.receipt['sha256']):
            return False
    elif work.kind != 'stop' or not await code_client.stop(work.manifest):
        return False
    await asyncio.to_thread(close_work, work, ack)
    return True


async def reconcile(org, owner, ident):
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = runs.own(db, org, owner, ident, True)
        if run.status not in ('failed', 'cancelled') or '_code' not in run.request:
            fail(409, 'CODE_SCOPE', '仅可核查已经停止的编程任务')
        work = list(
            db.scalars(
                select(SandboxWork)
                .where(SandboxWork.run_id == ident, SandboxWork.kind.in_(['watch', 'stop']))
                .with_for_update()
            )
        )
        for row in work:
            row.kind = 'stop'
    for row in work:
        try:
            await reconcile_work(row)
        except ModelCallError:
            fail(409, 'SANDBOX_OUTCOME_UNKNOWN', '等待核对执行环境')
    with SessionFactory.begin() as db:
        set_memory_scope(db, org, owner)
        run = runs.own(db, org, owner, ident, True)
        if ct.unresolved(db, run):
            fail(409, 'SANDBOX_OUTCOME_UNKNOWN', '尚未证实全部尝试已停止')
        return runs.public(db, run)
