"""控制权限探测完成与事件循环接收结果的时间，验证系统只接受有效期限内的探测。"""
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Event

import pytest

from app.integrations.models import ModelCallError
from app.modules.agents.harness import safe_failure_details
from app.services import execution_access as access


# 验证按时完成但延迟投递的探测会再次复核授权。
@pytest.mark.parametrize('revoked', [False, True])
def test_timely_probe_with_delayed_delivery_rechecks_current_authorization(revoked):
    started, calls = Event(), []
    # 记录每次续租探测的启动时间，并通知事件循环开始制造延迟。
    def renew(job):
        calls.append(time.monotonic())
        started.set()
        time.sleep(.1)
        if revoked and len(calls) == 2:
            raise ModelCallError('EXECUTION_REVOKED', 'revoked during event-loop stall')
    # 控制事件循环恢复时机，核对延迟投递是否触发额外的授权检查。
    async def scenario():
        task = asyncio.create_task(access.bounded_renew(renew, {}))
        while not started.is_set():
            await asyncio.sleep(.005)
        # 后台检查实际在 100 毫秒内完成，但事件循环在定时器之后才投递结果。
        time.sleep(2.15)
        if revoked:
            with pytest.raises(ModelCallError) as caught:
                await task
            assert caught.value.code == 'EXECUTION_REVOKED'
        else:
            await task
    asyncio.run(scenario())
    assert len(calls) == 2, 'A timely old result must be followed by one fresh probe'


# 验证实际执行超时的探测即使在事件循环恢复前结束也会失败。
def test_late_actual_probe_is_not_accepted_even_if_it_finished_before_loop_resumes():
    started = Event()
    # 让续租回调实际执行时间超过授权探测期限。
    def renew(job):
        started.set()
        time.sleep(2.15)
    # 在探测开始后延迟事件循环恢复，核对判断使用实际完成时间。
    async def scenario():
        task = asyncio.create_task(access.bounded_renew(renew, {}))
        while not started.is_set():
            await asyncio.sleep(.005)
        time.sleep(2.35)
        with pytest.raises(ModelCallError) as caught:
            await task
        assert caught.value.code == 'AUTHZ_CHECK_UNAVAILABLE'
        assert caught.value.details['probe_status'] == 'late'
    asyncio.run(scenario())


# 验证默认线程池耗尽不会阻塞独立的授权探测。
def test_default_executor_saturation_does_not_queue_authorization():
    release, started = Event(), Event()
    # 占用默认执行器的线程，直到测试显式释放。
    def blocking():
        started.set()
        release.wait(4)
    # 填满默认执行器后发起探测，检查授权线程是否仍可调度。
    async def scenario():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
        busy = asyncio.create_task(asyncio.to_thread(blocking))
        while not started.is_set():
            await asyncio.sleep(.005)
        try:
            await asyncio.wait_for(access.bounded_renew(lambda job: None, {}), .8)
        finally:
            release.set()
            await busy
    asyncio.run(scenario())


# 验证授权执行器排满时按期停止，并能区分队列等待超时。
def test_saturated_probe_executor_fails_closed_with_queue_diagnostics(monkeypatch):
    release, started = Event(), Event()
    calls = []
    # 占住授权执行器线程，以便后续探测进入等待队列。
    def blocking():
        started.set()
        release.wait(5)
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(access, '_probe_executor', executor)
        pending = executor.submit(blocking)
        assert started.wait(1)
        try:
            with pytest.raises(ModelCallError) as caught:
                asyncio.run(access.bounded_renew(lambda job: calls.append('must not execute'), {}))
            details = safe_failure_details(caught.value.details)
            assert caught.value.code == 'AUTHZ_CHECK_UNAVAILABLE'
            assert details['probe_status'] == 'queued' and details['probe_queue_ms'] >= 1900
        finally:
            release.set()
            pending.result(1)
    assert not calls


# 验证主动取消授权探测时仍能向调用方传播取消。
def test_cancelled_probe_remains_cancelled():
    release, started = Event(), Event()
    # 通知探测已经开始并保持阻塞，给外层提供取消时机。
    def renew(job):
        started.set()
        release.wait(2)
    # 等待探测启动后取消其异步任务，断言保留取消状态。
    async def scenario():
        task = asyncio.create_task(access.bounded_renew(renew, {}))
        while not started.is_set():
            await asyncio.sleep(.005)
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
    asyncio.run(scenario())


# 验证独立线程中的授权检查保留请求上下文变量。
def test_dedicated_executor_keeps_request_context_variables():
    request_scope = ContextVar('authorization_test_scope', default=None)
    token = request_scope.set('current-request')
    observed = []
    try:
        asyncio.run(access.bounded_renew(lambda job: observed.append(request_scope.get()), {}))
    finally:
        request_scope.reset(token)
    assert observed == ['current-request']


# 验证探测诊断只保留允许的计时等字段。
def test_probe_diagnostics_are_bounded_and_do_not_export_other_values():
    assert safe_failure_details({'stage': 'authorization_check', 'probe_status': 'queued',
        'probe_queue_ms': 123, 'probe_work_ms': float('nan'), 'probe_elapsed_ms': -1,
        'raw_response': 'PRIVATE', 'sql': 'PRIVATE'}) == {
            'stage': 'authorization_check', 'probe_status': 'queued', 'probe_queue_ms': 123}
