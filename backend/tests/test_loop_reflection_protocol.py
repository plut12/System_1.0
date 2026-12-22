"""将模型的反思响应交给独立校验流程，检查格式纠正及过早结束的处理。"""
import json
from pathlib import Path

import pytest

from app.integrations.models import ModelCallError
from app.modules.agents import loop_model, loop_tools
from app.modules.agents.loop_contracts import LoopAction
from tests.test_autonomous_tasks import get, isolated_worker, reply, work
from tests.test_chat_runs import configured, mocked
from tests.test_workbuddy_runtime import expert_conversation, import_archive, start


# 验证反思正文规范化后仍进入实际评审流程。
def test_reflect_content_is_canonicalized_without_bypassing_review():
    value = LoopAction(action='reflect', summary='核对候选交付', content='完整候选正文')
    assert loop_tools.validate_action(None, None, value, set()) == {'candidate': '完整候选正文'}


# 验证格式错误的反思收到针对具体字段且长度受控的反馈。
@pytest.mark.parametrize('arguments,content', [
    ({}, ''), ({'candidate': ''}, ''), ({'candidate': '   '}, ''),
    ({'candidate': 1}, ''), ({'candidate': 'x' * 30001}, ''),
    ({'candidate': 'candidate', 'passed': True}, ''),
    ({'candidate': 'candidate'}, 'different content'),
])
def test_malformed_reflection_has_precise_bounded_feedback(arguments, content):
    value = LoopAction(action='reflect', summary='检查候选交付', arguments=arguments, content=content)
    with pytest.raises(ModelCallError) as caught:
        loop_tools.validate_action(None, None, value, set())
    assert caught.value.code == 'TASK_REFLECTION_ARGUMENTS'
    assert 'arguments.candidate' in caught.value.message
    assert len(caught.value.message) < 500


# 验证过早结束后提交的旧式反思会触发实际评审与修改。
@pytest.mark.parametrize('provider', ['api', 'ollama'])
def test_premature_final_then_legacy_reflect_is_really_reviewed_and_revised(environment, owner_engine, monkeypatch, provider):
    admin, member, model, _ = configured(environment, provider)
    raw = Path(__file__).resolve().parents[2] / 'artifacts/workbuddy-integration/writing-expert-original.zip'
    package = import_archive(admin, raw.read_bytes(), 'reflection-recovery')
    conversation = expert_conversation(member, model, package['agents'][0]['key'])
    isolated_worker(monkeypatch, environment)
    final = '当前未提供论文原文；以下根据已确认范围提供章节大纲和图表编号规则。'
    bad = '我已读取并修改了你未提供的整篇论文。'
    decisions, reviews = [], []

    # 解析本轮模型上下文，按顺序提供提前结束、反思及修订结果。
    def handler(request):
        body = json.loads(request.content)
        payload = json.loads(body['messages'][1]['content'])
        if '独立交付检查员' in body['messages'][0]['content']:
            reviews.append(payload['candidate'])
            return reply({'passed': len(reviews) > 1,
                'findings': ['不能声称读取了未提供的论文'] if len(reviews) == 1 else [],
                'next_action': '依据实际材料修订' if len(reviews) == 1 else '交付'}, provider)
        assert 'arguments' in body['messages'][0]['content'] and 'candidate' in body['messages'][0]['content']
        decisions.append(payload)
        choices = {
            1: {'action': 'update_tasks', 'summary': '已整理用户要求',
                'tasks': [{**payload['tasks'][0], 'status': 'completed'}]},
            2: {'action': 'final', 'summary': '提前交付', 'content': bad},
            3: {'action': 'reflect', 'summary': '核对正文', 'content': bad},
            4: {'action': 'reflect', 'summary': '按审查缺口修订', 'arguments': {'candidate': final}},
        }
        return reply(choices[len(decisions)], provider)

    mocked(monkeypatch, handler)
    run = start(member, conversation, '给出学位论文结构和图表编号建议')
    work(owner_engine)
    current = get(member, run['id'])
    assert current['status'] == 'completed' and current['state']['final'] == final
    assert reviews == [bad, final]
    assert [item['kind'] for item in current['actions']] == ['reflect', 'reflect']
    rejected = next(item for item in current['events'] if item['type'] == 'action_rejected')
    assert rejected['code'] == 'TASK_REVIEW_REQUIRED'
    assert rejected['action']['action'] == 'final'
    assert rejected['action']['content_characters'] == len(bad)
    assert bad not in json.dumps(rejected, ensure_ascii=False)


# 验证连续缺少候选文稿时停止运行并给出可区分的诊断。
def test_repeated_missing_candidate_stops_with_specific_diagnostics(environment, owner_engine, monkeypatch):
    admin, member, model, _ = configured(environment, 'api')
    raw = Path(__file__).resolve().parents[2] / 'artifacts/workbuddy-integration/writing-expert-original.zip'
    package = import_archive(admin, raw.read_bytes(), 'missing-candidate')
    conversation = expert_conversation(member, model, package['agents'][0]['key'])
    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, lambda request: reply({'action': 'reflect', 'summary': '正文缺失', 'arguments': {}}))
    run = start(member, conversation)
    work(owner_engine)
    current = get(member, run['id'])
    assert current['status'] == 'failed' and current['last_error_code'] == 'TASK_REFLECTION_ARGUMENTS'
    assert '候选正文' in current['last_error_message']
    assert not current['actions'] and not current['state'].get('reviewed')
    rejected = [item for item in current['events'] if item['type'] == 'action_rejected']
    assert len(rejected) == 3
    assert all(item['action']['action'] == 'reflect' for item in rejected)
