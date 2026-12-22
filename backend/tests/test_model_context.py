"""验证已保存的模型上下文和输出预算应用于聊天、润色和模型探测请求。"""
import json

import httpx
import pytest

from app.core.config import get_settings
from app.integrations import models
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_model_stream import ByteStream, client_for
from tests.test_prompt_enhancement import enhance


# 验证已保存的模型配置传入聊天、增强及两个探测入口。
def test_saved_edits_reach_chat_enhancement_and_both_probes(environment, monkeypatch):
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    admin, member, model, conv = configured(environment)
    captured = []

    # 区分列举模型与生成请求，记录实际传给模型的配置。
    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, json={'models': [{'name': 'test-model'}]})
        body = json.loads(request.content)
        captured.append(body)
        result = {'message': {'content': '请说明具体需求与验收标准。'}, 'done': True, 'done_reason': 'stop'}
        if body['stream']:
            return httpx.Response(200, stream=ByteStream([(json.dumps(result) + '\n').encode()]))
        return httpx.Response(200, json=result)

    mocked(monkeypatch, handler)
    client_for(monkeypatch, handler)
    monkeypatch.setattr(models, 'make_client', lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    for window in (8192, 262144, 65536, 8192):
        # 使用与编辑器相同的保存接口，再读回实际持久化的配置值。
        saved = admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'context_window_tokens': window, 'max_tokens': 512})
        assert saved.status_code == 200, saved.text
        assert saved.json()['context_window_tokens'] == window
        captured.clear()
        assert events(ask(member, conv))[-1]['type'] == 'completed'
        assert events(enhance(member, model))[-1]['type'] == 'completed'
        path = '/api/v1/model-configs/' + model['id']
        sync_probe = admin.post(path + '/test')
        assert sync_probe.status_code == 200, sync_probe.text
        assert sync_probe.json()['diagnostics']['requested_context'] == window
        stream_result = events(admin.post(path + '/test-stream'))[-1]
        assert stream_result['type'] == 'result'
        assert stream_result['result']['diagnostics']['requested_context'] == window
        assert len(captured) == 4
        assert [body['options']['num_ctx'] for body in captured] == [window] * 4


# 验证保存的上下文窗口决定较大输入能否被接受。
@pytest.mark.parametrize('provider', ['ollama', 'api'])
def test_saved_window_controls_acceptance_of_large_input(environment, monkeypatch, provider):
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    admin, member, model, conv = configured(environment, provider)
    captured = []

    # 记录模型实际收到的请求，以核对保存配置的效果。
    def handler(request):
        body = json.loads(request.content)
        captured.append(body)
        if provider == 'ollama':
            assert body['options']['num_ctx'] == 65536
            raw = b'{"message":{"content":"OK"},"done":true,"done_reason":"stop"}\n'
        else:
            assert 'num_ctx' not in body and 'options' not in body
            raw = b'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, stream=ByteStream([raw]))

    mocked(monkeypatch, handler)
    large_question = '中' * 10000  # 约 30K 字节的 UTF-8 输入超过旧环境上限，但仍落在已保存的 64K 窗口内。
    for window in (8192, 65536):
        saved = admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'context_window_tokens': window})
        assert saved.status_code == 200, saved.text
        response = ask(member, conv, large_question)
        if window == 8192:
            assert response.status_code == 422, response.text
            assert not captured
        else:
            assert events(response)[-1]['type'] == 'completed'
            assert len(captured) == 1
            assert any(message['content'] == large_question for message in captured[0]['messages'])

# 验证不合理的输出与窗口组合在保存时被拒绝。
@pytest.mark.parametrize('provider', ['ollama', 'api'])
def test_invalid_output_window_is_rejected_at_save(environment, provider):
    admin, _, model, _ = configured(environment, provider)
    for window, output in [(131072, 131072), (8192, 8000), (2048, 769)]:
        response = admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'context_window_tokens': window, 'max_tokens': output})
        assert response.status_code == 422, response.text
        assert response.json()['error']['code'] == 'VALIDATION_ERROR'
    # 保存时和执行时的校验都应接受恰好达到下限的值。
    saved = admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'context_window_tokens': 2048, 'max_tokens': 768})
    assert saved.status_code == 200, saved.text
    from app.services.context_builder import input_budget
    assert input_budget(provider, 2048, 768)[1] == 256


# 验证非聊天模型不应用生成阶段的输出预算。
def test_non_chat_models_do_not_use_generation_budget():
    from app.schemas import ModelConfigIn
    for kind in ('embedding', 'rerank'):
        config = ModelConfigIn(name='test', model_type=kind, provider='api', base_url='http://localhost:19999', model_name='test', context_window_tokens=1024, max_tokens=4096)
        assert config.model_type == kind


# 验证上下文校验结果说明为输出预留的容量。
def test_context_validation_explains_reservation():
    from pydantic import ValidationError
    from app.schemas import ModelConfigIn
    with pytest.raises(ValidationError, match='1280'):
        ModelConfigIn(name='test', model_name='test', base_url='http://localhost:19999', context_window_tokens=131072, max_tokens=131072)
