"""记录 ASGI 请求耗时，通过有容量限制的队列批量写入请求日志。

安全审计仍由业务事务写入，不能因指标队列积压而丢弃。
"""
import asyncio
import logging
import time
from queue import Empty, Full, Queue
from threading import Lock, Thread
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

log = logging.getLogger('haigong.requests')


class BatchLogWriter:
    # 初始化定长队列、线程锁和写入计数器，实际持久化函数由应用注入。
    def __init__(self, persist, capacity: int = 2048):
        self.persist = persist
        self.queue = Queue(maxsize=capacity)
        self.lock = Lock()
        self.thread = None
        self.users = 0
        self.stopping = False
        self.dropped = self.failed = self.written = 0

    # 在锁内增加使用者计数，确保多个应用生命周期共用同一个后台写入线程。
    def start(self) -> None:
        with self.lock:
            self.users += 1
            self.stopping = False
            if self.thread is None or not self.thread.is_alive():
                self.thread = Thread(target=self._run, daemon=True, name='request-metrics')
                self.thread.start()

    # 请求路径只尝试非阻塞入队；队列已满则累计丢弃数，未启动后台线程时同步写入。
    def submit(self, record: dict) -> None:
        with self.lock:
            active = self.thread is not None and not self.stopping
            if active:
                try:
                    self.queue.put_nowait(record)
                except Full:
                    self.dropped += 1
                return
        # 测试或嵌入宿主未启动应用生命周期时，仍要可靠地写入记录。
        # ASGI 中间件在事件循环之外执行这条写入路径。
        self._persist([record])

    # 成批调用持久化函数，按成功或失败的记录条数更新指标；存储异常不回传给用户请求。
    def _persist(self, batch: list[dict]) -> None:
        try:
            self.persist(batch)
            with self.lock:
                self.written += len(batch)
        except Exception as exc:
            with self.lock:
                self.failed += len(batch)
            log.warning('Request metrics persistence failed: %s', type(exc).__name__)

    # 等待首条记录后取出同批最多一百条写入，无论写入结果如何都标记队列项处理完毕。
    def _run(self) -> None:
        while True:
            try:
                batch = [self.queue.get(timeout=.1)]
            except Empty:
                with self.lock:
                    if self.stopping:
                        return
                continue
            while len(batch) < 100:
                try:
                    batch.append(self.queue.get_nowait())
                except Empty:
                    break
            try:
                self._persist(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    # 最后一个使用者退出后通知线程清空队列，在限定时间内等待并报告未写完的情况。
    def stop(self) -> None:
        with self.lock:
            self.users = max(0, self.users - 1)
            if self.users or self.thread is None:
                return
            self.stopping = True
            thread = self.thread
        thread.join(timeout=5)
        with self.lock:
            if thread.is_alive():
                log.warning('Request metrics drain still pending: %d', self.queue.qsize())
            else:
                self.thread = None

    # 在锁内读取队列长度、容量和写入计数，供运维界面检查积压或丢弃。
    def snapshot(self) -> dict:
        with self.lock:
            return {'queued': self.queue.qsize(), 'capacity': self.queue.maxsize,
                    'dropped': self.dropped, 'failed': self.failed, 'written': self.written}


class RequestMetricsMiddleware:
    # 保存下游 ASGI 应用、配置和指标写入器，供每次请求复用。
    def __init__(self, app, *, settings, writer):
        self.app, self.settings, self.writer = app, settings, writer

    # 为 HTTP 请求设置追踪号并包装发送函数；记录完成或失败的请求，覆盖流式正文的实际发送时长。
    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        state = scope.setdefault('state', {})
        state['request_id'] = str(uuid4())
        started, status = time.perf_counter(), 500
        headers_ms = first_body_ms = finished_ms = None
        outcome, streaming = 'interrupted', False
        path = scope.get('path', '')

        # 在响应头中补充请求标识和安全字段，转发正文时跟踪响应真正结束的时间。
        async def measured_send(message):
            nonlocal status, headers_ms, first_body_ms, finished_ms, outcome, streaming
            now = (time.perf_counter() - started) * 1000
            if message['type'] == 'http.response.start':
                status, headers_ms = message['status'], now
                headers = [(k, v) for k, v in message.get('headers', [])
                           if k.lower() not in {b'x-request-id', b'x-content-type-options'}]
                streaming = any(k.lower() == b'content-type' and b'text/event-stream' in v for k, v in headers)
                headers += [(b'x-request-id', state['request_id'].encode()), (b'x-content-type-options', b'nosniff')]
                if path.startswith('/api/'):
                    headers = [(k, v) for k, v in headers if k.lower() != b'cache-control']
                    headers.append((b'cache-control', b'private, no-store'))
                message = {**message, 'headers': headers}
            if message['type'] == 'http.response.body' and message.get('body') and first_body_ms is None:
                first_body_ms = now
            await send(message)
            if message['type'] == 'http.response.body' and not message.get('more_body', False):
                finished_ms = (time.perf_counter() - started) * 1000
                outcome = 'complete'

        try:
            headers = dict(scope.get('headers', []))
            length = headers.get(b'content-length')
            maximum, code, message = None, '', ''
            workspace_upload = (scope['method'] == 'PUT' and path.startswith('/api/v1/workspaces/')
                                and '/imports/' in path and '/items/' in path)
            connector_upload = (scope['method'] == 'PUT' and path.startswith('/api/v1/connectors/jobs/')
                                and path.endswith('/content'))
            if (scope['method'] == 'POST' and path == '/api/v1/files') or workspace_upload or connector_upload:
                maximum = self.settings.max_upload_bytes + 1024 * 1024
                code, message = 'FILE_TOO_LARGE', '文件超过上传大小限制'
            elif scope['method'] == 'POST' and path.startswith('/api/v1/admin/capability-packages'):
                maximum, code, message = 17 * 1024 * 1024, 'CAPABILITY_PACKAGE_TOO_LARGE', '实现包不能超过16MiB'
            if maximum is not None and length is not None and (not length.isdigit() or int(length) > maximum):
                response = JSONResponse({'error': {'code': code, 'message': message, 'request_id': state['request_id']}}, status_code=413)
                await response(scope, receive, measured_send)
            else:
                await self.app(scope, receive, measured_send)
        except asyncio.CancelledError:
            outcome = 'cancelled'
            raise
        except Exception:
            outcome = 'error'
            raise
        finally:
            if path.startswith('/api/'):
                total_ms = finished_ms if finished_ms is not None else (time.perf_counter() - started) * 1000
                route = getattr(scope.get('route'), 'path', '/unmatched')
                record = {'org_id': state.get('org_id'), 'actor_id': state.get('actor_id'), 'method': scope['method'],
                          'route': route, 'status_code': status, 'duration_ms': int(total_ms), 'request_id': state['request_id']}
                if streaming:
                    log.info('Stream timing request=%s route=%s headers_ms=%s first_body_ms=%s total_ms=%.2f outcome=%s',
                             state['request_id'], route, headers_ms, first_body_ms, total_ms, outcome)
                try:
                    await run_in_threadpool(self.writer, record)
                except Exception as exc:
                    log.warning('Request metrics delivery failed: %s', type(exc).__name__)
