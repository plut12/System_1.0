"""复现检索耗尽的运行，验证更换来源或批次仍遵守预算，并能转入后续写作。"""
import asyncio
import copy
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.tasks import TaskAction, TaskJob, TaskRun
from app.modules.agents import loop_tools, research_budget as research
from app.modules.agents.decision_schema import DecisionSchema
from app.modules.agents.loop_contracts import LoopAction
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import get, respond
from tests.test_planning_runtime import approved, synthetic_snapshot


# 根据标识集合构造可比较新旧来源的搜索结果。
def result(*ids):
    return {'query_version': 2, 'items': [{'title': f'Paper {ident}', 'url': f'https://doi.org/10.1234/{ident}'} for ident in ids]}


# 验证即使持续发现新来源或切换提供方，也不能延长预算。
def test_novel_results_and_source_switches_cannot_extend_budget():
    state = synthetic_snapshot()['state']
    tasks = copy.deepcopy(state['tasks'])
    for index in range(research.SEARCH_LIMIT):
        research.record(state, {'query': str(index), 'source': 'arxiv' if index % 2 else 'crossref'}, result(index))
        # 模型更新进度和重新规划时，不能改写来源清单。
        state['tasks'] = copy.deepcopy(tasks)
        state['plan_version'] += 1
        state['approved_version'] = state['plan_version']
    assert research.progress(state) == state['runtime']['research']
    assert research.progress(state)['closed']
    assert research.progress(state)['unique_sources'] == research.SEARCH_LIMIT
    assert research.progress(state)['reason'] == 'search_budget'
    research.record(state, {'query': 'late'}, result(100))
    assert research.progress(state)['closed']  # 发现新结果不会自动解除检索暂停。


# 验证新专家共享搜索上限，同时保留旧协议的执行方式。
def test_new_experts_share_the_search_limit_without_upgrading_legacy_protocol():
    state = synthetic_snapshot()['state']
    state.update(protocol_version=1, _research_policy=1)
    assert not research.enabled({'protocol_version': 1})
    for index in range(research.SEARCH_LIMIT):
        research.record(state, {'query': str(index), 'source': 'arxiv' if index % 2 else 'crossref'}, result(index))
    assert state['protocol_version'] == 1
    assert research.progress(state)['closed']
    assert not research.allowed_tool(state, 'web_search')
    assert research.allowed_tool(state, 'write_document_section')


# 验证跨批次、跨来源切换时仍累计全局无新增次数。
def test_zero_novelty_counts_globally_even_if_batches_and_providers_change():
    state = synthetic_snapshot()['state']
    research.record(state, {'source': 'crossref'}, result(1, 2, 3))
    for source, batch in [('arxiv', (1, 2)), ('crossref', (2, 3)), ('arxiv', (3, 1))]:
        research.record(state, {'source': source}, result(*batch))
    assert research.progress(state)['closed']
    assert research.progress(state)['reason'] == 'no_new_evidence'
    assert research.progress(state)['calls'] == 4


# 验证标识与查询规范化去除冗余差异，同时保留不同含义。
def test_identity_and_query_normalization_preserve_real_distinctions():
    assert research.evidence_key('http://arxiv.org/abs/2401.00001v1') == research.evidence_key('https://arxiv.org/pdf/2401.00001v3.pdf')
    assert research.evidence_key('https://dx.doi.org/10.1234/ABC?tracking=x') == research.evidence_key('https://doi.org/10.1234/abc')
    assert research.query_key({'source': 'crossref', 'query': '  ＲＡＧ  Survey '}) == research.query_key({'source': 'crossref', 'query': 'rag survey'})
    assert research.query_key({'query': 'cat:cs.AI AND cat:cs.IR'}) != research.query_key({'query': 'cat:cs.AI and cat:cs.IR'})
    assert research.evidence_key('javascript://doi.org/10.1234/not-a-source') == ''
    assert research.query_key({'query': 'RAG', 'source': 'arxiv'}) != research.query_key({'query': 'RAG', 'source': 'crossref'})
    assert research.query_key({'query': 'RAG', 'limit': 5}) != research.query_key({'query': 'RAG', 'limit': 8})


# 验证研究关闭后必须提供产物或明确缺口才能交付。
def test_closed_generation_requires_artifact_or_explicit_gap_not_fake_completion():
    snapshot = synthetic_snapshot()
    snapshot['tools'] = [{'name': name, 'parameters': loop_tools.TOOL_SCHEMAS[name].model_json_schema()}
        for name in ['web_search', 'write_document_section', 'save_markdown', 'assemble_document']]
    state = snapshot['state']
    research.record(state, {'source': 'crossref'}, result(1))
    research.close_for_recovery(state)
    schema = DecisionSchema(snapshot)
    assert schema.allowed_tool_names == {'write_document_section', 'save_markdown'}
    assert {branch['properties']['action']['const'] for branch in schema.schema['anyOf']} == {'tool', 'ask'}
    before = copy.deepcopy(state['tasks'])
    with pytest.raises(ModelCallError, match='现有来源|本轮检索|文稿'):
        research.enforce(state, LoopAction(action='tool', summary='换源继续', name='web_search', arguments={'query': 'other'}))
    with pytest.raises(ModelCallError):
        research.enforce(state, LoopAction(action='update_tasks', summary='直接完成', tasks=before))
    assert state['tasks'] == before
    research.enforce(state, LoopAction(action='ask', summary='说明缺口', questions=[{'id': 'gap', 'text': '缺少某方向全文，请补充或调整范围', 'options': [], 'multiple': False}]))
    # 用户显式修订后可以重新审批，已产生的开销继续累计。
    state['approved_version'] = None
    research.enforce(state, LoopAction(action='plan', summary='按补充要求调整', tasks=before))
    assert 'plan' in {b['properties']['action']['const'] for b in DecisionSchema(snapshot).schema['anyOf']}
    assert research.progress(state)['closed']


# 验证关闭研究且缺少证据时只能就具体缺口提问。
def test_no_evidence_closed_state_can_only_ask_for_concrete_gap():
    snapshot = synthetic_snapshot()
    research.close_for_recovery(snapshot['state'])
    assert [b['properties']['action']['const'] for b in DecisionSchema(snapshot).schema['anyOf']] == ['ask']
    assert snapshot['state']['reviewed'] is False


# 验证能从历史动作重建成本，并排除旧协议的无效证据。
def test_historical_actions_rebuild_cost_and_ignore_legacy_arxiv_evidence():
    state = synthetic_snapshot()['state']
    actions = [SimpleNamespace(id=UUID(int=i + 1), name='web_search', kind='tool', status='completed',
        arguments={'query': str(i), 'source': 'arxiv' if i == 0 else 'crossref'},
        result={'items': result(i)['items']} if i == 0 else result(i)) for i in range(29)]
    research.rebuild(state, actions)
    research.rebuild(state, actions)
    assert research.progress(state)['calls'] == 29
    assert research.progress(state)['unique_sources'] == 28
    assert research.progress(state)['closed']


# 通过真实动作入口提交指定来源及查询，按返回状态处理后续执行。
def execute_search(member, created, job, engine, query, source='crossref'):
    status = runs.apply_action(job, LoopAction(action='tool', summary='检索来源', name='web_search',
        arguments={'query': query, 'source': source, 'limit': 5}))
    if status == 'waiting_tool':
        respond(member, get(member, created['id']), 'allow_run')
        job = task_worker.claim(engine, org_id=job['org_id'])
    snapshot = runs.snapshot(job)
    runs.start_action(job)
    found = asyncio.run(loop_tools.execute(job, snapshot, snapshot['pending']))
    runs.finish_action(job, snapshot['pending']['id'], found)
    return job, found


# 验证重复查询复用缓存，更新清单不会清零无进展计数。
def test_duplicate_requests_reuse_cache_and_checklist_does_not_clear_no_progress(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    network = []
    # 记录实际网络查询并返回固定来源，供核对缓存复用。
    async def search(arguments):
        network.append(arguments)
        return {'source': arguments['source'], **result(1, 2)}
    monkeypatch.setattr(loop_tools, 'search', search)
    job, _ = execute_search(member, created, job, owner_engine, 'RAG Survey')
    job, cached = execute_search(member, created, job, owner_engine, '  rag   survey  ')
    assert cached['cache_hit'] is True and len(network) == 1
    run = get(member, created['id'])
    assert run['state']['runtime']['stagnant_rounds'] == 1
    runs.apply_action(job, LoopAction(action='update_tasks', summary='更新清单', changes=[{'task_id': 'research', 'status': 'completed'}]))
    run = get(member, created['id'])
    assert run['state']['runtime']['stagnant_rounds'] == 1
    assert run['state']['runtime']['research']['calls'] == 2
    assert run['state']['runtime']['research']['cache_hits'] == 1


# 验证服务端会终止超额搜索，即使持续有新结果或改走任务入口。
def test_actual_server_stops_even_novel_searches_and_cannot_bypass_via_tasks(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    count = 0
    # 累加实际发出搜索的次数，返回受控来源。
    async def search(arguments):
        nonlocal count
        count += 1
        return {'source': arguments['source'], **result(count)}
    monkeypatch.setattr(loop_tools, 'search', search)
    for i in range(research.SEARCH_LIMIT):
        job, _ = execute_search(member, created, job, owner_engine, f'query {i}', 'arxiv' if i % 2 else 'crossref')
    run = get(member, created['id'])
    assert run['state']['runtime']['research']['closed'] is True
    assert any(event['type'] == 'research_closed' for event in run['events'])
    assert run['state']['tasks'][0]['status'] == 'running'
    assert run['state']['artifacts'] == [] and run['state']['reviewed'] is False
    assert 'web_search' not in {t['name'] for t in runs.snapshot(job)['tools']}
    with pytest.raises(ModelCallError) as rejected:
        runs.apply_action(job, LoopAction(action='tool', summary='换个任务和来源', task_id='research', name='web_search',
            arguments={'source': 'github', 'query': 'new novel query'}))
    assert rejected.value.code == 'TASK_RESEARCH_LIMIT'
    assert count == research.SEARCH_LIMIT


# 验证来源耗尽后可恢复一次进入写作，既有研究预算继续生效。
def test_exhausted_sources_recover_once_into_writing_without_research_reset(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        row.status, row.last_error_code, row.rounds = 'failed', 'TASK_STEP_LIMIT', 32
        state = copy.deepcopy(row.state)
        state.pop('_research', None)  # 此处使用修复前的原始检查点格式。
        state['_source_keys'] = ['https://doi.org/10.1234/saved']
        row.state = state
        task = db.scalar(select(TaskJob).where(TaskJob.run_id == row.id))
        task.status, task.lease_until, task.lease_token = 'failed', None, None
        db.add(TaskAction(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id, position=2,
            kind='tool', name='web_search', status='completed', arguments={'source': 'crossref', 'query': 'saved'}, result=result('saved')))
    before = get(member, created['id'])
    assert before['retry_mode'] == 'synthesize'
    response = member.post(f'/api/v1/task-runs/{created["id"]}/retry')
    assert response.status_code == 200
    resumed = response.json()
    assert resumed['round_limit'] == 64 and resumed['rounds'] == 32
    assert resumed['state']['tasks'] == before['state']['tasks']
    assert resumed['state']['approved_version'] == before['state']['approved_version']
    assert resumed['state']['runtime']['research']['closed']
    job = task_worker.claim(owner_engine, org_id=job['org_id'])
    snap = runs.snapshot(job)
    assert snap['evidence_total'] == 1
    assert 'web_search' not in {t['name'] for t in snap['tools']}
    assert {t['name'] for t in snap['tools']} <= research.MATERIALIZE_TOOLS
    # 重启或重试不能重新开放网络，也不能第二次授予写作额度。
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        row.status, row.last_error_code, row.rounds = 'failed', 'TASK_STEP_LIMIT', 64
        task = db.scalar(select(TaskJob).where(TaskJob.run_id == row.id))
        task.status, task.lease_until, task.lease_token = 'failed', None, None
    assert get(member, created['id'])['can_retry'] is False
