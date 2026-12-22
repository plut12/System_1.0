"""系统评估发现的输入边界与外部服务故障回归。"""
import asyncio

import httpx
import pytest

from app.integrations.models import ModelCallError
from app.modules.agents import loop_tools


# 验证含空字符的文本在写入数据库前即被拒绝。
@pytest.mark.parametrize('endpoint,body', [
    ('/conversations', {'title': '标题\x00尾部'}),
    ('/admin/roles', {'code': 'valid_role', 'name': '\x00', 'permissions': []}),
    ('/model-configs', {'name': '模型\x00', 'model_name': 'model', 'base_url': 'http://127.0.0.1:8080'}),
])
def test_nul_text_is_rejected_before_database(environment, endpoint, body):
    client = environment.client('one_admin')
    response = client.post('/api/v1' + endpoint, json=body)
    assert response.status_code == 422, response.text
    assert response.json()['error']['code'] == 'VALIDATION_ERROR'


# 验证含空字符的消息在进入数据库前被拒绝。
def test_nul_message_is_rejected_before_database(environment):
    client = environment.client('one_member')
    conversation = client.post('/api/v1/conversations', json={}).json()['id']
    response = client.post(f'/api/v1/conversations/{conversation}/messages', json={'content': '正文\x00尾部'})
    assert response.status_code == 422, response.text
    assert client.get(f'/api/v1/conversations/{conversation}/messages').json()['total'] == 0


# 验证记忆字段拒绝空字符。
@pytest.mark.parametrize('field', ['content', 'memory_key', 'entity_key'])
def test_nul_memory_fields_are_rejected(environment, field):
    client = environment.client('one_member')
    response = client.post('/api/v1/memories', json={'content': '项目资料', field: 'text\x00'})
    assert response.status_code == 422


# 验证搜索响应格式错误时返回可公开的错误信息。
@pytest.mark.parametrize('body', [[], {'message': None}, {'message': {'items': [None]}},
                                {'message': {'items': [{'title': 'invalid string'}]}}])
def test_malformed_search_response_has_safe_error(monkeypatch, body):
    original = httpx.AsyncClient
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)), **kwargs))
    with pytest.raises(ModelCallError) as error:
        asyncio.run(loop_tools.search({'source': 'crossref', 'query': 'ocean', 'limit': 2}))
    assert error.value.code == 'TASK_SEARCH_FAILED'


# 验证来源摘要为空时仍能正常处理搜索结果。
def test_optional_null_abstract_does_not_break_search(monkeypatch):
    original = httpx.AsyncClient
    monkeypatch.setattr(loop_tools.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            'message': {'items': [{'title': ['Paper'], 'abstract': None, 'URL': 'https://doi.org/example'}]}})), **kwargs))
    result = asyncio.run(loop_tools.search({'source': 'crossref', 'query': 'ocean', 'limit': 2}))
    assert result['items'][0]['title'] == 'Paper'
    assert result['items'][0]['summary'] == ''


# 验证输入模式拒绝无效 UTF-8 文本及空字符。
@pytest.mark.parametrize('content', ['正文\x00尾部', '正文\ud800', '\udfff'])
def test_invalid_utf8_and_nul_are_rejected_by_schema(content):
    from pydantic import ValidationError
    from app.schemas import MessageIn, ConversationIn
    for schema, field in [(MessageIn, 'content'), (ConversationIn, 'title')]:
        with pytest.raises(ValidationError):
            schema.model_validate({field: content})


# 验证文件名不满足输入要求时拒绝提交。
def test_invalid_filename_is_rejected(environment):
    client = environment.client('one_member')
    # httpx 的 files 参数会转义控制字符，用原始 multipart 复现实际非法文件名。
    payload = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="bad\x00.txt"\r\nContent-Type: text/plain\r\n\r\ntext\r\n--boundary--\r\n'
    response = client.post('/api/v1/files', content=payload,
                           headers={'Content-Type': 'multipart/form-data; boundary=boundary'})
    assert response.status_code == 422
    assert response.json()['error']['code'] == 'FILE_NAME'
