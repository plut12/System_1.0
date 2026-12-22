"""离线复现成员超长、重写、权限撤销及依赖阻断。无需数据库或模型服务。"""
import asyncio
from contextlib import nullcontext
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.integrations.models import ModelCallError, ModelConnection
from app.modules.agents import document_workspace, team_response
from app.services import task_runs, team_runs


def request_for(content, key='project-midterm-team', code='T02', version='1.0.1'):
    return {
        'content': content,
        'history': [{'content': '成员各作5字内短评。'}],
        '_expert': {
            'key': key, 'research_code': code, 'team_execution': 'parallel',
            'package': {'name': key, 'version': version},
            'expert_release': {'agent_key': key, 'release_id': str(uuid4()), 'expert_type': 'team'},
        },
    }


@pytest.mark.parametrize('content, expected', [
    ('成员各作100字内短评。负责人另存一份600字内报告。', 100),
    ('成员各作55字内短评。负责人另存一份600字内报告。', 55),
    ('每位成员的意见不得超过 80 个字。', 80),
    ('每人最多 ６０ 字。', 60),
    ('每位专家限五十个汉字。', 50),
    ('成员的意见控制在一百二十字以内。', 120),
    ('每份短评≤45字。', 45),
    ('每个专家控制在120字以内。', 120),
    ('每名成员限2000字。', team_response.COORDINATOR_CHARS),
    ('先请成员核对，再由负责人汇总成600字内报告。', 100),
    ('发给成员的原文摘录限 90 字。', 100),
    ('成员至少回复30字。', 100),
    ('成员的短评不要少于50字。', 100),
])
def test_only_extract_the_member_limit(content, expected):
    assert team_response.member_limit(request_for(content)) == expected


def test_pinned_legacy_and_unrelated_teams_keep_their_own_defaults():
    assert team_response.member_limit(request_for('一份600字内报告', version='1.0.0')) == 300
    assert team_response.member_limit(request_for('成员各作100字内短评', version='1.0.0')) == 100
    assert team_response.member_limit(request_for('成员各作100字内短评', key='outside-team')) is None
    assert team_response.member_limit(request_for('成员各作100字内短评', code=None)) is None
    assert team_response.member_limit(request_for('成员各作100字内短评', code='T01')) is None
    assert team_response.member_limit({}) is None


@pytest.mark.parametrize('outcome', ['complete', 'too_long', 'revoked'])
def test_short_comment_checkpoints_and_dependencies(monkeypatch, outcome):
    request = request_for('每名成员限40字。只有负责人能见的备注。')
    run = SimpleNamespace(state={}, request=request)
    action_id = uuid4()
    excerpt = '表 D 第4行，合格率为99.95%，尚无签署结论。'
    jobs = [{'id': key, 'member_key': key, 'task': key, 'context': excerpt, 'after': after, 'required': True}
            for key, after in [('result', []), ('audit', ['result'])]]
    rows = [SimpleNamespace(id=uuid4(), action_id=action_id, step_key=step['id'], member_key=step['member_key'],
                            member_name=step['member_key'], member_release_id=None, required=True, status='queued',
                            error_code=None, dependencies=step['after'], attempts=0, output=None) for step in jobs]
    action = SimpleNamespace(id=action_id, arguments={
        'jobs': jobs, '_roles': {row.member_key: {'instructions': '仅对读证据。'} for row in rows}})
    db = SimpleNamespace(get=lambda model, ident: next(row for row in rows if row.id == ident))
    events, calls = [], []
    monkeypatch.setattr(team_runs, 'SessionFactory', SimpleNamespace(begin=lambda: nullcontext(db)))
    monkeypatch.setattr(document_workspace, 'operation', lambda *args: (run, action))
    monkeypatch.setattr(team_runs, '_rows', lambda *args: rows)
    monkeypatch.setattr(task_runs, 'event', lambda db, run, kind, data: events.append((kind, data)))

    def check(db, run, role):
        if outcome == 'revoked' and rows[0].attempts == 2:
            raise ModelCallError('AGENT_DEFINITION_DISABLED', '成员停用')

    monkeypatch.setattr(team_runs, '_check_member', check)
    long_answer = '不应转发' * 9 + '合格率99.95%，尚无签署结论。'
    valid_answer = '表 D 第4行合格率99.95%，尚无签署结论。'

    async def stream(connection, messages, **kwargs):
        system, user = (m['content'] for m in messages)
        assert '全文最多 40 字' in system and '没有文件、网络' in system
        assert '只有负责人能见' not in system + user and '不应转发' not in system + user
        data = json.loads(user)
        calls.append(data['task'])
        context = json.loads(data['context'])
        assert context['provided_context'] == excerpt
        if data['task'] == 'result':
            assert not context['dependency_results']
            assert ('上次返回' in system) == (len(calls) == 2)
            content = long_answer if len(calls) == 1 or outcome == 'too_long' else valid_answer
        else:
            assert context['dependency_results'] == [{'id': 'result', 'member': 'result', 'output': valid_answer}]
            content = '签署情况待核。'
        yield {'type': 'delta', 'text': content}
        yield {'type': 'result', 'finish_reason': 'stop', 'diagnostics': {'output_tokens': 12}}

    snapshot = {'request': request, '_stream': stream, 'window': 32768,
                'connection': ModelConnection('api', 'chat', 'http://model.test', 'test-model')}
    job = team_runs.execute({}, snapshot, {'id': action_id})
    if outcome == 'complete':
        result = team_runs.coordinator_result(asyncio.run(job))
        assert [m['output'] for m in result['members']] == [valid_answer, '签署情况待核。']
        assert not any(m['excerpt_only'] for m in result['members'])
        assert calls == ['result', 'result', 'audit']
    else:
        with pytest.raises(ModelCallError) as error:
            asyncio.run(job)
        assert error.value.code == 'TEAM_REQUIRED_MEMBER_FAILED'
        assert rows[0].status == 'failed' and rows[0].output is None
        assert rows[1].status == 'blocked' and rows[1].attempts == 0
        assert rows[0].error_code == ('AGENT_DEFINITION_DISABLED' if outcome == 'revoked' else 'TASK_OUTPUT_TOO_LARGE')
        assert len(calls) == (1 if outcome == 'revoked' else 2)
        assert not team_runs.retry_possible([team_runs.public(row) for row in rows], str(action_id))
    measured = [data['metrics'] for kind, data in events if kind == 'model_measured']
    assert len(measured) == len(calls) and all(item['output_tokens'] == 12 for item in measured)
    assert measured[0]['received_characters'] == len(long_answer)
    assert measured[0]['outcome'] == 'failed' and '不应转发' not in str(events)
