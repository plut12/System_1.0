# 验证流式问答的上下文、持久化、幂等重发、重新生成及并发占用处理。
import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations import chat_stream
from app.integrations.cache import cache
from app.integrations.models import ModelConnection
from app.models.entities import AuditLog, Message
from app.services import chat_modes, chat_runs
from tests.test_model_stream import ByteStream


# 创建本组织受控模型和个人会话，返回管理员、成员及配置供协议测试复用。
def configured(environment, provider='ollama'):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    model = admin.post('/api/v1/model-configs', json={'name': '业务对话测试', 'model_type': 'chat', 'provider': provider,
        'base_url': 'http://model.test/v1' if provider == 'api' else 'http://model.test', 'model_name': 'test-model',
        'max_tokens': 2048, 'api_key': 'test-secret-key', 'is_default': True}).json()
    conv = member.post('/api/v1/conversations', json={'title': '新会话'}).json()['id']
    return admin, member, model, conv


# 只替换模型 HTTP 传输边界，保留上层业务、上下文和流解析实现。
def mocked(monkeypatch, handler):
    # 注入受控异步 HTTP 客户端，真实运行协议解析但不访问外部模型。
    monkeypatch.setattr(chat_stream, 'make_async_client', lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False))


# 解析真实 SSE data 帧，并首先确认响应建立成功。
def events(response):
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


# 提交带独立请求号的受控问题，默认走真实问答接口。
def ask(client, conv, content='第一问', **extra):
    return client.post(f'/api/v1/conversations/{conv}/runs', json={
        'client_request_id': str(uuid4()), 'content': content, **extra})


# 验证真实 SSE 协议、多轮上下文、持久化、幂等与重生成保持一致。
@pytest.mark.parametrize('provider', ['ollama', 'api'])
def test_chat_actual_protocol_context_persistence_idempotency_and_regenerate(environment, owner_engine, monkeypatch, provider):
    admin, member, model, conv = configured(environment, provider)
    bodies = []
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。 覆盖约束：真实 SSE 协议、多轮上下文、持久化、幂等与重生成保持一致。
    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        assert body['stream'] is True
        assert request.headers['Authorization'] == 'Bearer test-secret-key'
        if provider == 'ollama':
            assert body['options']['num_predict'] == 2048 and body['options']['num_ctx'] == 32768
            assert body['think'] is False
            raw = b'{"message":{"content":"answer"},"done":false}\n{"message":{"content":""},"done":true,"eval_duration":50000000}\n'
        else:
            assert body['max_tokens'] == 2048
            raw = b'data: {"choices":[\ndata: {"delta":{"content":"answer"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, stream=ByteStream([raw[i:i+7] for i in range(0, len(raw), 7)]))
    mocked(monkeypatch, handler)
    request_id = str(uuid4())
    first = events(ask(member, conv, client_request_id=request_id))
    assert first[0]['type'] == 'started' and first[-1]['type'] == 'completed'
    assert first[-1]['message']['content'] == 'answer'
    assert first[-1]['message']['run']['answer_metrics']['characters'] == 6
    assert ask(member, conv, client_request_id=request_id).status_code == 409
    second = events(ask(member, conv, '第二问'))
    model_question = '第二问' + chat_modes.POLICIES['ask']['answer_suffix']
    assert second[0]['user_message']['content'] == '第二问'
    assert second[-1]['message']['run']['memory']['answer_suffix_applied']
    assert [row for row in bodies[-1]['messages'] if row['role'] != 'system'] == [{'role': 'user', 'content': '第一问'},
        {'role': 'assistant', 'content': 'answer'}, {'role': 'user', 'content': model_question}]
    user_id = second[0]['user_message']['id']
    retry = events(ask(member, conv, '', user_message_id=user_id))
    assert retry[-1]['type'] == 'completed'
    assert bodies[-1]['messages'][-1] == {'role': 'user', 'content': model_question}
    rows = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert [row['role'] for row in rows] == ['user', 'assistant', 'user', 'assistant', 'assistant']
    assert all(row['status'] == 'complete' for row in rows)
    assert rows[-1]['reply_to_id'] == user_id and rows[-1]['run']['model_name'] == 'test-model'
    assert rows[-1]['run']['answer_metrics']['characters'] == 6
    assert not list(cache.scan_iter(f'hg:v1:chat-run:{environment.accounts["one_member"].org_id}:*'))
    with Session(owner_engine) as db:
        audit = list(db.scalars(select(AuditLog).where(AuditLog.org_id == environment.accounts['one_member'].org_id,
            AuditLog.action == 'conversation.run.complete')))
        assert len(audit) == 3
        assert 'test-secret-key' not in json.dumps([item.details for item in audit])
        assert 'answer' not in json.dumps([item.details for item in audit])


# 验证越权、不可用模型和会话忙碌都在创建消息前失败。
def test_chat_permissions_model_errors_and_conversation_busy_do_not_create_messages(environment):
    admin, member, model, conv = configured(environment)
    for client, expected in [(admin, 404), (environment.client('two_member'), 404), (environment.client('one_auditor'), 403)]:
        assert ask(client, conv).status_code == expected
    account = environment.accounts['one_member']
    lease = chat_runs.acquire_run(account.org_id, conv, uuid4())
    try:
        assert ask(member, conv).status_code == 409
        assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 0
    finally:
        chat_runs.release_run(lease, account.org_id, lease[1])
    file = member.post('/api/v1/files', files={'file': ('资料.txt', b'text', 'text/plain')}).json()
    assert ask(member, conv, attachment_ids=[file['id'], file['id']]).status_code == 422
    model['is_enabled'], model['is_default'] = False, False
    assert admin.patch('/api/v1/model-configs/' + model['id'], json=model).status_code == 200
    assert ask(member, conv).status_code == 409
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['total'] == 0


# 验证上游认证、超时或截断失败保留已有部分正文，不能误报完成。
@pytest.mark.parametrize('mode', ['truncated', 'auth', 'timeout'])
def test_failure_preserves_partial_and_is_not_completed(environment, monkeypatch, mode):
    _, member, _, conv = configured(environment)
    if mode == 'timeout':
        # 总预算含真实上下文数据库读取，留出首段交付空间，避免依赖80毫秒机器速度。
        monkeypatch.setattr(get_settings(), 'chat_request_timeout_seconds', 1)
    raw = json.dumps({'message': {'content': 'partial ' * 10}, 'done': False}).encode() + b'\n'
    upstream = ByteStream([raw] + ([b'\n'] * 300 if mode == 'timeout' else []), delay=.01)
    # 按参数模拟认证失败或受控流，用于检查安全错误和部分输出持久化。
    mocked(monkeypatch, lambda request: httpx.Response(401, text='credential-body') if mode == 'auth'
           else httpx.Response(200, stream=upstream))
    response = ask(member, conv)
    result = events(response)[-1]
    assert result['type'] == 'failed' and result['message']['status'] == 'failed'
    assert result['message']['run']['error_code'] == {'auth': 'MODEL_AUTH_FAILED', 'truncated': 'MODEL_STREAM_INCOMPLETE', 'timeout': 'MODEL_TIMEOUT'}[mode]
    assert 'credential-body' not in response.text
    history = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert history[-1]['status'] == 'failed'
    if mode != 'auth':
        assert upstream.closed and history[-1]['content'].startswith('partial')


# 显式取消仍关闭上游、保存部分正文并释放本次租约；页面断连不属于取消。
def test_cancel_closes_upstream_persists_partial_and_releases_lease(environment, owner_engine, monkeypatch):
    _, member, _, conv = configured(environment)
    account = environment.accounts['one_member']
    user = member.post(f'/api/v1/conversations/{conv}/messages', json={'content': '问题'}).json()
    run_id = uuid4()
    with Session(owner_engine) as db, db.begin():
        db.add(Message(id=run_id, org_id=account.org_id, conversation_id=UUID(conv), role='assistant', content='',
            reply_to_id=UUID(user['id']), status='streaming', run_details={'model_name': 'test-model'}))
    closed = []
    # 让受控输出持续等待或逐段到达，便于验证取消和总预算边界。 覆盖约束：取消回答关闭上游、保存部分正文并释放本次租约。
    async def slow(connection, history):
        try:
            yield {'type': 'delta', 'text': '已收到的正文', 'first_content_ms': 5}
            await asyncio.sleep(3600)
        finally:
            closed.append(True)
    monkeypatch.setattr(chat_runs, 'stream_chat', slow)
    lease = chat_runs.acquire_run(account.org_id, conv, run_id)
    # 在独立异步循环中执行并收尾本场景，避免测试驱动与事件循环状态相互干扰。 覆盖约束：取消回答关闭上游、保存部分正文并释放本次租约。
    async def run():
        generator = await chat_runs.start_run(ModelConnection('ollama', 'chat', 'http://model.test', 'test-model'), [], user,
            run_id, UUID(conv), account.org_id, account.user_id, 'cancel-check', lease)
        assert 'started' in await anext(generator)
        assert 'delta' in await anext(generator)
        response = await asyncio.to_thread(member.post, f'/api/v1/conversations/{conv}/runs/{run_id}/cancel')
        assert response.status_code == 200
        async for frame in generator:
            event = json.loads(frame[6:])
            if event['type'] == 'cancelled':
                assert event['message']['content'] == '已收到的正文'
        await generator.aclose()
    asyncio.run(run())
    assert closed and cache.get(lease[0]) is None
    # 人工插入的记录使用数据库时钟，按运行 ID 校验，避免宿主/容器时钟差影响排序。
    row = next(item for item in member.get(f'/api/v1/conversations/{conv}/messages').json()['items'] if item['id'] == str(run_id))
    assert row['status'] == 'cancelled' and row['content'] == '已收到的正文'
    with Session(owner_engine) as db:
        assert db.scalar(select(AuditLog).where(AuditLog.resource_id == str(run_id), AuditLog.action == 'conversation.run.cancelled'))


# 验证消费者断开后后台生成仍能保存检查点并完成。
@pytest.mark.parametrize('observer', ['disconnect', 'before_first_frame', 'slow', 'checkpoint_retry'])
def test_detached_generation_checkpoints_and_completes(environment, owner_engine, monkeypatch, observer):
    _, member, _, conv = configured(environment)
    account = environment.accounts['one_member']
    user = member.post(f'/api/v1/conversations/{conv}/messages', json={'content': '后台继续'}).json()
    run_id = uuid4()
    original_checkpoint = chat_runs.checkpoint_run
    with Session(owner_engine) as db, db.begin():
        db.add(Message(id=run_id, org_id=account.org_id, conversation_id=UUID(conv), role='assistant',
            content='', reply_to_id=UUID(user['id']), status='streaming', run_details={'model_name': 'test-model'}))

    # 通过事件控制生成与断开的顺序，核对后台保存的结果。
    async def scenario():
        produced, proceed, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original = chat_runs.checkpoint_run
        attempts = 0

        # 记录检查点写入次数，并控制测试观察持久化的时机。
        def checkpoint(*args):
            nonlocal attempts
            attempts += 1
            if observer == 'checkpoint_retry' and attempts == 1:
                raise RuntimeError('controlled transient checkpoint failure')
            original(*args)
            asyncio_loop.call_soon_threadsafe(saved.set)

        # 持续产出较小的文本增量，使测试可以在完成前断开消费者。
        async def slow(*args):
            yield {'type': 'status', 'phase': 'waiting', 'message': '等待受控模型'}
            for _ in range(80):
                yield {'type': 'delta', 'text': '片', 'first_content_ms': 1}
            produced.set()
            await proceed.wait()
            yield {'type': 'delta', 'text': '完成', 'first_content_ms': 1}
            yield {'type': 'result', 'first_content_ms': 1, 'diagnostics': {}, 'finish_reason': 'stop'}

        asyncio_loop = asyncio.get_running_loop()
        monkeypatch.setattr(chat_runs, 'checkpoint_run', checkpoint)
        monkeypatch.setattr(chat_runs, 'stream_chat', slow)
        lease = chat_runs.acquire_run(account.org_id, conv, run_id)
        before = set(chat_runs.background_runs)
        subscription = await chat_runs.start_run(ModelConnection('ollama', 'chat', 'http://model.test', 'test-model'),
            [], user, run_id, UUID(conv), account.org_id, account.user_id, 'detach-check', lease)
        task, = chat_runs.background_runs - before
        try:
            if observer == 'disconnect':
                assert 'started' in await anext(subscription)
                await subscription.aclose()
            elif observer == 'before_first_frame':
                await subscription.aclose()
            # slow 不读取订阅，超过队列容量的增量仍需全部被后台消费。
            await asyncio.wait_for(produced.wait(), 3)
            await asyncio.wait_for(saved.wait(), 3)
            if observer == 'checkpoint_retry':
                assert attempts >= 2
            assert not task.done()
            assert cache.get(lease[0]) == str(run_id)
            page = await asyncio.to_thread(member.get, f'/api/v1/conversations/{conv}/messages')
            row = next(item for item in page.json()['items'] if item['id'] == str(run_id))
            assert row['status'] == 'streaming' and row['content'] == '片' * 80
            assert row['run']['phase'] == {'key': 'waiting', 'message': '等待受控模型'}
            assert row['run']['latency_ms'] >= 1000
            assert (await asyncio.to_thread(ask, member, conv, '禁止同会话重入')).status_code == 409
            if observer == 'slow':
                frames = [frame async for frame in subscription]
                assert len(frames) == 1 and 'CHAT_OBSERVER_SLOW' in frames[0]
            proceed.set()
            await asyncio.wait_for(task, 3)
            assert task not in chat_runs.background_runs and cache.get(lease[0]) is None
        finally:
            proceed.set()
            await subscription.aclose()
            if not task.done():
                await asyncio.wait_for(task, 3)

    asyncio.run(scenario())
    monkeypatch.setattr(chat_runs, 'checkpoint_run', original_checkpoint)
    row = next(item for item in member.get(f'/api/v1/conversations/{conv}/messages').json()['items'] if item['id'] == str(run_id))
    assert row['status'] == 'complete' and row['content'] == '片' * 80 + '完成'
    # 终态后到达的旧检查点不得复活或覆盖已完成消息。
    chat_runs.checkpoint_run(account.org_id, UUID(conv), run_id, '旧正文', {})
    with Session(owner_engine) as db:
        assert db.get(Message, run_id).content == row['content']


# 持续检查点故障明确失败，不能误报为用户取消或让后台任务无限等待。
def test_repeated_checkpoint_failure_is_failed_instead_of_cancelled(monkeypatch):
    saved, attempts, closed = [], [], []

    # 在写检查点时记录尝试并抛错，触发持久化失败分支。
    def broken_checkpoint(*args):
        attempts.append(True)
        raise RuntimeError('controlled persistence failure')

    # 记录收尾时的运行状态，并构造对应的消息结果。
    def finish(org_id, actor_id, conversation_id, run_id, request_id, status, content, details):
        saved.append(status)
        return {'id': str(run_id), 'status': status, 'content': content, 'run': details}

    # 在部分输出后挂起，并在取消时记录上游已关闭。
    async def upstream(*args):
        try:
            yield {'type': 'delta', 'text': '部分正文', 'first_content_ms': 1}
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(chat_runs, 'stream_chat', upstream)
    monkeypatch.setattr(chat_runs, 'checkpoint_run', broken_checkpoint)
    monkeypatch.setattr(chat_runs, 'finish_run', finish)
    monkeypatch.setattr(chat_runs, 'cancellation_requested', lambda *args: False)
    monkeypatch.setattr(chat_runs, 'release_run', lambda *args: None)

    # 启动受控聊天运行并消费事件，观察持久化故障后的收尾。
    async def scenario():
        stream = await chat_runs.start_run(ModelConnection('ollama', 'chat', 'http://model.test', 'test-model'),
            [], {}, uuid4(), uuid4(), uuid4(), uuid4(), 'save-failed', ('lease', 'token'))
        return [json.loads(frame[6:]) async for frame in stream]

    result = asyncio.run(asyncio.wait_for(scenario(), 6))
    assert len(attempts) == 3 and closed and saved == ['failed']
    assert result[-1]['type'] == 'failed'
    assert result[-1]['message']['content'] == '部分正文'
    assert result[-1]['message']['run']['error_code'] == 'CHAT_SAVE_FAILED'


# 验证总时限耗尽时取消仍在等待的上下文准备，不再启动模型。
def test_total_budget_stops_pending_context_without_starting_model(monkeypatch):
    from app.services import context_builder
    closed, model_calls = [], []

    # 持续等待上下文，并在被取消时记录清理已执行。
    async def context(*args):
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    # 记录模型是否被调用，用于断言超时发生在调度之前。
    async def model(*args):
        model_calls.append(True)
        yield {'type': 'result'}

    # 构造带终态和已生成正文的结果供事件流返回。
    def finish(org_id, actor_id, conversation_id, run_id, request_id, status, content, details):
        return {'id': str(run_id), 'status': status, 'content': content, 'run': details}

    monkeypatch.setattr(get_settings(), 'chat_request_timeout_seconds', .05)
    monkeypatch.setattr(context_builder, 'build_context', context)
    monkeypatch.setattr(chat_runs, 'stream_chat', model)
    monkeypatch.setattr(chat_runs, 'finish_run', finish)
    monkeypatch.setattr(chat_runs, 'cancellation_requested', lambda *args: False)
    monkeypatch.setattr(chat_runs, 'release_run', lambda *args: None)

    # 启动受限时的聊天流并收集事件，核对超时与取消结果。
    async def scenario():
        stream = await chat_runs.start_run(ModelConnection('ollama', 'chat', 'http://model.test', 'test-model'),
            [], {}, uuid4(), uuid4(), uuid4(), uuid4(), 'context-budget', ('lease', 'token'),
            context_request={'knowledge_base_ids': []})
        return [json.loads(frame[6:]) async for frame in stream]

    result = asyncio.run(asyncio.wait_for(scenario(), 3))
    assert closed and not model_calls
    assert result[-1]['type'] == 'failed' and result[-1]['message']['run']['error_code'] == 'MODEL_TIMEOUT'


# 验证跨分片秘密仍被脱敏，只有真实上游完成才算回答成功。
def test_stream_redacts_across_fragments_and_requires_actual_completion(monkeypatch):
    secret = 'long-secret-key'
    chunks = [json.dumps({'message': {'content': part}, 'done': False}).encode() + b'\n'
              for part in ['正文 ', secret[:4], secret[4:], ' 结束']]
    chunks.append(b'{"done":true,"message":{"content":""}}\n')
    # 返回指定字节分片的模型流，验证跨分片解码与取消收尾。
    mocked(monkeypatch, lambda request: httpx.Response(200, stream=ByteStream(chunks)))
    # 收集异步模型事件直到终态，便于检查分片正文和清理行为。
    async def collect():
        return [event async for event in chat_stream.stream_chat(ModelConnection('ollama', 'chat', 'http://model.test', 'test-model', api_key=secret), [{'role':'user','content':'hello'}])]
    result = asyncio.run(collect())
    assert secret not in json.dumps(result)
    assert ''.join(event['text'] for event in result if event['type'] == 'delta') == '正文 [已隐藏] 结束'


# 验证重生成不能引用其他成员问题或已非最近一轮的问题。
def test_retry_rejects_other_private_and_older_questions(environment, monkeypatch):
    _, member, _, conv = configured(environment)
    first = member.post(f'/api/v1/conversations/{conv}/messages', json={'content':'old'}).json()['id']
    member.post(f'/api/v1/conversations/{conv}/messages', json={'content':'new'})
    assert ask(member, conv, '', user_message_id=first).status_code == 409
    assert ask(member, conv, '', user_message_id=str(uuid4())).status_code == 404
