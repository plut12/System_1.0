"""CSV pilot through the real API, Worker, Runner, Docker and object store."""
import asyncio
import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from time import monotonic, sleep, time
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from minio.error import S3Error
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.connectors import ConnectorJob
from app.models.entities import FileAsset, Membership, RolePermission
from app.models.tasks import SandboxWork, TaskRun, TaskSandboxAttempt
from app.modules.agents import sandbox_execution
from app.sandbox import contract as c
from app.sandbox.runner import Engine, create_app
from tests.test_autonomous_tasks import get, respond, setup, work
from tests.test_expert_releases import ok
from tests.test_project_workspace_execution import add, move, space

INPUT = 'A,B,C\n1,2,=UNTRUSTED()\n3,,word\n'
OUTPUT = b'column,rows,missing,numeric,min,max,mean\n1,2,0,2,1,3,2\n2,2,1,1,2,2,2\n3,2,0,0,,,\n'


@pytest.fixture(autouse=True)
def remove_isolated_work_intents(request):
    if 'environment' not in request.fixturenames:
        yield
        return
    env = request.getfixturevalue('environment')
    engine = request.getfixturevalue('owner_engine')
    try:
        yield
    finally:
        # These rows intentionally outlive their TaskRun. Remove only records of this test's disposable tenants.
        with Session(engine) as db, db.begin():
            db.execute(delete(SandboxWork).where(SandboxWork.org_id.in_(env.org_ids)))


@pytest.fixture
def sandbox_runner(monkeypatch, tmp_path):
    image = os.getenv('HAIGONG_TEST_SANDBOX_IMAGE')
    if not image:
        pytest.skip('set HAIGONG_TEST_SANDBOX_IMAGE to a local pinned Python image ID')
    token = uuid4().hex + uuid4().hex
    engine = Engine(tmp_path / 'runner', image)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(engine, token), log_level='error'))
        thread = Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        deadline = monotonic() + 30
        while not server.started and thread.is_alive() and monotonic() < deadline:
            sleep(.025)
        assert server.started
        settings = get_settings()
        monkeypatch.setattr(settings, 'sandbox_runner_url', f'http://127.0.0.1:{port}')
        monkeypatch.setattr(settings, 'sandbox_runner_token', token)
        monkeypatch.setattr(settings, 'sandbox_runner_image', image)
        monkeypatch.setattr(settings, 'sandbox_allow_projects', True)
        monkeypatch.setattr(settings, 'sandbox_allow_devices', True)
        try:
            yield engine
        finally:
            server.should_exit = True
            thread.join(25)
            assert not thread.is_alive()


def enable(admin, owner_engine, environment):
    path = '/api/v1/conversations/execution-policy'
    version = ok(admin.get(path))['revision']
    ok(admin.patch(path, json={'expected_revision': version, 'policy': {'allow_sandbox_compute': True}}))
    member = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        db.add(RolePermission(org_id=member.org_id, role_id=member.role_id, permission_code='execution:sandbox_run'))
        db.get(Membership, member.member_id).authz_version += 1


def submit(member, conv, files, source=None):
    selection = {'kind': 'tool', 'key': c.TOOL}
    if source:
        selection['source'] = source
    return member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': '计算统计摘要',
        'client_request_id': str(uuid4()), 'attachment_ids': files, 'selection': selection})


def approve(member, pending):
    return respond(member, pending, 'allow_once',
                   confirmation_digest=pending['state']['pending']['confirmation_digest'])


def prepared_project(environment, owner_engine):
    admin, member, _, conv = setup(environment)
    enable(admin, owner_engine, environment)
    project = space(member, 'CSV 并发回归')
    ok(move(member, conv, project, 0))
    _, entry = add(member, project, '样本.csv', INPUT)
    created = ok(submit(member, conv, [], {'kind': 'workspace_entry', 'entry_id': entry}), 201)
    work(owner_engine)
    pending = get(member, created['id'])
    assert pending['status'] == 'waiting_tool'
    return member, project, entry, pending


def object_exists(storage, bucket, key):
    try:
        storage.stat_object(bucket, key)
        return True
    except S3Error as error:
        if error.code not in {'NoSuchKey', 'NoSuchObject', 'NotFound'}:
            raise
        return False


def drive_cleanup(engine, run_id, storage, bucket, key):
    for _ in range(5):
        with Session(engine) as db, db.begin():
            db.execute(update(SandboxWork).where(SandboxWork.run_id == run_id, SandboxWork.kind != 'done')
                       .values(due_at=datetime.now(UTC)-timedelta(seconds=1)))
            # The real dispatcher selects across tenants. Exercise it only when all eligible work is this fixture's.
            assert db.scalar(select(SandboxWork.id).where(SandboxWork.run_id != run_id,
                             SandboxWork.kind != 'done', SandboxWork.due_at <= func.clock_timestamp()).limit(1)) is None
        asyncio.run(sandbox_execution.clean_attempts(engine))
        if not object_exists(storage, bucket, key):
            with Session(engine) as db:
                intent = db.scalars(select(SandboxWork).where(SandboxWork.run_id == run_id)).one()
                if intent.kind == 'done' and intent.upload == 'cleaned':
                    return
    pytest.fail('合成 CSV 的对象回收及其持久清理记录未完成')


def test_drain_rejects_new_approval_but_allows_denial(environment, owner_engine, sandbox_runner, monkeypatch):
    member, _, _, pending = prepared_project(environment, owner_engine)
    monkeypatch.setattr(get_settings(), 'sandbox_accept_new', False)
    endpoint = f"/api/v1/task-runs/{pending['id']}/respond"
    decision = {'revision': pending['revision'], 'decision': 'allow_once',
                'confirmation_digest': pending['state']['pending']['confirmation_digest']}
    assert member.post(endpoint, json=decision).status_code == 409
    assert get(member, pending['id'])['status'] == 'waiting_tool'
    assert member.post(endpoint, json={'revision': pending['revision'], 'decision': 'deny'}).is_success
    with Session(owner_engine) as db:
        assert db.scalar(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.run_id == UUID(pending['id']))) is None


def test_expired_csv_approval_returns_to_confirmation(environment, owner_engine, sandbox_runner):
    member, _, _, pending = prepared_project(environment, owner_engine)
    approve(member, pending)
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, UUID(pending['id']), with_for_update=True)
        state = deepcopy(run.state)
        grant, = state['_permission_grants']
        grant['expires_at'] = (datetime.now(UTC)-timedelta(seconds=10)).isoformat()
        run.state = state
    work(owner_engine)
    renewed = get(member, pending['id'])
    assert renewed['status'] == 'waiting_tool' and renewed['revision'] > pending['revision']
    with Session(owner_engine) as db:
        assert db.scalar(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.run_id == UUID(pending['id']))) is None
    approve(member, renewed)
    work(owner_engine)
    assert get(member, pending['id'])['status'] == 'completed'


def test_csv_confirmation_binds_current_policy_and_requires_digest(environment, owner_engine, sandbox_runner):
    member, _, _, pending = prepared_project(environment, owner_engine)
    ident = pending['id']
    admin = environment.client('one_admin')
    decision = {'revision': pending['revision'], 'decision': 'allow_once'}
    endpoint = f'/api/v1/task-runs/{ident}/respond'
    missing = member.post(endpoint, json=decision)
    assert missing.status_code in {409, 422}, missing.text
    pending = get(member, ident)
    decision['revision'] = pending['revision']
    policy_path = '/api/v1/conversations/execution-policy'
    old_policy = ok(admin.get(policy_path))
    allowed = dict(old_policy['policy'], allow_sandbox_compute=True, restricted_external='deny')
    ok(admin.patch(policy_path, json={'expected_revision': old_policy['revision'], 'policy': allowed}))
    stale = member.post(endpoint, json={**decision, 'confirmation_digest': pending['state']['pending']['confirmation_digest']})
    assert stale.status_code == 409 and stale.json()['error']['code'] == 'SANDBOX_CONFIRMATION_CHANGED'
    current = get(member, ident)
    assert current['status'] == 'waiting_tool'
    assert current['state']['pending']['confirmation_digest'] != pending['state']['pending']['confirmation_digest']
    with Session(owner_engine) as db:
        assert db.scalar(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.run_id == UUID(ident))) is None
    approve(member, current)
    work(owner_engine)
    assert get(member, ident)['status'] == 'completed'


def test_project_source_closed_by_server_rollout_gate(environment, owner_engine, monkeypatch, sandbox_runner):
    admin, member, _, conv = setup(environment)
    enable(admin, owner_engine, environment)
    project = space(member, '仅个人附件试点档')
    ok(move(member, conv, project, 0))
    _, entry = add(member, project, '未开放的项目来源.csv', INPUT)
    monkeypatch.setattr(get_settings(), 'sandbox_allow_projects', False)
    blocked = submit(member, conv, [], {'kind': 'workspace_entry', 'entry_id': entry})
    assert blocked.status_code in {403, 409, 422}, blocked.text
    with Session(owner_engine) as db:
        assert db.scalar(select(TaskRun.id).where(TaskRun.conversation_id == UUID(conv))) is None
        assert db.scalar(select(TaskSandboxAttempt.id).where(TaskSandboxAttempt.org_id == environment.org_ids[0])) is None


@pytest.mark.parametrize('remove_first', [True, False], ids=['remove-before-publish', 'publish-before-remove'])
def test_csv_project_source_removal_order(environment, owner_engine, monkeypatch, sandbox_runner, remove_first):
    member, project, entry, pending = prepared_project(environment, owner_engine)
    approve(member, pending)
    run_id, action_id = UUID(pending['id']), UUID(pending['state']['pending']['action_id'])
    entered, proceed = Event(), Event()
    original = sandbox_execution.publish

    def paused_publish(db, run, row, job, result):
        if run.id == run_id:
            entered.set()
            assert proceed.wait(30), '未释放测试发布屏障'
        return original(db, run, row, job, result)

    monkeypatch.setattr(sandbox_execution, 'publish', paused_publish)
    storage, bucket = object_storage(), get_settings().minio_bucket
    key = None
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            running = executor.submit(work, owner_engine)
            try:
                assert entered.wait(60), '未到达真实数据库发布前的同步点'
                with Session(owner_engine) as db:
                    attempt = db.scalars(select(TaskSandboxAttempt).where(TaskSandboxAttempt.run_id == run_id)).one()
                    key = sandbox_execution.object_key(attempt)
                assert object_exists(storage, bucket, key)
                if remove_first:
                    assert ok(member.delete(f'/api/v1/workspaces/{project}/entries/{entry}'))['ok']
            finally:
                proceed.set()
            running.result(timeout=40)
        if not remove_first:
            assert ok(member.delete(f'/api/v1/workspaces/{project}/entries/{entry}'))['ok']
        final = get(member, str(run_id))
        outputs = ok(member.get(f'/api/v1/workspaces/{project}/entries', params={'artifacts': True}))['items']
        if remove_first:
            assert final['status'] == 'failed' and not outputs and not final['state'].get('final_file_ids')
            with Session(owner_engine) as db:
                assert db.get(FileAsset, action_id) is None
                assert db.scalar(select(ConnectorJob.id).where(ConnectorJob.file_id == action_id)) is None
            drive_cleanup(owner_engine, run_id, storage, bucket, key)
        else:
            assert final['status'] == 'completed' and [item['file_id'] for item in outputs] == [str(action_id)]
            assert member.get(f'/api/v1/files/{action_id}/download').content == OUTPUT
    finally:
        if key is not None:
            with Session(owner_engine) as db:
                published = db.get(FileAsset, action_id) is not None
            if not published and object_exists(storage, bucket, key):
                storage.remove_object(bucket, key)


def test_late_csv_upload_after_cancel_is_reclaimed(environment, owner_engine, monkeypatch, sandbox_runner):
    member, _, _, pending = prepared_project(environment, owner_engine)
    approve(member, pending)
    run_id, action_id = UUID(pending['id']), UUID(pending['state']['pending']['action_id'])
    storage = object_storage()
    original = storage.put_object
    entered, proceed, uploaded = Event(), Event(), Event()
    target = []

    def slow_put(bucket, key, *args, **kwargs):
        if f'/{run_id}/{action_id}/sandbox-' not in key:
            return original(bucket, key, *args, **kwargs)
        target.append((bucket, key))
        entered.set()
        assert proceed.wait(40), '未释放测试对象上传屏障'
        result = original(bucket, key, *args, **kwargs)
        uploaded.set()
        return result

    monkeypatch.setattr(storage, 'put_object', slow_put)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            running = executor.submit(work, owner_engine)
            try:
                assert entered.wait(60), '未到达真实对象上传前的同步点'
                assert ok(member.post(f'/api/v1/task-runs/{run_id}/cancel'))['status'] == 'cancelled'
                with Session(owner_engine) as db:
                    intent = db.scalars(select(SandboxWork).where(SandboxWork.run_id == run_id)).one()
                    assert intent.kind == 'stop' and intent.upload in {'uploading', 'uncertain'}
                    assert db.get(FileAsset, action_id) is None
            finally:
                proceed.set()
            running.result(timeout=50)
        assert uploaded.is_set() and len(target) == 1
        bucket, key = target[0]
        drive_cleanup(owner_engine, run_id, storage, bucket, key)
        assert get(member, str(run_id))['status'] == 'cancelled'
        with Session(owner_engine) as db:
            assert db.get(FileAsset, action_id) is None
    finally:
        for bucket, key in target:
            if object_exists(storage, bucket, key):
                storage.remove_object(bucket, key)


@pytest.mark.parametrize('scenario', ['attachment', 'project', 'deny', 'revoked', 'unknown_then_retry'])
def test_csv_task_publication_and_reconciliation(environment, owner_engine, monkeypatch, sandbox_runner, scenario):
    admin, member, _, conv = setup(environment)
    enable(admin, owner_engine, environment)
    project = space(member, '受限 CSV 试点')
    ok(move(member, conv, project, 0))
    file, entry = add(member, project, '读数.csv', INPUT)
    if scenario == 'project':
        run = ok(submit(member, conv, [], {'kind': 'workspace_entry', 'entry_id': entry}), 201)
    else:
        run = ok(submit(member, conv, [file]), 201)
    ident = run['id']
    work(owner_engine)
    pending = get(member, ident)
    assert pending['status'] == 'waiting_tool', pending
    assert pending['state']['pending']['allowed_decisions'] == ['allow_once', 'deny']
    rejected = member.post(f'/api/v1/task-runs/{ident}/respond', json={'revision': pending['revision'], 'decision': 'allow_run'})
    assert rejected.status_code == 422
    if scenario == 'revoked':
        path = '/api/v1/conversations/execution-policy'
        current = ok(admin.get(path))
        ok(admin.patch(path, json={'expected_revision': current['revision'], 'policy': {'allow_sandbox_compute': False}}))
        denied = member.post(f'/api/v1/task-runs/{ident}/respond', json={'revision': pending['revision'], 'decision': 'allow_once',
            'confirmation_digest': pending['state']['pending']['confirmation_digest']})
        assert denied.status_code == 403 and denied.json()['error']['code'] == 'EXECUTION_POLICY_DENIED'
        with Session(owner_engine) as db:
            assert db.scalar(select(TaskSandboxAttempt).where(TaskSandboxAttempt.run_id == UUID(ident))) is None
        return
    if scenario == 'deny':
        respond(member, pending, 'deny')
        work(owner_engine)
        assert get(member, ident)['last_error_code'] == 'CAPABILITY_DENIED'
        with Session(owner_engine) as db:
            assert db.scalar(select(TaskSandboxAttempt).where(TaskSandboxAttempt.run_id == UUID(ident))) is None
        return

    approve(member, pending)
    if scenario == 'unknown_then_retry':
        actual = sandbox_execution.response

        async def drop_after_start(http, method, path, **kwargs):
            if path.endswith('/start'):
                await actual(http, method, path, **kwargs)
            if path.endswith(('/start', '/cancel')):
                raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '失联')
            return await actual(http, method, path, **kwargs)

        with monkeypatch.context() as failure:
            failure.setattr(sandbox_execution, 'response', drop_after_start)
            work(owner_engine)
        failed = get(member, ident)
        assert failed['sandbox_reconcile'] and not failed['can_retry'], failed
        assert member.post(f'/api/v1/task-runs/{ident}/retry').json()['error']['code'] == 'SANDBOX_OUTCOME_UNKNOWN'
        ok(member.post(f'/api/v1/task-runs/{ident}/sandbox/reconcile'))
        ok(member.post(f'/api/v1/task-runs/{ident}/retry'))
        work(owner_engine)
        again = get(member, ident)
        assert again['status'] == 'waiting_tool', again
        approve(member, again)
    work(owner_engine)
    complete = get(member, ident)
    assert complete['status'] == 'completed', (complete['last_error_code'], complete['events'][-5:])
    assert [action['name'] for action in complete['actions']] == [c.TOOL]
    result = complete['actions'][0]['result']['sandbox']
    assert result['input_sha256'] == c.sha(INPUT.encode()) and result['result_sha256'] == c.sha(OUTPUT)
    assert result['generation'] == (2 if scenario == 'unknown_then_retry' else 1)
    final, = complete['state']['final_file_ids']
    entries = ok(member.get(f'/api/v1/workspaces/{project}/entries', params={'artifacts': True}))['items']
    assert [entry['file_id'] for entry in entries] == [final]
    assert member.get(f'/api/v1/files/{final}/download').content == OUTPUT
    assert sandbox_runner.status(result['attempt_id'])['phase'] == 'acknowledged'


def test_runner_isolates_parallel_requests_and_idempotent_retry(sandbox_runner):
    async def test():
        async with sandbox_execution.client() as client:
            async with httpx.AsyncClient(trust_env=False) as unauthenticated:
                bad = await unauthenticated.get(get_settings().sandbox_runner_url + '/health')
                assert bad.status_code == 401
            health = (await client.get('/health')).json()
            assert health['protocol'] == 2 and health['ledger_id'] == sandbox_runner.ledger_id

            async def compute(raw):
                ident = str(uuid4())
                path = '/attempts/' + ident
                manifest = {key: str(uuid4()) for key in ('org_id', 'owner_id', 'run_id', 'action_id')}
                manifest.update(generation=1, image=sandbox_runner.image, profile=c.digest(c.PROFILE), input_size=len(raw),
                                input_sha256=c.sha(raw), arguments_sha256=c.sha(b'a'), authorization_sha256=c.sha(b'b'),
                                delivery_sha256=c.sha(b'c'), protocol=2, ledger_id=health['ledger_id'],
                                create_before=int(time())+55, approval_id=str(uuid4()))
                def permit(seq):
                    return {'ledger_id': health['ledger_id'], 'manifest_sha256': c.digest(manifest),
                            'generation': 1, 'seq': seq, 'not_after': time()+9}
                assert (await client.put(path, json=manifest)).status_code == 200
                assert (await client.put(path, json={**manifest, 'generation': 2})).status_code == 409
                assert (await client.put(path + '/input', content=raw)).status_code == 200
                assert (await client.post(path + '/start')).status_code == 422
                first = permit(1)
                for _ in range(2):
                    assert (await client.post(path + '/start', json=first)).status_code == 200
                for seq in range(2, 67):
                    result = (await client.post(path + '/renew', json=permit(seq))).json()
                    if result['phase'] != 'running':
                        break
                    await asyncio.sleep(.5)
                assert result['phase'] == 'sealed' and result['cleaned'] and result['profile_verified'], result
                artifact = await client.get(path + '/result')
                headers = {'X-Result-SHA256': c.sha(artifact.content), 'X-Ledger-Id': health['ledger_id'],
                           'X-Manifest-SHA256': c.digest(manifest)}
                for _ in range(2):
                    assert (await client.post(path + '/ack', headers=headers)).status_code == 200
                assert (await client.get(path + '/result')).status_code == 409
                return artifact.content

            first, second = await asyncio.gather(compute(INPUT.encode()), compute(b'A\n8\n12\n'))
            assert first == OUTPUT
            assert second.endswith(b'1,2,0,2,8,12,10\n')
    asyncio.run(test())


def test_runner_restart_cleans_unfinished_attempt_volume(sandbox_runner):
    runner = sandbox_runner
    ident = str(uuid4())
    volume, _, _ = runner.names(ident)
    runner.docker('volume', 'create', '--label', 'io.haigong.sandbox.attempt=' + ident, volume)
    with runner.connection() as db:
        db.execute('INSERT INTO attempts (id, manifest, phase, deadline) VALUES (?,?,?,?)',
                   (ident, json.dumps({}), 'running', 9999999999))
    rebooted = Engine(runner.root, runner.image)
    try:
        rebooted.initialize()
        recovered = rebooted.status(ident)
        assert recovered['phase'] == 'stopped' and recovered['cleaned']
        assert rebooted.docker('volume', 'inspect', volume, check=False).returncode != 0
    finally:
        rebooted.cleanup(ident)
        rebooted.pool.shutdown()
