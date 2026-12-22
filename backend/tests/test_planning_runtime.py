"""验证规划上下文预算、进度记录和旧检查点的处理，避免裁剪必要任务要求。"""
import asyncio
import copy
import json
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError, ModelConnection
from app.models.tasks import TaskAction, TaskRun
from app.modules.agents import loop_model
from app.modules.agents.harness import schema_messages, structured_generate
from app.modules.agents.loop_contracts import CoordinatorAction, LoopAction, Reflection
from app.modules.agents.planning_runtime import upgrade_state
from app.services import task_runs as runs
from app.services.context_builder import estimate, input_budget
from app.workers import task_worker
from tests.test_autonomous_tasks import PLAN, create, get, respond, setup


# 构造含检索动作、来源及观察结果的快照，以测试预算边界。
def synthetic_snapshot():
    sources = [{'action_id': str(UUID(int=index + 1)), 'source': 'crossref',
        'title': '真实检索论文标题' * 10, 'url': f'https://doi.org/10.1234/{index}',
        'summary': '真实摘要内容' * 110, 'published': '2025'} for index in range(24)]
    observations = [{'id': str(UUID(int=index + 1)), 'kind': 'tool', 'name': 'web_search',
        'result': json.dumps({'source': 'crossref', 'query_version': 2,
            'items': sources[index * 8:index * 8 + 8]}, ensure_ascii=False)} for index in range(3)]
    return {'state': upgrade_state({'tasks': PLAN, 'plan_version': 1, 'approved_version': 1,
        'observations': observations, 'artifacts': [], 'grants': [], 'reviewed': False}),
        'request': {'content': '根据真实文献撰写综述，保留来源与限制', 'history': []},
        'rounds': 6, 'round_limit': 32, 'window': 32768,
        'connection': ModelConnection('ollama', 'chat', 'http://unused.invalid', 'model', 0.2, 4096, ''),
        'tools': [{'name': 'write_document_section', 'parameters': {'type': 'object',
            'properties': {'title': {'type': 'string', 'title': 'Title'}, 'instructions': {'type': 'string'}},
            'required': ['title', 'instructions']}}], 'agents': [], 'skills': [], 'evidence': sources}


# 验证搜索上下文按实际模式计入预算，并保留已有检查点。
def test_search_context_uses_exact_schema_budget_without_erasing_checkpoints():
    snapshot = synthetic_snapshot()
    before = copy.deepcopy(snapshot['state'])
    messages, schema = loop_model.prepare_decision(snapshot)
    payload = json.loads(messages[1]['content'])
    _, budget = input_budget('ollama', 32768, 4096)
    assert estimate(schema_messages(messages, schema)) <= budget - 1024
    assert snapshot['context_metrics']['estimated_tokens'] == estimate(schema_messages(messages, schema))
    assert snapshot['state'] == before
    assert payload['evidence_count'] == 24 and payload['tasks'] == PLAN
    assert payload['runtime']['current_task_id'] == PLAN[0]['id']
    assert 'title' in payload['available_tools'][0]['parameters']['properties']
    assert payload['available_tools'][0]['parameters']['required'] == ['title', 'instructions']
    assert all('真实摘要内容' * 30 not in item.get('result', '') for item in payload['observations'])


# 验证核心要求过长时显式失败，避免静默截断。
def test_core_requirement_is_never_silently_cut_to_fit():
    snapshot = synthetic_snapshot()
    snapshot['request']['content'] = '不可丢弃的用户要求' * 5000
    original = snapshot['request']['content']
    with pytest.raises(ModelCallError) as caught:
        loop_model.prepare_decision(snapshot)
    assert caught.value.code == 'TASK_CONTEXT_TOO_LARGE'
    assert snapshot['request']['content'] == original
    assert snapshot['context_metrics']['omitted_sources'] == 24


# 验证控制类动作必须提供有业务含义的字段。
@pytest.mark.parametrize('value', [
    {'action': 'update_tasks', 'summary': '声称已完成'},
    {'action': 'update_tasks', 'summary': '更新放错位置', 'arguments': {'tasks': PLAN}},
    {'action': 'update_tasks', 'summary': '重复更新', 'changes': [{'task_id': 'a', 'status': 'running'}] * 2},
    {'action': 'plan', 'summary': '空计划'},
    {'action': 'tool', 'summary': '未注册名称缺失'},
])
def test_control_actions_have_meaningful_shape(value):
    with pytest.raises(ValidationError):
        CoordinatorAction.model_validate(value)


# 验证进度字段放错位置时给出针对该动作的安全修正反馈。
def test_wrong_location_progress_gets_action_specific_safe_repair_feedback():
    from app.modules.agents.harness import validation_issues
    try:
        CoordinatorAction.model_validate({'action': 'update_tasks', 'summary': 'PRIVATE INPUT', 'arguments': {'tasks': PLAN}})
    except ValidationError as error:
        issues = validation_issues(error, CoordinatorAction.model_json_schema())
    assert issues == [{'path': '$', 'code': 'update_tasks_nonempty_top_level_changes_required'}]
    assert 'PRIVATE INPUT' not in json.dumps(issues)


# 创建并通过规划审批，取得可验证后续动作的运行。
def approved(environment, engine, *, goal='请依据实际材料完成任务', plan=None, workspace=None):
    _, member, _, conv = setup(environment, 'api')
    if workspace:
        response = member.patch(f'/api/v1/conversations/{conv}/workspace', json={
            'project_workspace_id': workspace, 'expected_workspace_revision': 0})
        assert response.status_code == 200, response.text
    created = create(member, conv, goal)
    job = task_worker.claim(engine, org_id=environment.accounts['one_member'].org_id)
    runs.apply_action(job, LoopAction(action='plan', summary='形成待确认计划', tasks=plan or PLAN))
    respond(member, get(member, created['id']), 'approve')
    job = task_worker.claim(engine, org_id=environment.accounts['one_member'].org_id)
    runs.snapshot(job)
    return member, created, job


# 验证空变更、重复更新及进度倒退被拒绝，并记录实际差异。
def test_progress_rejects_noop_duplicate_regression_and_records_actual_diff(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    bad = [LoopAction(action='update_tasks', summary='空更新'),
        LoopAction(action='update_tasks', summary='错误位置', arguments={'tasks': PLAN}),
        LoopAction(action='update_tasks', summary='重复id', tasks=PLAN * 2),
        LoopAction(action='update_tasks', summary='不存在的id', changes=[{'task_id': 'missing', 'status': 'completed'}]),
        LoopAction(action='update_tasks', summary='没有实际变化', tasks=PLAN)]
    for value in bad:
        with pytest.raises(ModelCallError):
            runs.apply_action(job, value)
    assert not [event for event in get(member, created['id'])['events'] if event['type'] == 'update_tasks']
    runs.apply_action(job, LoopAction(action='update_tasks', summary='模型误写此项已完成',
        changes=[{'task_id': PLAN[0]['id'], 'status': 'running'}]))
    current = get(member, created['id'])
    event = next(item for item in current['events'] if item['type'] == 'update_tasks')
    assert event['changes'] == [{'task_id': PLAN[0]['id'], 'before': 'pending', 'after': 'running', 'evidence_action_ids': []}]
    assert event['message'] != '模型误写此项已完成'
    with pytest.raises(ModelCallError):
        runs.apply_action(job, LoopAction(action='update_tasks', summary='倒退进度', tasks=PLAN))


# 验证紧凑重试升级旧状态时不会重做成功动作。
def test_compact_retry_upgrades_old_state_without_repeating_successful_actions(environment, owner_engine):
    member, created, _ = approved(environment, owner_engine)
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        row.state = {key: value for key, value in row.state.items() if key not in {'runtime', 'protocol_version', 'clarifications'}}
        row.status, row.last_error_code = 'failed', 'TASK_CONTEXT_TOO_LARGE'
        from app.models.tasks import TaskJob
        task = db.scalar(select(TaskJob).where(TaskJob.run_id == row.id))
        task.status = 'failed'
        saved = TaskAction(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id, position=2,
            kind='tool', name='web_search', status='completed', arguments={'source': 'crossref'},
            result={'source': 'crossref', 'items': [{'title': '已获得来源', 'url': 'https://doi.org/10.1/saved'}]})
        db.add(saved)
        db.flush()
        saved_id = saved.id
    before = get(member, created['id'])
    assert before['retry_mode'] == 'compact'
    response = member.post(f'/api/v1/task-runs/{created["id"]}/retry')
    assert response.status_code == 200
    resumed = response.json()
    assert resumed['state']['protocol_version'] == 2
    assert resumed['state']['tasks'] == before['state']['tasks']
    assert resumed['state']['approved_version'] == before['state']['approved_version']
    assert resumed['rounds'] == before['rounds']
    job = task_worker.claim(owner_engine, org_id=environment.accounts['one_member'].org_id)
    snapshot = runs.snapshot(job)
    assert snapshot['pending'] is None and snapshot['evidence'][0]['action_id'] == str(saved_id)
    with Session(owner_engine) as db:
        assert db.get(TaskAction, saved_id).status == 'completed'


# 验证反复成功却没有新结果时停止，并明确提示原因。
def test_repeated_success_without_new_result_stops_with_truthful_warning(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    for _ in range(6):
        runs.apply_action(job, LoopAction(action='tool', name='list_files', summary='重复读取相同目录'))
        action = runs.snapshot(job)['pending']
        runs.start_action(job)
        status = runs.finish_action(job, action['id'], {'files': []})
    current = get(member, created['id'])
    assert status == 'failed' and current['last_error_code'] == 'TASK_NO_PROGRESS'
    assert any(item['type'] == 'progress_warning' for item in current['events'])
    assert current['state']['tasks'][0]['status'] != 'completed'


# 验证修复结构化输出使用的提示不会超过剩余输入空间。
def test_schema_repair_is_bounded_by_the_remaining_input_space():
    connection = ModelConnection('api', 'chat', 'http://unused.invalid', 'model', 0.2, 2048, '')
    messages = [{'role': 'system', 'content': '严格校验返回格式'}, {'role': 'user', 'content': 'evidence ' * 1200}]
    calls = []
    # 记录修复前后消息，先给出过长无效结果，再返回有效评审。
    async def stream(connection, messages, **kwargs):
        calls.append(copy.deepcopy(messages))
        value = 'invalid ' * 3000 if len(calls) == 1 else json.dumps({'passed': True, 'findings': [], 'next_action': '交付'})
        yield {'type': 'delta', 'text': value}
        yield {'type': 'result', 'finish_reason': 'stop'}
    value, _ = asyncio.run(structured_generate(connection=connection, window=16384, messages=messages,
        schema=Reflection, decode=loop_model.decode, normalize=lambda value: (value, []), stream=stream))
    budget = input_budget('api', 16384, 2048)[1]
    assert value.passed and len(calls) == 2
    assert all(estimate(messages) <= budget for messages in calls)
    assert len(json.loads(calls[-1][-1]['content'])['previous_output']) < 16000
