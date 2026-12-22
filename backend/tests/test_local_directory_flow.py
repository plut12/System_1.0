"""真实本机连接器进程、受限 API、项目 Worker 与 Windows 临时目录的贯穿验收。"""
import asyncio
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from docx import Document
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import FileAsset
from app.models.connectors import ConnectorBinding
from app.models.tasks import TaskAction
from app.integrations.models import ModelCallError
from app.modules.agents import loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.services import task_runs as runs
from app.workers import task_worker
from app.workers.agent_worker import process_one
from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_autonomous_tasks import get, isolated_worker, respond, setup, work
from tests.test_manuscript_agent import body, dispatcher, provider
from tests.test_project_workspace_execution import launch, move, ok, plan, space


PACKAGE = Path(__file__).resolve().parents[2] / 'frontend/public/downloads/haigong-directory-connector.pyz'
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def device(state, *args):
    return [sys.executable, str(PACKAGE), '--state-dir', str(state), *map(str, args)]


def invoke(state, *args):
    subprocess.run(device(state, *args), check=True, timeout=40, capture_output=True, creationflags=FLAGS)


def wait_for(check, seconds=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(.25)
    raise AssertionError('等待设备同步超时')


def deliver(member, db, workspace, name, content):
    conv = ok(member.post('/api/v1/conversations', json={'project_workspace_id': workspace, 'chat_mode': 'plan'}))
    item = launch(member, conv['id'], conv['workspace_revision'], content=name+'\n'+content,
                  selection={'kind': 'tool', 'key': 'save_markdown'})
    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(work, db).result()
        result = get(member, item['id'])
        if result['status'] == 'waiting_tool':
            respond(member, result, 'allow_run')
            worker.submit(work, db).result()
            result = get(member, item['id'])
    assert result['status'] == 'completed', result
    entries = ok(member.get(f'/api/v1/workspaces/{workspace}/entries', params={'artifacts': True}))['items']
    return next(e for e in entries if e['source_conversation_id'] == conv['id'])


def test_browser_pair_headless_write_conflict_resume_unbind(workbench, isolated_http, environment, owner_engine, monkeypatch, tmp_path):
    page, member = workbench
    setup(environment)
    isolated_worker(monkeypatch, environment)
    project = space(member, '现场目录验收')
    base = f'/api/v1/workspaces/{project}/connector'
    root, state = tmp_path/'工况', tmp_path/'设备状态'
    root.mkdir()
    (root/'资料.txt').write_text('甲板风速', encoding='utf-8')
    trigger = page.locator('.ws-trigger')
    trigger.click()
    page.get_by_role('button', name='现场目录验收', exact=True).click()
    trigger.click()
    page.get_by_role('button', name='查看空间文件与产物').click()
    page.get_by_role('button', name='本地目录', exact=True).click()
    with page.expect_response(lambda res: res.url.endswith('/connector/pairing') and res.request.method == 'POST') as receipt:
        page.get_by_role('button', name='生成配对码').click()
    ticket = receipt.value.json()
    invoke(state, 'pair', '--server', isolated_http, '--code', ticket['pairing_code'], '--folder', root, '--device-name', '试验电脑')
    invoke(state, 'run', '--once')
    assert ok(member.get(base))['binding']['online']
    assert str(tmp_path) not in member.get(base).text
    page.get_by_role('button', name='引用本机文件 资料.txt').wait_for(timeout=15000)
    page.context.browser.close()
    # No browser remains open. The delivery is committed before the offline device receives it.
    with Session(owner_engine) as db, db.begin():
        db.get(ConnectorBinding, UUID(ticket['binding_id'])).last_seen_at = datetime.now(UTC) - timedelta(seconds=61)
    entry = deliver(member, owner_engine, project, '实测报告', '位移 29 mm')
    offline = ok(member.get(base))['binding']
    assert not offline['online'] and offline['pending_writes'] == 1
    output = root / entry['relative_path']
    assert not output.exists()
    expected = member.get('/api/v1/files/'+entry['file_id']+'/download').content
    process = subprocess.Popen(device(state, 'run'), creationflags=FLAGS)
    try:
        wait_for(lambda: output.exists() and ok(member.get(base))['binding']['pending_writes'] == 0)
    finally:
        invoke(state, 'stop')
        process.wait(timeout=20)
    assert output.read_bytes() == expected
    synced = ok(member.get(base))['binding']
    assert synced['online'] and synced['last_sync_at']
    entry2 = deliver(member, owner_engine, project, '复核报告', '交付版')
    changed = root / entry2['relative_path']
    changed.write_text('人在离线期间补写的记录', encoding='utf-8')
    invoke(state, 'run', '--once')
    jobs = ok(member.get(base+'/writes'))['items']
    conflict = next(row for row in jobs if row['entry_id'] == entry2['id'])
    assert conflict['status'] == 'conflict'
    other = root / conflict['actual_path']
    assert other != changed and other.read_bytes() == member.get('/api/v1/files/'+entry2['file_id']+'/download').content
    assert changed.read_text(encoding='utf-8') == '人在离线期间补写的记录'
    invoke(state, 'run', '--once')
    assert len(list(root.glob('*.md'))) == 3
    pending = deliver(member, owner_engine, project, '撤销后不写回', '未同步版本')
    ok(member.delete(base, params={'binding_id': ticket['binding_id']}))
    invoke(state, 'run', '--once')
    assert ok(member.get(base))['binding'] is None
    assert not (root / pending['relative_path']).exists()
    assert not ok(member.get(base+'/files'))['items']


def test_worker_selects_one_local_version_and_keeps_real_file_identity(isolated_http, environment, owner_engine, tmp_path):
    _, member, _, conv = setup(environment)
    ws = space(member, '按需读取')
    url = f'/api/v1/workspaces/{ws}/connector'
    revision = ok(move(member, conv, ws, 0))['workspace_revision']
    ticket = ok(member.post(url+'/pairing'))
    root, state = tmp_path/'设计', tmp_path/'状态'
    root.mkdir()
    first = '设计载荷 35 kN'.encode()
    (root/'载荷.txt').write_bytes(first)
    (root/'未选.txt').write_text('另一份资料', encoding='utf-8')
    invoke(state, 'pair', '--server', isolated_http, '--code', ticket['pairing_code'], '--folder', root)
    invoke(state, 'run', '--once')
    catalog = ok(member.get(url+'/files'))['items']
    assert len(catalog) == 2 and all(n['file_id'] is None for n in catalog)
    other = environment.client('one_admin')
    assert other.get(url+'/files').status_code == 404
    run = launch(member, conv, revision)
    job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    job = plan(member, owner_engine, job)
    snapshot = runs.snapshot(job)
    node = loop_tools.list_files(snapshot, {'q':'载荷'})['local_files'][0]
    args = {k: node[k] for k in ('local_node_id','sha256')}
    runs.apply_action(job, LoopAction(action='tool', name='read_file', summary='核对本地设计载荷', arguments=args))
    if get(member, run['id'])['status'] == 'waiting_tool':
        respond(member, get(member, run['id']), 'allow_run')
        job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    asyncio.run(task_worker.execute(job, yield_at=0))
    assert get(member, run['id'])['status'] == 'queued'
    invoke(state, 'run', '--once')
    job = wait_for(lambda: task_worker.claim(owner_engine, org_id=environment.org_ids[0]))
    asyncio.run(task_worker.execute(job, yield_at=0))
    with Session(owner_engine) as db:
        read = db.scalars(select(TaskAction).where(TaskAction.run_id == UUID(run['id']),
                          TaskAction.name == 'read_file', TaskAction.status == 'completed')).one()
        result = read.result
    assert '35 kN' in result['content'] and result['sha256'] == sha256(first).hexdigest()
    files = ok(member.get(url+'/files'))['items']
    selected = next(n for n in files if n['id'] == node['local_node_id'])
    assert selected['file_id'] == result['file_id'] and selected['entry_id'] == result['entry_id']
    assert next(n for n in files if n['relative_path'] == '未选.txt')['file_id'] is None
    with Session(owner_engine) as db:
        assert db.get(FileAsset, UUID(result['file_id'])).sha256 == node['sha256']
    assert member.get('/api/v1/files/'+result['file_id']+'/download').content == first
    (root/'载荷.txt').write_text('修订为 42 kN', encoding='utf-8')
    invoke(state,'run','--once')
    assert member.post(url+'/files/'+selected['id']+'/read', json={'sha256':node['sha256']}).status_code == 409
    new = next(n for n in ok(member.get(url+'/files'))['items'] if n['id']==selected['id'])
    assert new['sha256'] != selected['sha256']
    ok(member.post(url+'/files/'+new['id']+'/read', json={'sha256':new['sha256']}))
    invoke(state,'run','--once')
    current = ok(member.post(url+'/files/'+new['id']+'/read', json={'sha256':new['sha256']}))
    assert current['file_id'] != selected['file_id'] and current['status']=='synced'
    assert member.get('/api/v1/files/'+result['file_id']+'/download').content == first
    # The old run may finish using its verified input after a later version arrives.
    # A fresh lookup of that superseded entry is disallowed.
    job = task_worker.claim(owner_engine, org_id=environment.org_ids[0])
    snapshot = runs.snapshot(job)
    assert snapshot['state']['_workspace_reads'][0]['sha256'] == node['sha256']
    with pytest.raises(ModelCallError):
        loop_tools.read_file(snapshot, {'file_id':selected['file_id']})
    (root/'载荷.txt').unlink()
    invoke(state,'run','--once')
    with pytest.raises(ModelCallError):
        runs.snapshot(job)
    ok(member.post('/api/v1/task-runs/'+run['id']+'/cancel'))


@pytest.mark.parametrize('edit_offline', [False, True], ids=['update-original', 'preserve-local-edit'])
def test_manuscript_writeback_targets_its_selected_subdirectory(isolated_http, environment, owner_engine, dispatcher, monkeypatch, tmp_path, edit_offline):
    _, member, model, _ = setup(environment)
    ws = space(member, '子目录文稿')
    conv = ok(member.post('/api/v1/conversations', json={'agent_key': 'manuscript', 'project_workspace_id': ws}))
    url = f'/api/v1/workspaces/{ws}/connector'
    ticket = ok(member.post(url+'/pairing'))
    root, state = tmp_path/'现场', tmp_path/'设备'
    folder = root/'设计说明'
    folder.mkdir(parents=True)
    target = folder/'阶段报告.docx'
    original = Document()
    original.add_paragraph('设计状态 A。')
    original.save(target)
    invoke(state, 'pair', '--server', isolated_http, '--code', ticket['pairing_code'], '--folder', root)
    invoke(state, 'run', '--once')
    node = ok(member.get(url+'/files'))['items'][0]
    read = url+'/files/'+node['id']+'/read'
    ok(member.post(read, json={'sha256': node['sha256']}))
    invoke(state, 'run', '--once')
    material = ok(member.post(read, json={'sha256': node['sha256']}))
    run = ok(member.post('/api/v1/agents/manuscript/runs', json=body(model, title='阶段报告',
             conversation_id=conv['id'], workspace_file_ids=[material['file_id']],
             expected_workspace_revision=conv['workspace_revision'])))
    provider(monkeypatch, [])
    assert asyncio.run(process_one(dispatcher))
    assert ok(member.get('/api/v1/agents/runs/'+run['run_id']))['status'] == 'completed'
    jobs = ok(member.get(url+'/writes'))['items']
    delivery = next(j for j in jobs if j['relative_path'].endswith('.docx'))
    assert delivery['relative_path'] == '设计说明/阶段报告.docx'
    expected = member.get('/api/v1/files/'+delivery['file_id']+'/download').content
    assert sha256(expected).hexdigest() != node['sha256']
    if edit_offline:
        original.add_paragraph('用户在离线时补充状态 B。')
        original.save(target)
        local_bytes = target.read_bytes()
    invoke(state, 'run', '--once')
    written = next(j for j in ok(member.get(url+'/writes'))['items'] if j['id'] == delivery['id'])
    assert (root / written['actual_path']).read_bytes() == expected
    if edit_offline:
        assert written['status'] == 'conflict' and written['actual_path'] != delivery['relative_path']
        assert target.read_bytes() == local_bytes
    else:
        assert written['status'] == 'synced' and target.read_bytes() == expected
