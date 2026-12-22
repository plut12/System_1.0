"""验证专家共用规划协调器、计划修订保留有效进度，以及附件写作的轮次预留。"""
import copy
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.tasks import TaskRun
from app.modules.agents import execution_budget, loop_model
from app.modules.agents.loop_contracts import LoopAction
from app.modules.agents.runtime_policy import reconcile_plan
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import get, reply
from tests.test_chat_runs import mocked
from tests.test_planning_documents import perform, stage
from tests.test_planning_runtime import approved, synthetic_snapshot
from tests.test_workbuddy_attachments import expert, start as create_expert


# 验证专家使用同一个带类型校验与预算限制的协调器。
def test_expert_uses_same_typed_budgeted_coordinator():
    normal = synthetic_snapshot()
    expert_snapshot = copy.deepcopy(normal)
    expert_snapshot['expert'] = {'name': '审稿专家', 'instructions': '按证据审稿', 'package': {}}
    expert_snapshot['state']['plan_approval'] = 'automatic'
    _, normal_schema = loop_model.prepare_decision(normal)
    messages, schema = loop_model.prepare_decision(expert_snapshot)
    assert schema.model_json_schema() == normal_schema.model_json_schema()
    assert expert_snapshot['_decision_connection'].max_tokens == normal['_decision_connection'].max_tokens
    assert '审稿专家' in messages[0]['content']
    assert json.loads(messages[1]['content'])['plan_approval'] == 'automatic'


# 验证计划修订后只有内容完全一致的验收才保留。
def test_plan_revisions_preserve_only_identical_acceptance():
    old = [{'id': 'a', 'title': '读取', 'acceptance': '全文', 'status': 'completed'},
           {'id': 'b', 'title': '写作', 'acceptance': '报告', 'status': 'running'}]
    proposed = [{**old[0], 'status': 'pending'}, {**old[1], 'acceptance': '另一个要求'}]
    before = copy.deepcopy(old)
    result = reconcile_plan(old, proposed)
    assert [x['status'] for x in result] == ['completed', 'pending']
    assert old == before


# 验证尚无产物时仍预留收尾轮次，且不会宣称已经完成。
def test_reserved_rounds_apply_without_artifact_and_do_not_claim_completion():
    state = {'protocol_version': 2, 'approved_version': 1, 'plan_version': 1, 'artifacts': []}
    assert execution_budget.should_close(state, 24, 32)
    assert not execution_budget.should_close(state, 10, 32)
    state['closing'] = True
    for action in [LoopAction(action='plan', summary='再规划'),
                   LoopAction(action='tool', name='read_file', summary='再读')]:
        with pytest.raises(ModelCallError, match='预留'):
            execution_budget.enforce(state, action)
    execution_budget.enforce(state, LoopAction(action='tool', name='write_document_section', summary='整理'))
    assert not state.get('reviewed') and 'final' not in state


# 验证上下文裁剪后附件及笔记仍能进入写作与评审。
def test_attachment_and_note_survive_context_eviction_and_reach_writing_and_review(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    raw = '原文定位：方法采用消融实验，结果必须与基线比较。\nPRIVATE-SOURCE-TAIL-4387'
    uploaded = member.post('/api/v1/files', files={'file': ('材料.txt', raw.encode(), 'text/plain')}).json()
    job, read_action, read = perform(member, owner_engine, job, 'read_file', {'file_id': uploaded['id']})
    quote = '方法采用消融实验'
    job, note_action, note = perform(member, owner_engine, job, 'record_material_note', {
        'source_action_id': str(read_action['id']), 'quote': quote, 'finding': '核查消融与基线是否充分；此为待核实解读'})
    assert note['material_note']['sha256'] == read['sha256']
    assert note['material_note']['end_offset'] - note['material_note']['offset'] == len(quote)
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        row.state = {**row.state, 'observations': []}
    snapshot = runs.snapshot(job)
    assert snapshot['material_notes'][0]['finding'].startswith('核查消融')
    assert snapshot['file_read_progress'][0]['complete']
    writes, reviews = [], []
    # 读取当前阶段的模型输入，供测试核实材料确实传入。
    def provider(request):
        body = json.loads(request.content)
        payload = json.loads(body['messages'][1]['content'])
        if '章节撰写员' in body['messages'][0]['content']:
            writes.append(payload)
            material = payload['context']['sources']
            assert any('PRIVATE-SOURCE-TAIL-4387' in x.get('excerpt', '') for x in material)
            assert any(x.get('finding', '').startswith('核查消融') for x in material)
            return reply('## 评审\n\n材料表明需要核查消融与基线；当前证据仍有限。')
        reviews.append(payload)
        assert any('PRIVATE-SOURCE-TAIL-4387' in x.get('excerpt', '') for x in payload['sources'])
        return reply({'passed': True, 'findings': [], 'next_action': '交付'})
    mocked(monkeypatch, provider)
    job, _, written = perform(member, owner_engine, job, 'write_document_section', {
        'title': '基于附件的审稿', 'instructions': '只按附件证据写意见', 'target_characters': 800,
        'source_action_ids': [str(read_action['id']), str(note_action['id'])]})
    job, _, reviewed = perform(member, owner_engine, job, '', {'candidate_file_id': written['file']['id']}, kind='reflect')
    assert reviewed['passed'] and len(writes) == len(reviews) == 1
    assert get(member, created['id'])['status'] != 'completed'  # 此时任务清单仍有未完成项。


# 验证附件来源拒绝伪造引文、跨运行引用及已变更文件。
def test_attachment_source_rejects_forged_quote_cross_run_and_changed_file(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    file = member.post('/api/v1/files', files={'file': ('材料.txt', b'actual evidence only', 'text/plain')}).json()
    job, action, _ = perform(member, owner_engine, job, 'read_file', {'file_id': file['id']})
    for source, quote in [(str(uuid4()), 'actual'), (str(action['id']), 'invented evidence')]:
        with pytest.raises(ModelCallError) as caught:
            runs.apply_action(job, LoopAction(action='tool', name='record_material_note', summary='错误材料',
                arguments={'source_action_id': source, 'quote': quote, 'finding': '解读'}))
        assert caught.value.code == 'TASK_SOURCE_UNAVAILABLE'
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(file['id'])).sha256 = '0' * 64
    with pytest.raises(ModelCallError) as changed:
        stage(member, owner_engine, job, 'write_document_section', {'title': '失效来源',
            'instructions': '不能复用旧文件', 'target_characters': 800, 'source_action_ids': [str(action['id'])]})
    assert changed.value.code == 'TASK_ATTACHMENT_UNAVAILABLE'


# 验证创建专家或显式重试可升级协议且不扩大授权。
def test_expert_creation_and_explicit_retry_upgrade_without_new_grants(environment, owner_engine):
    _, member, conversation = expert(environment)
    created = create_expert(member, conversation, []).json()
    assert created['state']['plan_approval'] == 'automatic'
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        assert row.state['protocol_version'] == 2
        before_permissions = copy.deepcopy(row.permission_snapshot)
        row.state = {k: v for k, v in row.state.items() if k != 'protocol_version'}
    job = task_worker.claim(owner_engine, org_id=environment.accounts['one_member'].org_id)
    runs.finish_error(job, 'TASK_TIMEOUT')
    response = member.post(f"/api/v1/task-runs/{created['id']}/retry")
    assert response.status_code == 200
    with Session(owner_engine) as db:
        row = db.get(TaskRun, UUID(created['id']))
        assert row.state['protocol_version'] == 2
        assert row.permission_snapshot == before_permissions


# 验证服务端预留综合写作预算，已有中间结果不会误标完成。
def test_server_reserves_synthesis_and_keeps_existing_results_unfinished(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    with Session(owner_engine) as db, db.begin():
        db.get(TaskRun, UUID(created['id'])).rounds = 24
    snapshot = runs.snapshot(job)
    assert snapshot['state']['closing'] and not snapshot['state']['artifacts']
    with pytest.raises(ModelCallError) as limited:
        runs.apply_action(job, LoopAction(action='plan', summary='无必要重规划', tasks=snapshot['state']['tasks']))
    assert limited.value.code == 'TASK_SYNTHESIS_REQUIRED'
    job, _, saved = perform(member, owner_engine, job, 'save_markdown', {
        'name': '已有结果与缺口', 'content': '现有材料不足以完成原验收，本稿保留具体缺口，后续需要补充。'})
    current = get(member, created['id'])
    assert current['status'] != 'completed' and not current['state']['reviewed']
    assert current['state']['runtime']['budget']['counts']['writing'] == 1
    assert current['state']['runtime']['budget']['counts']['unclassified'] == 23
    assert sum(current['state']['runtime']['budget']['counts'].values()) == current['rounds']
    assert saved['file']['id'] in {item['id'] for item in current['state']['artifacts']}


# 验证生成期间原文件变更会阻止产物发布。
def test_file_change_during_generation_blocks_publication(environment, owner_engine, monkeypatch):
    member, _, job = approved(environment, owner_engine)
    file = member.post('/api/v1/files', files={'file': ('source.txt', b'original evidence', 'text/plain')}).json()
    job, source, _ = perform(member, owner_engine, job, 'read_file', {'file_id': file['id']})
    # 在模拟生成时修改文件哈希，复现发布前证据变化。
    async def generate(*args, **kwargs):
        with Session(owner_engine) as db, db.begin():
            db.get(FileAsset, UUID(file['id'])).sha256 = '0' * 64
        return {'content': '## 测试章节\n\n引用在生成期间失效，不能发布。'}
    monkeypatch.setattr(loop_model, 'text_call', generate)
    job, snapshot, action = stage(member, owner_engine, job, 'write_document_section', {
        'title': '真实证据', 'instructions': '按原文输出', 'target_characters': 800,
        'source_action_ids': [str(source['id'])]})
    from app.modules.agents import loop_tools
    import asyncio
    with pytest.raises(ModelCallError) as changed:
        asyncio.run(loop_tools.execute(job, snapshot, action))
    assert changed.value.code == 'TASK_ATTACHMENT_UNAVAILABLE'
    with Session(owner_engine) as db:
        assert db.get(FileAsset, action['id']) is None


# 验证附件任务耗尽后，综合写作重试仍受次数限制。
def test_exhausted_attachment_run_has_bounded_synthesis_retry(environment, owner_engine):
    from tests.test_workbuddy_attachments import upload
    _, member, conversation = expert(environment)
    file = upload(member, 'source.txt', b'actual attachment evidence')
    created = create_expert(member, conversation, [file]).json()
    job = task_worker.claim(owner_engine, org_id=environment.accounts['one_member'].org_id)
    job, _, _ = perform(member, owner_engine, job, 'read_file', {'file_id': file['id']})
    runs.finish_error(job, 'TASK_STEP_LIMIT')
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(created['id']))
        row.rounds = 32
        row.state = {k: value for k, value in row.state.items() if k not in {'protocol_version', '_has_material_evidence'}}
    current = get(member, created['id'])
    # 旧附件检查点可选择使用共享且受预算限制的写作流程。
    assert member.post(f"/api/v1/task-runs/{created['id']}/retry").status_code == 200
    job = task_worker.claim(owner_engine, org_id=environment.accounts['one_member'].org_id)
    snapshot = runs.snapshot(job)
    names = {tool['name'] for tool in snapshot['tools']}
    assert 'write_document_section' in names and 'web_search' not in names
    assert snapshot['state']['research_retry_used'] and snapshot['round_limit'] == 64
    assert snapshot['state']['approved_version'] == current['state']['approved_version']
