"""只读的个人会话运行摘要；不加载正文、模型配置或执行快照。"""
from datetime import datetime, timedelta

from redis.exceptions import RedisError
from sqlalchemy import and_, case, select

from app.core.errors import fail
from app.integrations.cache import cache
from app.models.agents import AgentRun
from app.models.entities import Conversation, Message
from app.models.tasks import TaskRun

TERMINAL = frozenset({'completed', 'failed', 'cancelled'})
ACTIVE = ('queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool')


def checked_ask_rows(db, ctx, rows):
    """一次MGET核对Ask租约；失租后批量重查，避免把刚完成并释放租约的回答误判失败。"""
    candidates = [row for row in rows if not row['task_id'] and not row['agent_id'] and row['status'] == 'streaming']
    if not candidates:
        return rows
    keys = [f'hg:v1:chat-run:{ctx.org_id}:{row["conversation_id"]}' for row in candidates]
    try:
        leases = cache.mget(keys)
    except RedisError:
        fail(503, 'CHAT_UNAVAILABLE', '对话协调服务暂不可用，请稍后同步任务状态')
    lost = {row['run_id']: row for row, lease in zip(candidates, leases, strict=True) if lease != str(row['run_id'])}
    if not lost:
        return rows
    refreshed = {row['run_id']: row for row in db.execute(select(Message.id.label('run_id'), Message.status,
        Message.run_details['_finished_at'].astext.label('ask_finished_at'),
        Message.run_details['latency_ms'].astext.label('latency_ms')).join(Conversation, and_(
            Conversation.org_id == Message.org_id, Conversation.id == Message.conversation_id)).where(
                Message.org_id == ctx.org_id, Message.id.in_(lost), Conversation.org_id == ctx.org_id,
                Conversation.owner_id == ctx.member.id, Conversation.archived_at.is_(None))).mappings()}
    result = []
    for row in rows:
        if row['run_id'] in lost:
            current = refreshed.get(row['run_id'])
            if not current:
                continue
            row.update(current)
            if row['status'] == 'streaming':
                # 执行器已失去协调租约；不写库，不以最后检查点时间冒充真实结束时间。
                row.update(status='failed', ask_finished_at=None, latency_ms=None)
        result.append(row)
    return result


def ask_finished_at(value, created_at, latency_ms):
    """新运行使用持久终态时间；旧运行只在实际记录了耗时时估算。"""
    if isinstance(value, str):
        try:
            finished = datetime.fromisoformat(value)
            if finished.tzinfo is not None:
                return finished
        except ValueError:
            pass
    try:
        latency = float(latency_ms)
        if 0 <= latency <= 24 * 60 * 60 * 1000:
            return created_at + timedelta(milliseconds=latency)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def summaries(db, ctx, ids):
    """单次查询本人会话：活动运行优先，否则最新助手运行覆盖旧终态。"""
    if not ids:
        return []
    # 旧run_id恢复后仍可能有更新的终态消息，因此先取真实活动状态，再比较创建时间。
    # reply_to_id 排除系统提示与手工辅助消息；个人归属独立于组织RLS再次限定。
    active = case((TaskRun.id.is_not(None), and_(TaskRun.execution_epoch == ctx.member.execution_epoch,
        TaskRun.status.in_(ACTIVE))), (AgentRun.id.is_not(None), and_(
            AgentRun.execution_epoch == ctx.member.execution_epoch, AgentRun.status.in_(ACTIVE))),
        else_=Message.status == 'streaming')
    query = select(Message.id.label('run_id'), Message.conversation_id, Message.created_at,
        Message.status, Message.run_details['skill']['id'].astext.label('skill_id'),
        Message.run_details['_finished_at'].astext.label('ask_finished_at'),
        Message.run_details['latency_ms'].astext.label('latency_ms'),
        TaskRun.id.label('task_id'), TaskRun.status.label('task_status'),
        TaskRun.event_sequence.label('task_revision'), TaskRun.execution_epoch.label('task_epoch'),
        TaskRun.finished_at.label('task_finished_at'), TaskRun.created_at.label('task_created_at'),
        AgentRun.id.label('agent_id'), AgentRun.status.label('agent_status'),
        AgentRun.event_sequence.label('agent_revision'), AgentRun.execution_epoch.label('agent_epoch'),
        AgentRun.finished_at.label('agent_finished_at'), AgentRun.started_at.label('agent_started_at'),
        AgentRun.created_at.label('agent_created_at')).join(Conversation, and_(
            Conversation.org_id == Message.org_id, Conversation.id == Message.conversation_id)).outerjoin(TaskRun, and_(
            TaskRun.id == Message.id, TaskRun.conversation_id == Message.conversation_id,
            TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id)).outerjoin(AgentRun, and_(
                AgentRun.id == Message.id, AgentRun.conversation_id == Message.conversation_id,
                AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id)).where(
                    Conversation.org_id == ctx.org_id, Conversation.owner_id == ctx.member.id,
                    Conversation.archived_at.is_(None), Conversation.id.in_(ids), Message.org_id == ctx.org_id,
                    Message.role == 'assistant', Message.reply_to_id.is_not(None)).distinct(Message.conversation_id).order_by(
                        Message.conversation_id, active.desc(), Message.created_at.desc(), Message.id.desc())
    rows = checked_ask_rows(db, ctx, [dict(row) for row in db.execute(query).mappings()])
    items = []
    for row in rows:
        if row['task_id']:
            kind, status, revision = 'plan', row['task_status'], row['task_revision']
            started_at, finished_at = row['task_created_at'], row['task_finished_at']
            epoch = row['task_epoch']
        elif row['agent_id']:
            kind, status, revision = 'agent', row['agent_status'], row['agent_revision']
            started_at = row['agent_started_at'] or row['agent_created_at']
            finished_at, epoch = row['agent_finished_at'], row['agent_epoch']
        else:
            kind, revision, epoch = 'skill' if row['skill_id'] else 'ask', 0, ctx.member.execution_epoch
            status = {'streaming': 'running', 'complete': 'completed'}.get(row['status'], row['status'])
            started_at = row['created_at']
            finished_at = ask_finished_at(row['ask_finished_at'], started_at, row['latency_ms']) if status in TERMINAL else None
        # 与Task/Agent公开状态一致：被撤销的执行不再显示为仍在运行，也不能显示成功。
        if status != 'completed' and epoch != ctx.member.execution_epoch:
            status = 'failed'
        items.append({'conversation_id': row['conversation_id'], 'run_id': row['run_id'], 'kind': kind,
            'status': status, 'revision': revision, 'started_at': started_at, 'finished_at': finished_at,
            'updated_at': finished_at or started_at})
    return items
