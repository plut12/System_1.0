"""会话生成协调与持久化；流式网络等待期间不占用数据库连接。"""
import asyncio
import json
import logging
import math
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID

import anyio
from redis.exceptions import RedisError
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.core.db import SessionFactory, set_org, set_memory_scope
from app.core.errors import fail
from app.integrations.cache import cache
from app.integrations.chat_stream import stream_chat
from app.integrations.models import ModelCallError, ModelConnection
from app.models.entities import AuditLog, Conversation, Message
from app.services.message_feedback import snapshot as feedback_snapshot
from fastapi import HTTPException
from app.services import execution_access as access
from app.services.authorization import organization_lock

logger = logging.getLogger('haigong')

# 强引用属于执行器；HTTP 订阅结束不影响任务生命周期。
background_runs: set[asyncio.Task[None]] = set()


class RunSubscription:
    """单个 HTTP 观察者的有界队列；断连或消费过慢均不向执行器施加背压。"""

    # 为每个流式订阅者创建独立的有界队列，避免慢客户端占用无限内存。
    def __init__(self) -> None:
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=32)
        self.detached = False

    # 将事件推入订阅队列；若订阅端已脱离或队列已满，按断开策略处理而不阻塞生成。
    def publish(self, frame: str | None) -> None:
        if self.detached:
            return
        if self.queue.full():
            self.detach()
            self.queue.put_nowait('data: ' + json.dumps({'type': 'error', 'code': 'CHAT_OBSERVER_SLOW',
                'message': '连接读取较慢，任务仍在后台运行，请返回会话查看进度'}, ensure_ascii=False) + '\n\n')
        else:
            self.queue.put_nowait(frame)

    # 解除订阅并清空积压事件，使后台生成与已关闭的连接分离。
    def detach(self) -> None:
        self.detached = True
        while not self.queue.empty():
            self.queue.get_nowait()

    # 按顺序向客户端提供队列事件，收到结束标记或连接退出后清理订阅。
    async def events(self) -> AsyncIterator[str]:
        try:
            while True:
                frame = await self.queue.get()
                if frame is None:
                    return
                yield frame
                if self.detached:
                    return
        finally:
            self.detach()


async def start_run(connection: ModelConnection, history: list[dict], user_message: dict, run_id: UUID,
                    conversation_id: UUID, org_id: UUID, actor_id: UUID, request_id: str,
                    lease: tuple[str, str], context_request: dict | None = None) -> AsyncIterator[str]:
    """在响应体开始之前启动独立执行；订阅关闭不取消模型或释放运行租约。"""
    subscription = RunSubscription()

    # 消费实际生成事件并发布给订阅者，捕获失败时发送结束信号并释放上游流。
    async def execute() -> None:
        stream = run_events(connection, history, user_message, run_id, conversation_id, org_id, actor_id,
                            request_id, lease, context_request)
        try:
            async for frame in stream:
                subscription.publish(frame)
        except Exception:
            logger.error('Chat background execution failed', exc_info=False)
            subscription.publish('data: ' + json.dumps({'type': 'error', 'code': 'CHAT_FAILED',
                'message': '请刷新会话核对本次回答状态'}, ensure_ascii=False) + '\n\n')
        finally:
            with anyio.CancelScope(shield=True):
                await stream.aclose()
            subscription.publish(None)

    task = asyncio.create_task(execute(), name=f'chat-run:{run_id}')
    background_runs.add(task)
    task.add_done_callback(background_runs.discard)
    return subscription.events()


# 以组织及会话 Redis 租约排斥并发回答，返回令牌用于之后的所有权校验。
def acquire_run(org_id, conversation_id, run_id):
    lease = (f'hg:v1:chat-run:{org_id}:{conversation_id}', str(run_id))
    try:
        ok = cache.set(*lease, nx=True, ex=math.ceil(get_settings().chat_request_timeout_seconds) + 30)
    except RedisError:
        fail(503, 'CHAT_UNAVAILABLE', '对话协调服务暂不可用，请稍后重试')
    if not ok:
        fail(409, 'CHAT_RUNNING', '本会话已有回答正在生成，请先停止或等待完成')
    return lease


# 仅在令牌匹配时释放租约及取消标志，避免旧回答清理掉新回答的状态。
def release_run(lease, org_id, run_id):
    try:
        cache.eval("if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end return 0", 1, *lease)
        cache.delete(f'hg:v1:chat-cancel:{org_id}:{run_id}')
    except RedisError:
        logger.warning('Chat lease cleanup failed; lease will expire')


# 检查当前运行的取消标志及租约是否仍属本次请求。
def cancellation_requested(lease, org_id, run_id):
    try:
        current, cancelled = cache.mget(lease[0], f'hg:v1:chat-cancel:{org_id}:{run_id}')
    except RedisError:
        raise ModelCallError('CHAT_UNAVAILABLE', '对话协调服务中断，本次生成已停止') from None
    return current != lease[1] or cancelled is not None


# 为指定运行写入有时效的取消信号，不直接改变其他回答的租约。
def request_cancel(org_id, run_id):
    try:
        cache.setex(f'hg:v1:chat-cancel:{org_id}:{run_id}', math.ceil(get_settings().chat_request_timeout_seconds) + 30, '1')
    except RedisError:
        fail(503, 'CHAT_UNAVAILABLE', '停止请求暂未送达，请稍后重试')


# 确认会话租约仍对应指定回答，用于判断遗留 streaming 记录能否回收。
def run_is_active(org_id, conversation_id, run_id):
    try:
        return cache.get(f'hg:v1:chat-run:{org_id}:{conversation_id}') == str(run_id)
    except RedisError:
        fail(503, 'CHAT_UNAVAILABLE', '对话协调服务暂不可用，请稍后重试')


# 过滤运行详情中以下划线开头的内部字段，避免公开模式及技能完整快照。
def public_details(details):
    return {key: value for key, value in (details or {}).items() if not key.startswith('_')}


# 序列化助手消息及安全运行元数据，供 SSE 终态和历史读取使用。
def public_message(item):
    return {'id': str(item.id), 'role': item.role, 'content': item.content, 'created_at': item.created_at.isoformat(),
            'status': item.status, 'reply_to_id': str(item.reply_to_id) if item.reply_to_id else None,
            'run': public_details(item.run_details), 'attachments': [], **feedback_snapshot(item)}


# 在独立短事务锁定助手占位并幂等写入终态，完整回答才触发记忆处理。
def finish_run(org_id, actor_id, conversation_id, run_id, request_id, status, content, details):
    with SessionFactory.begin() as db:
        organization_lock(db, org_id, shared=True)
        set_org(db, org_id)
        item = db.scalar(select(Message).where(Message.org_id == org_id, Message.id == run_id,
            Message.conversation_id == conversation_id).with_for_update())
        if item is None:
            raise RuntimeError('Chat message unavailable')
        # 行锁内再次检查消息状态，重复收尾直接返回已保存结果，避免覆盖终态或重复写审计。
        if item.status != 'streaming':
            return public_message(item)
        guard = item.run_details.get('_access')
        if guard:
            set_memory_scope(db, org_id, UUID(guard['owner_id']))
        from app.services.knowledge_access import dependencies_allowed
        from app.services.knowledge_access import state as knowledge_state
        # 生成期间来源可能被撤权；若依赖校验失败或知识代次已变更，清空待发布正文并将运行记为失败。
        if (details.get('_knowledge_dependencies') and details.get('_knowledge_epoch') != knowledge_state(db, org_id)['epoch']) or not dependencies_allowed(db, details.get('_knowledge_dependencies', [])):
            status, content = 'failed', ''
            details.update(error_code='KNOWLEDGE_ACCESS_REVOKED', error_message='资料来源权限已失效')
        if status == 'complete' and guard:
            try:
                access.validate(db, org_id, UUID(guard['owner_id']), guard['epoch'], {'chat:use'}, UUID(guard['session_id']))
                from app.services.execution_policy import check_chat
                check_chat(db, org_id, UUID(guard['owner_id']), item.run_details.get('permission_snapshot'),
                           item.run_details.get('_skill_snapshot'))
            # 模型正常结束也要复核原会话和执行策略。复核失败时仅保存失败原因，避免已撤权成员取得生成内容。
            except ModelCallError as error:
                status = 'failed'
                content = ''
                details.update(error_code=error.code, error_message=error.message)
        if item.run_details.get('_ask_files'):
            from app.services.ask_files import allowed
            from app.services.authorization import effective_permissions
            owner = UUID(guard['owner_id'])
            if not allowed(db, org_id, owner, item.run_details['_ask_files'], effective_permissions(db, org_id, owner)):
                status = 'failed'
                details.update(error_code='ASK_FILE_UNAVAILABLE', error_message='附件已删除、版本改变或读取权限已撤回')
            if status != 'complete':
                content = ''
                details.pop('file_sources', None)
                details.pop('rag', None)
        item.content, item.status = content, status
        from app.services.answer_metrics import measure_answer
        details['answer_metrics'] = measure_answer(content, finish_reason=details.get('finish_reason'))
        if details.get('rag'):
            from app.modules.rag.context import actual_citations
            details['rag'] = {**details['rag'], 'citations': actual_citations(content, details['rag'].get('candidates', []))}
            provided = {row['n'] for row in details['rag'].get('candidates', [])}
            mentioned = {int(value) for value in re.findall(r'\[(\d{1,3})\](?!\()', content)}
            details['rag']['unresolved_citation_numbers'] = sorted(mentioned - provided)
        item.run_details = {**item.run_details, **details, '_finished_at': datetime.now(UTC).isoformat()}
        conversation = db.get(Conversation, conversation_id)
        if conversation:
            conversation.updated_at = datetime.now(UTC)
            if status == 'complete':
                from app.services.conversation_memory import after_complete
                set_memory_scope(db, org_id, conversation.owner_id)
                after_complete(db, conversation, item)
        db.add(AuditLog(org_id=org_id, actor_id=actor_id, action=f'conversation.run.{status}', resource_type='message',
            resource_id=str(run_id), request_id=request_id,
            details={key: value for key, value in item.run_details.items() if key in
                ('model_id', 'model_name', 'provider', 'latency_ms', 'first_content_ms', 'error_code', 'diagnostics', 'finish_reason')}))
        db.flush()
        return public_message(item)


# 只更新仍运行的消息；短事务不跨模型网络等待，终态写入后旧检查点不能覆盖结果。
def checkpoint_run(org_id: UUID, conversation_id: UUID, run_id: UUID, content: str, details: dict) -> None:
    with SessionFactory.begin() as db:
        set_org(db, org_id)
        item = db.scalar(select(Message).where(Message.org_id == org_id, Message.id == run_id,
            Message.conversation_id == conversation_id).with_for_update())
        if item is not None and item.status == 'streaming':
            if not item.run_details.get('_ask_files'):
                item.content = content
            item.run_details = {**item.run_details, **details}


# 协调上下文构建、上游生成、取消和心跳，先保存终态再向客户端发送完成事件。
# 此生成器只由后台执行器消费，finally 表示执行结束，不再表示页面断连。
async def run_events(connection, history, user_message, run_id, conversation_id, org_id, actor_id, request_id, lease, context_request=None):
    queue = asyncio.Queue(maxsize=8)
    started = monotonic()
    content, status = '', 'cancelled'
    details = {'permission_snapshot': context_request['permission_snapshot']} if context_request and context_request.get('permission_snapshot') else {}
    file_run = bool(context_request and context_request.get('ask_files'))
    file_evidence = None
    persisted = False
    access_failure = None
    last_checkpoint = started
    dirty = False
    checkpoint_failures = 0
    checkpoint_failure = None

    # 按时间间隔在线程池保存已生成的进度，持久化失败时记录诊断而不阻塞每个文本分片。
    async def checkpoint():
        nonlocal last_checkpoint, dirty, checkpoint_failures, checkpoint_failure
        if dirty and monotonic() - last_checkpoint >= 1:
            last_checkpoint = monotonic()
            try:
                await run_in_threadpool(checkpoint_run, org_id, conversation_id, run_id, content,
                                       {**details, 'latency_ms': round((monotonic() - started) * 1000)})
                dirty, checkpoint_failures = False, 0
            except Exception:
                logger.warning('Chat progress persistence failed', exc_info=False)
                checkpoint_failures += 1
                # 偶发写入失败可在下个检查点重试；连续三次失败后通知事件循环停止，以免继续积累无法保存的正文。
                if checkpoint_failures >= 3:
                    checkpoint_failure = {'type': 'error', 'code': 'CHAT_SAVE_FAILED',
                                          'message': '回答进度暂未能保存，请刷新会话核对结果'}

    # 后台构造有预算的上下文后读取模型增量，使用有界队列施加背压并及时关闭上游。
    async def produce():
        nonlocal file_evidence
        stream = None
        try:
            if context_request and 'execution_epoch' in context_request:
                await access.check(org_id, context_request['owner_id'], context_request['execution_epoch'],
                                   {'chat:use'}, context_request['session_id'])
                from app.services.execution_policy import check_chat_live
                await run_in_threadpool(check_chat_live, org_id, context_request['owner_id'], details.get('permission_snapshot'),
                                        details.get('_skill_snapshot'))
            messages = history
            if context_request:
                from app.services.context_builder import build_context
                if context_request.get('knowledge_base_ids'):
                    await queue.put({'type': 'status', 'phase': 'retrieval', 'message': '正在检索所选知识库'})
                if file_run:
                    await queue.put({'type': 'status', 'phase': 'attachments', 'message': '正在读取附件并定位相关原文'})
                messages, memory = await build_context(context_request)
                file_evidence = memory.pop('_file_evidence', None)
                from app.services.knowledge_access import check_run_sources
                dependencies = memory.get('_knowledge_dependencies', [])
                await run_in_threadpool(check_run_sources, org_id, context_request['owner_id'], dependencies, memory.get('_knowledge_epoch') if dependencies else None)
                details['_knowledge_dependencies'] = dependencies
                details['_knowledge_epoch'] = memory.get('_knowledge_epoch')
                # 首次请求模型前保存访问依赖，以便失败或部分生成的结果同样受保护。
                await run_in_threadpool(checkpoint_run, org_id, conversation_id, run_id, '', {'_knowledge_dependencies': dependencies, '_knowledge_epoch': details['_knowledge_epoch']})
                await queue.put({'type': 'context', 'memory': memory})
                if context_request.get('skill'):
                    await queue.put({'type': 'status', 'phase': 'skill', 'skill': context_request['skill'],
                                     'message': '已加载所选 Skill，正在按技能执行任务'})
            if file_run:
                from app.services.ask_files import check_live
                await run_in_threadpool(check_live, context_request)
            stream = stream_chat(connection, messages)
            async for event in stream:
                await queue.put(event)
        except ModelCallError as error:
            await queue.put({'type': 'error', 'code': error.code, 'message': error.message})
        except HTTPException as error:
            detail = error.detail if isinstance(error.detail, dict) else {}
            await queue.put({'type': 'error', 'code': detail.get('code', 'RAG_UNAVAILABLE'), 'message': detail.get('message', '知识库上下文不可用')})
        except Exception:
            logger.error('Chat upstream stream failed', exc_info=False)
            await queue.put({'type': 'error', 'code': 'CHAT_FAILED', 'message': '本次回答未能完成，请重新生成'})
        finally:
            with anyio.CancelScope(shield=True):
                if stream:
                    await stream.aclose()

    worker = None
    guard = None

    # 在长生成期间独立复核权限，确认撤权或探测失败时通知消费端并取消正在运行的生成。
    async def monitor_access():
        nonlocal access_failure, persisted, status
        while True:
            check_started = monotonic()
            try:
                await access.check(org_id, context_request['owner_id'], context_request['execution_epoch'],
                                   {'chat:use'}, context_request['session_id'])
                from app.services.execution_policy import check_chat_live
                await run_in_threadpool(check_chat_live, org_id, context_request['owner_id'], details.get('permission_snapshot'),
                                        details.get('_skill_snapshot'))
                if file_run:
                    from app.services.ask_files import check_live
                    await run_in_threadpool(check_live, context_request)
                from app.services.knowledge_access import check_run_sources
                await run_in_threadpool(check_run_sources, org_id, context_request['owner_id'], details.get('_knowledge_dependencies', []), details.get('_knowledge_epoch') if details.get('_knowledge_dependencies') else None)
            except ModelCallError as error:
                access_failure = {'type': 'error', 'code': error.code, 'message': error.message}
                status = 'failed'
                details.update(error_code=error.code, error_message=error.message,
                               latency_ms=round((monotonic() - started) * 1000))
                if worker:
                    worker.cancel()
                if not queue.full():
                    queue.put_nowait(access_failure)
                # 即使 SSE 消费者停在 yield，独立任务也取消上游并幂等保存终态。
                try:
                    await run_in_threadpool(finish_run, org_id, actor_id, conversation_id,
                                           run_id, request_id, status, content, dict(details))
                    persisted = True
                except Exception:
                    logger.error('Chat authorization stop persistence failed', exc_info=False)
                return
            await asyncio.sleep(max(0, 3 - (monotonic() - check_started)))

    try:
        worker = asyncio.create_task(produce())
        if context_request and 'execution_epoch' in context_request:
            guard = asyncio.create_task(monitor_access())
        yield 'data: ' + json.dumps({'type': 'started', 'run_id': str(run_id), 'user_message': user_message,
            'model_name': connection.model_name, 'timeout_seconds': get_settings().chat_request_timeout_seconds,
            'skill': context_request.get('skill') if context_request else None,
            'mode': context_request.get('mode') if context_request else None}, ensure_ascii=False) + '\n\n'
        last_heartbeat, last_poll = started, 0
        while True:
            now = monotonic()
            if now - last_poll >= .5:
                last_poll = now
                try:
                    cancelled = await run_in_threadpool(cancellation_requested, lease, org_id, run_id)
                    if cancelled:
                        event = {'type': 'cancelled'}
                    else:
                        event = None
                except ModelCallError as error:
                    event = {'type': 'error', 'code': error.code, 'message': error.message}
            else:
                event = None
            if now - started >= get_settings().chat_request_timeout_seconds:
                event = {'type': 'error', 'code': 'MODEL_TIMEOUT', 'message': '本次回答超过时间限制，请重试'}
            if checkpoint_failure:
                event = checkpoint_failure
            if access_failure:
                event = access_failure
            if event is None:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=.5)
                except TimeoutError:
                    await checkpoint()
                    if now - last_heartbeat < 5:
                        continue
                    last_heartbeat = now
                    event = {'type': 'heartbeat', 'elapsed_ms': round((now - started) * 1000)}
            if access_failure:
                event = access_failure
            if event['type'] == 'context':
                context = dict(event['memory'])
                context.pop('_knowledge_dependencies', None)
                context.pop('_knowledge_epoch', None)
                if context.get('rag'):
                    details['rag'] = context.pop('rag')
                if details.get('rag') and not file_run:
                    yield 'data: ' + json.dumps({'type': 'status', 'phase': 'retrieval', 'message': '知识库检索已完成', 'rag': details['rag']}, ensure_ascii=False) + '\n\n'
                details['memory'] = context
                event = {'type': 'status', 'phase': 'memory', 'message': '上下文已准备', 'memory': details['memory']}
            if access_failure:
                event = access_failure
            if event['type'] == 'delta':
                if context_request and details.get('_knowledge_dependencies'):
                    from app.services.knowledge_access import check_run_sources
                    try:
                        await run_in_threadpool(check_run_sources, org_id, context_request['owner_id'], details['_knowledge_dependencies'], details.get('_knowledge_epoch'))
                    except ModelCallError as error:
                        access_failure = {'type': 'error', 'code': error.code, 'message': error.message}
                        continue
                content += event['text']
                details['first_content_ms'] = event['first_content_ms']
                if file_run:
                    # Release the answer only after validating its citations and live file permissions.
                    continue
                dirty = True
            if event['type'] == 'status':
                details['phase'] = {'key': event['phase'], 'message': event['message']}
                if event['phase'] == 'retrieval':
                    details['retrieval_status'] = event['message']
                dirty = True
            terminal = event['type'] in ('result', 'error', 'cancelled')
            if terminal:
                worker.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.gather(worker, return_exceptions=True)
                    status = {'result': 'complete', 'error': 'failed', 'cancelled': 'cancelled'}[event['type']]
                    details.update(latency_ms=round((monotonic() - started) * 1000))
                    if file_run and event['type'] == 'result':
                        from app.services.ask_files import citations, remove_false_scope_claims
                        try:
                            content = remove_false_scope_claims(content, file_evidence)
                            details['file_sources'] = citations(content, file_evidence)
                        except ModelCallError as error:
                            event = {'type': 'error', 'code': error.code, 'message': error.message}
                            status = 'failed'
                    if event['type'] == 'result':
                        details.update({key: event[key] for key in ('first_content_ms', 'diagnostics', 'finish_reason')})
                    if event['type'] == 'error':
                        details.update(error_code=event['code'], error_message=event['message'])
                    try:
                        saved = await run_in_threadpool(finish_run, org_id, actor_id, conversation_id,
                            run_id, request_id, status, content, details)
                        persisted = True
                        actual_status = saved['status']
                        event = {'type': 'completed' if actual_status == 'complete' else actual_status,
                                 'message': saved, **({'code': details['error_code']} if status == 'failed' else {})}
                    except Exception:
                        logger.error('Chat response persistence failed', exc_info=False)
                        event = {'type': 'error', 'code': 'CHAT_SAVE_FAILED', 'message': '回答暂未能保存，请刷新会话核对结果'}
            else:
                await checkpoint()
            yield 'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n'
            if terminal:
                break
    finally:
        with anyio.CancelScope(shield=True):
            if guard:
                guard.cancel()
                await asyncio.gather(guard, return_exceptions=True)
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            if not persisted:
                try:
                    details.update(latency_ms=round((monotonic() - started) * 1000))
                    await run_in_threadpool(finish_run, org_id, actor_id, conversation_id,
                        run_id, request_id, status, content, details)
                except Exception:
                    logger.error('Chat final persistence failed', exc_info=False)
            await run_in_threadpool(release_run, lease, org_id, run_id)
