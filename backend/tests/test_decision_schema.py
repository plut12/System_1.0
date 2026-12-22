"""复现模型遗漏工具名的问题，验证决策结构要求已注册的工具及匹配的参数。"""
import copy
import json

from app.modules.agents.decision_schema import DecisionSchema
from app.modules.agents.harness import safe_failure_details
from app.modules.agents.loop_tools import Search
from tests.test_autonomous_tasks import PLAN, create, get, isolated_worker, reply, respond, setup, work
from tests.test_chat_runs import mocked
from tests.test_planning_runtime import synthetic_snapshot


# 按工具名称从联合模式中取出对应分支。
def selected_tool(schema, name):
    return next(item for item in schema['anyOf'] if item['properties'].get('name', {}).get('const') == name)


# 验证生成契约要求使用登记的工具名称和类型正确的参数。
def test_generation_contract_requires_registered_name_and_typed_parameters():
    snapshot = synthetic_snapshot()
    snapshot['tools'] = [{'name': 'web_search', 'parameters': Search.model_json_schema()}]
    schema = DecisionSchema(snapshot).model_json_schema()
    tool = selected_tool(schema, 'web_search')
    # 这里检验实际发送给模型服务的生成语法，
    # 确保矛盾在生成时受到约束，而非等到 Python 校验阶段才被发现。
    assert {'action', 'summary', 'name', 'arguments'} <= set(tool['required'])
    assert tool['properties']['action']['const'] == 'tool'
    assert tool['properties']['name'] == {'type': 'string', 'const': 'web_search'}
    arguments = schema['$defs'][tool['properties']['arguments']['$ref'].rsplit('/', 1)[1]]
    assert {'query', 'source'} <= set(arguments['required'])
    assert arguments['properties']['query']['minLength'] == 1
    assert arguments['properties']['source']['enum'] == ['arxiv', 'crossref', 'wikipedia', 'github']
    assert arguments['additionalProperties'] is False


# 验证规划中与来源受限时均有符合当前状态的可选动作。
def test_planning_and_blocked_sources_have_valid_generation_choices():
    snapshot = synthetic_snapshot()
    snapshot['state']['approved_version'] = None
    schema = DecisionSchema(snapshot).model_json_schema()
    assert {item['properties']['action']['const'] for item in schema['anyOf']} == {'ask', 'plan'}
    assert all(item['properties'].get('tasks', item['properties'].get('questions'))['minItems'] == 1 for item in schema['anyOf'])
    snapshot['state']['approved_version'] = 1
    parameters = Search.model_json_schema()
    parameters['properties']['source']['enum'] = []
    snapshot['tools'] = [{'name': 'web_search', 'parameters': parameters}]
    assert not any(item['properties']['action']['const'] == 'tool' for item in DecisionSchema(snapshot).model_json_schema()['anyOf'])


# 验证模型缺失工具名时可修正，修正结果仍需通过正常审批。
def test_live_model_missing_name_can_be_corrected_without_skipping_approval(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment, 'ollama')
    isolated_worker(monkeypatch, environment)
    requests = []
    malformed = {'action': 'tool', 'summary': '检索RAG文献', 'task_id': PLAN[0]['id'],
        'arguments': {'query': 'retrieval augmented generation survey', 'source': 'arxiv', 'limit': 8}}
    # 保留每次模型输入，以对照缺少名称后的修正请求。
    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return reply({'action': 'plan', 'summary': '确认资料检索', 'tasks': PLAN}, 'ollama')
        assert 'name' in selected_tool(body['format'], 'web_search')['required']
        return reply(malformed if len(requests) == 2 else {**malformed, 'name': 'web_search'}, 'ollama')
    mocked(monkeypatch, provider)
    row = create(member, conv)
    work(owner_engine)
    respond(member, get(member, row['id']), 'approve')
    work(owner_engine)
    current = get(member, row['id'])
    assert current['status'] == 'waiting_tool'
    assert len(current['actions']) == 1 and current['actions'][0]['status'] == 'pending'
    assert current['state']['pending']['name'] == 'web_search'
    assert 'registered_tool_name_required' in requests[-1]['messages'][-1]['content']


# 验证模型校验失败后仅保存允许公开的字段级诊断。
def test_failed_model_validation_persists_only_safe_field_diagnostics(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment, 'ollama')
    isolated_worker(monkeypatch, environment)
    calls = []
    # 按调用顺序返回规划及后续待校验动作。
    def provider(request):
        calls.append(request)
        if len(calls) == 1:
            return reply({'action': 'plan', 'summary': '确认检索计划', 'tasks': PLAN}, 'ollama')
        return reply({'action': 'tool', 'summary': 'PRIVATE-RESPONSE-MARKER', 'arguments': {'query': 'RAG'}}, 'ollama')
    mocked(monkeypatch, provider)
    row = create(member, conv)
    work(owner_engine)
    respond(member, get(member, row['id']), 'approve')
    work(owner_engine)
    current = get(member, row['id'])
    assert current['status'] == 'failed' and current['last_error_code'] == 'AGENT_INVALID_OUTPUT'
    assert current['last_error_details'] == {'attempts': 2, 'issues': [{'path': '$', 'code': 'registered_tool_name_required'}],
                                            'model_role': 'coordinator', 'model_phase': 'executing'}
    failed = next(item for item in current['events'] if item['type'] == 'failed')
    assert failed['details'] == current['last_error_details']
    assert not current['actions'] and 'PRIVATE-RESPONSE-MARKER' not in json.dumps(current)


# 验证错误详情不会泄露原始模型响应或任意附带字段。
def test_error_details_never_export_raw_response_or_arbitrary_values():
    details = {'attempts': 2, 'raw_response': 'PRIVATE', 'system_prompt': 'PRIVATE',
        'issues': [{'path': 'arguments.query', 'code': 'string_type', 'input': 'PRIVATE'},
            {'path': 'private field with spaces', 'code': 'private error text'}]}
    original = copy.deepcopy(details)
    assert safe_failure_details(details) == {'attempts': 2, 'issues': [
        {'path': 'arguments.query', 'code': 'string_type'}, {'path': '$', 'code': 'validation_error'}]}
    assert details == original
