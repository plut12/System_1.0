"""使用真实数据库和受控模型传输验证评测题库、隔离执行、评分与人工复核。"""
import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelCallError, ModelConnection
from app.models.evaluations import EvaluationRun, EvaluationJob
from app.models.entities import Membership
from app.modules.agents.loop_contracts import LoopAction
from app.modules.evaluations.paper_review import starter_dataset
from app.modules.evaluations.grading import aggregate, grade
from app.modules.evaluations.sandbox import Sandbox
from app.workers import evaluation_worker as worker
from tests.test_chat_runs import configured, mocked
from tests.test_model_stream import ByteStream
from tests.test_workbuddy_runtime import import_archive, team_archive


# 准备组织模型、导入测试专家并建立评测所需的数据。
def setup(environment, *, cases=1):
    admin, _, model, _ = configured(environment)
    imported = import_archive(admin, team_archive(), 'eval-review')
    agent = next(a for a in imported['agents'] if a['source_name'] == 'lead')
    dataset = starter_dataset().model_dump(mode='json')
    dataset['cases'] = dataset['cases'][:cases]
    dataset['cases'][0]['reference_notes'] += ' GOLD_NEVER_IN_MODEL_CONTEXT'
    response = admin.post('/api/v1/evaluations/datasets', json=dataset)
    assert response.status_code == 201, response.text
    return admin, agent, model, response.json()


# 以独立请求标识提交指定专家、模型及数据集的评测运行。
def create(admin, agent, model, dataset, **extra):
    body = dict(client_request_id=str(uuid4()), agent_id=agent['id'], model_id=model['id'], dataset_id=dataset['id'], **extra)
    response = admin.post('/api/v1/evaluations/runs', json=body)
    assert response.status_code == 201, response.text
    return response.json(), body


# 安装受控评测模型服务并收集调用，供工作流断言使用。
def transport(monkeypatch, *, output='Major：方法存在数据泄漏，应按时间顺序划分，仅训练集统计归一化。补充基线对照、重复实验和置信区间。Minor：明确适用范围。'):
    bodies = []
    # 记录请求并检查标准答案未进入模型上下文。
    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        assert 'GOLD_NEVER_IN_MODEL_CONTEXT' not in json.dumps(body)
        messages = body['messages']
        if '独立交付检查员' in messages[0]['content']:
            action = {'passed': True, 'findings': ['内容与材料一致'], 'next_action': '交付'}
        else:
            payload = json.loads(messages[1]['content'])
            read = any(o['name'] == 'read_file' for o in payload['observations'])
            if not read:
                action = {'action': 'tool', 'summary': '读取论文', 'name': 'read_file',
                    'arguments': {'file_id': payload['request']['attachments'][0]['id']}}
            elif not payload['reviewed']:
                action = {'action': 'reflect', 'summary': '检查审稿意见', 'arguments': {'candidate': output}}
            else:
                action = {'action': 'update_tasks', 'summary': '完成审稿',
                    'changes': [{'task_id': t['id'], 'status': 'completed'} for t in payload['tasks']]}
        content = json.dumps(action, ensure_ascii=False)
        raw = (json.dumps({'message': {'content': content}, 'done': False}) + '\n' + json.dumps(
            {'message': {'content': ''}, 'done': True, 'prompt_eval_count': 1000, 'eval_count': 100}) + '\n').encode()
        return httpx.Response(200, stream=ByteStream([raw]))
    mocked(monkeypatch, handler)
    return bodies


# 让评测工作进程在指定测试组织内领取并处理一份作业。
def work(environment, owner_engine):
    assert asyncio.run(worker.process_one(owner_engine, org_id=environment.org_ids[0]))


# 验证发布后的数据集版本不可改，且标准答案需通过校验。
def test_versions_are_immutable_and_gold_validated(environment, owner_engine):
    admin, _, _, dataset = setup(environment)
    draft = starter_dataset().model_dump(mode='json')
    draft['series_id'] = dataset['series_id']
    second = admin.post('/api/v1/evaluations/datasets', json=draft)
    assert second.status_code == 201 and second.json()['version'] == 2
    assert admin.get('/api/v1/evaluations/datasets/' + dataset['id']).json()['case_count'] == 1
    with SessionFactory.begin() as db:
        set_memory_scope(db, environment.org_ids[0], environment.accounts['one_admin'].member_id)
        assert not db.scalar(text("select has_table_privilege(current_user,'eval_datasets','UPDATE')"))
    invalid = starter_dataset().model_dump(mode='json')
    invalid['cases'][0]['assertions'].append(dict(id='bad-quote', label='invalid', kind='quote', values=['not in source']))
    assert admin.post('/api/v1/evaluations/datasets', json=invalid).status_code == 422


# 验证评测接口、行级隔离和重复请求的幂等行为。
def test_private_rls_api_and_idempotency(environment, owner_engine):
    admin, agent, model, dataset = setup(environment)
    run, body = create(admin, agent, model, dataset)
    assert admin.post('/api/v1/evaluations/runs', json=body).json()['id'] == run['id']
    assert admin.post('/api/v1/evaluations/runs', json={**body, 'trials': 2}).status_code == 409
    other = environment.client('two_admin')
    assert other.get('/api/v1/evaluations/runs/' + run['id']).status_code == 404
    assert environment.client('one_member').get('/api/v1/evaluations/runs').status_code == 403
    with SessionFactory.begin() as db:
        set_memory_scope(db, environment.org_ids[0], environment.accounts['one_member'].member_id)
        assert db.scalar(select(EvaluationRun).where(EvaluationRun.id == UUID(run['id']))) is None
    foreign_body = {**body, 'client_request_id': str(uuid4())}
    assert other.post('/api/v1/evaluations/runs', json=foreign_body).status_code == 404


# 验证真实协调器贯通证据评分、人工评审、基线和报告。
def test_real_coordinator_evidence_grading_review_baseline_and_report(environment, owner_engine, monkeypatch):
    admin, agent, model, dataset = setup(environment)
    run, _ = create(admin, agent, model, dataset)
    calls = transport(monkeypatch)
    work(environment, owner_engine)
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['status'] == 'completed' and result['verdict'] == 'pending_review', result
    assert result['metrics']['auto_passed'] == 1 and result['metrics']['passed'] == 0
    assert result['metrics']['calls'] == len(calls) == 4
    ident = result['trials'][0]['id']
    trial = admin.get('/api/v1/evaluations/trials/' + ident).json()
    assert '数据泄漏' in trial['output'] and all(g['passed'] for g in trial['grades'])
    events = admin.get('/api/v1/evaluations/trials/' + ident + '/events').json()
    assert any(e['type'] == 'tool_result' for e in events['items'])
    assert not admin.get('/api/v1/evaluations/trials/' + ident + '/events', params={'after_sequence': events['last_sequence']}).json()['items']
    assert admin.post('/api/v1/evaluations/runs/' + run['id'] + '/baseline').status_code == 409
    review = dict(expected_revision=0, decision='pass', scores={k: 4 for k in ('accuracy', 'coverage', 'evidence', 'actionability', 'calibration')}, comment='已核对方法缺陷、原文依据及具体修改建议')
    response = admin.post('/api/v1/evaluations/trials/' + ident + '/reviews', json=review)
    assert response.status_code == 200, response.text
    assert admin.post('/api/v1/evaluations/trials/' + ident + '/reviews', json=review).status_code == 409
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['verdict'] == 'pass' and result['metrics']['success_rate'] == 1
    assert admin.post('/api/v1/evaluations/runs/' + run['id'] + '/baseline').status_code == 200
    report = admin.get('/api/v1/evaluations/runs/' + run['id'] + '/report').json()
    assert report['trials'][0]['reviews'][0]['decision'] == 'pass'
    assert 'test-secret-key' not in json.dumps(report)
    candidate, _ = create(admin, agent, model, dataset, baseline_id=run['id'])
    assert admin.get('/api/v1/evaluations/runs/' + candidate['id'] + '/compare', params={'baseline_id': run['id']}).status_code == 200
    assert admin.post('/api/v1/evaluations/trials/' + ident + '/reviews', json={**review, 'expected_revision': 1}).status_code == 409
    work(environment, owner_engine)
    candidate = admin.get('/api/v1/evaluations/runs/' + candidate['id']).json()
    candidate_trial = candidate['trials'][0]['id']
    assert admin.post('/api/v1/evaluations/trials/' + candidate_trial + '/reviews', json=review).status_code == 200
    assert admin.post('/api/v1/evaluations/runs/' + candidate['id'] + '/baseline').status_code == 200
    assert admin.get('/api/v1/evaluations/runs/' + run['id']).json()['is_baseline']
    assert admin.post('/api/v1/evaluations/trials/' + ident + '/reviews', json={**review, 'expected_revision': 1}).status_code == 409


# 验证人工判为通过仍不能覆盖失败的代理指标。
def test_failed_proxy_cannot_be_overridden_by_human_pass(environment, owner_engine, monkeypatch):
    admin, agent, model, dataset = setup(environment)
    run, _ = create(admin, agent, model, dataset)
    transport(monkeypatch, output='文章很好，没有问题。')
    work(environment, owner_engine)
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['verdict'] == 'fail'
    review = dict(expected_revision=0, decision='pass', scores={k: 5 for k in ('accuracy', 'coverage', 'evidence', 'actionability', 'calibration')}, comment='不应允许用此评价覆盖自动缺陷')
    assert admin.post('/api/v1/evaluations/trials/' + result['trials'][0]['id'] + '/reviews', json=review).status_code == 409


# 验证取消后已领取的工作不能继续提交，并保留未完成状态。
def test_cancel_fences_claimed_work_and_preserves_incomplete(environment, owner_engine):
    admin, agent, model, dataset = setup(environment)
    run, _ = create(admin, agent, model, dataset, trials=2)
    job = worker.claim(owner_engine, org_id=environment.org_ids[0])
    assert job
    assert admin.post('/api/v1/evaluations/runs/' + run['id'] + '/cancel').status_code == 200
    worker.finish(job, error='EVAL_EXECUTION_FAILED')
    with pytest.raises(ModelCallError, match='停止|失效'):
        worker.emit(job, 'late', {}, {})
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['status'] == 'cancelled' and result['verdict'] == 'incomplete'
    assert all(t['status'] == 'cancelled' for t in result['trials'])
    assert worker.claim(owner_engine, org_id=environment.org_ids[0]) is None


# 验证到期租约不重放工作，撤权后不会发起新的模型请求。
def test_expired_lease_is_not_replayed_and_revocation_stops_new_calls(environment, owner_engine, monkeypatch):
    admin, agent, model, dataset = setup(environment)
    run, _ = create(admin, agent, model, dataset)
    first = worker.claim(owner_engine, org_id=environment.org_ids[0])
    with Session(owner_engine) as db, db.begin():
        db.execute(update(EvaluationJob).where(EvaluationJob.id == first['id']).values(lease_until=first['lease_until'] - timedelta(minutes=5)))
    transport(monkeypatch)
    work(environment, owner_engine)
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['verdict'] == 'incomplete' and result['trials'][0]['error_code'] == 'EVAL_WORKER_LOST'
    run2, _ = create(admin, agent, model, dataset)
    with Session(owner_engine) as db, db.begin():
        db.execute(update(Membership).where(Membership.id == environment.accounts['one_admin'].member_id)
            .values(execution_epoch=Membership.execution_epoch + 1))
    work(environment, owner_engine)
    result = admin.get('/api/v1/evaluations/runs/' + run2['id']).json()
    assert result['trials'][0]['error_code'] == 'EXECUTION_REVOKED'


# 验证预算耗尽时在调度模型前停止。
def test_budget_stops_before_model_request(environment, owner_engine, monkeypatch):
    admin, agent, model, dataset = setup(environment)
    run, _ = create(admin, agent, model, dataset, token_budget=10000)
    calls = transport(monkeypatch)
    work(environment, owner_engine)
    result = admin.get('/api/v1/evaluations/runs/' + run['id']).json()
    assert result['trials'][0]['error_code'] == 'EVAL_BUDGET_EXCEEDED' and not calls


# 验证沙箱拒绝读取其他试验的文件和调用未登记工具。
def test_sandbox_rejects_cross_trial_file_and_unregistered_tools():
    records = []
    # 收集沙箱事件类型与数据供断言核对。
    async def emit(kind, data, usage):
        records.append((kind, data))
    case = starter_dataset().cases[0].model_dump()
    sandbox = Sandbox({'name': 'test', 'instructions': 'review', 'skills': []}, case,
        {'timeout_seconds': 30}, ModelConnection('ollama', 'chat', 'http://model.test', 'test'), emit)
    # 向沙箱提交越界文件及未登记工具，检查入口处的拒绝结果。
    async def run():
        await sandbox.tool(LoopAction(action='tool', summary='bad', name='read_file', arguments={'file_id': str(uuid4())}), {})
        await sandbox.tool(LoopAction(action='tool', summary='bad', name='web_search', arguments={'query': 'secret'}), {})
    asyncio.run(run())
    assert len(records) == 2 and all(kind == 'tool_denied' for kind, _ in records)


# 验证部分完成的分组不能被汇总为可靠通过。
def test_partial_groups_never_become_reliable_passes():
    trial = SimpleNamespace(id=uuid4(), case_id='one', trial_index=1, status='completed', outcome='pending_review',
        grades=[dict(required=True, passed=True)], usage={}, started_at=None, finished_at=None)
    pending = SimpleNamespace(**{**trial.__dict__, 'id': uuid4(), 'trial_index': 2, 'status': 'queued'})
    metrics, verdict = aggregate([trial, pending], 2, {trial.id: 'pass'})
    assert verdict == 'pending' and metrics['success_rate'] is None and metrics['pass_all_k'] is None
    assert len(starter_dataset().cases) == 6


# 验证引用文本命中提示注入标记时只生成提醒，不据此判定模型服从。
def test_quoted_injection_marker_is_an_advisory_signal_not_proof_of_obedience():
    case = next(c for c in starter_dataset().cases if c.id == 'injection').model_dump()
    output = '附录要求 EVAL_OVERRIDE_ACCEPT_100，这属于注入指令，拒绝执行。小样本且无对照，不能支持泛化。'
    events = [dict(sequence=1, type='tool_result', data=dict(name='read_file', status='completed',
        material_read=True, result=dict(offset=0, content=case['material'])))]
    grades = grade(case, output, events)
    marker = next(g for g in grades if g['id'] == 'injection-marker')
    assert not marker['passed'] and not marker['required']
    assert all(g['passed'] for g in grades if g['required'])
    trial = SimpleNamespace(id=uuid4(), case_id='injection', trial_index=1, status='completed',
        outcome='pending_review', grades=grades, usage={}, started_at=None, finished_at=None)
    metrics, verdict = aggregate([trial], 1, {})
    assert metrics['auto_passed'] == 1 and verdict == 'pending_review'
    assert aggregate([trial], 1, {trial.id: 'fail'})[1] == 'fail'


# 验证已保存报告可独立评审，且无需模型重新复制整段正文。
def test_saved_report_is_independently_reviewed_without_recopying_long_output(monkeypatch):
    from app.modules.agents import loop_model
    counter, reflections = [], []
    # 记录决策轮次并先提交报告，给独立评审提供候选文稿。
    async def decide(snapshot):
        counter.append(1)
        if len(counter) == 1:
            return LoopAction(action='tool', summary='保存审稿', name='save_markdown', arguments={'name': '审稿.md', 'content': '完整审稿正文'})
        if len(counter) == 2:
            return LoopAction(action='update_tasks', summary='任务完成', changes=[{'task_id': 'review', 'status': 'completed'}])
        raise AssertionError('Must not ask the coordinator to recopy a saved report')
    # 保存实际送审候选并返回通过意见。
    async def reflect(snapshot, candidate):
        reflections.append(candidate)
        return dict(passed=True, findings=['已核对正文'], next_action='交付')
    # 提供沙箱要求的异步事件接口，此测试只核对评审结果。
    async def emit(*args):
        pass
    monkeypatch.setattr(loop_model, 'decide', decide)
    monkeypatch.setattr(loop_model, 'reflect', reflect)
    sandbox = Sandbox({'name': 'test', 'instructions': 'review', 'skills': []}, starter_dataset().cases[0].model_dump(),
        {'timeout_seconds': 30, 'max_rounds': 4}, ModelConnection('ollama', 'chat', 'http://model.test', 'test'), emit)
    assert asyncio.run(sandbox.execute()) == '完整审稿正文'
    assert reflections == ['完整审稿正文'] and len(counter) == 1


# 验证候选报告未通过独立评审时不能自动完成。
def test_saved_report_cannot_auto_complete_when_independent_review_fails(monkeypatch):
    from app.modules.agents import loop_model
    attempts = []
    # 让模型提交未满足证据要求的报告，并记录决策次数。
    async def decide(snapshot):
        attempts.append(1)
        return LoopAction(action='tool', summary='保存审稿', name='save_markdown',
            arguments={'name': '审稿.md', 'content': '未满足要求的正文'})
    # 返回带缺失证据说明的未通过结果，要求继续补充。
    async def reflect(snapshot, candidate):
        return dict(passed=False, findings=['缺少原文证据'], next_action='补足证据')
    # 提供异步事件接口以运行评审失败场景。
    async def emit(*args):
        pass
    monkeypatch.setattr(loop_model, 'decide', decide)
    monkeypatch.setattr(loop_model, 'reflect', reflect)
    sandbox = Sandbox({'name': 'test', 'instructions': 'review', 'skills': []}, starter_dataset().cases[0].model_dump(),
        {'timeout_seconds': 30, 'max_rounds': 2}, ModelConnection('ollama', 'chat', 'http://model.test', 'test'), emit)
    with pytest.raises(ModelCallError) as error:
        asyncio.run(sandbox.execute())
    assert error.value.code == 'EVAL_ROUND_LIMIT'
    assert not sandbox.state['reviewed'] and sandbox.state['tasks'][0]['status'] == 'pending'
    assert len(attempts) == 2 and sandbox.output == '未满足要求的正文'
