# 验证个人记忆跨会话的使用、编辑、停用、遗忘和缓存失效。
import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope, set_org
from app.integrations import memory_model
from app.integrations.memory_vectors import MemoryVectors
from app.models.entities import AuditLog, Message, ModelConfig
from app.models.memory import MemoryItem, MemoryJob
from app.services.context_builder import estimate
from app.services.conversation_memory import schedule_summary
from app.services.personal_memory import profile_for
from app.workers.memory_worker import claim, execute, process_one
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_model_stream import ByteStream


# 建立受限任务调度连接，用于验证领取权限而非读取私有业务正文。
@pytest.fixture
def dispatcher():
    engine = create_engine(get_settings().memory_worker_database_url, hide_parameters=True)
    yield engine
    engine.dispose()


# 为隔离组织配置记忆处理模型并打开必要测试开关，不修改工作台配置。
def enable(member, collect=False):
    response = member.patch('/api/v1/memory/preferences', json={'read_enabled': True, 'collect_enabled': collect})
    assert response.status_code == 200, response.text


# 创建经确认的测试记忆，保留可用于跨会话召回的版本和所有者。
def remember(member, content='回答默认使用中文', **extra):
    response = member.post('/api/v1/memories', json={'content': content, 'category': 'preference', **extra})
    assert response.status_code == 201, response.text
    return response.json()


# 注入受控聊天上游并捕获实际发送的上下文，验证召回不只停留在 UI。
def upstream(monkeypatch, bodies):
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。
    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, stream=ByteStream([b'{"message":{"content":"answer"},"done":true}\n']))
    mocked(monkeypatch, handler)


# 验证确认记忆跨会话召回，并遵守停用、编辑、忘记和缓存版本。
def test_confirmed_memory_cross_conversation_disable_edit_forget_and_cache(environment, monkeypatch):
    _, member, _, conv = configured(environment)
    assert not member.get('/api/v1/memory/preferences').json()['read_enabled']
    item = remember(member)
    bodies = []; upstream(monkeypatch, bodies)
    events(ask(member, conv, '第一问'))
    assert '回答默认使用中文' not in json.dumps(bodies[-1]['messages'], ensure_ascii=False)
    enable(member)
    conv2 = member.post('/api/v1/conversations', json={'title': '另一会话'}).json()['id']
    result = events(ask(member, conv2))[-1]['message']
    assert '回答默认使用中文' in json.dumps(bodies[-1]['messages'], ensure_ascii=False)
    assert result['run']['memory']['memory_ids'] == [item['id']]
    patch = {**item, 'content': '回答默认使用表格', 'expected_version': item['content_version']}
    edited = member.patch('/api/v1/memories/' + item['id'], json=patch)
    assert edited.status_code == 200
    assert member.patch('/api/v1/memories/' + item['id'], json=patch).status_code == 409
    # 新建会话以排除之前轮次本可通过短期历史引用的数据。
    conv3 = member.post('/api/v1/conversations', json={}).json()['id']
    events(ask(member, conv3))
    assert '回答默认使用表格' in json.dumps(bodies[-1]['messages'], ensure_ascii=False)
    assert member.delete('/api/v1/memories/' + item['id'] + '?version=1').status_code == 409
    assert member.delete('/api/v1/memories/' + item['id'] + '?version=2').status_code == 200
    conv4 = member.post('/api/v1/conversations', json={}).json()['id']
    result = events(ask(member, conv4))[-1]['message']
    assert result['run']['memory']['memory_ids'] == []
    assert '回答默认使用表格' not in json.dumps(bodies[-1]['messages'], ensure_ascii=False)


# 验证候选来源、权限、敏感正文过滤和成员组合 RLS 均受验证。
def test_pending_source_permissions_secrets_and_composite_rls(environment, owner_engine):
    admin, member, _, conv = configured(environment)
    source = member.post(f'/api/v1/conversations/{conv}/messages', json={'content': '海工甲水深120米'}).json()
    item = remember(member, '水深120米', category='fact', message_id=source['id'], confirmed=False)
    assert member.get('/api/v1/memories').json()['total'] == 0
    pending = member.get('/api/v1/memories?status=pending').json()['items'][0]
    assert pending['sources'][0]['message_id'] == source['id']
    assert member.post('/api/v1/memories', json={'content': '不是来源原文', 'message_id': source['id']}).status_code == 422
    for client, status in [(admin, 404), (environment.client('two_member'), 404), (environment.client('one_auditor'), 403)]:
        assert client.delete('/api/v1/memories/' + item['id'] + '?version=1').status_code == status
    assert member.post('/api/v1/memories', json={'content': 'API Key: sk-secret-key-sample'}).status_code == 422
    account = environment.accounts['one_member']
    with SessionFactory.begin() as db:
        set_org(db, account.org_id)
        assert db.scalar(select(func.count()).select_from(MemoryItem)) == 0
        set_memory_scope(db, account.org_id, environment.accounts['one_admin'].member_id)
        assert db.scalar(select(func.count()).select_from(MemoryItem)) == 0
        set_memory_scope(db, account.org_id, account.member_id)
        assert db.scalar(select(func.count()).select_from(MemoryItem)) == 1
    with Session(owner_engine) as db:
        logs = list(db.scalars(select(AuditLog).where(AuditLog.org_id == account.org_id)))
        assert '水深120米' not in json.dumps([row.details for row in logs], ensure_ascii=False)
    with SessionFactory() as db:
        set_memory_scope(db, account.org_id, environment.accounts['one_admin'].member_id)
        with pytest.raises(DBAPIError):
            db.add(MemoryItem(org_id=account.org_id, owner_id=account.member_id, content='denied', category='fact', fingerprint='x'))
            db.flush()
        db.rollback()


# 验证上下文重置保留历史但退出模型输入，裁剪保持完整轮次和当前问题。
def test_context_reset_whole_turn_budget_and_current_question(environment, monkeypatch):
    _, member, model, conv = configured(environment)
    bodies = []; upstream(monkeypatch, bodies)
    for question in ['记住当前任务代号A', '继续处理任务A']:
        events(ask(member, conv, question))
    before = member.get(f'/api/v1/conversations/{conv}/messages').json()['total']
    assert member.post(f'/api/v1/conversations/{conv}/memory/reset').status_code == 200
    events(ask(member, conv, '新的话题'))
    assert [row for row in bodies[-1]['messages'] if row['role'] != 'system'] == [{'role': 'user', 'content': '新的话题'}]
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == before + 2
    admin = environment.client('one_admin')
    updated = {**model, 'context_window_tokens': 4096, 'max_tokens': 2048}
    assert admin.patch('/api/v1/model-configs/' + model['id'], json=updated).status_code == 200
    assert ask(member, conv, '中' * 600).status_code == 422
    for _ in range(5):
        events(ask(member, conv, '测试内容' * 15))
    messages = bodies[-1]['messages']
    assert estimate(messages) <= 1024
    assert messages[-1]['role'] == 'user'
    turns = [m for m in messages if m['role'] != 'system']
    assert [m['role'] for m in turns[:-1]] == ['user', 'assistant'] * ((len(turns)-1)//2)


# 验证会话与成员总开关共同控制长期读取，不能只检查其中一项。
def test_conversation_and_global_memory_switches(environment, monkeypatch):
    _, member, _, conv = configured(environment)
    remember(member); enable(member)
    member.patch(f'/api/v1/conversations/{conv}/memory', json={'long_term_enabled': False})
    bodies = []; upstream(monkeypatch, bodies)
    assert events(ask(member, conv))[-1]['message']['run']['memory']['memory_ids'] == []
    member.patch(f'/api/v1/conversations/{conv}/memory', json={'long_term_enabled': True})
    assert events(ask(member, conv))[-1]['message']['run']['memory']['memory_ids']
    enable_response = member.patch('/api/v1/memory/preferences', json={'read_enabled': False})
    assert enable_response.status_code == 200
    new = member.post('/api/v1/conversations', json={}).json()['id']
    assert events(ask(member, new))[-1]['message']['run']['memory']['memory_ids'] == []


# 创建有明确顺序的完整问答历史，供摘要覆盖、预算与游标测试使用。
def seed_turns(engine, account, conv, count):
    from uuid import uuid4
    start = datetime.now(UTC) - timedelta(hours=2)
    with Session(engine) as db, db.begin():
        for i in range(count):
            user_id = uuid4()
            db.add(Message(id=user_id, org_id=account.org_id, conversation_id=UUID(conv), role='user',
                content='海工甲的设计水深是120米。' if i == 0 else f'完成任务第{i}步', created_at=start+timedelta(seconds=i*2)))
            db.flush()
            db.add(Message(org_id=account.org_id, conversation_id=UUID(conv), role='assistant', content='已确认。',
                reply_to_id=user_id, status='complete', created_at=start+timedelta(seconds=i*2+1)))


# 验证长历史经过持久 Worker 摘要后进入真实模型上下文，近期轮次仍完整保留。
def test_hundred_turn_summary_enters_actual_context_and_durable_worker(environment, owner_engine, dispatcher, monkeypatch):
    admin, member, model, conv = configured(environment)
    assert admin.patch('/api/v1/memory/settings', json={'summary_model_id': model['id'], 'allow_shared': True}).status_code == 200
    account = environment.accounts['one_member']
    seed_turns(owner_engine, account, conv, 100)
    seen = []
    # 对选定完整历史生成可识别摘要，供实际上下文包含性和游标校验。 覆盖约束：长历史经过持久 Worker 摘要后进入真实模型上下文，近期轮次仍完整保留。
    async def summarize(model, **kwargs):
        seen.append(kwargs['messages'])
        return '海工甲的设计水深是120米。'
    monkeypatch.setattr(memory_model, 'call', summarize)
    with SessionFactory.begin() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        schedule_summary(db, account.org_id, account.member_id, UUID(conv))
        schedule_summary(db, account.org_id, account.member_id, UUID(conv))
        assert db.scalar(select(func.count()).select_from(MemoryJob)) == 1
    for _ in range(20):
        if not asyncio.run(process_one(dispatcher)):
            break
    state = member.get(f'/api/v1/conversations/{conv}/memory').json()
    assert state['status'] == 'ready' and state['version'] >= 1
    assert '海工甲' in json.dumps(seen[0], ensure_ascii=False)
    bodies = []; upstream(monkeypatch, bodies)
    reply = events(ask(member, conv, '最开始确定的设计水深是多少'))[-1]['message']
    assert '设计水深是120米' in json.dumps(bodies[-1]['messages'], ensure_ascii=False)
    assert reply['run']['memory']['summary_version'] == state['version']
    assert reply['run']['memory']['input_estimate'] <= reply['run']['memory']['input_budget']
    # 独立调度账号无权读取实际记忆正文。
    with Session(dispatcher) as db:
        with pytest.raises(DBAPIError):
            db.execute(text('select content from memory_items'))
        db.rollback()


# 验证重置或清空后，旧摘要和候选提取任务不能写回已失效内容。
def test_worker_summary_reset_and_extraction_clear_cannot_resurrect(environment, owner_engine, dispatcher, monkeypatch):
    admin, member, model, conv = configured(environment)
    admin.patch('/api/v1/memory/settings', json={'summary_model_id': model['id'], 'allow_shared': True})
    account = environment.accounts['one_member']
    seed_turns(owner_engine, account, conv, 20)
    with SessionFactory.begin() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        schedule_summary(db, account.org_id, account.member_id, UUID(conv))
    job = claim(dispatcher)
    assert job['kind'] == 'summarize'
    member.post(f'/api/v1/conversations/{conv}/memory/reset')
    assert asyncio.run(execute(job)) == 'cancelled'
    assert not member.get(f'/api/v1/conversations/{conv}/memory').json()['summary_text']
    enable(member, collect=True)
    bodies = []; upstream(monkeypatch, bodies)
    question = '请记住，我喜欢先给结论。'
    events(ask(member, conv, question))
    job = claim(dispatcher)
    assert job['kind'] == 'extract'
    member.post('/api/v1/memories/clear')
    assert asyncio.run(execute(job)) == 'cancelled'
    assert member.get('/api/v1/memories?status=pending').json()['total'] == 0


# 验证提取只引用用户材料并作为待确认候选，已忘记来源不能静默再出现。
def test_extraction_only_user_quote_pending_and_forgotten_suppression(environment, dispatcher, monkeypatch):
    admin, member, model, conv = configured(environment)
    admin.patch('/api/v1/memory/settings', json={'summary_model_id': model['id'], 'allow_shared': True})
    enable(member, collect=True)
    bodies = []; upstream(monkeypatch, bodies)
    # 返回带可追溯用户引用的候选，覆盖确认前状态及忘记后的抑制逻辑。 覆盖约束：提取只引用用户材料并作为待确认候选，已忘记来源不能静默再出现。
    async def extract(model, **kwargs):
        return json.dumps({'memories': [{'content': '我喜欢先给结论', 'category': 'preference'},
            {'content': '用户是某单位领导', 'category': 'fact'}]}, ensure_ascii=False)
    monkeypatch.setattr(memory_model, 'call', extract)
    events(ask(member, conv, '请记住，我喜欢先给结论。'))
    assert asyncio.run(process_one(dispatcher))
    pending = member.get('/api/v1/memories?status=pending').json()['items']
    assert len(pending) == 1 and pending[0]['content'] == '我喜欢先给结论'
    assert member.get('/api/v1/memories').json()['total'] == 0
    member.delete('/api/v1/memories/' + pending[0]['id'] + '?version=1')
    # 删除任务可能排在提取任务之前，应在无需远程模型的条件下安全处理。
    events(ask(member, conv, '请记住，我喜欢先给结论。'))
    for _ in range(4):
        if not asyncio.run(process_one(dispatcher)):
            break
    assert member.get('/api/v1/memories?status=pending').json()['total'] == 0


# 验证真实向量召回保持成员私有，过期版本被 SQL 剔除且忘记触发删除。
def test_real_milvus_private_semantic_recall_stale_filter_and_delete(environment, owner_engine, dispatcher, monkeypatch):
    admin, member, _, conv = configured(environment)
    embedding = admin.post('/api/v1/model-configs', json={'name': 'memory-embed', 'model_type': 'embedding',
        'provider': 'ollama', 'base_url': 'http://embed.test', 'model_name': 'test-embed'}).json()
    admin.patch('/api/v1/memory/settings', json={'embedding_model_id': embedding['id']})
    # 读取受控或真实集合中的指定向量，辅助验证成员过滤、版本和删除结果。 覆盖约束：真实向量召回保持成员私有，过期版本被 SQL 剔除且忘记触发删除。
    async def vectors(model, **kwargs):
        return [[1., 0., 0.] for _ in kwargs['texts']]
    monkeypatch.setattr(memory_model, 'call', vectors)
    item = remember(member, '海工甲设计水深120米', category='fact')
    enable(member)
    with Session(owner_engine) as db:
        profile = profile_for(db.get(ModelConfig, UUID(embedding['id'])))
    store = MemoryVectors(profile, 3)
    try:
        assert asyncio.run(process_one(dispatcher))
        assert store.search(environment.accounts['one_member'].org_id, environment.accounts['one_member'].member_id, 0, [1.,0.,0.])
        assert not store.search(environment.accounts['one_admin'].org_id, environment.accounts['one_admin'].member_id, 0, [1.,0.,0.])
        bodies = []; upstream(monkeypatch, bodies)
        result = events(ask(member, conv, '当时确定的水深是多少'))[-1]['message']
        assert result['run']['memory']['memory_ids'] == [item['id']], result['run']['memory']
        assert '120米' in json.dumps(bodies[-1]['messages'], ensure_ascii=False)
        from app.services import context_builder
        # 返回故意过期的向量版本，证明 SQL 版本复核会剔除该候选。
        monkeypatch.setattr(context_builder, 'vector_search', lambda *args: [{'distance': 1., 'entity': {'memory_id': item['id'], 'content_version': 999, 'memory_epoch': 0}}])
        assert events(ask(member, conv))[-1]['message']['run']['memory']['memory_ids'] == []
        member.delete('/api/v1/memories/' + item['id'] + '?version=1')
        assert asyncio.run(process_one(dispatcher))
        assert not store.search(environment.accounts['one_member'].org_id, environment.accounts['one_member'].member_id, 0, [1.,0.,0.])
    finally:
        if store.client.has_collection(store.collection):
            store.client.drop_collection(store.collection)
        store.close()


# 验证记忆模型请求协议、容量预算及不完整响应拒绝符合实际适配器行为。
@pytest.mark.parametrize('provider', ['ollama', 'api'])
@pytest.mark.parametrize('mode', ['complete', 'truncated', 'embedding_order'])
def test_memory_model_wire_protocol_budget_and_incomplete_output(monkeypatch, provider, mode):
    from app.integrations.models import ModelCallError
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    original_client = httpx.AsyncClient
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：记忆模型请求协议、容量预算及不完整响应拒绝符合实际适配器行为。
    def handler(request):
        body = json.loads(request.content)
        assert request.headers['Authorization'] == 'Bearer memory-secret'
        if mode == 'embedding_order':
            return httpx.Response(200, json={'embeddings': [[1.]]} if provider == 'ollama' else {'data': [{'index': 1, 'embedding': [1.,0.,0.]}]})
        assert body.get('options', {}).get('num_predict', body.get('max_tokens')) == 64
        if provider == 'ollama':
            assert body['options']['num_ctx'] == 65536
        result = {'message': {'content': 'remember memory-secret'}, 'done': True, 'done_reason': 'length' if mode == 'truncated' else 'stop'} if provider == 'ollama' else {
            'choices': [{'message': {'content': 'remember memory-secret'}, 'finish_reason': 'length' if mode == 'truncated' else 'stop'}]}
        return httpx.Response(200, json=result)
    # 在保留真实客户端参数的同时替换传输层，验证记忆模型请求协议。
    monkeypatch.setattr(memory_model.httpx, 'AsyncClient', lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs))
    model = {'provider': provider, 'base_url': 'http://memory.test' if provider == 'ollama' else 'http://memory.test/v1',
        'model_name': 'test', 'api_key': 'memory-secret', 'context_window_tokens': 65536, 'max_tokens': 64}
    # 在独立异步循环中执行并收尾本场景，避免测试驱动与事件循环状态相互干扰。 覆盖约束：记忆模型请求协议、容量预算及不完整响应拒绝符合实际适配器行为。
    async def run():
        if mode == 'embedding_order':
            await memory_model.call(model, texts=['question'])
        else:
            return await memory_model.call(model, messages=[{'role': 'user', 'content': 'question' * 3000}])
    if mode == 'complete':
        assert asyncio.run(run()) == 'remember [已隐藏]'
    else:
        with pytest.raises(ModelCallError) as caught:
            asyncio.run(run())
        assert caught.value.code == ('MEMORY_GENERATION_TRUNCATED' if mode == 'truncated' else 'MEMORY_MODEL_FAILED')
