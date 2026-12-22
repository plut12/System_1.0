"""通过发布 API、真实 Worker 和成员检查点验收组织内团队。"""
import asyncio
import json
from uuid import uuid4

import pytest

from app.integrations.models import ModelCallError
from app.modules.agents import loop_model
from tests.test_autonomous_tasks import get, isolated_worker, reply, work
from tests.test_chat_runs import configured, mocked
from tests.test_expert_releases import new_agent, ok, preview

pytestmark = pytest.mark.current_experts


def publish(admin, agent, **options):
    path, request = preview(admin, agent, [], **options)
    return path, ok(admin.post(path, json=request), 201)


def team(environment, *, mode='parallel'):
    admin, member, model, _ = configured(environment, 'api')
    left = new_agent(admin, key='team-left', name='资料分类', instructions='SOURCE_V1 核对分类。')
    right = new_agent(admin, key='team-right', name='证据核对', instructions='CROSSCHECK 核对证据。')
    first_path, first = publish(admin, left)
    _, second = publish(admin, right)
    lead = new_agent(admin, key='team-lead', name='验收主理人')
    path, release = publish(admin, lead, member_release_ids=[first['release_id'], second['release_id']], team_execution=mode)
    return admin, member, model, lead, release, (left, first_path, first, second, path)


def start(member, model, lead, release):
    conversation = ok(member.post('/api/v1/conversations', json={'agent_key': lead['key'], 'model_config_id': model['id'],
        'expected_expert_release_id': release['release_id']}), 201)
    return ok(member.post(f'/api/v1/conversations/{conversation["id"]}/task-runs', json={
        'content': '请核对分类与证据并汇总。', 'client_request_id': str(uuid4())}), 201)


def coordinator(monkeypatch, jobs, *, preliminary=None, mode='parallel'):
    issued = []

    def respond(request):
        payload = json.loads(request.content)
        if '独立交付检查员' in payload['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'}, 'api')
        data = json.loads(payload['messages'][1]['content'])
        tools = {item['name'] for item in data['available_tools']}
        if 'valid' not in issued:
            assert ('delegate_team' in tools) == (mode == 'parallel')
        if preliminary and not issued:
            issued.append('invalid')
            return reply({'action': 'tool', 'summary': '提交待校验批次', 'name': 'delegate_team',
                          'arguments': {'jobs': preliminary}}, 'api')
        if 'valid' not in issued:
            issued.append('valid')
            if mode == 'sequential':
                return reply({'action': 'delegate', 'summary': '交给资料分类成员', 'name': 'team-left',
                              'arguments': {'task': '分类', 'context': '已选材料'}}, 'api')
            return reply({'action': 'tool', 'summary': '并行核对两类材料', 'name': 'delegate_team',
                          'arguments': {'jobs': jobs}}, 'api')
        if data['tasks'][0]['status'] != 'completed':
            if mode == 'parallel':
                observation = next(item for item in data['observations'] if item.get('name') == 'delegate_team')
                output = observation['result']
                actual = json.loads(output)['members'] if isinstance(output, str) else output['members']
                assert {item['step_key'] for item in actual} == {item['id'] for item in jobs}
                assert any(item['status'] == 'completed' and item['output'] for item in actual)
            return reply({'action': 'update_tasks', 'summary': '工作完成',
                          'tasks': [{**data['tasks'][0], 'status': 'completed'}]}, 'api')
        return reply({'action': 'reflect', 'summary': '检查汇总',
                      'arguments': {'candidate': '分类和证据均已核对，结果已据实汇总。'}}, 'api')

    mocked(monkeypatch, respond)


JOBS = [
    {'id': 'merge', 'member_key': 'team-left', 'task': '汇总', 'after': ['classify', 'check']},
    {'id': 'classify', 'member_key': 'team-left', 'task': '分类', 'context': '分类资料'},
    {'id': 'check', 'member_key': 'team-right', 'task': '核对', 'context': '核对资料'},
]


def test_native_team_rejects_foreign_nested_and_duplicate_versions(environment):
    admin, member, _, lead, release, (left, _, first, second, path) = team(environment)
    card = ok(member.get('/api/v1/agents/catalog/' + lead['key']))
    assert card['expert_type'] == 'team' and card['team_execution'] == 'parallel'
    assert {item['key'] for item in card['members']} == {'team-left', 'team-right'}
    assert release['member_release_ids'] == [first['release_id'], second['release_id']]
    assert 'delegate_team' not in {tool['key'] for tool in ok(member.get('/api/v1/tools'))}
    foreign_admin = environment.client('two_admin')
    _, foreign = publish(foreign_admin, new_agent(foreign_admin))
    _, another = publish(admin, left)
    _, nested = publish(admin, new_agent(admin, key='other-team'), member_release_ids=[first['release_id']])
    for ids, code in [
        ([foreign['release_id']], 'EXPERT_TEAM_MEMBER_UNAVAILABLE'),
        ([release['release_id']], 'EXPERT_TEAM_MEMBER_UNAVAILABLE'),
        ([nested['release_id']], 'EXPERT_TEAM_MEMBER_UNAVAILABLE'),
        ([first['release_id'], another['release_id']], 'EXPERT_TEAM_MEMBER_DUPLICATE'),
    ]:
        result = admin.post(path + '/preview', json={'expected_version': lead['version'], 'member_release_ids': ids})
        assert result.json()['error']['code'] == code


def test_sequential_native_team_passes_frozen_member_role_to_model(environment, owner_engine, monkeypatch):
    admin, member, model, lead, release, (left, _, first, _, _) = team(environment, mode='sequential')
    revised = ok(admin.patch(f'/api/v1/admin/agents/{left["id"]}', json={'expected_version': left['version'],
        'instructions': 'SOURCE_V2 新角色。'}))
    publish(admin, revised)
    calls = []

    async def text_call(snapshot, instruction, task, context, **options):
        assert 'SOURCE_V1' in instruction and 'SOURCE_V2' not in instruction
        assert task == '分类' and context == '已选材料'
        calls.append(task)
        return {'content': '分类完成'}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, [], mode='sequential')
    isolated_worker(monkeypatch, environment)
    run = start(member, model, lead, release)
    work(owner_engine)
    result = get(member, run['id'])
    assert result['status'] == 'completed' and calls == ['分类'], result
    delegated = next(item for item in result['actions'] if item['kind'] == 'delegate')
    assert delegated['result']['member_release_id'] == first['release_id']


def test_parallel_members_overlap_and_pass_only_declared_dependencies(environment, owner_engine, monkeypatch):
    admin, member, model, lead, release, (left, _, first, second, _) = team(environment)
    revised = ok(admin.patch(f'/api/v1/admin/agents/{left["id"]}', json={'expected_version': left['version'],
        'instructions': 'SOURCE_V2 新角色。'}))
    publish(admin, revised)
    started = []
    both = asyncio.Event()

    async def text_call(snapshot, instruction, task, context, **options):
        started.append(task)
        data = json.loads(context)
        assert 'SOURCE_V2' not in instruction
        assert options == {'output_tokens': 1200, 'max_characters': 2400}
        if task == '汇总':
            assert 'SOURCE_V1' in instruction
            assert {x['output'] for x in data['dependency_results']} == {'分类已核实', '核对已核实'}
        else:
            assert data == {'provided_context': task + '资料', 'dependency_results': []}
            if len(started) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), timeout=8)
        return {'content': task + '已核实', 'model_metrics': {'output_tokens': 12}}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, JOBS, preliminary=[{'id': 'foreign', 'member_key': 'unknown-role', 'task': '范围校验'}])
    isolated_worker(monkeypatch, environment)
    run = start(member, model, lead, release)
    work(owner_engine)
    result = get(member, run['id'])
    assert result['status'] == 'completed', (result['last_error_code'], result['last_error_details'], result['team_members'], started)
    assert set(started[:2]) == {'分类', '核对'} and started[-1] == '汇总'
    items = {item['step_key']: item for item in result['team_members']}
    assert set(items) == {'merge', 'classify', 'check'}
    assert items['classify']['member_release_id'] == first['release_id']
    assert items['check']['member_release_id'] == second['release_id']
    assert all(item['status'] == 'completed' and item['attempts'] == 1 for item in items.values())
    assert any(event['type'] == 'action_rejected' for event in result['events'])
    assert len([event for event in result['events'] if event['type'] == 'team_member_changed']) == 6
    assert environment.client('one_admin').get('/api/v1/task-runs/' + run['id']).status_code == 404
    from uuid import UUID
    from app.core.db import SessionFactory, set_memory_scope
    from app.models.tasks import TaskMemberRun
    with SessionFactory.begin() as db:
        actor = environment.accounts['one_admin']
        set_memory_scope(db, actor.org_id, actor.member_id)
        assert db.get(TaskMemberRun, UUID(items['classify']['id'])) is None


@pytest.mark.parametrize('recovers', [True, False])
def test_parallel_member_retry_preserves_successes_and_has_a_limit(environment, owner_engine, monkeypatch, recovers):
    _, member, model, lead, release, _ = team(environment)
    calls = []

    async def text_call(snapshot, instruction, task, context, **options):
        calls.append(task)
        if task == '核对' and (not recovers or calls.count(task) == 1):
            raise ModelCallError('MODEL_TIMEOUT', '受控模型失败')
        return {'content': task + '已核实'}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, JOBS)
    isolated_worker(monkeypatch, environment)
    run = start(member, model, lead, release)
    work(owner_engine)
    failed = get(member, run['id'])
    assert failed['last_error_code'] == 'TEAM_REQUIRED_MEMBER_FAILED' and failed['can_retry'], failed
    previous = {item['step_key']: item for item in failed['team_members']}
    assert {key: item['status'] for key, item in previous.items()} == {'classify': 'completed', 'check': 'failed', 'merge': 'blocked'}
    url = f'/api/v1/task-runs/{run["id"]}/retry'
    ok(member.post(url))
    work(owner_engine)
    result = get(member, run['id'])
    assert result['status'] == ('completed' if recovers else 'failed'), (
        result['last_error_code'], result['last_error_details'], result['team_members'], calls)
    assert calls.count('分类') == 1 and calls.count('核对') == 2
    assert calls.count('汇总') == int(recovers)
    assert {item['step_key']: item['id'] for item in result['team_members']} == {key: item['id'] for key, item in previous.items()}
    assert not result['can_retry']
    if not recovers:
        assert member.post(url).json()['error']['code'] == 'TEAM_RETRY_EXHAUSTED'


def test_cancelling_parent_prevents_child_late_results_and_successors(environment, owner_engine, monkeypatch):
    _, member, model, lead, release, _ = team(environment)
    run = start(member, model, lead, release)
    arrived = asyncio.Event()
    release_calls = asyncio.Event()
    started = []

    async def text_call(snapshot, instruction, task, context, **options):
        started.append(task)
        assert task != '汇总'
        if len(started) == 2:
            arrived.set()
        await release_calls.wait()
        return {'content': '取消之后的结果'}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, JOBS)
    isolated_worker(monkeypatch, environment)
    from app.workers import task_worker

    async def exercise():
        worker = asyncio.create_task(task_worker.process_one(owner_engine))
        try:
            await asyncio.wait_for(arrived.wait(), timeout=12)
            cancelled = await asyncio.to_thread(member.post, f'/api/v1/task-runs/{run["id"]}/cancel')
            assert ok(cancelled)['status'] == 'cancelled'
        finally:
            release_calls.set()
            await worker

    asyncio.run(exercise())
    result = get(member, run['id'])
    assert result['status'] == 'cancelled' and set(started) == {'分类', '核对'}
    assert all(item['status'] == 'cancelled' for item in result['team_members'])
    assert '取消之后的结果' not in json.dumps(result, ensure_ascii=False)


def test_revoked_optional_member_discards_inflight_result_and_team_can_finish(environment, owner_engine, monkeypatch):
    admin, member, model, lead, release, (_, first_path, first, _, _) = team(environment)
    run = start(member, model, lead, release)

    async def text_call(snapshot, instruction, task, context, **options):
        if task == '分类':
            response = await asyncio.to_thread(admin.post, f'{first_path}/{first["release_id"]}/revoke',
                                               json={'reason': '执行中撤回该成员'})
            ok(response)
            return {'content': '撤回后返回的内容'}
        return {'content': '核对已完成'}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, [{**JOBS[1], 'required': False}, JOBS[2]])
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    result = get(member, run['id'])
    assert result['status'] == 'completed', result
    members = {item['step_key']: item for item in result['team_members']}
    assert members['classify']['status'] == 'failed' and members['classify']['error_code'] == 'EXPERT_RELEASE_REVOKED'
    assert members['check']['status'] == 'completed'
    assert '撤回后返回的内容' not in json.dumps(result, ensure_ascii=False)


def test_expired_parent_lease_recovers_from_persisted_members(environment, owner_engine, monkeypatch):
    from sqlalchemy import func, update
    from sqlalchemy.orm import Session
    from app.models.tasks import TaskJob
    from app.workers import task_worker

    _, member, model, lead, release, _ = team(environment)
    run = start(member, model, lead, release)
    started = asyncio.Event()
    calls = []

    async def text_call(snapshot, instruction, task, context, **options):
        calls.append(task)
        if task == '核对' and calls.count(task) == 1:
            started.set()
            await asyncio.Event().wait()
        return {'content': task + '已完成'}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, JOBS)
    isolated_worker(monkeypatch, environment)
    job = task_worker.claim(owner_engine)

    async def interrupted_worker():
        worker = asyncio.create_task(task_worker.execute(job))
        try:
            await asyncio.wait_for(started.wait(), timeout=12)
            async with asyncio.timeout(10):
                while True:
                    progress = await asyncio.to_thread(get, member, run['id'])
                    if any(item['step_key'] == 'classify' and item['status'] == 'completed' for item in progress['team_members']):
                        break
                    await asyncio.sleep(.05)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(interrupted_worker())
    with Session(owner_engine) as db, db.begin():
        db.execute(update(TaskJob).where(TaskJob.id == job['id']).values(lease_until=func.clock_timestamp()))
    work(owner_engine)
    interrupted = get(member, run['id'])
    assert interrupted['last_error_code'] == 'EXECUTION_RECOVERY_REQUIRED' and interrupted['can_retry']
    ok(member.post(f'/api/v1/task-runs/{run["id"]}/retry'))
    work(owner_engine)
    assert get(member, run['id'])['status'] == 'completed'
    assert calls.count('分类') == 1 and calls.count('核对') == 2 and calls[-1] == '汇总'
