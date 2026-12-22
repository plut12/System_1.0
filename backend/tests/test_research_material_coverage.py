"""五位科研专家按本轮附件和实际成功读取范围交付，不能按预读次数判断完整性。"""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.modules.agents import research_coverage
from app.modules.agents.loop_memory import durable_context

pytestmark = pytest.mark.current_experts


def _request(key='project-mandate'):
    return {'_expert': {'key': key, 'executor_key': 'workbuddy', 'package': {},
            'research_code': research_coverage.EXPERT_CODES.get(key),
            'expert_release': {'agent_key': key, 'release_id': 'version', 'expert_type': 'agent'}},
            'attachments': [{'id': 'chosen', 'sha256': 'original'}]}


def _read(start=0, count=100, *, ident='chosen', sha='original', status='completed'):
    return SimpleNamespace(id=uuid4(), name='read_file', kind='tool', status=status,
        arguments={'file_id': ident}, result={'file_id': ident, 'name': 'private-name.txt', 'sha256': sha,
            'offset': start, 'content': 'X' * count, 'total_characters': 100})


@pytest.mark.parametrize('key', ['project-mandate', 'project-opening', 'project-docs',
                                 'project-summary', 'project-evidence-audit'])
def test_only_native_releases_with_this_turn_attachments(key):
    request = _request(key)
    initial = research_coverage.report(request, {})
    assert initial['manual_review_required'] and initial['files'][0]['status'] == 'pending'
    for change in ({'executor_key': 'another'}, {'research_code': None}, {'package': {'id': 'imported'}}, {'expert_release': {}},
                   {'expert_release': {'agent_key': key, 'release_id': 'version', 'expert_type': 'team'}}):
        assert research_coverage.report({**request, '_expert': {**request['_expert'], **change}}, {}) is None
    assert research_coverage.report({**request, 'attachments': []}, {}) is None
    assert research_coverage.report(_request('other'), {}) is None
    assert research_coverage.report({'attachments': request['attachments']}, {}) is None


def test_partial_and_complete_match_durable_progress_without_other_workspace_material():
    reads = [_read(0, 20), _read(10, 20), _read(40, 10), _read(70, 30),
             _read(0, 100, status='failed'), _read(ident='other-workspace-file')]
    report = research_coverage.report(_request(), {}, actions=reads)
    progress = durable_context(reads)['file_read_progress']
    assert report == research_coverage.report(_request(), {'_attachments_prepared': ['chosen']}, progress=progress)
    assert report['files'] == [{'index': 1, 'file_id': 'chosen', 'attempted': True, 'status': 'partial',
        'ranges': [[0, 30], [40, 50], [70, 100]], 'unread_ranges': [[30, 40], [50, 70]],
        'total_characters': 100, 'covered_characters': 70, 'next_unread_offset': 30}]
    assert '人工复核' in report['summary']
    assert all(value not in str(report) for value in ['other-workspace-file', 'private-name', 'original', 'XXXXX'])
    compact = research_coverage.for_model(report)
    assert compact['files'][0]['next_unread_offset'] == 30 and 'ranges' not in compact['files'][0]
    final = research_coverage.report(_request(), {}, actions=[*reads, _read(30, 40)])['files'][0]
    assert final['status'] == 'complete' and final['covered_characters'] == 100
    assert final['next_unread_offset'] is None and final['unread_ranges'] == []


def test_prepared_empty_failed_or_changed_never_counts_as_complete():
    failed = research_coverage.report(_request(), {}, actions=[_read(status='failed')])
    assert failed == research_coverage.report(_request(), {'_attachments_prepared': ['chosen']}, progress=[])
    assert failed['files'][0]['status'] == 'unread'
    empty = research_coverage.report(_request(), {}, actions=[_read(count=0)])['files'][0]
    assert empty['status'] == 'unread' and empty['unread_ranges'] == [[0, 100]]
    stale = research_coverage.report(_request(), {}, actions=[_read(), _read(sha='other')])['files'][0]
    assert stale['status'] == 'version_changed' and not stale['ranges'] and not stale['covered_characters']


def partial_delivery(environment, owner_engine, monkeypatch):
    from tests.test_autonomous_tasks import get, isolated_worker, reply, work
    from tests.test_chat_runs import configured, mocked
    from tests.test_expert_releases import ok
    from tests.test_research_experts import action, preview

    admin, member, model, _ = configured(environment, 'api')
    action(admin, action(admin, preview(admin)), 'publish')
    card = ok(member.get('/api/v1/agents/catalog/project-mandate'))
    expected = {'expected_expert_release_id': card['release_id']}
    conv = ok(member.post('/api/v1/conversations', json={**expected, 'agent_key': card['key'],
        'model_config_id': model['id'], 'client_request_id': str(uuid4())}), 201)
    file = member.post('/api/v1/files', files={'file': ('source.txt', b'ABCD' * 4000, 'text/plain')}).json()
    run = ok(member.post(f'/api/v1/conversations/{conv["id"]}/task-runs', json={**expected,
        'content': '仅核对开头，说明未读范围。', 'attachment_ids': [file['id']], 'client_request_id': str(uuid4())}), 201)
    assert run['state']['research_coverage']['files'][0]['status'] == 'pending'
    reviewed = []

    def model_reply(request):
        messages = json.loads(request.content)['messages']
        instruction = messages[0]['content']
        payload = json.loads(messages[1]['content'])
        entry = payload['research_coverage']['files'][0]
        assert entry['status'] == 'partial' and entry['next_unread_offset'] == 10000
        if '独立交付检查员' in instruction:
            assert '局部核对' in instruction and '不得通过' in instruction
            reviewed.append(payload['candidate'])
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        observation = next(item for item in payload['observations'] if item.get('name') == 'read_file')
        result = json.loads(observation['result'])
        assert result['visible_range'] == [0, 1000] and result['excerpt_only']
        if payload['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '完成局部核对',
                          'tasks': [{**payload['tasks'][0], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '检查', 'arguments': {'candidate': '开头为 ABCD，余文未核。'}})

    mocked(monkeypatch, model_reply)
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    result = get(member, run['id'])
    assert result['status'] == 'completed' and reviewed == ['开头为 ABCD，余文未核。']
    coverage = result['state']['research_coverage']
    assert coverage['manual_review_required'] and coverage['files'][0]['ranges'] == [[0, 10000]]
    # read_file 按带段落定位符的解析文本计数，不能用上传文件的字节数作为终点。
    total = next(item['result']['total_characters'] for item in result['actions'] if item['name'] == 'read_file')
    assert total == len('[段落 1]\n') + 16000
    assert coverage['files'][0]['unread_ranges'] == [[10000, total]]
    return member, run


def test_partial_delivery_keeps_coverage_in_decision_review_and_api(environment, owner_engine, monkeypatch):
    from app.services import task_runs
    from tests.test_autonomous_tasks import get

    member, run = partial_delivery(environment, owner_engine, monkeypatch)
    monkeypatch.setattr(task_runs, 'permissions', lambda *_: {'chat:use', 'agents:use'})
    restricted = get(member, run['id'])
    assert 'research_coverage' not in restricted['state']
    assert all(not item['result'] and not item['arguments'] for item in restricted['actions'] if item['kind'] == 'tool')
