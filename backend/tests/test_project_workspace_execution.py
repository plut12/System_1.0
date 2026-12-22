"""通过真实 API、PostgreSQL 和对象存储验证执行范围、恢复与正式交付。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools, task_files
from app.modules.agents.loop_contracts import LoopAction
from app.services import task_runs as runs
from app.workers import task_worker
from app.workers.agent_worker import process_one
from tests.test_autonomous_tasks import PLAN, get, respond, setup
from tests.test_manuscript_agent import body, dispatcher, provider
from tests.test_planning_documents import perform


def ok(response):
    assert response.is_success, response.text
    return response.json()


def space(member, name):
    return ok(member.post('/api/v1/workspaces', json={'name': name, 'client_request_id': str(uuid4())}))['id']


def move(member, conv, workspace, revision):
    return member.patch(f'/api/v1/conversations/{conv}/workspace', json={
        'project_workspace_id': workspace, 'expected_workspace_revision': revision})


def archive(member, workspace):
    revision = ok(member.get(f'/api/v1/workspaces/{workspace}'))['revision']
    return member.patch(f'/api/v1/workspaces/{workspace}', json={'archived': True, 'expected_revision': revision})


def add(member, workspace, name, content, parent=None):
    file = ok(member.post('/api/v1/files', files={'file': (name, content.encode(), 'text/plain')}))
    item = ok(member.post(f'/api/v1/workspaces/{workspace}/entries', json={
        'file_id': file['id'], 'kind': 'file', 'parent_id': parent}))
    return file['id'], item['id']


def launch(member, conv, revision, content='整理实际项目材料并完成交付', **extra):
    return ok(member.post(f'/api/v1/conversations/{conv}/task-runs', json={'content': content,
        'client_request_id': str(uuid4()), 'expected_workspace_revision': revision, **extra}))


def plan(member, engine, job):
    runs.apply_action(job, LoopAction(action='plan', summary='整理项目材料', tasks=PLAN))
    respond(member, get(member, job['run_id']), 'approve')
    return task_worker.claim(engine, org_id=job['org_id'])


@pytest.mark.parametrize('expert_mode', [False, True], ids=['plan', 'imported-expert'])
def test_workspace_tools_authorize_discovery_ids_attachments_and_checkpoints(environment, owner_engine, expert_mode):
    if expert_mode:
        from tests.test_workbuddy_attachments import expert
        _, member, conv = expert(environment)
    else:
        _, member, _, conv = setup(environment)
    a, b = space(member, '项目 A'), space(member, '项目 B')
    revision = ok(move(member, conv, a, 0))['workspace_revision']
    folder = ok(member.post(f'/api/v1/workspaces/{a}/entries', json={'kind': 'folder', 'name': '设计'}))['id']
    local, entry = add(member, a, '说明.txt', 'A 的原始材料', folder)
    if expert_mode:
        with Session(owner_engine) as db, db.begin():
            db.get(FileAsset, UUID(local)).sha256 = None
    other, _ = add(member, b, '说明.txt', 'B 的未选材料')
    explicit, _ = add(member, b, '临时.txt', '本轮明确选择')
    created = launch(member, conv, revision, attachment_ids=[explicit])
    job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    snap = runs.snapshot(job)
    assert snap['request']['workspace'] == {'project_workspace_id': a, 'workspace_revision': revision}
    roots = loop_tools.list_files(snap)
    assert [row['id'] for row in roots['folders']] == [folder]
    assert {row['id'] for row in roots['files']} == {explicit}
    assert {row['id'] for row in loop_tools.list_files(snap, {'parent_id': folder})['files']} == {local}
    assert {row['id'] for row in loop_tools.list_files(snap, {'q': '说明'})['files']} == {local}
    with pytest.raises(ModelCallError):
        task_files.read(snap, {'file_id': other})
    assert '本轮明确选择' in task_files.read(snap, {'file_id': explicit})['content']
    if not expert_mode:
        job = plan(member, owner_engine, job)
    with pytest.raises(ModelCallError):
        runs.apply_action(job, LoopAction(action='tool', name='read_file', summary='读取其他材料', arguments={'file_id': other}))
    job, _, result = perform(member, owner_engine, job, 'read_file', {'file_id': local})
    assert result['entry_id'] == entry and 'A 的原始材料' in result['content']
    with Session(owner_engine) as db:
        assert db.get(TaskRun, UUID(created['id'])).state['_workspace_reads'] == [
            {'file_id': local, 'entry_id': entry, 'sha256': result['sha256'] or result['content_sha256']}]
    ok(member.delete(f'/api/v1/workspaces/{a}/entries/{entry}'))
    assert not loop_tools.list_files(snap, {'q': '说明'})['files']
    with pytest.raises(ModelCallError):
        runs.snapshot(job)


def test_retry_keeps_original_space_and_archived_space_blocks_retry(environment, owner_engine):
    _, member, _, conv = setup(environment)
    a, b = space(member, '原项目'), space(member, '后续项目')
    revision = ok(move(member, conv, a, 0))['workspace_revision']
    created = launch(member, conv, revision, content='同名报告\n实际报告', selection={'kind': 'tool', 'key': 'save_markdown'})
    retry_url = '/api/v1/task-runs/' + created['id'] + '/retry'
    assert move(member, conv, b, revision).status_code == 409
    assert archive(member, a).status_code == 409
    job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    runs.finish_error(job, 'TASK_TOOL_FAILED')
    ok(move(member, conv, b, revision))
    ok(member.post(retry_url))
    job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    assert runs.snapshot(job)['request']['workspace']['project_workspace_id'] == a
    assert archive(member, a).status_code == 409
    runs.finish_error(job, 'TASK_TOOL_FAILED')
    ok(archive(member, a))
    response = member.post(retry_url)
    assert response.status_code == 409 and response.json()['error']['code'] == 'WORKSPACE_ARCHIVED'


def test_parallel_homonyms_publish_once_after_upload_interruption(environment, owner_engine, monkeypatch):
    _, member, _, conv = setup(environment)
    ws = space(member, '正式交付')
    revision = ok(move(member, conv, ws, 0))['workspace_revision']
    second = ok(member.post('/api/v1/conversations', json={'project_workspace_id': ws, 'chat_mode': 'plan'}))
    convs = [(conv, revision), (second['id'], second['workspace_revision'])]
    pending = []
    for index, (conversation, rev) in enumerate(convs):
        launch(member, conversation, rev, content=f'同名报告\n第{index}份结果', selection={'kind': 'tool', 'key': 'save_markdown'})
        job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
        snap = runs.snapshot(job)
        from app.modules.agents.turn_capabilities import direct_action
        runs.apply_action(job, direct_action(snap))
        current = get(member, job['run_id'])
        if current['status'] == 'waiting_tool':
            respond(member, current, 'allow_run')
            job = task_worker.claim(owner_engine, org_id=job['org_id'])
        snap = runs.snapshot(job)
        runs.start_action(job)
        pending.append((job, snap, snap['pending']))
    first_job, first_snap, first_action = pending[0]
    from app.modules.agents import document_workspace
    original = document_workspace.operation
    calls = []

    def interrupt_before_publication(*args):
        calls.append(True)
        if len(calls) == 3:
            raise RuntimeError('模拟对象写入完成后进程中断')
        return original(*args)

    with monkeypatch.context() as patch:
        patch.setattr(document_workspace, 'operation', interrupt_before_publication)
        with pytest.raises(ModelCallError) as stopped:
            asyncio.run(loop_tools.execute(first_job, first_snap, first_action))
        assert stopped.value.details['stage'] == 'artifact_publish'
    with Session(owner_engine) as db:
        assert db.get(FileAsset, first_action['id']) is None
    runs.finish_error(first_job, stopped.value.code, stopped.value.details)
    new_workspace = space(member, '会话的新项目')
    ok(move(member, conv, new_workspace, revision))
    ok(member.post(f'/api/v1/task-runs/{first_job["run_id"]}/retry'))
    recovered = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    assert recovered['run_id'] == first_job['run_id'] and recovered['lease_token'] != first_job['lease_token']
    recovered_snapshot = runs.snapshot(recovered)
    assert recovered_snapshot['pending']['id'] == first_action['id']
    runs.start_action(recovered)
    pending[0] = recovered, recovered_snapshot, recovered_snapshot['pending']

    def complete(item):
        job, snap, action = item
        result = asyncio.run(loop_tools.execute(job, snap, action))
        runs.finish_action(job, action['id'], result)
        return result['file']['id']

    with ThreadPoolExecutor(max_workers=2) as pool:
        files = set(pool.map(complete, pending))
    url = f'/api/v1/workspaces/{ws}/entries'
    artifacts = ok(member.get(url, params={'artifacts': 'true'}))['items']
    assert not ok(member.get(f'/api/v1/workspaces/{new_workspace}/entries', params={'artifacts': 'true'}))['items']
    assert {entry['file_id'] for entry in artifacts} == files
    assert len({entry['name'] for entry in artifacts}) == 2
    assert {entry['source_conversation_id'] for entry in artifacts} == {x[0] for x in convs}
    assert {entry['source_message_id'] for entry in artifacts} == {str(x[0]['run_id']) for x in pending}
    for job, _, _ in pending:
        current = get(member, job['run_id'])
        assert current['status'] == 'completed' and len(current['state']['final_file_ids']) == 1
    removed = artifacts[0]
    ok(member.delete(f'{url}/{removed["id"]}'))
    with SessionFactory.begin() as db:
        set_memory_scope(db, first_job['org_id'], first_job['owner_id'])
        run = db.get(TaskRun, UUID(removed['source_message_id']))
        runs.register_deliveries(db, run, dict(run.state), UUID(removed['file_id']))
    assert len(ok(member.get(url, params={'artifacts': 'true'}))['items']) == 1


def test_manuscript_explicit_excerpt_budget_and_authenticated_delivery(environment, owner_engine, dispatcher, monkeypatch):
    _, member, model, _ = setup(environment)
    a, b = space(member, '文稿材料'), space(member, '其他材料')
    conv = ok(member.post('/api/v1/conversations', json={'agent_key': 'manuscript', 'project_workspace_id': a}))
    local, entry = add(member, a, '数据.txt', '当前项目实测值' * 2300)
    other, _ = add(member, b, '无关.txt', '其他材料')
    url = '/api/v1/agents/manuscript/runs'
    request = body(model, conversation_id=conv['id'], expected_workspace_revision=conv['workspace_revision'])
    assert member.post(url, json={**request, 'workspace_file_ids': [other]}).status_code == 409
    # 用同一长材料检验截断，并为真实模型输入留出预算。
    from app.models.entities import ModelConfig
    with Session(owner_engine) as db, db.begin():
        db.get(ModelConfig, UUID(model['id'])).context_window_tokens = 131072
    item = ok(member.post(url, json={**request, 'workspace_file_ids': [local]}))
    from app.models.agents import AgentRun
    with Session(owner_engine) as db:
        row = db.get(AgentRun, UUID(item['run_id']))
        source = row.workspace_snapshot['sources'][0]
        assert source['file_id'] == local and source['entry_id'] == entry and source['truncated']
        assert '当前项目实测值' in row.brief['reference_text'] and len(row.brief['reference_text']) <= 12000
    provider(monkeypatch, [])
    assert asyncio.run(process_one(dispatcher))
    assert ok(member.get('/api/v1/agents/runs/' + item['run_id']))['status'] == 'completed'
    artifacts = ok(member.get(f'/api/v1/workspaces/{a}/entries', params={'artifacts': 'true'}))['items']
    assert len(artifacts) == 2 and all(i['source_message_id'] == item['run_id'] for i in artifacts)
    revision = body(model, conversation_id=conv['id'], expected_workspace_revision=conv['workspace_revision'],
                    requirements='根据上一轮结果修改文稿')
    followup = ok(member.post(url, json=revision))
    ok(member.delete(f'/api/v1/workspaces/{a}/entries/{entry}'))
    assert member.post(url, json=revision).status_code == 409
    assert asyncio.run(process_one(dispatcher))
    result = ok(member.get('/api/v1/agents/runs/' + followup['run_id']))
    assert result['status'] == 'failed' and not result['brief'] and not result['document_markdown']
    assert len(ok(member.get(f'/api/v1/workspaces/{a}/entries', params={'artifacts': 'true'}))['items']) == 2


def test_pre_migration_task_resumes_after_binding_without_collecting_its_file(environment, owner_engine, monkeypatch):
    from tests.test_autonomous_tasks import isolated_worker, work
    _, member, _, conv = setup(environment)
    ws = space(member, '以后归组的会话')
    content = '旧任务原稿\n旧检查点生成的原文。'
    item = ok(member.post(f'/api/v1/conversations/{conv}/task-runs', json={'client_request_id': str(uuid4()),
        'content': content, 'selection': {'kind': 'tool', 'key': 'save_markdown'}}))
    with Session(owner_engine) as db, db.begin():
        row = db.get(TaskRun, UUID(item['id']))
        row.request = {key: value for key, value in row.request.items() if key != 'workspace'}
    job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    runs.finish_error(job, 'TASK_TIMEOUT')
    ok(move(member, conv, ws, 0))
    ok(member.post(f'/api/v1/task-runs/{item["id"]}/retry'))
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    current = get(member, item['id'])
    if current['status'] == 'waiting_tool':
        respond(member, current, 'allow_run')
        work(owner_engine)
        current = get(member, item['id'])
    assert current['status'] == 'completed'
    file = current['state']['artifacts'][0]
    assert member.get(f'/api/v1/files/{file["id"]}/download').content.decode() == content
    assert not ok(member.get(f'/api/v1/workspaces/{ws}/entries', params={'artifacts': 'true'}))['items']


def test_pre_migration_manuscript_resumes_with_null_snapshot(environment, owner_engine, dispatcher, monkeypatch):
    from app.models.agents import AgentRun
    _, member, model, _ = setup(environment)
    ws = space(member, '现有文稿会话归组')
    conv = ok(member.post('/api/v1/conversations', json={'agent_key': 'manuscript'}))
    run = ok(member.post('/api/v1/agents/manuscript/runs', json=body(model, conversation_id=conv['id'])))
    with Session(owner_engine) as db, db.begin():
        db.get(AgentRun, UUID(run['run_id'])).workspace_snapshot = None
    path = '/api/v1/agents/runs/' + run['run_id']
    ok(member.post(path + '/cancel'))
    ok(move(member, conv['id'], ws, 0))
    ok(member.post(path + '/retry'))
    provider(monkeypatch, [])
    assert asyncio.run(process_one(dispatcher))
    detail = ok(member.get(path))
    assert detail['status'] == 'completed' and {f['format'] for f in detail['artifacts']} == {'docx', 'pdf'}
    assert not ok(member.get(f'/api/v1/workspaces/{ws}/entries', params={'artifacts': 'true'}))['items']
