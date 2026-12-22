"""侧栏状态使用持久执行事实，批量隔离且不读取正文或创建任务。"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from redis.exceptions import RedisError
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.integrations.cache import cache
from app.models.agents import AgentRun
from app.models.entities import Message
from app.models.tasks import TaskRun
from tests.legacy_experts import seed_academic_experts
from app.services import conversation_activity
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_conversation_composer import conversation


@pytest.fixture(autouse=True)
def cleanup_activity_leases(environment):
    """只清理本文件隔离夹具组织写入的Ask协调租约。"""
    yield
    for org_id in environment.org_ids:
        keys = list(cache.scan_iter(match=f'hg:v1:chat-run:{org_id}:*'))
        if keys:
            cache.delete(*keys)


# 批量请求指定会话的活动摘要，并检查响应成功。
def activity(client, ids):
    response = client.get('/api/v1/conversations/activity', params=[('ids', str(ident)) for ident in ids])
    assert response.status_code == 200, response.text
    return response.json()['items']


def record(db, account, conversation_id, *, status='complete', created=None, details=None, ident=None):
    """只插入隔离组织的持久运行事实，不创建可被Worker领取的Job。"""
    created = created or datetime.now(UTC)
    question = Message(org_id=account.org_id, conversation_id=UUID(conversation_id), role='user',
        content='不应出现在摘要的用户正文', created_at=created)
    db.add(question)
    db.flush()
    answer = Message(id=ident or uuid4(), org_id=account.org_id, conversation_id=UUID(conversation_id),
        role='assistant', content='不应出现在摘要的生成正文', status=status, reply_to_id=question.id,
        run_details=details or {}, created_at=created + timedelta(microseconds=1))
    db.add(answer)
    db.flush()
    return answer


# 验证问答活动采用最新技能及终态，并保留稳定的元数据。
def test_activity_latest_ask_skill_terminal_status_and_stable_metadata(environment, owner_engine):
    client = environment.client('one_member')
    account = environment.accounts['one_member']
    ids = [conversation(client) for _ in range(4)]
    finished = datetime.now(UTC) - timedelta(seconds=1)
    with Session(owner_engine) as db, db.begin():
        # 新一轮正在执行必须覆盖更早的完成提示；技能来自本轮快照，不取可被移除的当前选择。
        record(db, account, ids[0], created=finished - timedelta(minutes=1))
        newest = record(db, account, ids[0], status='streaming', details={'skill': {'id': str(uuid4())}})
        complete = record(db, account, ids[1], details={'_finished_at': finished.isoformat(), 'private': 'hidden'})
        record(db, account, ids[2], status='failed')
        record(db, account, ids[3], status='cancelled')
        latest_id, complete_id = str(newest.id), str(complete.id)
    cache.setex(f'hg:v1:chat-run:{account.org_id}:{ids[0]}', 600, latest_id)
    rows = {row['conversation_id']: row for row in activity(client, ids)}
    assert rows[ids[0]]['run_id'] == latest_id and rows[ids[0]]['kind'] == 'skill'
    assert rows[ids[0]]['status'] == 'running' and rows[ids[0]]['finished_at'] is None
    assert rows[ids[1]]['run_id'] == complete_id and rows[ids[1]]['kind'] == 'ask'
    assert rows[ids[1]]['status'] == 'completed' and datetime.fromisoformat(rows[ids[1]]['finished_at']) == finished
    assert rows[ids[2]]['status'] == 'failed' and rows[ids[3]]['status'] == 'cancelled'
    assert set(rows[ids[1]]) == {'conversation_id', 'run_id', 'kind', 'status', 'revision', 'started_at', 'finished_at', 'updated_at'}
    assert '正文' not in str(rows) and 'hidden' not in str(rows)
    assert client.patch('/api/v1/conversations/' + ids[1], json={'title': '改标题不产生新通知'}).status_code == 200
    assert {row['conversation_id']: row for row in activity(client, ids)} == rows


# 验证计划活动读取运行检查点与重试后的修订。
@pytest.mark.parametrize('state', ['queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool', 'completed', 'failed', 'cancelled'])
def test_activity_plan_uses_run_checkpoint_and_retry_revision(environment, owner_engine, state):
    _, client, model, ident = configured(environment)
    account = environment.accounts['one_member']
    finish = datetime.now(UTC) if state in conversation_activity.TERMINAL else None
    with Session(owner_engine) as db, db.begin():
        message = record(db, account, ident, status='streaming')
        run_id = message.id
        # 故意保留过期的streaming消息，摘要仍须读取TaskRun的真实等待/终态。
        db.add(TaskRun(id=run_id, org_id=account.org_id, owner_id=account.member_id,
            conversation_id=UUID(ident), model_config_id=UUID(model['id']), client_request_id=uuid4(),
            request_digest='fixture', model_snapshot={}, request={}, state={}, status=state,
            stage=state, event_sequence=7, finished_at=finish))
    result = activity(client, [ident])[0]
    assert result['kind'] == 'plan' and result['status'] == state and result['revision'] == 7
    assert result['run_id'] == str(run_id)
    assert (result['finished_at'] is not None) == (finish is not None)
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, run_id)
        run.status, run.event_sequence = 'completed', 12
        run.finished_at = datetime.now(UTC)
    retried = activity(client, [ident])[0]
    assert retried['run_id'] == str(run_id) and retried['revision'] == 12 and retried['status'] == 'completed'
    assert activity(client, [ident])[0] == retried


# 验证普通专家及学术专家活动均采用实际运行状态。
@pytest.mark.parametrize('agent_key', ['manuscript', 'academic-paper', 'academic-review'])
def test_activity_agent_and_academic_use_actual_run_state(environment, owner_engine, agent_key):
    _, client, model, _ = configured(environment)
    account = environment.accounts['one_member']
    if agent_key.startswith('academic-'):
        with Session(owner_engine) as db, db.begin():
            seed_academic_experts(db, account.org_id)
    ident = conversation(client, agent_key=agent_key)
    project_id = None
    if agent_key.startswith('academic-'):
        task = 'paper' if agent_key == 'academic-paper' else 'review'
        template = next(item for item in client.get('/api/v1/academic/templates').json()['items'] if item['task'] == task)
        response = client.post('/api/v1/academic/projects', json={'conversation_id': ident, 'agent_key': agent_key,
            'template_version_id': template['version_id'], 'title': '隔离学术项目', 'fields': {}, 'target_length': 6000})
        assert response.status_code == 201, response.text
        project_id = UUID(response.json()['id'])
    started = datetime.now(UTC) - timedelta(seconds=12)
    with Session(owner_engine) as db, db.begin():
        message = record(db, account, ident, status='complete', details={'agent_key': agent_key})
        run_id = message.id
        db.add(AgentRun(id=run_id, org_id=account.org_id, owner_id=account.member_id,
            conversation_id=UUID(ident), project_id=project_id, agent_key=agent_key, client_request_id=uuid4(), request_digest='fixture',
            model_config_id=UUID(model['id']), model_snapshot={}, brief={}, title='隔离任务', status='running',
            started_at=started, event_sequence=3))
    result = activity(client, [ident])[0]
    assert result['kind'] == 'agent' and result['status'] == 'running' and result['revision'] == 3
    assert datetime.fromisoformat(result['started_at']) == started
    with Session(owner_engine) as db, db.begin():
        run = db.get(AgentRun, run_id)
        run.status, run.event_sequence, run.finished_at = 'completed', 9, datetime.now(UTC)
    result = activity(client, [ident])[0]
    assert result['status'] == 'completed' and result['revision'] == 9 and result['finished_at']


# 验证会话活动受所有者、组织、归档状态、权限及输入数量约束。
def test_activity_owner_org_archive_permissions_and_input_limits(environment, owner_engine):
    one, two, other = [environment.client(who) for who in ('one_member', 'two_member', 'one_admin')]
    own, foreign, teammate, archived, empty = [conversation(client) for client in (one, two, other, one, one)]
    with Session(owner_engine) as db, db.begin():
        for who, ident in [('one_member', own), ('two_member', foreign), ('one_admin', teammate), ('one_member', archived)]:
            record(db, environment.accounts[who], ident)
        db.add(Message(org_id=environment.accounts['one_member'].org_id, conversation_id=UUID(empty),
            role='assistant', content='只有系统辅助消息，不是运行'))
    assert one.delete('/api/v1/conversations/' + archived).status_code == 200
    rows = activity(one, [own, foreign, teammate, archived, empty, uuid4(), own])
    assert len(rows) == 1 and rows[0]['conversation_id'] == own
    assert activity(one, []) == []
    assert environment.client('one_auditor').get('/api/v1/conversations/activity').status_code == 403
    assert one.get('/api/v1/conversations/activity', params={'ids': 'invalid'}).status_code == 422
    assert one.get('/api/v1/conversations/activity', params=[('ids', own)] * 201).status_code == 422


# 验证撤权运行报告失败，批量读取只查询一次元数据。
def test_activity_revoked_run_is_failure_and_batch_has_one_metadata_query(environment, owner_engine):
    _, _client, model, ident = configured(environment)
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        message = record(db, account, ident, status='streaming')
        db.add(TaskRun(id=message.id, org_id=account.org_id, owner_id=account.member_id,
            conversation_id=UUID(ident), model_config_id=UUID(model['id']), client_request_id=uuid4(),
            request_digest='fixture', model_snapshot={}, request={}, status='running', execution_epoch=0))
    statements = []
    # 收集执行过的 SQL，供测试核对批量查询次数。
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    with Session(owner_engine) as db:
        # 服务仍显式限定所有者；这里只替换执行epoch，验证撤销后的公开状态语义。
        ctx = SimpleNamespace(org_id=account.org_id, member=SimpleNamespace(id=account.member_id, execution_epoch=1))
        event.listen(owner_engine, 'before_cursor_execute', capture)
        try:
            rows = conversation_activity.summaries(db, ctx, [UUID(ident)] * 100)
        finally:
            event.remove(owner_engine, 'before_cursor_execute', capture)
    assert len(statements) == 1 and rows[0]['status'] == 'failed'
    assert 'messages.content' not in statements[0] and 'model_snapshot' not in statements[0]


# 验证恢复中的旧运行比更新的已结束消息优先显示。
def test_old_run_resume_has_priority_over_newer_terminal_message(environment, owner_engine):
    _, client, model, ident = configured(environment)
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        message = record(db, account, ident, status='failed', created=datetime.now(UTC) - timedelta(minutes=2))
        run_id = message.id
        db.add(TaskRun(id=run_id, org_id=account.org_id, owner_id=account.member_id,
            conversation_id=UUID(ident), model_config_id=UUID(model['id']), client_request_id=uuid4(),
            request_digest='fixture', model_snapshot={}, request={}, status='waiting_input', event_sequence=5))
        record(db, account, ident, status='complete')
    row = activity(client, [ident])[0]
    assert row['run_id'] == str(run_id) and row['status'] == 'waiting_input' and row['kind'] == 'plan'


# 验证问答真正结束时将完成时间保存到私有记录。
def test_actual_ask_completion_persists_private_finish_time(environment, owner_engine, monkeypatch):
    _, client, _, ident = configured(environment, 'api')
    mocked(monkeypatch, lambda request: httpx.Response(200, content=(
        'data: {"choices":[{"delta":{"content":"隔离完成结果"},"finish_reason":"stop"}]}\n\n'
        'data: [DONE]\n\n').encode()))
    frames = events(ask(client, ident))
    assert frames[-1]['type'] == 'completed'
    row = activity(client, [ident])[0]
    assert row['status'] == 'completed' and row['finished_at'] and row['run_id'] == frames[0]['run_id']
    assert '_finished_at' not in frames[-1]['message']['run']
    with Session(owner_engine) as db:
        stored = db.scalar(select(Message).where(Message.id == UUID(row['run_id'])))
        assert stored.run_details['_finished_at'] == datetime.fromisoformat(row['finished_at']).isoformat()


# 验证一批问答租约的命中与缺失可由一次批量读取区分。
def test_activity_ask_uses_one_mget_for_matching_and_missing_leases(environment, owner_engine, monkeypatch):
    client = environment.client('one_member')
    account = environment.accounts['one_member']
    ids = [conversation(client) for _ in range(3)]
    run_ids = []
    with Session(owner_engine) as db, db.begin():
        for ident in ids:
            run_ids.append(str(record(db, account, ident, status='streaming', details={'latency_ms': 1234}).id))
    cache.setex(f'hg:v1:chat-run:{account.org_id}:{ids[0]}', 600, run_ids[0])
    cache.setex(f'hg:v1:chat-run:{account.org_id}:{ids[1]}', 600, str(uuid4()))
    calls = []
    original = cache.mget
    # 记录批量读取的租约键，再转交真实实现。
    def tracked(keys):
        calls.append(keys)
        return original(keys)
    monkeypatch.setattr(cache, 'mget', tracked)
    rows = {row['conversation_id']: row for row in activity(client, ids)}
    assert len(calls) == 1 and len(calls[0]) == 3
    assert rows[ids[0]]['status'] == 'running'
    assert all(rows[ident]['status'] == 'failed' and rows[ident]['finished_at'] is None for ident in ids[1:])
    with Session(owner_engine) as db:
        # 摘要只读，不篡改持久记录；打开会话可继续核查中断结果。
        assert all(db.get(Message, UUID(ident)).status == 'streaming' for ident in run_ids)


# 验证读取元数据与释放租约之间完成的问答不会被误报为失败。
def test_activity_completion_between_sql_and_lease_release_is_not_failure(environment, owner_engine, monkeypatch):
    client = environment.client('one_member')
    account = environment.accounts['one_member']
    ident = conversation(client)
    with Session(owner_engine) as db, db.begin():
        run_id = record(db, account, ident, status='streaming').id
    finished = datetime.now(UTC)
    # 在租约读取期间写入完成状态，复现数据库和缓存更新的时间差。
    def finished_while_reading(keys):
        with Session(owner_engine) as db, db.begin():
            message = db.get(Message, run_id)
            message.status = 'complete'
            message.run_details = {'_finished_at': finished.isoformat()}
        return [None]
    monkeypatch.setattr(cache, 'mget', finished_while_reading)
    statements = []
    # 只收集读取消息表的查询，以便核对并发完成后的补查。
    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith('SELECT') and 'FROM messages' in statement:
            statements.append(statement)
    from app.core.db import engine
    event.listen(engine, 'before_cursor_execute', capture)
    try:
        row = activity(client, [ident])[0]
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert len(statements) == 2
    assert row['status'] == 'completed' and datetime.fromisoformat(row['finished_at']) == finished


# 验证活动同步遇到 Redis 故障时显式报告同步失败。
def test_activity_redis_unavailable_reports_sync_failure(environment, owner_engine, monkeypatch):
    client = environment.client('one_member')
    account = environment.accounts['one_member']
    ident = conversation(client)
    with Session(owner_engine) as db, db.begin():
        record(db, account, ident, status='streaming')
    # 模拟租约缓存不可用，触发活动同步的故障分支。
    def unavailable(keys):
        raise RedisError('fixture unavailable')
    monkeypatch.setattr(cache, 'mget', unavailable)
    response = client.get('/api/v1/conversations/activity', params={'ids': ident})
    assert response.status_code == 503 and response.json()['error']['code'] == 'CHAT_UNAVAILABLE'


# 验证任务、专家及已结束问答的活动状态无需访问问答租约。
def test_activity_task_agent_and_terminal_asks_do_not_require_redis(environment, owner_engine, monkeypatch):
    _, client, model, ident = configured(environment)
    account = environment.accounts['one_member']
    other = conversation(client)
    agent_conversation = conversation(client, agent_key='manuscript')
    with Session(owner_engine) as db, db.begin():
        run_id = record(db, account, ident, status='streaming').id
        db.add(TaskRun(id=run_id, org_id=account.org_id, owner_id=account.member_id,
            conversation_id=UUID(ident), model_config_id=UUID(model['id']), client_request_id=uuid4(),
            request_digest='fixture', model_snapshot={}, request={}, status='running'))
        record(db, account, other)
        agent_id = record(db, account, agent_conversation, status='streaming').id
        db.add(AgentRun(id=agent_id, org_id=account.org_id, owner_id=account.member_id,
            conversation_id=UUID(agent_conversation), agent_key='manuscript', client_request_id=uuid4(),
            request_digest='fixture', model_config_id=UUID(model['id']), model_snapshot={}, brief={},
            title='隔离Agent', status='running'))
    # 若无需租约的状态触发了缓存访问，立即使测试失败。
    def unexpected(keys):
        raise AssertionError('Task/Agent/终态Ask不依赖Ask协调租约')
    monkeypatch.setattr(cache, 'mget', unexpected)
    rows = {row['conversation_id']: row for row in activity(client, [ident, other, agent_conversation])}
    assert rows[ident]['status'] == 'running' and rows[other]['status'] == 'completed'
    assert rows[agent_conversation]['status'] == 'running' and rows[agent_conversation]['kind'] == 'agent'
