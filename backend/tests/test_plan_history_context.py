"""检查规划历史的 SQL 和上下文组装，验证仅选取可用的完整问答轮次。"""
import copy
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.agents import loop_model, task_files
from app.modules.agents.loop_contracts import TaskCreate
from app.services import conversation_memory as memory, knowledge_access, task_runs
from tests.test_planning_runtime import synthetic_snapshot


NOW = datetime(2026, 11, 16, tzinfo=UTC)
ORG, OWNER, CONV = [UUID(int=n) for n in (1, 2, 3)]


# 构造一对带固定顺序的用户提问和助手回答。
def pair(number, user='question', answer='answer'):
    return (SimpleNamespace(id=UUID(int=number), role='user', content=user, created_at=NOW, run_details={}),
            SimpleNamespace(id=UUID(int=number + 1), role='assistant', content=answer, created_at=NOW, run_details={}))


class ReadSession:
    """夹具只实现读取方法；若代码尝试创建记忆偏好或状态，测试会失败。"""
    # 保存模拟结果行与重置时间，并初始化查询记录。
    def __init__(self, rows=(), reset_at=None):
        self.rows, self.reset_at = rows, reset_at
        self.queries = []

    # 记录读取重置时间的查询并返回预设边界。
    def scalar(self, query):
        self.queries.append(query)
        return self.reset_at

    # 记录读取历史的查询并返回预设消息行。
    def execute(self, query):
        self.queries.append(query)
        return self.rows


# 按 PostgreSQL 方言编译查询并分别返回 SQL 与绑定值。
def compile_query(query):
    compiled = query.compile(dialect=postgresql.dialect())
    return str(compiled), compiled.params


# 替换知识依赖批量查询，收集实际参与判断的消息。
def dependencies(monkeypatch, groups=None):
    calls = []
    # 记录查询消息顺序并为每条消息返回预设依赖。
    def lookup(db, messages):
        calls.append([m.id for m in messages])
        return [list((groups or {}).get(m.id, [])) for m in messages]
    monkeypatch.setattr(knowledge_access, 'message_dependencies_many', lookup)
    return calls


# 验证历史查询选择最新完整回答，并排除孤立消息与附件记录。
def test_canonical_sql_selects_latest_complete_answer_and_excludes_orphans_and_attachments(monkeypatch):
    dependencies(monkeypatch)
    db = ReadSession([pair(10)])
    turns = memory.canonical_turns(db, ORG, CONV, reset_at=NOW, limit=3, allow_knowledge=False)
    sql, params = compile_query(db.queries[0])
    # PostgreSQL 应先选出最近的已完成回答版本，再关联其真实问题，
    # 不能简单截取六行互不关联的消息。
    assert 'DISTINCT ON (messages.reply_to_id)' in sql
    assert 'ORDER BY messages.reply_to_id, messages.created_at DESC, messages.id DESC' in sql
    assert 'messages.reply_to_id IS NOT NULL' in sql
    assert 'anon_1.reply_to_id = messages.id' in sql
    assert sql.count('NOT IN (SELECT message_attachments.message_id') == 2
    assert 'messages.created_at >' in sql
    assert list(params.values()).count('complete') == 2
    assert 'assistant' in params.values() and 'user' in params.values()
    assert NOW in params.values() and ORG in params.values() and CONV in params.values()
    assert turns[0]['messages'] == [{'role': 'user', 'content': 'question'}, {'role': 'assistant', 'content': 'answer'}]


# 验证计划历史只要一侧消息依赖知识资料就剔除整轮。
@pytest.mark.parametrize('side', [0, 1])
def test_plan_excludes_whole_turn_if_either_side_has_any_knowledge_dependency(monkeypatch, side):
    clean, restricted = pair(10), pair(20)
    dependency = {'unknown': True}
    calls = dependencies(monkeypatch, {restricted[side].id: [dependency]})
    monkeypatch.setattr(knowledge_access, 'dependencies_allowed_many',
                        lambda *args: pytest.fail('Plan must not authorize knowledge for untracked propagation'))
    db = ReadSession([restricted, clean])
    turns = memory.canonical_turns(db, ORG, CONV, allow_knowledge=False)
    assert [turn['user_id'] for turn in turns] == [str(clean[0].id)]
    assert set(calls[0]) == {m.id for row in (clean, restricted) for m in row}


# 验证问答历史仍复核当前访问权并保留知识依赖。
def test_ask_default_still_checks_current_knowledge_access_and_keeps_dependencies(monkeypatch):
    rows = pair(10)
    dependency = {'document_id': str(UUID(int=100)), 'document_version': 1, 'usage': 'doc.retrieve'}
    calls = dependencies(monkeypatch, {rows[1].id: [dependency]})
    checked = []
    monkeypatch.setattr(knowledge_access, 'dependencies_allowed_many',
                        lambda db, groups: checked.append(groups) or [True])
    db = ReadSession([rows])
    turns = memory.canonical_turns(db, ORG, CONV)
    assert calls == [[rows[1].id]] and checked == [[[dependency]]]
    assert turns[0]['knowledge_dependencies'] == [dependency]
    assert compile_query(db.queries[0])[0].count('NOT IN (SELECT message_attachments.message_id') == 1


# 验证摘要策略继续排除含知识依赖的对话轮次。
def test_summary_policy_still_excludes_dependency_turns(monkeypatch):
    rows = pair(10)
    dependencies(monkeypatch, {rows[1].id: [{'unknown': True}]})
    monkeypatch.setattr(knowledge_access, 'dependencies_allowed_many', lambda *args: pytest.fail('Summary must remain conservative'))
    assert memory.canonical_turns(ReadSession([rows]), ORG, CONV, newest=False) == []


# 验证只读取当前范围内已有的重置边界，并按完整轮次冻结历史。
@pytest.mark.parametrize('reset_at', [None, NOW])
def test_planning_history_reads_only_existing_scoped_reset_and_freezes_full_turns(monkeypatch, reset_at):
    dependencies(monkeypatch)
    rows = pair(10, user='u' * 5000, answer='a' * 5000)
    db = ReadSession([rows], reset_at)
    actual = memory.planning_history(db, ORG, OWNER, CONV)
    assert [len(item['content']) for item in actual] == [5000, 5000], 'never clip each message at the old 3000-character boundary'
    sql, params = compile_query(db.queries[0])
    assert sql.startswith('SELECT conversation_memory_states.reset_at')
    assert all(key in params.values() for key in (ORG, OWNER, CONV))
    history_sql, _ = compile_query(db.queries[1])
    assert ('messages.created_at >' in history_sql) == (reset_at is not None)
    assert len(db.queries) == 2


# 验证最新轮次过大时舍弃整段历史，避免改用失去上下文的旧轮次。
def test_newest_oversized_turn_drops_whole_history_instead_of_substituting_stale_turns(monkeypatch):
    dependencies(monkeypatch)
    newest, older = pair(10, user='u' * 10000, answer='a' * 10000), pair(20)
    assert memory.planning_history(ReadSession([newest, older]), ORG, OWNER, CONV) == []
    actual = memory.planning_history(ReadSession([newest, older]), ORG, OWNER, CONV, max_characters=20000)
    assert [len(item['content']) for item in actual] == [10000, 10000]


# 验证旧版扁平历史只保留相邻且非空的问答。
@pytest.mark.parametrize('history,expected', [
    (None, []), ({'role': 'user', 'content': 'bad container'}, []),
    ([{'role': 'assistant', 'content': 'orphan'}], []),
    ([{'role': 'user', 'content': 'unanswered'}], []),
    ([{'role': 'user', 'content': 'question'}, {'role': 'assistant', 'content': ''}], []),
    ([{'role': 'user', 'content': 'question'}, None, {'role': 'assistant', 'content': 'unlinked'}], []),
    ([{'role': 'user', 'content': 'earlier'}, {'role': 'user', 'content': 'question'},
      {'role': 'assistant', 'content': 'answer'}, {'role': 'assistant', 'content': 'orphan'}],
     [{'role': 'user', 'content': 'question'}, {'role': 'assistant', 'content': 'answer'}]),
])
def test_legacy_flat_history_only_retains_nonempty_adjacent_turns(history, expected):
    original = copy.deepcopy(history)
    assert memory.completed_history(history) == expected
    assert history == original


# 验证协调器优先移除最旧完整轮次，原始冻结请求不被改写。
def test_coordinator_budget_discards_entire_oldest_turn_without_mutating_frozen_request():
    snapshot = synthetic_snapshot()
    snapshot['request']['history'] = [{'role': 'user', 'content': 'U' * 7000},
        {'role': 'assistant', 'content': 'A' * 30}, {'role': 'user', 'content': 'U2'}, {'role': 'assistant', 'content': 'A2'}]
    snapshot['connection'] = replace(snapshot['connection'], max_tokens=1536)
    snapshot['window'] = 12000
    before = copy.deepcopy(snapshot['request'])
    messages, _ = loop_model.prepare_decision(snapshot)
    history = json.loads(messages[1]['content'])['request']['history']
    assert history == before['history'][2:]
    assert snapshot['request'] == before
    assert snapshot['context_metrics']['compacted']
    assert snapshot['context_metrics']['estimated_tokens'] <= snapshot['context_metrics']['budget_tokens'] - 1024


# 验证旧协议与评审路径同样规范化冻结历史。
@pytest.mark.parametrize('protocol,candidate', [(1, None), (2, 'review candidate')])
def test_legacy_protocol_and_review_paths_also_normalize_frozen_history(protocol, candidate):
    snapshot = synthetic_snapshot()
    snapshot['state']['protocol_version'] = protocol
    snapshot['state']['observations'] = []
    snapshot['evidence'] = []
    snapshot['window'] = 65536
    snapshot['request']['history'] = [{'role': 'assistant', 'content': 'orphan'},
        {'role': 'user', 'content': 'question'}, {'role': 'assistant', 'content': 'answer'}]
    before = copy.deepcopy(snapshot['request'])
    messages = loop_model.context(snapshot, 'rules', candidate=candidate)
    assert json.loads(messages[1]['content'])['request']['history'] == before['history'][1:]
    assert snapshot['request'] == before


# 验证创建任务可冻结共享历史，持久化仍兼容原扁平格式。
def test_task_create_freezes_shared_history_without_changing_flat_persisted_contract(monkeypatch):
    ctx = SimpleNamespace(org_id=ORG, member=SimpleNamespace(id=OWNER, execution_epoch=0), permissions=task_runs.REQUIRED)
    conversation = SimpleNamespace(id=CONV, org_id=ORG, owner_id=OWNER, archived_at=None,
        project_workspace_id=None, workspace_revision=0, agent_key=None, chat_mode='plan',
        model_config_id=UUID(int=4), skill_id=None, title='test')
    model = SimpleNamespace(id=UUID(int=4), org_id=ORG, is_enabled=True, model_type='chat', name='test')
    queries = iter([None, None, conversation, conversation, None, 0])
    added = []
    db = SimpleNamespace(scalar=lambda query: next(queries), scalars=lambda query: [], get=lambda *args: model,
                         add=added.append, add_all=added.extend, flush=lambda: None)
    history = [{'role': 'user', 'content': 'original question'}, {'role': 'assistant', 'content': 'latest answer'}]
    calls = []
    monkeypatch.setattr(task_runs, 'fresh_actor', lambda *args, **kwargs: ctx)
    monkeypatch.setattr(task_runs.access, 'retire_revoked', lambda *args: None)
    monkeypatch.setattr(task_files, 'bind', lambda *args: [])
    monkeypatch.setattr(task_runs, 'model_stamp', lambda *args: {})
    monkeypatch.setattr(task_runs.execution_policy, 'resolve_run_policy', lambda *args: {})
    monkeypatch.setattr(task_runs, 'event', lambda *args: None)
    monkeypatch.setattr(memory, 'planning_history', lambda *args: calls.append(args) or copy.deepcopy(history))
    run = task_runs.create(db, ctx, CONV, TaskCreate(content='new task', client_request_id=UUID(int=90)))
    assert calls == [(db, ORG, OWNER, CONV)]
    assert run.request['history'] == history and run.request['history'] is not history
    assert run.request['content'] == 'new task' and run.state['_restricted_context'] is True
    assert next(queries, 'exhausted') == 'exhausted'
