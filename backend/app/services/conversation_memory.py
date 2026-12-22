"""整理已完成的会话轮次，在回答完成后调度摘要更新和记忆提取任务。"""
import hashlib
import json
from sqlalchemy import select, tuple_
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.models.entities import Message, MessageAttachment, Organization
from app.services.personal_memory import conversation_state, enqueue, preferences


# 读取有效问答轮次，每个问题只采用最近完成的回答，并尊重重置及覆盖边界。
def canonical_turns(db, org_id, conversation_id, *, before=None, after=None, reset_at=None, limit=200, newest=True,
                    allow_knowledge=True):
    # 每个问题只取最新的已完成回答，失败或已取消的版本不进入上下文。
    latest = select(Message).where(Message.org_id == org_id, Message.conversation_id == conversation_id,
        Message.role == 'assistant', Message.status == 'complete', Message.reply_to_id.is_not(None)).distinct(
            Message.reply_to_id).order_by(Message.reply_to_id, Message.created_at.desc(), Message.id.desc()).subquery()
    answer = aliased(Message, latest)
    attached = select(MessageAttachment.message_id).where(MessageAttachment.org_id == org_id)
    query = select(Message, answer).join(answer, answer.reply_to_id == Message.id).where(
        Message.org_id == org_id, Message.conversation_id == conversation_id, Message.role == 'user',
        Message.status == 'complete', ~Message.id.in_(attached), Message.content != '', answer.content != '',
        answer.run_details['integration'].astext.is_(None))
    if not allow_knowledge:
        query = query.where(~answer.id.in_(attached))
    if before:
        query = query.where(tuple_(Message.created_at, Message.id) < tuple_(*before))
    if after:
        query = query.where(tuple_(Message.created_at, Message.id) > tuple_(*after))
    if reset_at:
        query = query.where(Message.created_at > reset_at)
    query = query.order_by(Message.created_at.desc(), Message.id.desc()) if newest else query.order_by(Message.created_at, Message.id)
    rows = list(db.execute(query.limit(limit)))
    if newest:
        rows.reverse()
    from app.services.knowledge_access import dependencies_allowed_many, message_dependencies_many
    if allow_knowledge:
        groups = message_dependencies_many(db, [answer for _, answer in rows])
        permissions = dependencies_allowed_many(db, groups) if newest else [not group for group in groups]
    else:
        # 规划上下文不会传播知识依赖，只要问题或回答一侧依赖知识库，
        # 即使当前账号可以读取，也须排除整轮历史。
        both = message_dependencies_many(db, [message for pair in rows for message in pair])
        groups = [both[index] + both[index + 1] for index in range(0, len(both), 2)]
        permissions = [not group for group in groups]
    result = []
    for (u, a), dependencies, allowed in zip(rows, groups, permissions, strict=True):
        if not allowed:
            continue
        result.append({'user_id': str(u.id), 'answer_id': str(a.id), 'created_at': u.created_at,
            **({'knowledge_dependencies': dependencies} if dependencies else {}),
            'messages': [{'role': 'user', 'content': u.content}, {'role': 'assistant', 'content': a.content}]})
    return result


def completed_history(history):
    """保守读取旧版扁平快照，只保留相邻且完整的问答轮次。"""
    result, question = [], None
    for item in history if isinstance(history, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get('content'), str) or not item['content'].strip():
            question = None
            continue
        message = {'role': item.get('role'), 'content': item['content']}
        if message['role'] == 'user':
            question = message
        elif message['role'] == 'assistant' and question is not None:
            result.extend([question, message])
            question = None
        else:
            question = None
    return result


def planning_history(db, org_id, owner_id, conversation_id, *, limit=3, max_characters=18000):
    """固定个人历史中已完成的问答轮次，读取期间不创建记忆偏好或状态记录。"""
    from app.models.memory import ConversationMemory
    reset_at = db.scalar(select(ConversationMemory.reset_at).where(ConversationMemory.org_id == org_id,
        ConversationMemory.owner_id == owner_id, ConversationMemory.conversation_id == conversation_id))
    turns = canonical_turns(db, org_id, conversation_id, reset_at=reset_at, limit=limit, allow_knowledge=False)
    history, used = [], 0
    for turn in reversed(turns):
        messages = completed_history(turn['messages'])
        cost = sum(len(message['content']) for message in messages)
        # 与问答模式一致，按连续的最近轮次选取历史；
        # 当前最近的完整轮次超预算后，停止回溯，不跳选更早的对话。
        if used + cost > max_characters:
            break
        history = messages + history
        used += cost
    return history


# 按稳定序列生成来源摘要，用于阻止旧摘要任务覆盖已经变化的上下文。
def turns_digest(turns):
    return hashlib.sha256(json.dumps([{k: v for k, v in turn.items() if k != 'created_at'} for turn in turns],
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()


# 为超出保留范围的完整历史排队摘要任务，任务键和目标版本避免重复处理。
def schedule_summary(db, org_id, owner_id, conversation_id):
    org = db.get(Organization, org_id)
    if not org.memory_summary_model_id:
        return
    state = conversation_state(db, org_id, owner_id, conversation_id)
    after = (state.covered_until_created_at, state.covered_until_message_id) if state.covered_until_message_id else None
    turns = canonical_turns(db, org_id, conversation_id, after=after, reset_at=state.reset_at,
        limit=get_settings().memory_recent_turns + 5, newest=False)
    if len(turns) >= get_settings().memory_recent_turns + 5:
        enqueue(db, org_id, owner_id, 'summarize', conversation_id, state.version, state.epoch)
        if not state.summary_text:
            state.status = 'pending'


# 在完整回答落库后安排摘要和允许的候选提取；失败或取消回答不触发收集。
def after_complete(db, conversation, message):
    from app.services.knowledge_access import message_dependencies
    if (message.run_details or {}).get('integration') or (message.run_details or {}).get('_ask_files') or message_dependencies(db, message):
        return
    org_id, owner_id = conversation.org_id, conversation.owner_id
    schedule_summary(db, org_id, owner_id, conversation.id)
    pref = preferences(db, org_id, owner_id)
    state = conversation_state(db, org_id, owner_id, conversation.id)
    snapshot = message.run_details.get('memory', {})
    if pref.collect_enabled and state.long_term_enabled and snapshot.get('collect_allowed') and snapshot.get('epoch') == pref.memory_epoch:
        enqueue(db, org_id, owner_id, 'extract', message.reply_to_id, message.run_details.get('memory', {}).get('context_epoch', 0),
            pref.memory_epoch, payload={'conversation_id': str(conversation.id), 'context_epoch': state.epoch})
