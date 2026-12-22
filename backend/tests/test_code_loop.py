"""纯合成测试。使用 MockTransport 验证模型协议，既不执行代码也不访问任何模型端点。"""

import asyncio
import hashlib
import json

import httpx
import pytest

from app.integrations import chat_stream
from app.integrations.models import ModelCallError, ModelConnection
from app.modules.agents import code_loop as loop
from tests.test_model_stream import ByteStream


PRIVATE = 'unapproved-file-value'
RUN = {
    'action': 'run_python',
    'source': 'import pandas as pd\nx = pd.read_csv("/input/f001.csv")\n',
    'outputs': ['summary.xlsx', 'chart.png'],
}
DELIVER = {'action': 'propose_delivery', 'outputs': RUN['outputs']}
OUTPUTS = [
    {'alias': 'summary.xlsx', 'metrics': {'rows': 3, 'columns': 2, 'sheets': 1}},
    {'alias': 'chart.png', 'metrics': {'width': 320, 'height': 240}},
]


def snapshot(**updates):
    return {
        'goal': '合并两个表格，生成工作簿和趋势图',
        'window': 16384,
        'connection': ModelConnection('ollama', 'chat', 'http://model.test', 'synthetic'),
        'state': {'observations': [PRIVATE]},
        'request': {'history': [PRIVATE]},
        'code': {
            'inputs': [
                {'alias': 'f001.csv', 'name': PRIVATE, 'metrics': {'rows': 3, 'columns': 2, 'raw': PRIVATE}},
                {'alias': 'f002.xlsx', 'metrics': {'sheets': 1}},
            ],
            'allowed_outputs': ['xlsx', 'png'],
            'elapsed_ms': 100,
            'stdout': PRIVATE,
            'stderr': PRIVATE,
            'debug': PRIVATE,
            **updates,
        },
    }


def test_success_is_a_review_turn_with_explicit_revision():
    review = snapshot(script=RUN['source'], runs=1, outputs=OUTPUTS)
    request = {'action': 'revise_outputs', 'issue': 'unexpected_shape'}
    assert loop.validate_decision(review, request) == request
    assert 'run_python' not in json.dumps(loop._prepare(review)[2].model_json_schema())
    with pytest.raises(ValueError):
        loop.validate_decision(review, {**RUN, 'source': 'other'})
    review['code'].update(revision_issue='unexpected_shape', review_count=1)
    with pytest.raises(ValueError):
        loop.validate_decision(review, DELIVER)
    assert loop.validate_decision(review, {**RUN, 'source': 'other'})['action'] == 'run_python'
    review['code'].update(revision_issue=None, review_count=2)
    with pytest.raises(ValueError):
        loop.validate_decision(review, request)


def test_required_output_set_and_repair_visibility():
    checks = [{'name': 'summary.xlsx', 'rows': 3, 'columns': 2}, {'name': 'chart.png'}]
    review = snapshot(outputs=OUTPUTS, checks=checks)
    assert loop.validate_decision(review, DELIVER) == DELIVER
    with pytest.raises(ValueError):
        loop.validate_decision(review, {**DELIVER, 'outputs': ['chart.png']})
    failed = snapshot(
        error='CODE_EXPECTATION_MISMATCH',
        script=RUN['source'],
        checks=checks,
        prior=[{'alias': 'm001.xlsx', 'metrics': {'rows': 0, 'columns': 2, 'body': PRIVATE}}],
    )
    request = loop._prepare(failed)[1][1]['content']
    payload = json.loads(request)
    assert PRIVATE not in request and payload['required_outputs'] == checks
    assert payload['prior'][0]['metrics']['rows'] == 0 and payload['phase'] == 'repair'


def test_ollama_schema_repair_and_delivery(monkeypatch):
    # 模拟同一个任务的三个检查点。真实协议第一次生成程序，第二次修正，第三次选择已验收文件。
    revised = {**RUN, 'source': RUN['source'].replace('f001.csv")', 'f001.csv", dtype=str)')}
    replies = iter([RUN, revised, DELIVER])
    requests = []

    def endpoint(request):
        body = json.loads(request.content)
        requests.append(body)
        assert request.url.path == '/api/chat'
        assert body['stream'] is True and body['think'] is False
        assert PRIVATE not in json.dumps(body)
        answer = json.dumps(next(replies))
        payload = b''.join(
            json.dumps(packet).encode() + b'\n'
            for packet in (
                {'done': False, 'message': {'content': answer[:7], 'thinking': PRIVATE}},
                {'done': False, 'message': {'content': answer[7:]}},
                {'done': True, 'done_reason': 'stop', 'message': {'content': ''}, 'eval_count': 13},
            )
        )
        return httpx.Response(200, stream=ByteStream([payload]))

    monkeypatch.setattr(
        chat_stream,
        'make_async_client',
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(endpoint), trust_env=False),
    )
    first = snapshot()
    failed = snapshot(script=RUN['source'], version=1, runs=1, failures=1, error='CODE_KEY_ERROR', error_line=2)
    checked = snapshot(
        script=revised['source'],
        version=2,
        runs=2,
        outputs=OUTPUTS,
        prior=[{'alias': 'm001.csv', 'metrics': {'rows': 4}}],
    )
    for data, expected in [(first, RUN), (failed, revised), (checked, DELIVER)]:
        result = asyncio.run(loop.decide(data))
        metrics = result.pop('metrics')
        assert metrics['output_tokens'] == 13
        assert PRIVATE not in json.dumps([metrics, data['_model_attempts']])
        assert loop.validate_decision(data, result) == expected
        assert data['context_metrics']['estimated_tokens'] <= data['context_metrics']['budget_tokens']
    assert len(requests) == 3
    assert 'propose_delivery' not in json.dumps(requests[0]['format'])
    assert 'propose_delivery' in json.dumps(requests[-1]['format'])
    projected = json.loads(requests[1]['messages'][1]['content'])
    assert projected['script'] == RUN['source']
    assert (projected['error'], projected['error_line']) == ('CODE_KEY_ERROR', 2)
    assert projected['inputs'][0] == {'alias': 'f001.csv', 'metrics': {'rows': 3, 'columns': 2}}


def responses(*replies):
    items = iter(replies)

    async def stream(connection, messages, *, budget, output_schema):
        item, finish = next(items)
        yield {'type': 'delta', 'text': item}
        yield {'type': 'result', 'finish_reason': finish, 'diagnostics': {'trace': PRIVATE, 'output_tokens': 11}}

    return stream


def test_format_repair_without_executing_truncated_text():
    s = snapshot()
    s['_stream'] = responses((json.dumps(RUN), 'length'), (json.dumps(RUN), 'stop'))
    answer = asyncio.run(loop.decide(s))
    assert answer['metrics']['output_retries'] == 1
    assert len(s['_model_attempts']) == 2
    assert PRIVATE not in json.dumps(answer)
    s['_stream'] = responses(
        ('{"action":"ask","action":"ask","question":"duplicate"}', 'stop'),
        ('{"action":"ask","question":"按哪一列分组？"}', 'stop'),
    )
    answer = asyncio.run(loop.decide(s))
    assert answer['question'] == '按哪一列分组？'
    assert answer['metrics']['repairs'] == 1


def test_format_repair_bounded_and_error_sanitized():
    s = snapshot()
    bad = (json.dumps({'action': 'run_python', 'source': PRIVATE, 'outputs': ['bad.pdf']}), 'stop')
    s['_stream'] = responses(bad, bad)
    with pytest.raises(ModelCallError) as exc:
        asyncio.run(loop.decide(s))
    assert exc.value.code == 'AGENT_INVALID_OUTPUT'
    assert PRIVATE not in str(exc.value) + str(exc.value.details)
    assert len(s['_model_attempts']) == 2


@pytest.mark.parametrize(
    'action',
    [
        {'action': 'unregistered'},
        {'action': 'ask', 'question': ''},
        {'action': 'ask', 'question': 'line\nbreak'},
        {'action': 'ask', 'question': 'ok', 'source': 'extra'},
        {**RUN, 'source': ' '},
        {**RUN, 'source': 'x\x00'},
        {**RUN, 'source': '汉' * 25000},
        {**RUN, 'outputs': ['broken.txt']},
        {**RUN, 'outputs': ['X.png', 'x.png']},
        {**RUN, 'outputs': ['../x.png']},
        {**RUN, 'outputs': ['a.xlsx\n']},
        {**RUN, 'outputs': ['x.png'] * 11},
        {**RUN, 'outputs': []},
        {**RUN, 'network': 'enabled'},
        {**DELIVER, 'outputs': ['created.xlsx']},
        {**DELIVER, 'source': 'unexpected'},
    ],
)
def test_static_server_validation_rejects_invalid_action(action):
    with pytest.raises(ValueError):
        loop.validate_decision(snapshot(outputs=OUTPUTS), action)


def test_reject_repeat_and_delivery_of_stale_candidate():
    data = snapshot(script=RUN['source'], outputs=OUTPUTS, error='CODE_VALUE_ERROR')
    with pytest.raises(ValueError, match='duplicate_script'):
        loop.validate_decision(data, {**RUN, 'source': RUN['source'].replace('\n', '\r\n')})
    with pytest.raises(ValueError, match='unknown_output'):
        loop.validate_decision(data, DELIVER)
    with pytest.raises(ValueError, match='invalid_outputs'):
        loop.validate_decision(snapshot(max_outputs=1), RUN)


@pytest.mark.parametrize(
    'over',
    [
        {'runs': 8},
        {'max_runs': 2, 'runs': 2},
        {'elapsed_ms': 240000},
        {'elapsed_ms': 180001},
        {'rounds': 31, 'round_limit': 32},
    ],
)
def test_reserve_delivery_round(over):
    with pytest.raises(ModelCallError) as exc:
        loop.validate_decision(snapshot(**over), RUN)
    assert exc.value.code == 'TASK_STEP_LIMIT'
    final = snapshot(outputs=OUTPUTS, **over)
    assert loop.validate_decision(final, DELIVER) == DELIVER
    with pytest.raises(ValueError):
        loop.validate_decision(final, RUN)


@pytest.mark.parametrize(
    'state, expected',
    [
        ({'failures': 3}, 'TASK_NO_PROGRESS'),
        ({'error': 'SANDBOX_OUTCOME_UNKNOWN'}, 'SANDBOX_CODE_BLOCKED'),
        ({'error': 'SANDBOX_ISOLATION_UNAVAILABLE'}, 'SANDBOX_CODE_BLOCKED'),
        ({'error': PRIVATE}, 'SANDBOX_CODE_BLOCKED'),
        ({'inputs': [{'alias': PRIVATE, 'metrics': {'rows': 5}}]}, 'SANDBOX_CODE_CONTEXT_INVALID'),
        ({'inputs': [{'alias': 'main.py', 'metrics': {'rows': 5}}]}, 'SANDBOX_CODE_CONTEXT_INVALID'),
        ({'prior': [{'alias': 'f001.csv', 'metrics': {'rows': 5}}]}, 'SANDBOX_CODE_CONTEXT_INVALID'),
        ({'outputs': [{'alias': 'x.png', 'metrics': {'width': True}}]}, 'SANDBOX_CODE_CONTEXT_INVALID'),
        ({'runs': -1}, 'SANDBOX_CODE_CONTEXT_INVALID'),
        ({'allowed_outputs': []}, 'SANDBOX_CODE_CONTEXT_INVALID'),
        ({'script': 'x' * 30000}, 'TASK_CONTEXT_TOO_LARGE'),
    ],
)
def test_invalid_or_exhausted_context_never_contacts_model(state, expected):
    s = snapshot(**state)
    s['_stream'] = lambda *args, **kw: pytest.fail('Blocked before model dispatch')
    with pytest.raises(ModelCallError) as exc:
        asyncio.run(loop.decide(s))
    assert exc.value.code == expected
    assert PRIVATE not in str(exc.value)


def test_script_revision_metadata_and_utf8_hash():
    original = '开头\n替换前\n结尾\n'
    changed = '开头\n替换后\n新增\n结尾\n'
    first = loop.script_version(original, None, 0)
    assert first['version'] == 1 and first['added'] == 3 and first['removed'] == 0
    second = loop.script_version(changed, original, 1)
    assert second == {
        'version': 2,
        'sha256': hashlib.sha256(changed.encode()).hexdigest(),
        'bytes': len(changed.encode()),
        'added': 2,
        'removed': 1,
    }
    with pytest.raises(ValueError):
        loop.script_version('x' * 65537, None, 0)
