"""Offline checks for task authorization, checkpoint lifetime and object handoff."""

import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from minio.error import S3Error

from app.integrations.models import ModelCallError
from app.modules.agents import code_tasks as tasks, code_transfer as transfer
from app.sandbox import code_contract as contract


@pytest.fixture
def case(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    config = NS(
        sandbox_code_emergency_stop=False,
        sandbox_code_accept_new=True,
        sandbox_production=True,
        minio_bucket='synthetic',
    )
    db, storage = Mock(), Mock()
    db.scalar.return_value = None
    monkeypatch.setattr(tasks, 'now', lambda db: now)
    monkeypatch.setattr(tasks, 'get_settings', lambda: config)
    monkeypatch.setattr(transfer, 'get_settings', lambda: config)
    monkeypatch.setattr(transfer, 'SessionFactory', NS(begin=lambda: nullcontext(db)))
    monkeypatch.setattr(transfer, 'set_memory_scope', lambda *args: None)
    monkeypatch.setattr(transfer, 'object_storage', lambda: storage)
    monkeypatch.setattr(transfer.code_client, 'configured', lambda: True)
    monkeypatch.setattr(transfer, 'verify_file', Mock())
    work = NS(
        id=uuid4(),
        org_id=uuid4(),
        owner_id=uuid4(),
        run_id=uuid4(),
        kind='sweep',
        upload='verified',
        manifest={'protocol': 3, 'outputs': ['one.csv', 'two.txt']},
    )
    files = [
        dict(
            slot=slot,
            key=transfer.object_key(work, slot),
            bucket=config.minio_bucket,
            size=3,
            sha256=contract.sha(b'abc'),
        )
        for slot in work.manifest['outputs']
    ]
    work.receipt = dict(files=files, retain_until=now.timestamp() + 60)
    db.get.return_value = work
    info = dict(
        files=files,
        attempt=str(work.id),
        versions=[],
        elapsed_ms=0,
        failures=0,
        runs=1,
        snapshot=1,
        grant=dict(mode='task', id=str(uuid4()), scope='approved', expires=now.timestamp() + 60),
    )
    run = NS(
        id=work.run_id,
        org_id=work.org_id,
        owner_id=work.owner_id,
        status='failed',
        request={'_code': {'mode': 'requested'}},
        state={'_code': info, 'tasks': []},
        rounds=2,
        last_error_code='TASK_WORKER_LOST',
    )
    job = dict(org_id=work.org_id, owner_id=work.owner_id)
    monkeypatch.setattr(transfer.runs, 'locked', Mock(return_value=(run, NS(), tasks.PERMISSIONS)))
    monkeypatch.setattr(transfer.runs, 'publish_completion', Mock())
    monkeypatch.setattr(transfer, 'source_files', Mock())
    return NS(db=db, config=config, work=work, storage=storage, run=run, info=info, files=files, job=job, now=now)


@pytest.mark.parametrize('cause', ['emergency', 'missing_role', 'missing_write', 'ordinary_db'])
def test_policy_fails_closed_before_model_lookup(case, cause):
    permissions = set(tasks.PERMISSIONS)
    if cause == 'emergency':
        case.config.sandbox_code_emergency_stop = True
    elif cause == 'ordinary_db':
        case.config.sandbox_production = False
        case.config.environment = 'test'
        case.config.database_url = 'postgresql:///ordinary'
    else:
        permissions.remove('files:write' if cause == 'missing_write' else 'execution:sandbox_code')
    with pytest.raises(ModelCallError) as exc:
        tasks.policy_for(case.db, case.run.org_id, permissions)
    assert exc.value.code == 'CODE_SCOPE'
    case.db.get.assert_not_called()


@pytest.mark.parametrize('cause', ['expired', 'scope_changed', 'missing_grant'])
def test_current_authorization_required(case, monkeypatch, cause):
    monkeypatch.setattr(tasks, 'scope', lambda *args: 'new' if cause == 'scope_changed' else 'approved')
    if cause == 'expired':
        case.info['grant']['expires'] = case.now.timestamp()
    if cause == 'missing_grant':
        case.info.pop('grant')
    with pytest.raises(ModelCallError) as exc:
        tasks.require_active(case.db, case.run, tasks.PERMISSIONS)
    assert exc.value.code == ('CODE_EXPIRED' if cause == 'expired' else 'CODE_SCOPE')


@pytest.mark.parametrize('cause', ['expired', 'mismatch', 'owner', 'org', 'run', 'uncertain', 'stopped'])
def test_snapshot_rejected_before_model_projection(case, cause):
    tasks.check_snapshot(case.db, case.run)
    if cause == 'expired':
        case.work.receipt['retain_until'] = case.now.timestamp()
    elif cause == 'mismatch':
        case.work.receipt['files'] = case.files[:1]
    elif cause == 'uncertain':
        case.work.upload = 'uncertain'
    elif cause == 'stopped':
        case.work.kind = 'stop'
    else:
        setattr(case.work, cause + '_id', uuid4())
    with pytest.raises(ModelCallError) as exc:
        tasks.model_snapshot(case.db, case.run)
    assert exc.value.code == 'CODE_SNAPSHOT'


@pytest.mark.parametrize(
    'checks',
    [
        [{'name': '../one.csv'}],
        [{'name': 'one.csv', 'rows': -1}],
        [{'name': 'one.csv', 'rows': True}],
        [{'name': 'chart.png', 'columns': 1}],
        [{'name': 'one.csv'}, {'name': 'One.csv'}],
        [{'name': 'x.md', 'source': 'secret'}],
        [{'name': 'bad.py'}],
    ],
)
def test_request_rejects_invalid_checks(checks):
    from app.modules.agents.loop_contracts import TaskCreate

    with pytest.raises(ValueError):
        TaskCreate(content='review', client_request_id=uuid4(), code_mode='requested', code_checks=checks)


def test_required_structure_checked_before_publication(case):
    case.run.request['_code']['checks'] = [dict(name='one.csv', rows=1, columns=1), dict(name='two.txt')]
    case.files[0]['metrics'] = {'rows': 0, 'columns': 1}
    case.files[1]['metrics'] = {'characters': 3}
    assert not transfer.meets_requirements(case.run, case.files)
    with pytest.raises(ModelCallError):
        transfer.publish(case.job, ['one.csv', 'two.txt'])
    case.db.add.assert_not_called()
    case.files[0]['metrics']['rows'] = 1
    assert transfer.meets_requirements(case.run, case.files[::-1])
    assert not transfer.meets_requirements(case.run, case.files[:1])


def test_worker_readiness_is_pinned_and_separate_from_cleanup(case, monkeypatch):
    from app.integrations.cache import cache
    from app.modules.agents import code_client
    from redis.exceptions import RedisError

    config = NS(
        sandbox_production=True,
        sandbox_code_image='img',
        sandbox_code_ledger_id='a',
        sandbox_code_url='https://code.invalid',
        sandbox_code_model_urls=['https://model.invalid'],
        sandbox_code_accept_new=True,
        sandbox_code_emergency_stop=False,
    )
    monkeypatch.setattr(code_client, 'get_settings', lambda: config)
    key = code_client.worker_key(config)
    monkeypatch.setattr(cache, 'get', lambda k: 'ready' if k == key else None)
    assert code_client.accepting()
    config.sandbox_code_ledger_id = 'b'
    assert not code_client.accepting()
    config.sandbox_code_ledger_id = 'a'
    config.sandbox_code_emergency_stop = True
    assert not code_client.accepting()
    config.sandbox_code_emergency_stop = False
    monkeypatch.setattr(cache, 'get', Mock(side_effect=RedisError()))
    assert not code_client.accepting()


def test_retry_reserves_full_attempt_and_final_round(case):
    case.info.update(files=[], elapsed_ms=tasks.code_loop.MAX_COMPUTE_MS - 1000 * contract.HARD_SECONDS)
    assert tasks.can_resume(case.run)
    case.info['elapsed_ms'] += 1
    assert not tasks.can_resume(case.run)
    case.run.rounds = 31
    case.info.update(files=case.files, runs=tasks.LIMITS['max_runs'])
    assert tasks.can_resume(case.run)  # a verified batch can still be delivered
    case.run.rounds = 32
    assert not tasks.can_resume(case.run)


@pytest.mark.parametrize('error', ['SANDBOX_DEADLINE', 'SANDBOX_ISOLATION_UNAVAILABLE', 'SANDBOX_OUTCOME_UNKNOWN'])
def test_nonrepairable_result_never_retried(case, error):
    case.info['error'] = error
    assert not tasks.can_resume(case.run)


@pytest.mark.parametrize('open_attempt', [True, False])
def test_pending_stop_alone_blocks_retry(case, open_attempt):
    case.db.scalar.side_effect = [uuid4()] if open_attempt else [None, uuid4()]
    public = dict(can_retry=True, retry_mode='retry')
    tasks.public_status(case.db, case.run, public)
    assert public['code']['unknown'] and public['sandbox_reconcile']
    assert not public['can_retry'] and public['retry_mode'] is None


@pytest.mark.parametrize(
    'fault', [None, 'closed', 'cleaned', 'generation', 'ledger_id', 'manifest_sha256', 'result_state']
)
def test_failed_run_needs_matching_terminal_proof(case, monkeypatch, fault):
    work = case.work
    work.kind = 'watch'
    work.manifest['ledger_id'] = str(uuid4())
    digest = contract.digest(work.manifest)
    action = NS(id=uuid4(), name='run_python', status='running', authorization={'manifest_sha256': digest})
    attempt = NS(action_id=action.id, manifest=work.manifest, generation=1, phase='running')
    case.db.get.return_value = action
    case.info['elapsed_ms'] = 60_000
    monkeypatch.setattr(transfer, 'locked', lambda *args: (case.run, None, attempt, work))
    monkeypatch.setattr(transfer.runs, 'event', Mock())
    receipt = dict(
        protocol=3,
        phase='failed',
        closed=True,
        cleaned=True,
        result_state='none',
        generation=1,
        ledger_id=work.manifest['ledger_id'],
        manifest_sha256=digest,
        error='CODE_KEY_ERROR',
        error_line=2,
    )
    if fault:
        receipt.pop(fault)
        with pytest.raises(ModelCallError) as exc:
            transfer.checkpoint(case.job, work.id, receipt, 1400)
        assert exc.value.code == 'SANDBOX_OUTCOME_UNKNOWN' and work.kind == 'watch'
        return
    transfer.checkpoint(case.job, work.id, receipt, 1400)
    assert work.kind == 'done' and attempt.phase == 'failed' and work.closure['cleaned']
    state = case.run.state['_code']
    assert state['error'] == 'CODE_KEY_ERROR' and state['elapsed_ms'] == 1400 and state['failures'] == 1


def test_unconfirmed_stop_keeps_pending_work(case, monkeypatch):
    case.work.kind = 'stop'
    monkeypatch.setattr(transfer.code_client, 'stop', AsyncMock(return_value=None))
    assert not asyncio.run(transfer.reconcile_work(case.work))
    assert case.work.kind == 'stop'
    case.db.get.assert_not_called()


def test_sweep_protects_published_file_and_rechecks_private_slot(case):
    first, second = case.files
    case.work.upload = 'published'
    case.work.receipt.update(published_slots=[first['slot']], written={second['slot']: 'v1'})
    case.storage.stat_object.side_effect = [
        NS(size=3, version_id='v1'),
        S3Error(response=None, code='NoSuchKey', message='', resource='', request_id='', host_id=''),
    ]
    assert transfer.sweep(case.work)
    assert case.work.kind == 'sweep'
    transfer.verify_file.assert_called_once_with(second)
    case.storage.remove_object.assert_called_once_with(second['bucket'], second['key'], version_id='v1')
    assert transfer.sweep(case.work)
    assert case.work.kind == 'done' and case.work.upload == 'published'
    assert all(call.args[1] == second['key'] for call in case.storage.stat_object.call_args_list)


def test_sweep_refuses_replaced_object(case):
    case.work.receipt['written'] = {'one.csv': 'v1'}
    case.storage.stat_object.return_value = NS(size=3, version_id='v2')
    assert not transfer.sweep(case.work)
    assert case.work.kind == 'sweep'
    case.storage.remove_object.assert_not_called()


def test_late_put_after_cancellation_records_version_without_publication(case, monkeypatch):
    work = case.work
    work.kind, work.upload = 'watch', 'uploading'
    monkeypatch.setattr(transfer, 'locked', lambda *args: (case.run, None, NS(phase='sealed'), work))

    def finish_after_stop(*args, **kwargs):
        assert work.receipt['writing'] == 'one.csv'
        work.kind = 'sweep'
        assert transfer.sweep(work)
        assert work.kind == 'sweep' and work.upload == 'uncertain'
        assert work.due_at >= case.now + timedelta(minutes=1)
        case.storage.remove_object.assert_not_called()
        return NS(version_id='late')

    case.storage.put_object.side_effect = finish_after_stop
    transfer.stage_file(case.job, work.id, case.files[0], b'abc')
    assert work.receipt['written'] == {'one.csv': 'late'} and not work.receipt['writing']
    assert work.kind == 'sweep' and work.upload == 'uncertain'
    case.db.add.assert_not_called()


@pytest.mark.parametrize('cause', ['second_file', 'revoked_after_lock', 'unknown'])
def test_publication_failure_creates_no_file_references(case, cause):
    if cause == 'second_file':
        transfer.verify_file.side_effect = [None, ModelCallError('CODE_SNAPSHOT', 'bad digest')]
    elif cause == 'revoked_after_lock':
        locked = transfer.runs.locked
        locked.side_effect = [
            locked.return_value,
            locked.return_value,
            ModelCallError('TASK_ACCESS_REVOKED', 'revoked'),
        ]
    else:
        case.db.scalar.return_value = uuid4()
    with pytest.raises(ModelCallError) as exc:
        transfer.publish(case.job, ['one.csv', 'two.txt'])
    assert exc.value.code == ('TASK_ACCESS_REVOKED' if cause == 'revoked_after_lock' else 'CODE_SNAPSHOT')
    if cause == 'unknown':
        transfer.verify_file.assert_not_called()
    case.db.add.assert_not_called()
    transfer.runs.publish_completion.assert_not_called()
    assert 'published_slots' not in case.work.receipt and case.work.upload == 'verified'
