"""三团按发布包内的流程模板分派。仅替换模型 HTTP 响应，任务和成员检查点由 Worker 实际执行。"""
import json
from collections import Counter
from uuid import uuid4

import pytest

from app.modules.agents.bundled_experts import sources
from tests.test_autonomous_tasks import get, isolated_worker, reply, work
from tests.test_chat_runs import configured, mocked
from tests.test_expert_releases import ok
from tests.test_workbuddy_attachments import upload

pytestmark = pytest.mark.current_experts
BASE = '/api/v1/admin/expert-bundles/teams'
INITIATION = 'project-initiation-team'
MIDTERM = 'project-midterm-team'
CLOSEOUT = 'project-closeout-team'
CASES = [
    (INITIATION, 'application', 4, '指南 V1 第1条要求一年内交付，采集需两年，尚未批复。', '周期冲突，暂不设生效指标。'),
    (INITIATION, 'opening', 3, '批复 V1 第2条要求不少于1000条，开题稿第3条拟按编号去重。', '去重属于计划，尚无实测。'),
    (INITIATION, 'joint', 6, '申报稿 V1 列两项成果，生效批复第2条只含目录，开题稿仍列两项。', '保留申报差异，只按批复核对目录。'),
    (MIDTERM, 'midterm', 6, '核算表 V1 第1行核定980条，任务书要求1000条，单项进度98%。', '98%仅适用于本项。'),
    (CLOSEOUT, 'closeout', 6, '清单 V2 第1项的交付物已签收，未附验收结论，确认版缺章。', '待补签章和验收意见。'),
]


def publish_teams(admin, member):
    plan = ok(admin.get(BASE + '/preview'))
    assert plan['can_publish']
    assert ok(admin.post(BASE + '/publish', json={'expected_digest': plan['digest']})) == {'published': 3}
    cards = {key: ok(member.get('/api/v1/agents/catalog/' + key)) for key in (INITIATION, MIDTERM, CLOSEOUT)}
    for card in cards.values():
        assert (card['source_kind'], card['expert_type'], card['team_execution']) == ('package', 'team', 'parallel')
        assert len(card['members']) == 6
    # 即使 R12 在每个团里同名，仍是三个分别固定的包内角色。
    assert len({role['key'] for card in cards.values() for role in card['members']}) == 18
    return cards


@pytest.mark.parametrize('team,branch,count,excerpt,answer', CASES, ids=[row[1] for row in CASES])
def test_bundle_team_runs_declared_workflow(environment, owner_engine, monkeypatch, team, branch, count, excerpt, answer):
    admin, member, model, _ = configured(environment, 'api')
    cards = publish_teams(admin, member)
    card = cards[team]
    foreign = cards[MIDTERM if team == INITIATION else INITIATION]['members'][-1]['key']
    package = next(item.plugin.parsed for item in sources('teams') if item.key == team)
    roles = {a['source_name']: a for a in package['agents'] if not a['is_entry']}
    skill, = package['skills']
    workflow = skill['base_path'] + '/references/workflows.json'
    expected = json.loads(package['files'][workflow])[branch]['jobs']
    assert len(expected) == count and all(job['required'] for job in expected)
    assert len({job['member_key'] for job in expected}) == count
    if count == 6:
        assert {job['member_key'] for job in expected} == roles.keys()

    attached = upload(member, '虚构项目摘录.txt', (excerpt + '\n附注只给负责人。').encode())
    conversation = ok(member.post('/api/v1/conversations', json={
        'agent_key': team, 'model_config_id': model['id'], 'expected_expert_release_id': card['release_id'],
        'client_request_id': str(uuid4())}), 201)
    length_request = '成员各作60字内短评。' if branch == 'joint' else ''
    run = ok(member.post(f'/api/v1/conversations/{conversation["id"]}/task-runs', json={
        'client_request_id': str(uuid4()), 'expected_expert_release_id': card['release_id'],
        'content': f'请按 {branch} 分工联审附件。仅向成员转交首行短摘录。{length_request}请在对话中交付意见。',
        'attachment_ids': [attached['id']]}), 201)

    calls = Counter()
    reviews = []
    mapping = {}
    by_id = {job['id']: job for job in expected}

    def opinion(step):
        return step + ' 已核对首行。' + (answer if step == 'audit' else '')

    def child(instruction, data):
        job, = [j for j in expected if j['task'] == data['task']]
        step = job['id']
        calls[step] += 1
        assert roles[job['member_key']]['instructions'] in instruction
        assert skill['instructions'] not in instruction
        assert f"全文最多 {60 if branch == 'joint' else 100} 字" in instruction
        assert json.loads(data['context']) == {
            'provided_context': excerpt,
            'dependency_results': [
                {'id': parent, 'member': mapping[by_id[parent]['member_key']], 'output': opinion(parent)}
                for parent in job['after']],
        }
        # 首次核算模拟超长响应。数据库应保留已完成步骤，且不把截断内容传给后续成员。
        if branch == 'midterm' and step == 'results' and calls[step] == 1:
            return reply('长' * 2401)
        if branch == 'joint' and step == 'topic':
            if calls[step] == 1:
                return reply('待查' * 29 + '1000条未核实。')
            assert '上次返回' in instruction and '1000条未核实' not in instruction
        return reply(opinion(step))

    def model_reply(request):
        messages = json.loads(request.content)['messages']
        instruction = messages[0]['content']
        data = json.loads(messages[1]['content'])
        if 'task' in data and 'context' in data:
            return child(instruction, data)
        if '独立交付检查员' in instruction:
            activity = data['research_coverage']
            assert workflow in activity['read_package_resource']
            assert {s['step']: s['status'] for s in activity['team_steps']} == {key: 'completed' for key in by_id}
            reviews.append(data['candidate'])
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})

        assert skill['instructions'] in instruction
        assert data['package']['name'] == team and workflow in data['package']['resource_paths']
        observations = data['observations']
        seen = {item.get('name'): item for item in observations}
        task = data['tasks'][0]
        if task['status'] == 'completed':
            return reply({'action': 'reflect', 'summary': '复核交付', 'arguments': {'candidate': answer}})
        if 'delegate_team' in seen:
            batch = seen['delegate_team']
            result = batch['result']
            rows = (json.loads(result) if isinstance(result, str) else result)['members']
            assert {r['step_key']: r['output'] for r in rows} == {key: opinion(key) for key in by_id}
            return reply({'action': 'update_tasks', 'summary': '成员结果已核实', 'changes': [
                {'task_id': task['id'], 'status': 'completed', 'evidence_action_ids': [batch['id']]}]})

        assert data['research_coverage']['files'][0]['status'] == 'complete'
        first_line = json.loads(seen['read_file']['result'])['content']
        assert excerpt in first_line
        tools = {item['name'] for item in data['available_tools']}
        assert 'delegate_team' in tools
        if 'read_package_resource' not in seen:
            if 'read_package_resource' not in tools:
                return reply({'action': 'focus_tools', 'summary': '查看包内资料工具',
                              'arguments': {'tools': ['read_package_resource']}})
            return reply({'action': 'tool', 'name': 'read_package_resource', 'summary': '查阅本团分工模板',
                          'arguments': {'path': workflow}})
        resource = json.loads(seen['read_package_resource']['result'])
        jobs = json.loads(resource['content'])[branch]['jobs']
        assert jobs == expected
        mapping.update({role['source_name']: role['key'] for role in data['available_agents']})
        assert mapping.keys() == roles.keys() and set(mapping.values()) == {r['key'] for r in card['members']}
        if not any(obs.get('rejected_action') == 'TASK_TOOL_ARGUMENTS' for obs in observations):
            # 同组织另一个真实专家团里的审校员也不能跨包借用。
            selected = [{**jobs[-1], 'member_key': foreign, 'after': []}]
        else:
            selected = [{**j, 'member_key': mapping[j['member_key']], 'context': excerpt} for j in jobs]
        return reply({'action': 'tool', 'name': 'delegate_team', 'summary': '按流程核对材料',
                      'arguments': {'jobs': selected}})

    # Worker 会统一处理模型错误，在测试进程保留断言位置，避免将模拟器错误误判为运行时故障。
    failures = []
    def checked_reply(request):
        try:
            return model_reply(request)
        except Exception as exc:
            failures.append(exc)
            raise

    mocked(monkeypatch, checked_reply)
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    if failures:
        raise failures[0]
    result = get(member, run['id'])
    if branch == 'midterm':
        assert result['status'] == 'failed' and result['last_error_code'] == 'TEAM_REQUIRED_MEMBER_FAILED'
        assert not reviews and not result['state'].get('final')
        before = {r['step_key']: r for r in result['team_members']}
        assert {key: row['status'] for key, row in before.items()} == {
            'baseline': 'completed', 'method': 'completed', 'events': 'completed',
            'results': 'failed', 'progress': 'blocked', 'audit': 'blocked'}
        assert before['results']['error_code'] == 'TASK_OUTPUT_TOO_LARGE'
        assert not calls['progress'] and not calls['audit']
        ok(member.post(f'/api/v1/task-runs/{run["id"]}/retry'))
        work(owner_engine)
        result = get(member, run['id'])
        assert {row['step_key']: row['id'] for row in result['team_members']} == {k: v['id'] for k, v in before.items()}

    assert result['status'] == 'completed', result['last_error_code']
    assert reviews == [answer] and result['state']['final'] == answer
    assert result['expert']['release_id'] == card['release_id']
    assert any(ev['type'] == 'action_rejected' and ev['code'] == 'TASK_TOOL_ARGUMENTS' for ev in result['events'])
    assert len(result['team_members']) == count
    for row in result['team_members']:
        job = by_id[row['step_key']]
        assert row['member_key'] == mapping[job['member_key']] != foreign
        assert row['after'] == job['after'] and row['required'] and row['status'] == 'completed'
        retried = (branch, job['id']) in {('midterm', 'results'), ('joint', 'topic')}
        assert row['attempts'] == calls[job['id']] == (2 if retried else 1)
