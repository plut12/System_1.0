"""真实失败的回归：检索语义、断路换源、超时恢复与修订计划预算。"""
import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.integrations import chat_stream
from app.integrations.models import ModelCallError, ModelConnection
from app.models.tasks import TaskRun
from app.modules.agents import loop_model, loop_tools
from tests.test_autonomous_tasks import PLAN, setup, create, get, respond, isolated_worker, work, reply
from tests.test_chat_runs import mocked


# 断言真正发送的检索表达式，避免仅以 HTTP 200 或解析成功判断检索正确。
@pytest.mark.parametrize('query,expected', [
    ('Retrieval-Augmented Generation survey', 'all:"Retrieval-Augmented" AND all:"Generation" AND all:"survey"'),
    ('"retrieval augmented generation" survey', 'all:"retrieval augmented generation" AND all:"survey"'),
    ('all:"retrieval augmented generation" AND all:survey', 'all:"retrieval augmented generation" AND all:survey'),
    ('RAG OR GraphRAG', 'all:"RAG" OR all:"GraphRAG"'),
])
def test_arxiv_uses_explicit_query_and_relevance(monkeypatch, query, expected):
    captured = []
    # 记录外部搜索请求并返回可解析的论文订阅条目。
    def handler(request):
        captured.append(request)
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>RAG survey</title><id>https://arxiv.org/abs/1234.56789</id><summary>Evidence</summary></entry></feed>')
    original = httpx.AsyncClient
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    result = asyncio.run(loop_tools.search({'query': query, 'source': 'arxiv', 'limit': 1}))
    assert captured[0].url.params['search_query'] == expected
    assert captured[0].url.params['sortBy'] == 'relevance'
    assert result['effective_query'] == expected and result['query_version'] == 2
    assert result['items'][0]['title'] == 'RAG survey'


# 远端错误 Atom 条目不能被当作成功的论文证据。
def test_arxiv_error_feed_and_blank_query_are_rejected(monkeypatch):
    with pytest.raises(ValidationError):
        loop_tools.Search(query='   ')
    original = httpx.AsyncClient
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Error</title><id>http://arxiv.org/api/errors#incorrect_id_format</id></entry></feed>')), **kwargs))
    with pytest.raises(ModelCallError) as error:
        asyncio.run(loop_tools.search({'query': 'RAG', 'source': 'arxiv'}))
    assert error.value.code == 'TASK_SEARCH_QUERY_INVALID'


# 来源健康度独立，失败、空结果、连续相同结果均有界；不会全局禁用其他任务的工具。
def test_search_health_is_bounded_and_source_scoped():
    state = {}
    for _ in range(2):
        loop_tools.record_search_health(state, {'source': 'wikipedia'}, {'code': 'TASK_SEARCH_UNAVAILABLE'}, True)
    assert state['search_health']['wikipedia']['blocked']
    loop_tools.record_search_health(state, {'source': 'crossref'}, {'items': [{'url': 'https://doi.org/10.1/test'}]}, False)
    assert not state['search_health']['crossref']['blocked']
    for _ in range(3):
        loop_tools.record_search_health(state, {'source': 'arxiv'}, {'items': [{'url': 'https://arxiv.org/abs/1234.56789'}]}, False)
    assert state['search_health']['arxiv']['blocked']
    for _ in range(2):
        loop_tools.record_search_health(state, {'source': 'github'}, {'items': []}, False)
    assert state['search_health']['github']['blocked']


# 恢复旧任务时隔离错误查询的证据；压缩摘要不会截断标题、来源地址或修改原始审计结果。
def test_context_invalidates_legacy_arxiv_and_keeps_complete_source_links():
    result = {'source': 'arxiv', 'items': [{'title': 'Unrelated latest paper', 'url': 'https://arxiv.org/abs/1', 'summary': 'X' * 4000}]}
    original = {'name': 'web_search', 'result': json.dumps(result)}
    legacy = json.loads(loop_model.observation_context(original)['result'])
    assert legacy['items'] == [] and 'Crossref' in legacy['note']
    assert json.loads(original['result'])['items'] == result['items']
    truncated = loop_model.observation_context({'name': 'web_search', 'result': original['result'][:70]})
    assert '不能作为引用证据' in json.loads(truncated['result'])['note']
    result['query_version'] = 2
    result['items'] = [{**result['items'][0], 'url': 'https://arxiv.org/abs/' + str(i)} for i in range(8)]
    compact = json.loads(loop_model.observation_context({'name': 'web_search', 'result': json.dumps(result)})['result'])
    assert len(compact['items']) == 5 and compact['context_items_omitted'] == 3
    assert compact['items'][-1]['url'].endswith('/4') and len(compact['items'][0]['summary']) == 650


# 在真实运行与数据库中复现两次连接失败：第三次被阻止联网，协调模型看到原因并改用 Crossref。
def test_unreachable_source_circuit_breaker_routes_to_working_source(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    model_calls, network = [], []
    original = httpx.AsyncClient
    # 保存模型真正收到的协调上下文，按测试阶段返回决策。
    def provider(request):
        context = json.loads(json.loads(request.content)['messages'][1]['content'])
        model_calls.append(context)
        step = len(model_calls)
        if step == 1:
            return reply({'action': 'plan', 'summary': '获取真实文献', 'tasks': PLAN})
        if step in {2, 3, 4}:
            return reply({'action': 'tool', 'summary': '检索资料', 'name': 'web_search', 'arguments': {'query': 'RAG survey', 'source': 'wikipedia'}})
        if step == 5:
            assert context['search_status']['wikipedia']['blocked']
            assert '暂停' in context['observations'][-1]['message']
            tool = next(tool for tool in context['available_tools'] if tool['name'] == 'web_search')
            assert 'wikipedia' not in tool['parameters']['properties']['source']['enum']
            return reply({'action': 'tool', 'summary': '改用可用资料源', 'name': 'web_search', 'arguments': {'query': 'RAG survey', 'source': 'crossref'}})
        assert step == 6
        assert context['evidence_count'] == 1 and context['evidence'][0]['title'] == '真实 RAG 文献'
        return reply({'action': 'ask', 'summary': '已有真实资料，补充确认报告侧重', 'questions': [{'id': 'scope', 'text': '侧重哪部分？'}]})
    # 记录访问的搜索服务并模拟指定站点连接失败。
    def search(request):
        network.append(request.url.host)
        if request.url.host == 'en.wikipedia.org':
            raise httpx.ConnectError('controlled connection failure', request=request)
        return httpx.Response(200, json={'message': {'items': [{'title': ['真实 RAG 文献'], 'URL': 'https://doi.org/10.1/rag'}]}})
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(search), **kwargs))
    monkeypatch.setattr(chat_stream, 'make_async_client', lambda: original(transport=httpx.MockTransport(provider), trust_env=False, follow_redirects=False))
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'approve'); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'allow_run'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_tool' and run['state']['pending']['arguments']['source'] == 'crossref'
    respond(member, run, 'allow_run'); work(owner_engine); run = get(member, run['id'])
    assert network == ['en.wikipedia.org', 'en.wikipedia.org', 'api.crossref.org']
    assert run['status'] == 'waiting_input' and len(run['actions']) == 3
    assert run['state']['search_health']['wikipedia']['blocked']
    member.post('/api/v1/task-runs/' + run['id'] + '/cancel')


# 大量摘要须先结构化压缩再持久化观察，不能截断 JSON 而丢失来源元数据；完整结果仍保存在动作记录。
def test_large_search_result_keeps_valid_observation_and_complete_action(environment, owner_engine, monkeypatch):
    from sqlalchemy import select
    from app.models.tasks import TaskAction
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    calls = []
    original = httpx.AsyncClient
    # 记录搜索失败前后的模型上下文，供检查恢复决策。
    def provider(request):
        context = json.loads(json.loads(request.content)['messages'][1]['content'])
        calls.append(context)
        if len(calls) == 1:
            return reply({'action': 'plan', 'summary': '检索证据', 'tasks': PLAN})
        if len(calls) == 2:
            return reply({'action': 'tool', 'summary': '取得多篇论文摘要', 'name': 'web_search', 'arguments': {'query': 'RAG survey', 'source': 'arxiv', 'limit': 8}})
        result = json.loads(context['observations'][-1]['result'])
        assert result['query_version'] == 2 and result['returned_items'] == 8
        assert context['evidence_count'] == 8 and len(context['evidence']) == 4
        return reply({'action': 'ask', 'summary': '确认下一阶段范围', 'questions': [{'id': 'scope', 'text': '侧重何种评估？'}]})
    xml = '<feed xmlns="http://www.w3.org/2005/Atom">' + ''.join(
        f'<entry><title>RAG survey {i}</title><id>https://arxiv.org/abs/{i}</id><summary>{"E" * 4000}</summary></entry>' for i in range(8)) + '</feed>'
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, text=xml)), **kwargs))
    monkeypatch.setattr(chat_stream, 'make_async_client', lambda: original(transport=httpx.MockTransport(provider), trust_env=False, follow_redirects=False))
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'approve'); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'allow_run'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_input'
    with Session(owner_engine) as db:
        action = db.scalar(select(TaskAction).where(TaskAction.run_id == UUID(run['id'])))
        assert len(action.result['items']) == 8 and len(action.result['items'][-1]['summary']) == 4000
        state = db.get(TaskRun, UUID(run['id'])).state
        result = json.loads(state['observations'][-1]['result'])
        assert len(result['items']) == 5 and result['context_items_omitted'] == 3
    member.post('/api/v1/task-runs/' + run['id'] + '/cancel')


# 真正的协议超时保存可读原因，重试清除旧消息错误；普通问答端点不能将等待规划的消息标为失败。
def test_timeout_retry_restores_message_and_rejects_competing_qa(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    # 模拟读取上游超时，以核对错误映射与回退。
    def timeout(request):
        raise httpx.ReadTimeout('controlled timeout', request=request)
    mocked(monkeypatch, timeout)
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'failed' and run['last_error_code'] == 'AGENT_MODEL_TIMEOUT'
    assert '秒内未返回完整结果' in run['last_error_message']
    messages = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert messages[-1]['status'] == 'failed' and messages[-1]['run']['error_message'] == run['last_error_message']
    assert member.post('/api/v1/task-runs/' + run['id'] + '/retry').status_code == 200
    mocked(monkeypatch, lambda request: reply({'action': 'plan', 'summary': '恢复规划', 'tasks': PLAN}))
    work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'waiting_plan' and run['last_error_message'] is None
    conflict = member.post(f'/api/v1/conversations/{conv}/runs', json={'content': '并发旧问答', 'chat_mode': 'plan', 'client_request_id': str(uuid4())})
    assert conflict.status_code == 409 and conflict.json()['error']['code'] == 'TASK_RUNNING'
    messages = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert len(messages) == 2 and messages[-1]['status'] == 'streaming' and messages[-1]['run']['error_message'] is None
    member.post('/api/v1/task-runs/' + run['id'] + '/cancel')


# 修订计划等待与修改意见不增加预算；用户明确批准才允许继续，且不会重置累计轮次或突破 96 轮硬上限。
def test_revised_plan_receives_budget_only_on_explicit_approval(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, lambda request: reply({'action': 'plan', 'summary': '修订计划', 'tasks': PLAN}))
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'revise', text='修复检索后继续'); work(owner_engine); run = get(member, run['id'])
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(run['id'])); row.rounds = 29
    run = get(member, run['id'])
    assert run['state']['plan_version'] == 2 and run['round_limit'] == 32
    approved = respond(member, run, 'approve')
    assert approved['round_limit'] == 61 and approved['rounds'] == 29
    assert member.post('/api/v1/task-runs/' + run['id'] + '/respond', json={'revision': run['revision'], 'decision': 'approve'}).status_code == 409
    member.post('/api/v1/task-runs/' + run['id'] + '/cancel')
    from app.modules.agents.loop_contracts import round_limit
    assert round_limit({'round_limit': 1000}) == 96


# 检查员必须收到完整候选正文，不能因固定 16000 字符裁剪漏掉尾部矛盾。
def test_reflection_receives_entire_candidate(monkeypatch):
    candidate = '这是候选报告。' * 2500 + '尾部存在待核实矛盾'
    # 从模型请求中核对待评审候选与测试提交的正文一致。
    def provider(request):
        value = json.loads(json.loads(request.content)['messages'][1]['content'])
        assert value['candidate'] == candidate
        return reply({'passed': False, 'findings': ['尾部存在待核实矛盾'], 'next_action': '补充核实'})
    mocked(monkeypatch, provider)
    snapshot = {'state': {'tasks': PLAN, 'observations': []}, 'request': {'content': '核实报告'}, 'rounds': 3,
                'connection': ModelConnection('api', 'chat', 'http://model.test/v1', 'test'), 'window': 65536,
                'tools': [], 'agents': [], 'skills': []}
    result = asyncio.run(loop_model.reflect(snapshot, candidate))
    assert not result['passed'] and '尾部' in result['findings'][0]
