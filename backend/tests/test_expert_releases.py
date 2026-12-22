"""覆盖专家发布、兼容召唤、版本固定及后台撤回校验。"""
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from tests.test_autonomous_tasks import get, isolated_worker, reply, work
from tests.test_chat_runs import configured, mocked
from tests.test_workbuddy_runtime import import_archive, team_archive

pytestmark = pytest.mark.current_experts


def ok(result, status=200):
    assert result.status_code == status, result.text
    return result.json()


def new_agent(admin, **kwargs):
    return ok(admin.post('/api/v1/admin/agents', json={'key': 'release-review', 'name': '资料审校',
        'executor_key': 'workbuddy', 'instructions': 'RELEASE_ONE 使用真实资料。', 'is_enabled': True,
        **kwargs}), 201)


def preview(admin, agent, tools=None, **options):
    path = f'/api/v1/admin/agents/{agent["id"]}/releases'
    body = {'expected_version': agent['version'], 'tool_keys': tools, **options}
    staged = ok(admin.post(path + '/preview', json=body))
    return path, {**body, 'expected_dependency_digest': staged['expected_dependency_digest'], 'client_request_id': str(uuid4())}


def test_release_freezes_new_conversation_and_turn_and_recovers_lost_create(environment, owner_engine, monkeypatch):
    admin, member, model, ordinary = configured(environment, 'api')
    assert ok(member.get('/api/v1/agents/catalog'))['items'] == []
    agent = new_agent(admin)
    path, request = preview(admin, agent, ['read_file'])
    initial = ok(admin.post(path, json=request), 201)
    assert ok(admin.post(path, json=request), 201)['release_id'] == initial['release_id']
    assert environment.client('two_admin').get(path).status_code == 404
    assert member.get(path).status_code == 403
    assert ok(member.post('/api/v1/agents/release-review/prepare', json={'expected_release_id': initial['release_id']}))['launchable']
    create = {'agent_key': agent['key'], 'model_config_id': model['id'], 'expected_expert_release_id': initial['release_id'],
              'client_request_id': str(uuid4())}
    conversation = ok(member.post('/api/v1/conversations', json=create), 201)
    assert conversation['expert']['release_id'] == initial['release_id']
    updated = ok(admin.patch(f'/api/v1/admin/agents/{agent["id"]}', json={'expected_version': 1,
        'name': '资料审校二版', 'instructions': 'RELEASE_TWO 逐条列出问题。'}))
    card = ok(member.get('/api/v1/agents/catalog/release-review'))
    assert card['name'] == agent['name'] and card['release_id'] == initial['release_id']
    _, next_request = preview(admin, updated, ['save_markdown'])
    two = ok(admin.post(path, json=next_request), 201)
    assert ok(member.post('/api/v1/conversations', json=create), 201)['id'] == conversation['id']
    assert member.post('/api/v1/conversations', json={**create, 'client_request_id': str(uuid4())}).status_code == 409
    query = f'/api/v1/agents/manuscript/options?agent_key={agent["key"]}&conversation_id={conversation["id"]}'
    options = ok(member.get(query))
    assert options['agent_name'] == agent['name'] and options['current_release_id'] == two['release_id']

    def model_reply(request):
        data = json.loads(request.content)
        instruction = data['messages'][0]['content']
        if '独立交付检查员' in instruction:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'}, 'api')
        assert 'RELEASE_ONE' in instruction and 'RELEASE_TWO' not in instruction
        context = json.loads(data['messages'][1]['content'])
        if context['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '完成', 'tasks': [{**context['tasks'][0], 'status': 'completed'}]}, 'api')
        return reply({'action': 'reflect', 'summary': '检查', 'arguments': {'candidate': '报告已逐条核对证据。'}}, 'api')

    mocked(monkeypatch, model_reply)
    isolated_worker(monkeypatch, environment)
    url = f'/api/v1/conversations/{conversation["id"]}/task-runs'
    for turn in range(2):
        payload = {'content': f'检查报告 {turn + 1}', 'client_request_id': str(uuid4()),
                   'expected_expert_release_id': initial['release_id']}
        run = ok(member.post(url, json=payload), 201)
        assert run['expert']['release_id'] == initial['release_id']
        work(owner_engine)
        assert get(member, run['id'])['status'] == 'completed'
        with Session(owner_engine) as db:
            saved = db.get(TaskRun, UUID(run['id']))
            assert saved.request['_expert']['tool_keys'] == ['read_file']
    card = ok(member.get('/api/v1/agents/catalog/release-review'))
    selected = {'kind': 'expert', 'key': agent['key'], 'definition_id': agent['id'], 'version': int(card['version']), 'release_id': two['release_id']}
    task = ok(member.post(f'/api/v1/conversations/{ordinary}/task-runs',
        json={'content': '仅本轮审校', 'client_request_id': str(uuid4()), 'selection': selected}), 201)
    assert task['expert']['release_id'] == two['release_id']
    assert ok(member.get(f'/api/v1/conversations/{ordinary}'))['expert_release_id'] is None

    ok(admin.post(f'{path}/{two["release_id"]}/revoke', json={'reason': '测试撤回'}))
    work(owner_engine)
    failed = get(member, task['id'])
    assert failed['last_error_code'] == 'EXPERT_RELEASE_REVOKED' and not failed['can_retry']
    assert member.post(f'/api/v1/task-runs/{task["id"]}/retry').status_code == 409
    assert member.get('/api/v1/agents/catalog/release-review').status_code == 404
    ok(admin.post(f'{path}/{initial["release_id"]}/activate', json={'expected_current_release_id': two['release_id']}))
    assert ok(member.get('/api/v1/agents/catalog/release-review'))['release_id'] == initial['release_id']


def test_release_preview_detects_skill_changes_and_unregistered_tools(environment):
    admin = environment.client('one_admin')
    skill = ok(admin.post('/api/v1/admin/skills', json={'key': 'release-method', 'name': '评阅规程',
        'instructions': '版本一', 'is_enabled': True}), 201)
    agent = new_agent(admin, skill_ids=[skill['id']])
    path, body = preview(admin, agent)
    assert admin.post(path + '/preview', json={'expected_version': 1, 'tool_keys': ['missing']}).status_code == 422
    ok(admin.patch(f'/api/v1/admin/skills/{skill["id"]}', json={'expected_version': skill['version'], 'instructions': '版本二'}))
    result = admin.post(path, json=body)
    assert result.status_code == 409 and result.json()['error']['code'] == 'EXPERT_RELEASE_PREVIEW_CHANGED'


def test_package_revision_keeps_published_team_and_skill_resources(environment, owner_engine):
    admin, member, model, _ = configured(environment, 'api')
    imported = import_archive(admin, team_archive(b'FIRST_RESOURCE'), 'release-team')
    leader = next(agent for agent in imported['agents'] if agent['source_name'] == 'lead')
    path, body = preview(admin, {**leader, 'version': 1})
    first = ok(admin.post(path, json=body), 201)
    files = {'file': ('new-team.zip', team_archive(b'SECOND_RESOURCE', version='1.1.0'), 'application/zip')}
    target = {'target_agent_id': leader['id'], 'expected_version': '1'}
    package_url = '/api/v1/admin/capability-packages'
    staged = ok(admin.post(package_url + '/preview', files=files, data=target))
    assert staged['update_target']['changed_text_files'] == 2
    upload = {**target, 'expected_sha256': staged['package']['sha256']}
    applied = ok(admin.post(package_url, files=files, data=upload), 201)
    assert applied['target_agent_id'] == leader['id']
    assert ok(admin.post(package_url, files=files, data=upload), 201)['reused']
    catalog = '/api/v1/agents/catalog/' + leader['key']
    card = ok(member.get(catalog))
    assert card['release_id'] == first['release_id'] and len(card['members']) == 1
    assert card['presentation']['source_version'] == '1.0.0'
    original = ok(member.post('/api/v1/conversations', json={'agent_key': leader['key'], 'model_config_id': model['id']}), 201)
    _, body = preview(admin, {**leader, 'version': 2})
    second = ok(admin.post(path, json=body), 201)
    next_card = ok(member.get(catalog))
    assert next_card['id'] == card['id']
    assert next_card['presentation']['source_version'] == '1.1.0'
    changed = ok(member.post('/api/v1/conversations', json={'agent_key': leader['key'], 'model_config_id': model['id']}), 201)
    for conversation, release, marker in [(original, first, 'FIRST_RESOURCE'), (changed, second, 'SECOND_RESOURCE')]:
        task = ok(member.post(f'/api/v1/conversations/{conversation["id"]}/task-runs',
            json={'client_request_id': str(uuid4()), 'content': '读取已有参考资料'}), 201)
        assert task['expert']['release_id'] == release['release_id']
        with Session(owner_engine) as db:
            saved = db.get(TaskRun, UUID(task['id']))
            profile = saved.request['_expert']
            assert profile['package']['resources']['skills/method/references/guide.md'] == marker
            _, roles, _ = loop_tools.available(db, saved.org_id, {'agents:use', 'skills:use'}, profile=profile)
            assert len(roles) == 1 and roles[0]['name'] == profile['package']['agents'][0]['name']


def test_evaluation_runs_exact_release_and_limits_sandbox_tools(environment, owner_engine, monkeypatch):
    from app.modules.evaluations.paper_review import starter_dataset
    from tests.test_evaluations import create, transport, work as evaluate

    admin, _, model, _ = configured(environment)
    agent = new_agent(admin, instructions='REVIEW_RELEASE_ONE 核对证据。')
    path, body = preview(admin, agent, ['read_file', 'web_search'])
    first = ok(admin.post(path, json=body), 201)
    revised = ok(admin.patch(f'/api/v1/admin/agents/{agent["id"]}', json={'expected_version': 1,
        'instructions': 'REVIEW_RELEASE_TWO 检查引用。'}))
    _, body = preview(admin, revised, ['read_file', 'save_markdown'])
    second = ok(admin.post(path, json=body), 201)
    ok(admin.patch(f'/api/v1/admin/agents/{agent["id"]}', json={'expected_version': revised['version'],
        'instructions': 'UNPUBLISHED_DRAFT 三版。'}))
    options = ok(admin.get('/api/v1/evaluations/options'))['agents']
    choice = next(item for item in options if item['id'] == agent['id'])
    assert choice['current_release_id'] == second['release_id']
    assert [r['release_id'] for r in choice['releases']] == [second['release_id'], first['release_id']]

    fixture = starter_dataset().model_dump(mode='json')
    fixture['cases'] = fixture['cases'][:1]
    dataset = ok(admin.post('/api/v1/evaluations/datasets', json=fixture), 201)
    run, request = create(admin, agent, model, dataset, expert_release_id=first['release_id'])
    assert run['snapshot']['expert_release']['content_sha256'] == first['content_sha256']
    assert ok(admin.post('/api/v1/evaluations/runs', json=request), 201)['id'] == run['id']
    assert admin.post('/api/v1/evaluations/runs', json={**request, 'expert_release_id': second['release_id']}).status_code == 409
    calls = transport(monkeypatch)
    evaluate(environment, owner_engine)
    assert ok(admin.get('/api/v1/evaluations/runs/' + run['id']))['status'] == 'completed'
    coordinator_calls = [call for call in calls if '独立交付检查员' not in call['messages'][0]['content']]
    assert coordinator_calls
    for call in coordinator_calls:
        assert 'REVIEW_RELEASE_ONE' in call['messages'][0]['content']
        assert all(mark not in call['messages'][0]['content'] for mark in ('REVIEW_RELEASE_TWO', 'UNPUBLISHED_DRAFT'))
        data = json.loads(call['messages'][1]['content'])
        assert {tool['name'] for tool in data['available_tools']} == {'read_file'}

    default, _ = create(admin, agent, model, dataset)
    assert default['snapshot']['expert_release']['release_id'] == second['release_id']
    queued, _ = create(admin, agent, model, dataset, expert_release_id=first['release_id'])
    ok(admin.post(f'{path}/{first["release_id"]}/revoke', json={'reason': '撤回验收版本'}))
    denied = admin.post('/api/v1/evaluations/runs', json={**request, 'client_request_id': str(uuid4())})
    assert denied.status_code == 409 and denied.json()['error']['code'] == 'EXPERT_RELEASE_REVOKED'
    evaluate(environment, owner_engine)
    call_count = len(calls)
    evaluate(environment, owner_engine)
    result = ok(admin.get('/api/v1/evaluations/runs/' + queued['id']))
    assert len(calls) == call_count and result['trials'][0]['error_code'] == 'EXPERT_RELEASE_REVOKED', result
