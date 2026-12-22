"""验证响应耗时记录、日志队列背压、消费者故障恢复和受限的知识召回。"""
import asyncio
from threading import BoundedSemaphore, Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from starlette.responses import StreamingResponse

from app.core.request_metrics import BatchLogWriter, RequestMetricsMiddleware
from app.modules.rag import ranking, retrieval
from app.workers import runtime


# 验证流式耗时统计覆盖最后一段正文，并保留安全响应头。
def test_stream_timings_cover_final_body_and_keep_security_headers():
    app, records = FastAPI(), []
    app.add_middleware(RequestMetricsMiddleware, settings=SimpleNamespace(max_upload_bytes=20), writer=records.append)

    # 返回由延迟片段组成的流，以检查响应完成时机。
    @app.get('/api/stream')
    async def endpoint():
        # 逐段延迟发送正文，使响应头与正文完成时间可区分。
        async def body():
            for _ in range(3):
                await asyncio.sleep(.05)
                yield 'data: text\n\n'
        return StreamingResponse(body(), media_type='text/event-stream',
                                 headers={'X-Request-ID': 'old', 'X-Content-Type-Options': 'nosniff'})

    with TestClient(app) as client:
        response = client.get('/api/stream')
    assert response.status_code == 200
    assert response.headers['x-request-id'] == records[0]['request_id']
    assert response.headers['cache-control'] == 'private, no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert records[0]['duration_ms'] >= 140


# 验证日志队列容量受限，提交不阻塞且已有记录能排空。
def test_log_queue_is_bounded_and_drains_without_blocking_submit():
    started, release, saved = Event(), Event(), []

    # 阻塞持久化并通知测试，以便在消费者忙时填满队列。
    def persist(batch):
        started.set()
        assert release.wait(10)
        saved.extend(batch)

    writer = BatchLogWriter(persist, capacity=1)
    writer.start()
    try:
        writer.submit({'id': 1})
        assert started.wait(1)
        writer.submit({'id': 2})
        writer.submit({'id': 3})
        assert writer.snapshot()['queued'] == 1
        assert writer.snapshot()['dropped'] == 1
    finally:
        release.set()
        writer.stop()
    assert [row['id'] for row in saved] == [1, 2]
    assert writer.snapshot()['written'] == 2


# 验证依赖失败不会杀死消费者，主动取消能正常退出。
def test_dependency_failure_does_not_kill_consumer_and_cancellation_exits():
    # 协调依赖故障和恢复时机，观察消费者是否继续处理任务。
    async def scenario():
        recovered = asyncio.Event()
        attempts = 0

        # 记录消费尝试并按测试设定触发故障或恢复。
        async def operation():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OperationalError('claim', {}, OSError())
            recovered.set()
            return False

        task = asyncio.create_task(runtime.consume(operation, name='test'))
        try:
            await asyncio.wait_for(recovered.wait(), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert attempts >= 2
    asyncio.run(scenario())


# 验证消费者会向上抛出编程错误。
def test_consumer_does_not_hide_programming_errors():
    # 主动抛出参数错误，区分程序错误与可恢复依赖故障。
    async def operation():
        raise ValueError('invalid definition')
    with pytest.raises(ValueError):
        asyncio.run(runtime.consume(operation, name='test'))


# 验证文稿任务长时间运行时独立计划队列仍可前进。
def test_long_manuscript_does_not_stop_plan_lane(monkeypatch):
    from app.workers import agent_worker

    # 同步两个工作通道，核对文稿挂起期间计划已经开始。
    async def scenario():
        manuscript_started, plan_started = asyncio.Event(), asyncio.Event()
        # 通知文稿处理已启动并持续等待取消。
        async def manuscript(_):
            manuscript_started.set()
            await asyncio.Event().wait()
        # 等待文稿进入运行后标记计划已开始，证明调度独立。
        async def plan(_):
            await manuscript_started.wait()
            plan_started.set()
            await asyncio.Event().wait()
        # 提供保持等待的心跳任务，以便观察关闭时的取消。
        async def heartbeat(*args, **kwargs):
            await asyncio.Event().wait()
        engine = SimpleNamespace(dispose=lambda: None)
        monkeypatch.setattr(agent_worker, 'create_engine', lambda *a, **kw: engine)
        monkeypatch.setattr(agent_worker, 'get_settings', lambda: SimpleNamespace(agent_worker_database_url='fixture', agent_worker_concurrency=2))
        monkeypatch.setattr(agent_worker, 'process_one', manuscript)
        monkeypatch.setattr(agent_worker.task_worker, 'process_one', plan)
        monkeypatch.setattr(agent_worker, 'heartbeat', heartbeat)
        main = asyncio.create_task(agent_worker.main())
        try:
            await asyncio.wait_for(plan_started.wait(), 1)
        finally:
            main.cancel()
            await asyncio.gather(main, return_exceptions=True)
    asyncio.run(scenario())


# 验证关键词索引可复用，范围或版本变更则重建。
def test_large_keyword_index_reused_but_scope_and_version_changes_rebuild(monkeypatch):
    calls = []
    # 记录参与分词的输入，以核对索引是否重复构建。
    def tokenize(value):
        calls.append(value)
        return value.split()
    monkeypatch.setattr(ranking, 'tokenize', tokenize)
    ranking._indexes.clear()
    chunks = [{'chunk_id': str(i), 'text': 'wave fatigue ' * 60} for i in range(1000)]
    try:
        first = ranking.keyword_search('fatigue', chunks, 10, ('org', 'member1'))
        after_first = len(calls)
        assert ranking.keyword_search('fatigue', chunks, 10, ('org', 'member1')) == first
        assert len(calls) == after_first + 1  # 仅对查询文本分词。
        ranking.keyword_search('fatigue', chunks, 10, ('org', 'member2'))
        assert len(calls) > after_first + 1000
        chunks[0] = {**chunks[0], 'chunk_id': 'new-published-version'}
        before = len(calls)
        ranking.keyword_search('fatigue', chunks, 10, ('org', 'member1'))
        assert len(calls) == before + 1001
        assert ranking.cache_info()['bytes'] <= 128 * 1024 * 1024
    finally:
        ranking._indexes.clear()


# 验证召回超时后到后台 I/O 真正结束才释放并发名额。
def test_recall_timeout_holds_admission_until_background_io_finishes(monkeypatch):
    release = Event()
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(retrieval, '_slots', slots)
    monkeypatch.setattr(retrieval, 'get_settings', lambda: SimpleNamespace(rag_retrieval_timeout_seconds=.03))
    monkeypatch.setattr(retrieval, 'live_chunks', lambda *args: ([], {'profile': {}}, None, None))
    monkeypatch.setattr(retrieval, 'live_candidate_ids', lambda *args: set())
    # 模拟持续占用线程的向量查询，在测试释放后返回空结果。
    def vector(*args):
        assert release.wait(10)
        return [], None
    monkeypatch.setattr(retrieval, 'vector_search', vector)
    scope = SimpleNamespace(org_id=uuid4(), member_id=uuid4())
    body = SimpleNamespace(query='wave', knowledge_base_ids=[], limit=8)
    try:
        result = retrieval.retrieve(scope, body)
        assert 'RAG_RECALL_TIMEOUT' in result.diagnostics['warnings']
        with pytest.raises(HTTPException) as caught:
            retrieval.retrieve(scope, body)
        assert caught.value.status_code == 429
    finally:
        release.set()
    assert slots.acquire(timeout=1), 'slot must be restored once I/O exits'
    slots.release()


# 验证健康检查报告队列和模型可用性，无需实际推理。
def test_health_reports_queue_and_model_readiness_without_inference(environment):
    response = environment.client('one_admin').get('/api/v1/system/health')
    assert response.status_code == 200
    data = response.json()
    assert set(data['queues']) == {'manuscript', 'plan', 'knowledge', 'memory', 'evaluation'}
    assert all(row['queued'] == 0 for row in data['queues'].values())
    assert data['capability_health']['chat'] == 'not_configured'
    assert data['request_metrics']['capacity'] > 0


# 验证任务队列满时仍允许幂等重放与取消。
def test_task_admission_limit_preserves_idempotent_replay_and_cancel(environment, monkeypatch):
    from app.core.config import get_settings
    from tests.test_autonomous_tasks import setup, create
    monkeypatch.setattr(get_settings(), 'member_task_queue_capacity', 1)
    _, member, model, conv = setup(environment)
    request_id = uuid4()
    first = create(member, conv, request_id=request_id)
    assert create(member, conv, request_id=request_id)['id'] == first['id']
    another = member.post('/api/v1/conversations', json={'chat_mode': 'plan', 'model_config_id': model['id']}).json()['id']
    body = {'content': '第二项任务', 'client_request_id': str(uuid4())}
    denied = member.post(f'/api/v1/conversations/{another}/task-runs', json=body)
    assert denied.status_code == 429 and denied.json()['error']['code'] == 'TASK_QUEUE_FULL'
    assert member.post(f'/api/v1/task-runs/{first["id"]}/cancel').status_code == 200
    assert member.post(f'/api/v1/conversations/{another}/task-runs', json=body).status_code == 201


# 验证队列等待时间按当前可领取时间计算。
def test_queue_wait_uses_current_available_time_instead_of_original_job_age(environment, owner_engine):
    from datetime import UTC, datetime, timedelta
    from sqlalchemy import update
    from sqlalchemy.orm import Session
    from app.models.tasks import TaskJob
    from tests.test_autonomous_tasks import setup, create
    admin, _, model, _ = setup(environment)
    conv = admin.post('/api/v1/conversations', json={'chat_mode': 'plan', 'model_config_id': model['id']}).json()['id']
    run = create(admin, conv)
    with Session(owner_engine) as db, db.begin():
        from uuid import UUID
        db.execute(update(TaskJob).where(TaskJob.run_id == UUID(run['id'])).values(
            created_at=datetime.now(UTC) - timedelta(days=2), available_at=datetime.now(UTC) - timedelta(seconds=60)))
    row = admin.get('/api/v1/system/health').json()['queues']['plan']
    assert row['queued'] == 1
    assert 55 <= row['oldest_queued_seconds'] <= 120
