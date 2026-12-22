"""真实收尾故障回归：持久证据、已通过正文、最后一轮与有限恢复。"""
import asyncio
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelConnection
from app.integrations.models import ModelCallError
from app.models.tasks import TaskRun, TaskJob, TaskAction
from app.modules.agents import loop_model
from app.modules.agents.loop_contracts import LoopAction
from app.modules.agents.loop_memory import durable_context
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import PLAN, FINAL, setup, create, get, respond, isolated_worker, work, reply
from tests.test_chat_runs import mocked


# 证据从成功动作重建，滑动观察和后来的失败不会抹掉早期来源；旧错误查询不能混入。
def test_durable_evidence_survives_history_window_and_ignores_invalid_sources():
    # 构造带名称、类型、状态与结果的动作记录。
    def row(name, arguments, result, status='completed', kind='tool'):
        return SimpleNamespace(id=uuid4(), name=name, kind=kind, status=status, arguments=arguments, result=result)
    source = {'title': '真实早期综述', 'url': 'https://doi.org/10.1/evidence', 'summary': '完整来源摘要'}
    values = [row('web_search', {}, {'source': 'crossref', 'items': [source]}),
              row('web_search', {}, {'source': 'arxiv', 'items': [{'title': '无关旧结果', 'url': 'https://arxiv.org/abs/1'}]}),
              row('web_search', {}, {'source': 'github', 'items': [{'title': '失败来源', 'url': 'https://github.com/org/failure'}]}, 'failed')]
    values += [row('save_markdown', {'content': '新草稿引用 https://doi.org/10.1/evidence'}, {'file': {'id': str(uuid4()), 'name': '新草稿.md'}})]
    memory = durable_context(values)
    assert len(memory['evidence']) == 1 and memory['evidence'][0]['title'] == source['title']
    assert memory['working_draft']['file']['name'] == '新草稿.md'
    assert not durable_context([row('web_search', {}, {'items': [{'title': '坏地址', 'url': 'http://['}]})])['evidence']


# 复现真实第36轮：检查通过后即交付，不让后续模型改写正文或因“建议额外审阅”重新陷入循环。
def test_passed_reflection_delivers_exact_candidate_without_another_model_call(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment); isolated_worker(monkeypatch, environment)
    calls = []
    # 解析模型消息并区分协调器策略与其他请求，返回本场景的受控动作。
    def provider(request):
        body = json.loads(request.content)
        if not any(policy in body['messages'][0]['content'] for policy in (loop_model.POLICY, loop_model.LEAN_COORDINATOR_POLICY)):
            return reply({'passed': True, 'findings': [], 'next_action': '可选地再做一次reviewer和更多检索'})
        calls.append(body)
        return reply({
            1: {'action': 'plan', 'summary': '核对已有材料', 'tasks': PLAN},
            2: {'action': 'update_tasks', 'summary': '材料分析已完成', 'tasks': [{**PLAN[0], 'status': 'completed'}]},
            3: {'action': 'reflect', 'summary': '检查完整候选正文', 'task_id': PLAN[0]['id'], 'arguments': {'candidate': FINAL}},
        }[len(calls)])
    mocked(monkeypatch, provider)
    run = create(member, conv); work(owner_engine); run = get(member, run['id'])
    respond(member, run, 'approve'); work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'completed' and len(calls) == 3
    assert run['state']['tasks'][0]['status'] == 'completed'
    assert run['state']['final'] == FINAL and not run['can_retry']
    assert member.get(f'/api/v1/conversations/{conv}/messages').json()['items'][-1]['content'] == FINAL


# 已消耗最后一轮的工具动作仍执行一次；检查通过可在同一事务交付，不能在执行前被上限误杀。
def test_last_budgeted_reflection_runs_and_uses_early_persisted_evidence(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment); isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, lambda request: reply({'action': 'plan', 'summary': '先批准', 'tasks': PLAN}))
    run = create(member, conv); work(owner_engine); run = get(member, run['id']); respond(member, run, 'approve')
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(run['id']))
        row.rounds = 31
        row.state = {**row.state, 'tasks': [{**PLAN[0], 'status': 'completed'}], 'observations': []}
        db.add(TaskAction(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id, position=2, kind='tool', name='web_search',
            status='completed', arguments={'source': 'crossref'}, result={'source': 'crossref', 'items': [
                {'title': '真实RAG综述', 'url': 'https://doi.org/10.1/early', 'summary': '已持久化的证据'}]}))
    job = task_worker.claim(owner_engine); runs.snapshot(job)
    runs.apply_action(job, LoopAction(action='reflect', summary='最后一轮完成检查', arguments={'candidate': FINAL}))
    # 释放领取回真实执行器：同一租约执行 execute，不绕过阶段、网络协议或事务。
    def check(request):
        context = json.loads(json.loads(request.content)['messages'][1]['content'])
        assert context['observations'] == [] and context['evidence'][0]['title'] == '真实RAG综述'
        return reply({'passed': True, 'findings': [], 'next_action': '交付'})
    mocked(monkeypatch, check)
    asyncio.run(task_worker.execute(job))
    final = get(member, run['id'])
    assert final['rounds'] == 32 and final['status'] == 'completed'


# 修复截图61/61：允许一次明确的有限收尾，取消未执行的重复检索，不重置历史、不开放额外检索。
def test_exhausted_run_has_one_bounded_closure_recovery(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment); isolated_worker(monkeypatch, environment)
    run = create(member, conv)
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(run['id'])); job = db.scalar(select(TaskJob).where(TaskJob.run_id == row.id))
        pending = TaskAction(org_id=row.org_id, owner_id=row.owner_id, run_id=row.id, position=61,
            kind='tool', name='web_search', status='pending', arguments={'query': '重复检索', 'source': 'crossref'}, result={})
        db.add(pending); db.flush()
        row.rounds, row.status, row.last_error_code, job.status = 61, 'failed', 'TASK_STEP_LIMIT', 'failed'
        row.state = {**row.state, 'tasks': PLAN, 'plan_version': 2, 'approved_version': 2, 'round_limit': 61,
                     'pending_action_id': str(pending.id), 'artifacts': [{'id': str(uuid4()), 'name': '已有报告.md'}]}
    run = get(member, run['id'])
    assert run['can_retry'] and run['retry_mode'] == 'finish'
    resumed = member.post('/api/v1/task-runs/' + run['id'] + '/retry')
    assert resumed.status_code == 200
    value = resumed.json(); assert value['rounds'] == 61 and value['round_limit'] == 77
    assert value['state']['closing'] and 'pending_action_id' not in value['state']
    assert member.post('/api/v1/task-runs/' + run['id'] + '/retry').status_code == 409
    job = task_worker.claim(owner_engine); snapshot = runs.snapshot(job)
    assert snapshot['agents'] == [] and not any(tool['name'] == 'web_search' for tool in snapshot['tools'])
    with pytest.raises(ModelCallError) as blocked:
        runs.apply_action(job, LoopAction(action='delegate', name='reviewer', summary='继续重复审阅', arguments={'task': '再次审阅'}))
    assert blocked.value.code == 'TASK_CLOSING_ACTION'
    for name in ['web_search', 'execute_skill']:
        with pytest.raises(ModelCallError) as tool_blocked:
            runs.apply_action(job, LoopAction(action='tool', name=name, summary='收尾时不得扩展调用', arguments={}))
        assert tool_blocked.value.code == 'TASK_CLOSING_ACTION'
    # 确定性导出属于交付动作；参数无效时仍应通过校验失败，
    # 不应因为已进入收尾阶段就统一禁止所有导出。
    with pytest.raises(ModelCallError) as invalid_export:
        runs.apply_action(job, LoopAction(action='tool', name='export_document', summary='导出已有文稿', arguments={}))
    assert invalid_export.value.code == 'TASK_TOOL_ARGUMENTS'
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(run['id'])); row.rounds, row.status = 77, 'failed'
    assert not get(member, run['id'])['can_retry']
    assert member.post('/api/v1/task-runs/' + run['id'] + '/retry').status_code == 409


# 收尾仅有两次定向检查；不通过会保留真实问题并停下，不伪造完成或无限新增版本。
def test_closure_recheck_is_bounded_and_does_not_fake_completion(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment); isolated_worker(monkeypatch, environment)
    calls = []
    # 按请求采用的协调器策略返回测试模型结果，供核对后续工作流。
    def provider(request):
        body = json.loads(request.content)
        if not any(policy in body['messages'][0]['content'] for policy in (loop_model.POLICY, loop_model.LEAN_COORDINATOR_POLICY)):
            return reply({'passed': False, 'findings': ['关键证据未提供'], 'next_action': '需补充资料'})
        calls.append(body)
        return reply({'action': 'plan', 'summary': '先批准', 'tasks': PLAN} if len(calls) == 1 else
                     {'action': 'reflect', 'summary': '定向检查', 'arguments': {'candidate': FINAL}})
    mocked(monkeypatch, provider)
    run = create(member, conv); work(owner_engine); run = get(member, run['id']); respond(member, run, 'approve')
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(run['id'])); row.state = {**row.state, 'closing': True, 'closing_reviews': 0}
    work(owner_engine); run = get(member, run['id'])
    assert run['status'] == 'failed' and run['last_error_code'] == 'TASK_REVIEW_NOT_CONVERGED'
    assert run['state']['closing_reviews'] == 2 and len(run['actions']) == 2 and not run['can_retry']
    assert 'final' not in run['state'] and len(calls) == 3


# 子代理输出限制会及时关闭真实上游，避免模型忽略最大 token 后输出大量重复审阅内容。
def test_reviewer_output_bound_closes_upstream(monkeypatch):
    import httpx
    from tests.test_model_stream import ByteStream
    captured = []
    packet = ('data: ' + json.dumps({'choices': [{'delta': {'content': 'X' * 200}}]}) + '\n\ndata: [DONE]\n\n').encode()
    stream = ByteStream([packet])
    # 保存模型请求并返回指定字节流，以检查中断与消费行为。
    def provider(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, stream=stream)
    mocked(monkeypatch, provider)
    snapshot = {'connection': ModelConnection('api', 'chat', 'http://model.test/v1', 'test', max_tokens=8192), 'window': 32768}
    with pytest.raises(ModelCallError) as error:
        asyncio.run(loop_model.text_call(snapshot, '独立审阅', '检查事实', '已有资料', output_tokens=1800, max_characters=100))
    assert error.value.code == 'TASK_OUTPUT_TOO_LARGE' and stream.closed
    assert captured[0]['max_tokens'] == 1800
