"""通过真实路由和数据库检查执行模式切换、确认、范围授权与后台任务检查点。"""
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.entities import MembershipRole, Organization, RolePermission
from app.models.tasks import TaskRun
from app.modules.agents.loop_contracts import LoopAction
from app.services import execution_policy as policy, task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import PLAN, get, respond, setup
from tests.test_planning_runtime import approved


# 为当前测试成员的角色授予使用完整执行模式所需的权限。
def enable_full(engine, environment):
    account = environment.accounts['one_member']
    with Session(engine) as db, db.begin():
        role_id = db.scalar(select(MembershipRole.role_id).where(MembershipRole.membership_id == account.member_id))
        db.add(RolePermission(org_id=account.org_id, role_id=role_id, permission_code='execution:full_access'))


# 携带预期修订号请求在默认模式与完整模式之间切换。
def switch(client, conv, revision=0, full=True, acknowledged=True):
    return client.patch(f'/api/v1/conversations/{conv}/permission-mode', json={
        'permission_mode': 'full_access' if full else 'default',
        'expected_permission_revision': revision, 'acknowledged': acknowledged})


def test_create_with_draft_permission_checks_current_policy_and_replays_once(environment, owner_engine):
    _, member, _, _ = setup(environment, 'api')
    url = '/api/v1/conversations'
    options = url + '/permission-options'
    body = {'chat_mode': 'plan', 'client_request_id': str(uuid4()), 'permission_mode': 'full_access', 'acknowledged': True}
    assert member.get(options).json()['allowed_modes'] == ['default']
    assert member.post(url, json=body).status_code == 403
    enable_full(owner_engine, environment)
    assert member.get(options).json()['allowed_modes'] == ['default', 'full_access']
    admin = environment.client('one_admin')
    policy_url = url + '/execution-policy'
    revision = admin.get(policy_url).json()['revision']
    assert admin.patch(policy_url, json={'expected_revision': revision, 'policy': {'full_access_enabled': False}}).status_code == 200
    assert member.post(url, json=body).status_code == 403
    assert admin.patch(policy_url, json={'expected_revision': revision + 1, 'policy': {'full_access_enabled': True}}).status_code == 200
    assert member.post(url, json={**body, 'acknowledged': False}).status_code == 422
    response = member.post(url, json=body)
    assert response.status_code == 201, response.text
    conversation = response.json()
    assert conversation['permission_mode'] == 'full_access' and conversation['permission_revision'] == 1
    assert member.post(url, json=body).json()['id'] == conversation['id']
    assert member.post(url, json={**body, 'permission_mode': 'default'}).status_code == 409
    run = member.post(f"{url}/{conversation['id']}/task-runs", json={
        'content': '新会话权限检查', 'client_request_id': str(uuid4()), 'expected_permission_revision': 1})
    assert run.status_code == 201, run.text
    assert run.json()['permission_snapshot']['mode'] == 'full_access'


# 验证模式切换的能力、确认、版本比较、所有者校验和旧客户端行为。
def test_mode_capability_confirmation_cas_ownership_and_old_client(environment, owner_engine):
    _, member, _, conv = setup(environment, 'api')
    url = f'/api/v1/conversations/{conv}/permission-mode'
    assert member.get(url).json()['allowed_modes'] == ['default']
    assert switch(member, conv).status_code == 403
    assert environment.client('two_admin').get(url).status_code == 404
    assert environment.client('one_admin').patch(url, json={'permission_mode': 'default', 'expected_permission_revision': 0}).status_code == 404
    enable_full(owner_engine, environment)
    assert switch(member, conv, acknowledged=False).status_code == 422
    assert switch(member, conv).json()['permission_revision'] == 1
    assert switch(member, conv, full=False).status_code == 409
    # 仅默认模式兼容缺少修订号的请求，不允许调用方注入权限快照。
    response = member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': 'test', 'client_request_id': str(uuid4())})
    assert response.status_code == 409
    response = member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'content': 'test', 'client_request_id': str(uuid4()), 'expected_permission_revision': 1,
        'permission_snapshot': {'mode': 'full_access'}})
    assert response.status_code == 422
    created = member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'content': 'test', 'client_request_id': str(uuid4()), 'expected_permission_revision': 1}).json()
    assert created['permission_snapshot']['mode'] == 'full_access'
    assert switch(member, conv, 1, False).status_code == 409
    assert member.post(f'/api/v1/task-runs/{created["id"]}/cancel').status_code == 200
    assert switch(member, conv, 1, False).status_code == 200
    assert get(member, created['id'])['permission_snapshot']['mode'] == 'full_access'


# 验证默认模式可自动生成个人产物，搜索授权受范围限制。
def test_default_artifacts_auto_and_scope_bound_search_grants(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    runs.apply_action(job, LoopAction(action='tool', name='save_markdown', summary='保存本任务产物',
        arguments={'name': 'test', 'content': '测试的真实个人任务产物'}))
    current = get(member, created['id'])
    assert current['status'] == 'running'
    assert current['actions'][-1]['authorization']['source'] == 'default_policy'
    runs.start_action(job)
    pending = runs.snapshot(job)['pending']
    runs.finish_action(job, pending['id'], {'saved': True})
    runs.apply_action(job, LoopAction(action='tool', name='web_search', summary='查询公开文献',
        arguments={'source': 'arxiv', 'query': 'retrieval augmented generation'}))
    waiting = get(member, created['id'])
    assert waiting['status'] == 'waiting_tool'
    respond(member, waiting, 'allow_run')
    job = task_worker.claim(owner_engine, org_id=job['org_id'])
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(created['id']))
        assert run.state['grants'] == []  # 新版权限引擎不写入旧版用于跳过检查的字符串标记。
        assert policy.evaluate_action(db, run, 'web_search', {'source': 'arxiv', 'query': 'different query'}, uuid4())['source'] == 'user_run'
        assert policy.evaluate_action(db, run, 'web_search', {'source': 'crossref', 'query': 'different query'}, uuid4())['decision'] == 'ask'
        assert policy.evaluate_action(db, run, 'web_search', {'source': 'arxiv', 'query': 'private query'}, uuid4(),
            state={**run.state, '_restricted_context': True})['decision'] == 'ask'


# 验证完整模式区分公开与私有来源，并遵守实时组织限制和单次授权。
def test_full_public_auto_private_taint_exact_once_and_live_org_deny(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, UUID(created['id']))
        run.permission_snapshot = {**run.permission_snapshot, 'mode': 'full_access'}
    enable_full(owner_engine, environment)
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, UUID(created['id']))
        args = {'source': 'crossref', 'query': 'public RAG'}
        assert policy.evaluate_action(db, run, 'web_search', args, uuid4())['source'] == 'full_access_policy'
        state = {**run.state, '_restricted_context': True}
        ident = uuid4()
        assert policy.evaluate_action(db, run, 'web_search', args, ident, state=state)['decision'] == 'ask'
        row = SimpleNamespace(id=ident, kind='tool', name='web_search', arguments=args)
        policy.grant_action(db, run, row, state, once=False)
        assert state['_permission_grants'][-1]['source'] == 'user_once'
        assert policy.evaluate_action(db, run, 'web_search', args, ident, state=state)['decision'] == 'allow'
        assert policy.evaluate_action(db, run, 'web_search', {**args, 'query': 'changed private query'}, ident, state=state)['decision'] == 'ask'
        assert policy.evaluate_action(db, run, 'web_search', args, uuid4(), state=state)['decision'] == 'ask'
        org = db.get(Organization, run.org_id)
        org.execution_policy, org.execution_policy_revision = {'deny_effects': ['public_search']}, org.execution_policy_revision + 1
        db.flush()
        assert policy.evaluate_action(db, run, 'web_search', args, ident, state=state)['decision'] == 'deny'


# 验证角色撤权即时影响执行，重试仍以冻结的执行条件为准。
def test_live_role_revocation_and_frozen_retry(environment, owner_engine):
    _, member, _, conv = setup(environment, 'api')
    enable_full(owner_engine, environment)
    assert switch(member, conv).status_code == 200
    created = member.post(f'/api/v1/conversations/{conv}/task-runs', json={
        'content': '恢复测试', 'client_request_id': str(uuid4()), 'expected_permission_revision': 1}).json()
    job = task_worker.claim(owner_engine)
    runs.apply_action(job, LoopAction(action='plan', summary='确认恢复计划', tasks=PLAN))
    respond(member, get(member, created['id']), 'approve')
    job = task_worker.claim(owner_engine)
    runs.finish_error(job, 'TASK_TIMEOUT')
    assert switch(member, conv, 1, False).status_code == 200
    assert member.post(f'/api/v1/task-runs/{created["id"]}/retry').json()['permission_snapshot']['mode'] == 'full_access'
    job = task_worker.claim(owner_engine)
    account = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        db.execute(delete(RolePermission).where(RolePermission.org_id == account.org_id,
            RolePermission.permission_code == 'execution:full_access'))
    with pytest.raises(ModelCallError) as caught:
        runs.snapshot(job)
    assert caught.value.code == 'EXECUTION_POLICY_DENIED'


# 验证旧审批仍生效，组织允许的来源构成执行上限。
def test_legacy_approval_remains_and_organization_source_upper_bound(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    with Session(owner_engine) as db, db.begin():
        db.get(TaskRun, UUID(created['id'])).permission_snapshot = {}
    runs.apply_action(job, LoopAction(action='tool', name='save_markdown', summary='兼容旧版人工许可', arguments={'name': 'legacy', 'content': '旧任务不能自动扩大许可'}))
    assert get(member, created['id'])['status'] == 'waiting_tool'
    admin = environment.client('one_admin')
    url = '/api/v1/conversations/execution-policy'
    assert member.get(url).status_code == 403
    initial = admin.get(url).json()
    response = admin.patch(url, json={'expected_revision': initial['revision'], 'policy': {'allowed_sources': ['crossref']}})
    assert response.status_code == 200, response.text
    assert admin.patch(url, json={'expected_revision': initial['revision'], 'policy': {}}).status_code == 409
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(created['id']))
        assert policy.evaluate_action(db, run, 'web_search', {'source': 'arxiv'}, uuid4())['decision'] == 'deny'
        # 旧版仅按名称记录的许可不能突破当前私有上下文的访问上限。
        row = SimpleNamespace(id=uuid4(), kind='tool', name='web_search', arguments={'source': 'crossref', 'query': 'private'})
        result = policy.authorize_task(db, run, row, set(), state={**run.state,
            'grants': ['web_search'], '_restricted_context': True})
        assert result['decision'] == 'ask' and result['restricted']


# 验证并发切换权限模式和创建运行不会混用两套设置。
def test_permission_cas_and_new_run_serialize_without_mixing_modes(environment, owner_engine):
    _, member, _, conv = setup(environment, 'api')
    enable_full(owner_engine, environment)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result().status_code for future in [
            pool.submit(switch, member, conv), pool.submit(switch, member, conv)]]
    assert sorted(results) == [200, 409]
    with ThreadPoolExecutor(max_workers=2) as pool:
        start = pool.submit(member.post, f'/api/v1/conversations/{conv}/task-runs', json={
            'content': '并发验收', 'client_request_id': str(uuid4()), 'expected_permission_revision': 1})
        change = pool.submit(switch, member, conv, 1, False)
        result, changed = start.result(), change.result()
    assert (result.status_code, changed.status_code) in {(201, 409), (409, 200)}
    if result.status_code == 201:
        assert result.json()['permission_snapshot']['mode'] == 'full_access'


# 验证组织策略收紧后，实际待执行动作重新进入确认。
def test_organization_tightening_reopens_actual_pending_action_for_confirmation(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    runs.apply_action(job, LoopAction(action='tool', name='save_markdown', summary='真实许可检查点',
        arguments={'name': 'checkpoint', 'content': '生成待保存的个人文稿'}))
    with Session(owner_engine) as db, db.begin():
        org = db.get(Organization, job['org_id'])
        org.execution_policy, org.execution_policy_revision = {'ask_effects': ['personal_artifact']}, org.execution_policy_revision + 1
    assert runs.start_action(job) is None
    waiting = get(member, created['id'])
    assert waiting['status'] == 'waiting_tool'
    respond(member, waiting, 'allow_once')
    job = task_worker.claim(owner_engine)
    assert runs.start_action(job) is not None


# 验证问答与原生专家会冻结权限，并在生成产物前检查组织策略。
def test_ask_and_native_agent_snapshots_and_organization_artifact_preflight(environment, owner_engine, monkeypatch):
    from tests.test_chat_runs import configured, events, mocked
    from tests.test_autonomous_tasks import reply
    from tests.test_agent_conversation import summon
    from tests.test_manuscript_agent import body
    _, member, model, conv = configured(environment, 'api')
    enable_full(owner_engine, environment)
    assert switch(member, conv).status_code == 200
    mocked(monkeypatch, lambda request: reply('权限快照验收回答'))
    response = member.post(f'/api/v1/conversations/{conv}/runs', json={
        'content': '只做快照验收', 'client_request_id': str(uuid4()), 'expected_permission_revision': 1})
    assert events(response)[-1]['type'] == 'completed'
    messages = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert messages[-1]['run']['permission_snapshot']['mode'] == 'full_access'
    expert = summon(member)
    assert switch(member, expert).status_code == 200
    denied = member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=expert))
    assert denied.status_code == 409
    request = body(model, conversation_id=expert, expected_permission_revision=1)
    run = member.post('/api/v1/agents/manuscript/runs', json=request)
    assert run.status_code == 201, run.text
    assert run.json()['permission_snapshot']['mode'] == 'full_access'
    with Session(owner_engine) as db, db.begin():
        org = db.get(Organization, environment.accounts['one_member'].org_id)
        org.execution_policy, org.execution_policy_revision = {'deny_effects': ['personal_artifact']}, org.execution_policy_revision + 1
    member.post(f'/api/v1/agents/runs/{run.json()["run_id"]}/cancel')
    denied = member.post('/api/v1/agents/manuscript/runs', json=body(model))
    assert denied.status_code == 403, denied.text


# 验证完整模式仍受文件所有权及实际写入能力约束。
def test_full_access_never_grants_another_owners_file_or_missing_write_capability(environment, owner_engine):
    member, created, job = approved(environment, owner_engine)
    enable_full(owner_engine, environment)
    with Session(owner_engine) as db, db.begin():
        run = db.get(TaskRun, UUID(created['id']))
        run.permission_snapshot = {**run.permission_snapshot, 'mode': 'full_access'}
    private = environment.client('one_admin').post('/api/v1/files', files={
        'file': ('private.txt', b'Other owner private data', 'text/plain')})
    assert private.status_code == 201
    with pytest.raises(ModelCallError):
        runs.apply_action(job, LoopAction(action='tool', name='read_file', summary='越权读取必须拒绝',
            arguments={'file_id': private.json()['id']}))
    with Session(owner_engine) as db, db.begin():
        db.execute(delete(RolePermission).where(RolePermission.org_id == job['org_id'], RolePermission.permission_code == 'files:write'))
    with pytest.raises(ModelCallError):
        runs.apply_action(job, LoopAction(action='tool', name='save_markdown', summary='缺少写能力必须拒绝',
            arguments={'name': 'denied', 'content': '不能借完全访问创建文件'}))
