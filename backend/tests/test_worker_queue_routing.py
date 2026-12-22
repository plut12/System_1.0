"""用模拟任务验证共享与独立 Worker 的队列分配顺序，防止跨队列领取任务。"""
import asyncio
from types import SimpleNamespace

import pytest

from app.workers import agent_worker
from app.services.worker_status import combined_execution_online, executor_worker_online


# 验证默认单通道仍按原顺序检查两类队列。
@pytest.mark.parametrize('agent_work,task_work', [(False, False), (True, False), (False, True), (True, True)])
def test_default_single_lane_keeps_both_queues_and_existing_order(monkeypatch, agent_work, task_work):
    calls = []
    # 记录专家队列被检查的顺序，并返回预设领取结果。
    async def manuscript(engine):
        calls.append(('agent', engine))
        return agent_work
    # 记录计划队列被检查的顺序，并返回预设领取结果。
    async def planning(engine):
        calls.append(('task', engine))
        return task_work
    monkeypatch.setattr(agent_worker, 'process_one', manuscript)
    monkeypatch.setattr(agent_worker.task_worker, 'process_one', planning)
    engine = object()
    lanes = agent_worker.consumer_lanes(engine, 1)
    assert len(lanes) == 1 and lanes[0][0] == 'agent-sequential'
    assert asyncio.run(lanes[0][1]()) is (agent_work or task_work)
    assert calls == [('agent', engine), ('task', engine)]


# 验证默认并行通道保留原有队列分配。
@pytest.mark.parametrize('concurrency', [2, 3, 8])
def test_default_parallel_lanes_keep_original_queue_allocation(monkeypatch, concurrency):
    calls = []
    # 记录专家队列获得工作，以核对并行通道分配。
    async def manuscript(engine):
        calls.append('agent')
        return True
    # 记录计划队列获得工作，以核对并行通道分配。
    async def planning(engine):
        calls.append('task')
        return True
    monkeypatch.setattr(agent_worker, 'process_one', manuscript)
    monkeypatch.setattr(agent_worker.task_worker, 'process_one', planning)
    lanes = agent_worker.consumer_lanes(None, concurrency)
    # 逐一运行已分配的消费函数，收集实际访问的队列。
    async def run():
        for _, operation in lanes:
            await operation()
    asyncio.run(run())
    assert len(lanes) == concurrency
    assert calls == ['agent' if index % 2 == 0 else 'task' for index in range(concurrency)]


# 验证专用队列空闲时也不会领取其他类型的任务。
@pytest.mark.parametrize('queue', ['agent', 'task'])
def test_dedicated_queue_never_claims_other_type_even_when_empty(monkeypatch, queue):
    calls = []
    # 记录专家队列领取尝试，并模拟当前没有可用任务。
    async def manuscript(engine):
        calls.append('agent')
        return False
    # 记录计划队列领取尝试，并模拟当前没有可用任务。
    async def planning(engine):
        calls.append('task')
        return False
    monkeypatch.setattr(agent_worker, 'process_one', manuscript)
    monkeypatch.setattr(agent_worker.task_worker, 'process_one', planning)
    # 运行指定队列的消费通道，核实只检查本类型且均返回空闲。
    async def run():
        for _, operation in agent_worker.consumer_lanes(None, 2, queue):
            assert await operation() is False
    asyncio.run(run())
    assert calls == [queue, queue]


# 验证文稿挂起时专用计划通道可运行，取消信号也能到达文稿任务。
def test_blocked_manuscript_does_not_prevent_dedicated_plan_lane_and_cancel_propagates(monkeypatch):
    # 协调文稿阻塞、计划启动及取消，核对两个工作通道的实际状态。
    async def scenario():
        entered, release, planned, cancelled = (asyncio.Event() for _ in range(4))
        # 挂起文稿处理，收到取消时发出标记并继续传播取消。
        async def manuscript(engine):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return True
        # 标记计划工作已经执行，返回已领取任务。
        async def planning(engine):
            planned.set()
            return True
        monkeypatch.setattr(agent_worker, 'process_one', manuscript)
        monkeypatch.setattr(agent_worker.task_worker, 'process_one', planning)
        agent_operation = agent_worker.consumer_lanes(None, 1, 'agent')[0][1]
        task_operation = agent_worker.consumer_lanes(None, 1, 'task')[0][1]
        running = asyncio.create_task(agent_operation())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            assert await asyncio.wait_for(task_operation(), 1)
            assert planned.is_set() and not running.done()
        finally:
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        assert cancelled.is_set()
    asyncio.run(scenario())


# 验证不合法的通道配置在领取任务前失败。
@pytest.mark.parametrize('queue,concurrency', [('unknown', 1), ('all', 0), ('task', 9)])
def test_invalid_lane_configuration_fails_before_claim(queue, concurrency):
    with pytest.raises(ValueError):
        agent_worker.consumer_lanes(None, concurrency, queue)


# 验证各工作进程的可用性与对应执行器及汇总健康状态一致。
@pytest.mark.parametrize('legacy,manuscript,task', [
    (False, False, False), (True, False, False), (False, True, False),
    (False, False, True), (False, True, True),
])
def test_worker_availability_matches_the_actual_executor_and_combined_health(legacy, manuscript, task):
    class Cache:
        # 按心跳键返回旧版、文稿或计划执行器的预设状态。
        def get(self, key):
            return {'hg:v1:agent-worker:heartbeat': legacy,
                    'hg:v1:manuscript-worker:heartbeat': manuscript,
                    'hg:v1:task-worker:heartbeat': task}[key]
    cache = Cache()
    assert executor_worker_online(cache, 'workbuddy') is (legacy or task)
    assert executor_worker_online(cache, 'manuscript') is (legacy or manuscript)
    assert executor_worker_online(cache, 'academic-literature-review') is (legacy or manuscript)
    assert combined_execution_online({'agent-worker': legacy, 'manuscript-worker': manuscript,
                                      'task-worker': task}) is (legacy or (manuscript and task))


# 验证缓存不可用时不会将工作进程报告为就绪。
def test_worker_availability_does_not_report_ready_when_cache_is_unavailable():
    class Cache:
        # 模拟读取心跳时的连接故障，检查健康状态如何降级。
        def get(self, key):
            raise ConnectionError('synthetic Redis outage')
    assert executor_worker_online(Cache(), 'workbuddy') is False
    assert executor_worker_online(Cache(), 'manuscript') is False


# 验证选项接口使用对应执行器的健康状态，且保持既有权限检查。
@pytest.mark.parametrize('task_online,agent_online', [(True, False), (False, True), (True, True)])
def test_options_endpoints_use_executor_specific_health_without_changing_permissions(monkeypatch, task_online, agent_online):
    from app.api import agents, academic
    class Cache:
        # 分别提供计划与文稿执行器的在线状态，隔离健康判断。
        def get(self, key):
            return {'hg:v1:agent-worker:heartbeat': False,
                    'hg:v1:task-worker:heartbeat': task_online,
                    'hg:v1:manuscript-worker:heartbeat': agent_online}[key]
    definition = SimpleNamespace(id='definition', executor_key='workbuddy', key='imported', name='Imported', version=1)
    monkeypatch.setattr(agents, 'cache', Cache())
    monkeypatch.setattr(academic, 'cache', Cache())
    monkeypatch.setattr(agents, 'export_ready', lambda: True)
    monkeypatch.setattr(academic, 'export_ready', lambda: True)
    monkeypatch.setattr(agents.definitions, 'by_key', lambda *args, **kwargs: definition)
    monkeypatch.setattr(agents.definitions, 'linked', lambda *args: [])
    monkeypatch.setattr(agents.definitions, 'executable', lambda *args: True)
    db = SimpleNamespace(scalars=lambda *args: [])
    ctx = SimpleNamespace(org_id='org', permissions={'agents:use', 'chat:use'})
    imported = agents.options(db, ctx, 'imported')
    assert imported['worker_online'] is task_online and imported['can_create'] is True
    definition.executor_key = 'manuscript'
    manuscript = agents.options(db, ctx, 'manuscript')
    assert manuscript['worker_online'] is agent_online and manuscript['can_create'] is False
    scholarly = academic.options(db, ctx)
    assert scholarly['worker_online'] is agent_online and scholarly['can_write'] is False
