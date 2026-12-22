"""真实任务和发布链路，外部服务与上游模型均使用受控传输。"""

import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.models.tasks import TaskRun
from tests.test_autonomous_tasks import (
    PLAN,
    get,
    isolated_worker,
    reply,
    respond,
    setup,
    work,
)
from tests.test_chat_runs import mocked
from tests.test_expert_releases import new_agent, ok, preview
from tests.test_integration_api import BASE, configure, link, remote

__all__ = ['remote']  # 复用连接协议测试的远程服务夹具。

ANSWER = '据项目台账，记录已整理完毕。'


def source(member, binding):
    return ok(
        member.post(BASE + '/ledger/read', json={'connection_id': binding, 'action': 'read', 'resource': 'A101'})
    )['id']


def request_for(ref):
    return {'content': '请整理选中材料', 'client_request_id': str(uuid4()), 'integration_source_id': ref}


@pytest.mark.parametrize('expert', [False, True])
def test_source_run_and_revocation(environment, remote, owner_engine, monkeypatch, expert):
    admin, member, model, conv = setup(environment)
    configure(admin, approved_actions=['read'], model_ids=[model['id']])
    binding = link(member)
    body = request_for(source(member, binding))
    if expert:
        agent = new_agent(admin)
        path, _ = preview(admin, agent)
        opts = ok(admin.post(path + '/preview', json={'expected_version': agent['version']}))
        (key,) = [v['key'] for v in opts['tool_options'] if v['key'].startswith('external_')]
        assert key not in opts['tool_keys']
        for tools in (['read_file'], [key]):
            path, release = preview(admin, agent, tools)
            current = ok(admin.post(path, json=release), 201)
            convo = ok(
                member.post(
                    '/api/v1/conversations',
                    json={
                        'agent_key': agent['key'],
                        'model_config_id': model['id'],
                        'expected_expert_release_id': current['release_id'],
                        'client_request_id': str(uuid4()),
                    },
                ),
                201,
            )
            conv = convo['id']
            body['expected_expert_release_id'] = current['release_id']
            if key not in tools:
                denied = member.post(f'/api/v1/conversations/{conv}/task-runs', json=body)
                assert denied.status_code == 409 and denied.json()['error']['code'] == 'INTEGRATION_EXPERT'

    url = f'/api/v1/conversations/{conv}'
    start = url + '/task-runs'
    isolated_worker(monkeypatch, environment)
    calls = []

    def decide(request):
        data = json.loads(request.content)
        context = json.loads(data['messages'][1]['content'])
        calls.append(context)
        if '独立交付检查员' in data['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if not context['tasks']:
            return reply({'action': 'plan', 'summary': '整理台账', 'tasks': PLAN})
        if context['tasks'][0]['status'] != 'completed':
            return reply(
                {
                    'action': 'update_tasks',
                    'summary': '完成',
                    'tasks': [{**context['tasks'][0], 'status': 'completed'}],
                }
            )
        return reply({'action': 'reflect', 'summary': '检查', 'arguments': {'candidate': ANSWER}})

    mocked(monkeypatch, decide)
    ident = ok(member.post(start, json=body), 201)['id']
    assert ok(member.post(start, json=body), 201)['id'] == ident
    work(owner_engine)
    run = get(member, ident)
    if run['status'] == 'waiting_plan':
        respond(member, run, 'approve')
        work(owner_engine)
        run = get(member, ident)
    assert (run['status'], run.get('last_error_code')) == ('completed', None)
    assert calls and remote.reads == ['A101', 'A101']
    for context in calls:
        user = context['request']
        assert user['external_source']['text'] == '台账记录正文'
        assert not user['history'] and '_integration' not in user
        assert not any(
            context.get(k)
            for k in ('available_tools', 'available_skills', 'available_agents', 'discoverable_tools')
        )
    with Session(owner_engine) as db:
        task = db.get(TaskRun, UUID(ident))
        assert task.request['_integration'] == body['integration_source_id']
        assert 'external_source' not in task.request
    assert member.post(start, json={**body, 'client_request_id': str(uuid4())}).status_code == 409
    answer = ok(member.get(url + '/messages'))['items'][-1]
    assert ANSWER in answer['content'] and answer['run']['integration']['service'] == 'ledger'
    path = BASE + '/sources/' + body['integration_source_id']
    copy = ok(member.get(path))
    assert copy['text'] == '台账记录正文' and '_resource' not in copy
    assert environment.client('one_admin').get(path).status_code == 404
    ok(member.post(BASE + '/ledger/disconnect', json={'connection_id': binding}))
    assert member.get(path).status_code == 403
    assert member.get('/api/v1/task-runs/' + ident).status_code == 403
    masked = ok(member.get(url + '/messages'))['items'][-1]
    assert ANSWER not in masked['content'] and masked['run']['file_unavailable']


def test_model_whitelist_and_queued_revocation(environment, remote, owner_engine, monkeypatch):
    admin, member, model, conv = setup(environment)
    start = f'/api/v1/conversations/{conv}/task-runs'
    configure(admin, approved_actions=['read'])
    body = request_for(source(member, link(member)))
    assert member.post(start, json=body).status_code == 409
    configure(admin, approved_actions=['read'], model_ids=[model['id']])
    body = request_for(source(member, link(member)))
    assert member.post(start, json={**body, 'attachment_ids': [str(uuid4())]}).status_code == 422
    remote.content = '新版本台账'
    mismatch = member.post(start, json=body)
    assert mismatch.status_code == 409 and mismatch.json()['error']['code'] == 'INTEGRATION_CHANGED'
    remote.content = '台账记录正文'
    remote.read_error = 'denied'
    assert member.post(start, json=body).status_code == 403
    remote.read_error = None
    ident = ok(member.post(start, json=body), 201)['id']
    configure(admin, enabled=False)
    calls = []
    mocked(monkeypatch, lambda request: calls.append(True))
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    assert not calls
    with Session(owner_engine) as db:
        task = db.get(TaskRun, UUID(ident))
        assert (task.status, task.last_error_code) == ('failed', 'INTEGRATION_REVOKED')
