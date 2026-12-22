"""校验 ZIP 专家多批次公开文献在生成、检查和小窗口中的可见范围。"""
import asyncio
import copy
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from app.modules.agents import idea_mining, loop_memory, loop_model
from app.modules.agents.harness import schema_messages
from app.modules.zip_folders import read
from app.services.context_builder import estimate
from tests.test_planning_runtime import synthetic_snapshot


def profile():
    return {'name': '创新点挖掘专家', 'executor_key': 'workbuddy',
            'package': {'name': 'lab-idea-mining', 'agent_name': 'lab-idea-mining'}}


def search(index, size=8, *, version=2, status='completed'):
    return SimpleNamespace(id=UUID(int=index), status=status, name='web_search', kind='tool',
        result={'source': 'arxiv', 'query_version': version, 'items': [
            {'url': f'https://arxiv.org/abs/2601.{index:02d}{i:03d}v1', 'title': f'work-{index}-{i}',
             'summary': ('evidence ' * 250) if i else '', 'published': '2026'} for i in range(size)]})


def snapshot(window=131072):
    data = synthetic_snapshot()
    actions = [search(index) for index in range(1, 9)]
    data.update(expert=profile(), window=window, **loop_memory.durable_context(actions, literature=True))
    data['state']['observations'] = [{'id': str(a.id), 'kind': a.kind, 'name': a.name,
                                      'result': json.dumps(a.result)} for a in actions]
    return data


def test_multi_search_reaches_generation_and_review_without_mutating_ledger():
    data = snapshot()
    before = copy.deepcopy(data['evidence'])
    messages, _ = loop_model.prepare_decision(data)
    payload = json.loads(messages[1]['content'])
    assert len(payload['evidence']) == 20 and payload['evidence_count'] == 64
    assert data['context_metrics']['omitted_sources'] == 44
    assert len({i['action_id'] for i in payload['evidence'][:8]}) == 8
    assert all(i['summary_truncated'] and len(i['summary']) == 2000 for i in payload['evidence'])
    assert all('items' not in json.loads(o['result']) for o in payload['observations'])
    cited = before[-1]['url']
    messages = loop_model.context(data, 'review', candidate='See ' + cited)
    review = json.loads(messages[1]['content'])
    assert review['evidence'][0]['url'] == cited
    assert review['evidence'][0]['title'] == before[-1]['title']
    assert review['evidence'][0]['summary'] == before[-1]['summary']
    assert data['evidence'] == before


def test_dedup_preserves_provenance_and_does_not_invent_missing_abstracts():
    first, second = search(1, 2), search(2, 1)
    second.result['items'][0].update(url='https://arxiv.org/pdf/2601.01001v2.pdf', summary='short')
    rows = [first, second, search(3, version=1), search(4, status='failed')]
    ledger = loop_memory.durable_context(rows, literature=True)['evidence']
    view = idea_mining.literature(ledger)
    assert len(view) == 2 and view[0]['action_id'] == str(first.id)
    assert view[1]['summary'] == '' and not view[1]['summary_truncated']
    cited = second.result['items'][0]
    view = idea_mining.literature(ledger, cited=cited['url'])
    assert view[0]['action_id'] == str(second.id) and view[0]['summary'] == 'short'
    assert view[0]['title'] == cited['title'] and view[0]['url'] == cited['url']
    assert idea_mining.literature([]) == []
    assert len(loop_memory.durable_context(rows)['evidence'][1]['summary']) == 650


def test_budget_compacts_excerpts_before_dropping_whole_queries():
    data = snapshot(32768)
    messages, schema = loop_model.prepare_decision(data)
    payload = json.loads(messages[1]['content'])
    assert estimate(schema_messages(messages, schema)) <= data['context_metrics']['budget_tokens'] - 1024
    assert len({item['action_id'] for item in payload['evidence']}) == 8
    assert all(0 < len(item['summary']) <= 650 for item in payload['evidence'])
    assert all(item['summary_truncated'] for item in payload['evidence'])
    assert payload['request']['content'] == data['request']['content']


def test_paper_links_use_identifiers_not_raw_string_equality():
    data = snapshot()
    data['evidence'][1]['url'] = 'http://arxiv.org/abs/2601.01001v1'
    data['evidence'].append({'url': 'https://doi.org/10.1234/ABC(1)'})
    answer = ('[机制](https://arxiv.org/pdf/2601.01001v2.pdf)提出分层验证。'
              '[实验](https://dx.doi.org/10.1234/abc(1))给出对照。')
    assert not idea_mining.unmatched_papers(data, answer)
    assert not idea_mining.unmatched_papers(data, '这条引用 https://arxiv.org/abs/2601.01001。')
    assert idea_mining.literature(data['evidence'], cited=answer)[0]['title'] == 'work-1-1'
    assert not idea_mining.unmatched_papers(data, '[基准](https://example.org/benchmark)')


def test_unverified_paper_id_requires_revision_but_supplied_material_is_preserved():
    data = snapshot()
    link = 'https://arxiv.org/abs/2510.99999'
    answer = f'[论文]({link})指出……'
    assert idea_mining.unmatched_papers(data, answer) == [link]
    review = asyncio.run(loop_model.reflect(data, answer))
    assert not review['passed'] and 'arXiv' in review['findings'][0]
    data['request']['history'] = [{'role': 'user', 'content': link}]
    assert not idea_mining.unmatched_papers(data, answer)
    data['request'].update(history=[], attachments=[{'name': 'paper.md'}])
    assert not idea_mining.unmatched_papers(data, answer)


def test_other_experts_and_feishu_keep_original_views():
    data = snapshot()
    data['expert']['package']['agent_name'] = 'different-role'
    messages, _ = loop_model.prepare_decision(data)
    evidence = json.loads(messages[1]['content'])['evidence']
    assert len(evidence) == 4 and all('summary' not in e for e in evidence)
    assert '同预算对照和判负结果' not in messages[0]['content']
    assert data['_decision_connection'].max_tokens == loop_model.get_settings().agent_coordinator_execution_tokens
    data['request']['connector'] = {'service': 'feishu'}
    messages, _ = loop_model.prepare_decision(data)
    evidence = json.loads(messages[1]['content'])['evidence']
    assert len(evidence) == 8 and all('summary' in e for e in evidence)


def test_early_reflect_has_space_and_guidance_before_checklist_completion():
    data = snapshot(32768)
    data['tools'] = [{'name': 'web_search', 'parameters': {'type': 'object'}}]
    data['connection'] = replace(data['connection'], max_tokens=8192)
    settings = loop_model.get_settings()
    messages, schema = loop_model.prepare_decision(data)
    assert data['_decision_phase'] == 'executing'
    assert '同预算对照和判负结果' in messages[0]['content'] and '优先补查' in messages[0]['content']
    assert data['_decision_connection'].max_tokens == max(settings.agent_coordinator_execution_tokens,
                                                          settings.agent_coordinator_recovery_tokens)
    assert estimate(schema_messages(messages, schema)) <= data['context_metrics']['budget_tokens'] - 1024
    loop_model.prepare_decision(data, output_limit=1200)
    assert data['_decision_connection'].max_tokens == 1200
    data['connection'] = replace(data['connection'], max_tokens=1800)
    loop_model.prepare_decision(data)
    assert data['_decision_connection'].max_tokens == 1800
    data['state']['approved_version'] = 0
    assert '同预算对照和判负结果' not in loop_model.prepare_decision(data)[0][0]['content']


def test_search_suggestion_respects_tool_and_research_limits():
    data = snapshot()
    assert '优先补查' not in idea_mining.synthesis_guidance(data)
    data['tools'] = [{'name': 'web_search'}]
    for patch in ({'runtime': {'research': {'closed': True}}}, {'review_failures': 1}, {'closing': True},
                  {'observations': [{'action': 'web_search', 'result': {'error': '用户拒绝本次工具'}}]}):
        current = {**data, 'state': {**data['state'], **patch}}
        assert '优先补查' not in idea_mining.synthesis_guidance(current)


def test_review_flags_overreach_for_inspection_without_a_keyword_veto():
    data = snapshot()
    messages = loop_model.context(data, 'review', candidate='两类思路尚无统一框架。')
    assert '特别核对领域空白' in messages[0]['content']
    assert '能否定假设的可观察结果' in messages[0]['content']
    assert '特别核对领域空白' not in idea_mining.review_guidance('摘要未说明该设置，需要核对全文。')
    assert '特别核对领域空白' not in loop_model.context({**data, 'expert': None}, 'review',
                                                       candidate='两类思路尚无统一框架。')[0]['content']


def test_actual_zip_and_preloaded_instructions_fit_32k():
    folder = Path(__file__).resolve().parents[2] / '科研专家/01-选题探索类/02-创新点挖掘专家'
    plugin = read(folder, 'lab-idea-mining').plugin
    assert plugin.archive == (folder / '02-lab-idea-mining.zip').read_bytes()
    assert not plugin.parsed['blockers']
    role, skill = plugin.parsed['agents'][0], plugin.parsed['skills'][0]
    data = snapshot(32768)
    data['expert'].update(instructions=role['instructions'], skills=[dict(skill, package_id='fixture')])
    data['expert']['package'].update(id='fixture', role_preloads={role['source_name']: role['preload_skills']})
    data['state']['tasks'] = [dict(item, status='completed') for item in data['state']['tasks']]
    messages, _ = loop_model.prepare_decision(data)
    assert skill['instructions'] in messages[0]['content']
    assert data['_decision_connection'].max_tokens <= data['connection'].max_tokens
    assert json.loads(messages[1]['content'])['evidence']
