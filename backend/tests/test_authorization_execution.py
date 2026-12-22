"""撤权与恢复事件、挂起模型、取消预算和过期运行接管。模型边界受控，数据库真实。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.tasks import TaskJob, TaskRun, TaskAction
from app.services import chat_runs, execution_access as access
from app.workers import task_worker
from tests.authorization_helpers import member_body
from tests.test_autonomous_tasks import setup, create, get
from tests.test_chat_runs import configured, ask, events


# 验证快速撤权再恢复后旧计划不能续跑，而新计划可以启动。
def test_fast_revoke_restore_old_plan_cannot_resume_and_new_plan_can_start(environment):
    admin, member, model, conv = setup(environment)
    old = create(member, conv); account = environment.accounts['one_member']
    path = f'/api/v1/admin/users/{account.member_id}'
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.roles['auditor'].id])).status_code == 200
    assert admin.patch(path, json=member_body(admin, account.member_id, [account.role_id])).status_code == 200
    stale = get(member, old['id'])
    assert stale['status'] == 'failed' and stale['last_error_code'] == 'EXECUTION_REVOKED' and not stale['can_retry']
    assert member.post('/api/v1/task-runs/' + old['id'] + '/retry').json()['error']['code'] == 'EXECUTION_REVOKED'
    assert member.post('/api/v1/task-runs/' + old['id'] + '/respond', json={'revision': old['revision'], 'decision': 'approve'}).json()['error']['code'] == 'EXECUTION_REVOKED'
    new = create(member, conv)
    assert new['id'] != old['id'] and new['status'] == 'queued'


# 验证流式模型挂起时，撤权能在模型返回前结束调用。
def test_sse_hanging_model_is_cancelled_on_revoke_before_model_returns(environment, monkeypatch):
    admin, member, model, conv = configured(environment)
    started, closed = Event(), Event()
    # 先产出部分回答，再挂起上游直到取消，以观察流是否关闭。
    async def hanging(*args, **kwargs):
        try:
            yield {'type': 'delta', 'text': '已收到的部分回答', 'first_content_ms': 1}
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()
    monkeypatch.setattr(chat_runs, 'stream_chat', hanging)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(ask, member, conv)
        assert started.wait(5)
        account = environment.accounts['one_member']
        start = monotonic()
        assert admin.patch(f'/api/v1/admin/users/{account.member_id}',
            json=member_body(admin, account.member_id, [account.roles['auditor'].id])).status_code == 200
        response = pending.result(9)
    terminal = events(response)[-1]
    assert terminal['type'] == 'failed' and terminal['message']['run']['error_code'] == 'EXECUTION_REVOKED'
    assert closed.is_set() and monotonic() - start < 7


# 验证执行代次变化会停止工作进程中挂起的调用。
def test_worker_hanging_call_stops_on_execution_epoch_change(environment, monkeypatch):
    admin, member, model, conv = setup(environment)
    run = create(member, conv); started = Event(); account = environment.accounts['one_member']
    # 先读取真实运行快照，再挂起模型调用以等待撤权。
    async def hanging(job):
        await asyncio.to_thread(task_worker.runs.snapshot, job)
        started.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(task_worker, 'execute', hanging)
    engine = create_engine(get_settings().agent_worker_database_url, hide_parameters=True)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(asyncio.run, task_worker.process_one(engine))
            assert started.wait(5)
            assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin, account.member_id,
                [account.roles['auditor'].id])).status_code == 200
            assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin, account.member_id,
                [account.role_id])).status_code == 200
            assert pending.result(8)
    finally:
        engine.dispose()
    result = get(member, run['id'])
    assert result['last_error_code'] == 'EXECUTION_REVOKED' and not result['can_retry']


# 验证到期的运行租约只触发收尾，不能重放业务动作。
def test_expired_running_lease_only_finalizes_does_not_execute(environment, owner_engine, monkeypatch):
    admin, member, model, conv = setup(environment); run = create(member, conv)
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(run['id'])); row.status = 'running'
        job = db.scalar(select(TaskJob).where(TaskJob.run_id == row.id))
        job.status, job.lease_until = 'running', datetime.now(UTC) - timedelta(seconds=1)
    # 一旦过期任务进入执行业务的路径就让测试失败。
    async def must_not_execute(*args):
        pytest.fail('过期 running 租约不能自动恢复业务')
    monkeypatch.setattr(task_worker, 'execute', must_not_execute)
    engine = create_engine(get_settings().agent_worker_database_url, hide_parameters=True)
    try:
        assert asyncio.run(task_worker.process_one(engine))
    finally:
        engine.dispose()
    result = get(member, run['id'])
    assert result['status'] == 'failed' and result['last_error_code'] == 'EXECUTION_RECOVERY_REQUIRED'


# 验证授权探测超时有明确上限，无法确认授权时停止执行。
def test_authorization_probe_timeout_is_bounded_and_fail_closed():
    release = Event()
    # 阻塞续租回调直到测试释放，模拟授权检查迟迟没有返回。
    def unavailable(job):
        release.wait(5)
    # 计量续租等待时长，并核对超时被映射为授权不可用。
    async def scenario():
        start = monotonic()
        try:
            with pytest.raises(ModelCallError) as error:
                await access.bounded_renew(unavailable, {})
            assert error.value.code == 'AUTHZ_CHECK_UNAVAILABLE' and monotonic() - start < 3
        finally:
            release.set()
    asyncio.run(scenario())


# 验证产物发布前撤权时不会登记新的文件记录。
def test_revocation_before_agent_publish_does_not_register_new_artifacts(environment, owner_engine, monkeypatch):
    from app.services import agent_runs
    from app.workers import agent_worker
    from app.integrations.storage import object_storage
    from tests.test_manuscript_agent import create as create_agent, SAMPLE
    admin, member, model, conv = configured(environment)
    create_agent(member, model)
    engine = create_engine(get_settings().agent_worker_database_url, hide_parameters=True)
    uploaded, release = Event(), Event()
    storage = object_storage()
    class Gate:
        # 先写入对象再通知测试，使撤权可发生在登记数据库记录之前。
        def put_object(self, *args, **kwargs):
            value = storage.put_object(*args, **kwargs)
            uploaded.set()
            assert release.wait(10)
            return value
        # 将对象移除操作转发给测试存储，以检查失败后的清理。
        def remove_object(self, *args, **kwargs):
            return storage.remove_object(*args, **kwargs)
    monkeypatch.setattr(agent_runs, 'object_storage', lambda: Gate())
    try:
        job = agent_worker.claim(engine)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(agent_runs.publish, job, SAMPLE)
            try:
                assert uploaded.wait(8)
                account = environment.accounts['one_member']
                assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin,
                    account.member_id, [account.roles['auditor'].id])).status_code == 200
            finally:
                release.set()
            with pytest.raises(ModelCallError) as error:
                pending.result(8)
            assert error.value.code == 'EXECUTION_REVOKED'
        with Session(owner_engine) as db:
            assert not list(db.scalars(select(FileAsset.id).where(FileAsset.org_id == account.org_id)))
    finally:
        release.set(); engine.dispose()


# 验证外部动作结果不确定时禁止自动重试。
def test_uncertain_external_action_cannot_be_automatically_retried(environment, owner_engine):
    admin, member, model, conv = setup(environment); run = create(member, conv)
    engine = create_engine(get_settings().agent_worker_database_url, hide_parameters=True)
    try:
        job = task_worker.claim(engine)
        with Session(owner_engine) as db, db.begin():
            row = db.get(TaskRun, UUID(run['id'])); ident = uuid4()
            db.add(TaskAction(id=ident, org_id=row.org_id, owner_id=row.owner_id, run_id=row.id,
                position=0, kind='tool', name='web_search', status='running', arguments={},
                result={'external_request_id': 'controlled-request'}))
            row.status, row.state = 'running', {**row.state, 'pending_action_id': str(ident)}
        task_worker.runs.finish_error(job, 'AUTHZ_CHECK_UNAVAILABLE')
        data = get(member, run['id'])
        assert not data['can_retry']
        assert data['actions'][0]['result']['external_outcome'] == 'external_outcome_unknown'
        response = member.post('/api/v1/task-runs/' + run['id'] + '/retry')
        assert response.status_code == 409 and response.json()['error']['code'] == 'EXTERNAL_OUTCOME_UNKNOWN'
    finally:
        engine.dispose()


# 验证流式消费者读取缓慢时，撤权监测仍能独立运行。
@pytest.mark.parametrize('observer', ['stalled_executor', 'detached_subscription'])
def test_sse_consumer_backpressure_does_not_pause_revoke_monitor(environment, owner_engine, monkeypatch, observer):
    from app.core.security import decode_access
    from app.models.entities import Message
    from app.integrations.models import ModelConnection
    from app.services import context_builder
    admin, member, model, conv = configured(environment)
    account = environment.accounts['one_member']; ident = uuid4()
    session_id = UUID(decode_access(member.headers['Authorization'].split(' ', 1)[1])['sid'])
    closed, saved = Event(), Event()
    with Session(owner_engine) as db, db.begin():
        db.add(Message(id=ident, org_id=account.org_id, conversation_id=UUID(conv), role='assistant',
                       content='', status='streaming'))
    # 返回空上下文及元数据，将测试集中在生成和撤权的时序。
    async def context(*args):
        return [], {}
    # 产出部分回答后等待取消，并在流关闭时通知测试。
    async def hanging(*args):
        try:
            yield {'type': 'delta', 'text': '部分回答', 'first_content_ms': 1}
            await asyncio.Event().wait()
        finally:
            closed.set()
    original = chat_runs.finish_run
    # 观察运行持久化结果，在失败状态写入后发出同步信号。
    def observe(*args):
        result = original(*args)
        if result['status'] == 'failed':
            saved.set()
        return result
    monkeypatch.setattr(context_builder, 'build_context', context)
    monkeypatch.setattr(chat_runs, 'stream_chat', hanging)
    monkeypatch.setattr(chat_runs, 'finish_run', observe)
    lease = chat_runs.acquire_run(account.org_id, UUID(conv), ident)
    connection = ModelConnection('ollama', 'chat', 'http://model.test', 'test-model', .3, 2048, '')
    # 控制消费者读取与上游撤权的时序，核对失败状态能及时保存。
    async def scenario():
        args = (connection, [], {}, ident, UUID(conv), account.org_id, account.user_id, str(uuid4()), lease)
        context = {'owner_id': account.member_id, 'execution_epoch': 0, 'session_id': session_id}
        before = set(chat_runs.background_runs)
        stream = await chat_runs.start_run(*args, context) if observer == 'detached_subscription' else chat_runs.run_events(*args, context)
        tasks = chat_runs.background_runs - before
        try:
            while '"type": "delta"' not in await anext(stream):
                pass
            if observer == 'detached_subscription':
                await stream.aclose()
            # 不再调用 anext；模拟浏览器停止接收，撤权任务仍须取消上游并保存失败。
            body = member_body(admin, account.member_id, [account.roles['auditor'].id])
            response = await asyncio.to_thread(admin.patch, f'/api/v1/admin/users/{account.member_id}', json=body)
            assert response.status_code == 200
            assert await asyncio.to_thread(closed.wait, 7)
            assert await asyncio.to_thread(saved.wait, 2)
        finally:
            await stream.aclose()
            if tasks:
                await asyncio.wait_for(asyncio.gather(*tasks), 3)
    asyncio.run(scenario())
