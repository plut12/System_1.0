"""Check Worker/Runner v2 boundaries against a disposable organization and the real services."""
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset, Membership
from app.models.tasks import TaskSandboxAttempt, SandboxWork
from app.modules.agents import sandbox_execution as sandbox
from app.sandbox import contract
from app.services import task_runs, conversation_memory
from tests.test_sandbox_csv import (INPUT, OUTPUT, approve, enable, get, ok, prepared_project,
                                    remove_isolated_work_intents, sandbox_runner, setup, submit, work)  # noqa: F401


def dispatch_one(engine, ident):
    with Session(engine) as db, db.begin():
        row = db.get(SandboxWork, ident)
        row.due_at = datetime.now(UTC) - timedelta(seconds=1)
        assert not db.scalar(select(SandboxWork.id).where(SandboxWork.id != ident,
            SandboxWork.kind != 'done', SandboxWork.due_at <= datetime.now(UTC)).limit(1))
    asyncio.run(sandbox.clean_attempts(engine))


def test_cleanup_table_owner_scope_and_dispatcher_projection(environment, owner_engine):
    owner = environment.accounts['one_member']
    ident = uuid4()
    with SessionFactory.begin() as db:
        set_memory_scope(db, owner.org_id, owner.member_id)
        db.add(SandboxWork(id=ident, org_id=owner.org_id, owner_id=owner.member_id, run_id=uuid4(),
                           action_id=uuid4(), kind='stop', manifest={}, due_at=datetime.now(UTC)-timedelta(minutes=1)))
    for account in ['one_member', 'one_admin', 'two_member']:
        subject = environment.accounts[account]
        with SessionFactory.begin() as db:
            set_memory_scope(db, subject.org_id, subject.member_id)
            assert (db.get(SandboxWork, ident) is not None) == (account == 'one_member')
    url = get_settings().agent_worker_database_url
    if not url:
        pytest.skip('dispatcher connection not configured')
    dispatcher = create_engine(url, hide_parameters=True)
    try:
        with dispatcher.connect() as conn, owner_engine.connect() as owner_conn:
            assert conn.scalar(text('select current_database()')) == owner_conn.scalar(text('select current_database()'))
            for column in ('manifest', 'receipt', 'closure'):
                assert not conn.scalar(text("select has_column_privilege('task_sandbox_work', :col, 'SELECT')"),
                                       {'col': column})
        assert (ident, owner.org_id, owner.member_id) in sandbox.due(dispatcher)
    finally:
        dispatcher.dispose()


def test_legacy_personal_attachment_no_model_or_history(environment, owner_engine, sandbox_runner, monkeypatch):
    admin, member, _, conv = setup(environment)
    enable(admin, owner_engine, environment)
    monkeypatch.setattr(get_settings(), 'sandbox_allow_projects', False)
    file = ok(member.post('/api/v1/files', files={'file': ('old.csv', INPUT.encode(), 'text/csv')}), 201)
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(file['id'])).sha256 = None

    def unexpected(*args, **kwargs):
        pytest.fail('fixed CSV action must not load model credentials or planning history')

    monkeypatch.setattr(conversation_memory, 'planning_history', unexpected)
    monkeypatch.setattr(task_runs, 'decrypt_api_key', unexpected)
    run = ok(submit(member, conv, [file['id']]), 201)
    work(owner_engine)
    pending = get(member, run['id'])
    args = pending['state']['pending']['arguments']
    assert args['sha256'] == contract.sha(INPUT.encode())
    assert args['delivery_mode'] == 'server_only'
    assert args['source_kind'] == 'attachment'
    approve(member, pending)
    work(owner_engine)
    assert get(member, run['id'])['status'] == 'completed'


def test_policy_revoked_after_manifest_does_not_send_bytes(environment, owner_engine, sandbox_runner, monkeypatch):
    member, _, _, pending = prepared_project(environment, owner_engine)
    admin = environment.client('one_admin')
    approve(member, pending)
    original = sandbox.httpx.AsyncClient.request
    transfers = []

    async def intercept(self, method, url, **kwargs):
        response = await original(self, method, url, **kwargs)
        if method == 'PUT' and str(url).startswith('/attempts/'):
            transfers.append(response.status_code)
            if len(transfers) == 1:
                endpoint = '/api/v1/conversations/execution-policy'
                policy = ok(admin.get(endpoint))
                ok(admin.patch(endpoint, json={'expected_revision': policy['revision'],
                   'policy': {**policy['policy'], 'allow_sandbox_compute': False}}))
        return response

    monkeypatch.setattr(sandbox.httpx.AsyncClient, 'request', intercept)
    work(owner_engine)
    assert transfers == [200]
    assert get(member, pending['id'])['status'] == 'failed'


def test_lost_create_closed_on_original_ledger(environment, owner_engine, sandbox_runner, monkeypatch):
    member, _, _, pending = prepared_project(environment, owner_engine)
    approve(member, pending)
    original = sandbox.response

    async def disconnect(http, method, path, **kwargs):
        if method == 'PUT' or path.endswith('/cancel'):
            raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '模拟请求未到达')
        return await original(http, method, path, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(sandbox, 'response', disconnect)
        work(owner_engine)
    run = get(member, pending['id'])
    assert run['sandbox_reconcile'] and not run['can_retry']
    ident = run['sandbox']['attempt_id']
    with Session(owner_engine) as db:
        manifest = db.get(SandboxWork, UUID(ident)).manifest
    endpoint = f"/api/v1/task-runs/{run['id']}/sandbox/reconcile"
    ledger = sandbox_runner.ledger_id
    with monkeypatch.context() as m:
        m.setattr(sandbox_runner, 'ledger_id', str(uuid4()))
        assert member.post(endpoint).status_code == 409
        assert not get(member, run['id'])['can_retry']
    assert sandbox_runner.ledger_id == ledger
    assert ok(member.post(endpoint))['can_retry']

    async def delayed():
        async with sandbox.client() as http:
            assert (await http.put(f'/attempts/{ident}', json=manifest)).status_code == 409
    asyncio.run(delayed())
    assert sandbox_runner.status(ident)['closed']
    assert sandbox_runner.status(ident)['cleaned']


def test_late_ack_after_expiry_preserves_published_object(environment, owner_engine, sandbox_runner, monkeypatch):
    member, _, _, pending = prepared_project(environment, owner_engine)
    approve(member, pending)
    original = sandbox.response

    async def drop_ack(http, method, path, **kwargs):
        if path.endswith('/ack'):
            raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '模拟确认丢失')
        return await original(http, method, path, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(sandbox, 'response', drop_ack)
        work(owner_engine)
    run = get(member, pending['id'])
    assert run['status'] == 'completed'
    file_id, = run['state']['final_file_ids']
    ident = run['sandbox']['attempt_id']
    with sandbox_runner.connection() as conn:
        conn.execute('UPDATE attempts SET deadline=0 WHERE id=?', (ident,))
    assert sandbox_runner.status(ident)['result_state'] == 'expired'
    dispatch_one(owner_engine, UUID(ident))
    assert sandbox_runner.status(ident)['result_state'] == 'acknowledged'
    assert member.get(f'/api/v1/files/{file_id}/download').content == OUTPUT
    with Session(owner_engine) as db:
        assert db.get(SandboxWork, UUID(ident)).kind == 'done'
        assert db.get(TaskSandboxAttempt, UUID(ident)).phase == 'published'


@pytest.mark.parametrize('revocation', ['policy', 'epoch'])
def test_revoke_after_start_persists_stop_and_blocks_publication(
        environment, owner_engine, sandbox_runner, monkeypatch, revocation):
    member, _, _, pending = prepared_project(environment, owner_engine)
    admin = environment.client('one_admin')
    approve(member, pending)
    original = sandbox.response
    reached = []

    async def revoke(http, method, path, **kwargs):
        if path.endswith('/cancel'):
            raise ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '模拟停止请求丢失')
        res = await original(http, method, path, **kwargs)
        if path.endswith('/start') and res.is_success:
            ident = UUID(path.split('/')[2])
            if revocation == 'policy':
                policy_url = '/api/v1/conversations/execution-policy'
                body = ok(admin.get(policy_url))
                ok(admin.patch(policy_url, json={'expected_revision': body['revision'],
                   'policy': {**body['policy'], 'allow_sandbox_compute': False}}))
            else:
                with Session(owner_engine) as db, db.begin():
                    db.get(Membership, environment.accounts['one_member'].member_id).execution_epoch += 1
            with Session(owner_engine) as db:
                assert db.get(SandboxWork, ident).kind == 'stop'
            reached.append(ident)
        return res

    with monkeypatch.context() as m:
        m.setattr(sandbox, 'response', revoke)
        work(owner_engine)
    ident, = reached
    dispatch_one(owner_engine, ident)
    with Session(owner_engine) as db:
        intent = db.get(SandboxWork, ident)
        assert intent.kind == 'done' and intent.closure['cleaned']
        assert not db.get(FileAsset, intent.action_id)
        assert db.get(TaskSandboxAttempt, ident).phase == 'stopped'
    assert sandbox_runner.status(str(ident))['closed']
    if revocation == 'epoch':
        assert member.post(f"/api/v1/task-runs/{pending['id']}/retry").status_code in {403, 409}
