"""在内存数据库和对象存储中重现同一任务审稿前后导出两次 Word 的情况。"""
import asyncio
import io
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import JSON, Column, MetaData, Table, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.integrations import document_export
from app.integrations.models import ModelCallError
from app.models import knowledge  # noqa: F401  注册 FileAsset 关联表的映射
from app.models.entities import FileAsset
from app.models.tasks import TaskAction
from app.modules.agents import document_workspace as documents, loop_tools, workspace_scope
from app.services import execution_policy, task_runs as runs


@pytest.fixture
def task(monkeypatch):
    # 只建查询需要的两张表，保留应用的映射与查询过滤，不依赖 PostgreSQL 或文件服务。
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    schema = MetaData()
    for model in (FileAsset, TaskAction):
        Table(model.__tablename__, schema, *(Column(c.name, JSON if isinstance(c.type, JSONB) else c.type,
              primary_key=c.primary_key) for c in model.__table__.columns))
    schema.create_all(engine)
    sessions = sessionmaker(engine)
    run = SimpleNamespace(id=uuid4(), org_id=uuid4(), owner_id=uuid4(), status='running',
                          request={'workspace': {}}, state={'artifacts': [], 'observations': []})
    job = dict(run_id=run.id, owner_id=run.owner_id, org_id=run.org_id, lease_token=uuid4())
    allowed = {'files:read', 'files:write'}
    for module in (documents, loop_tools, runs):
        monkeypatch.setattr(module, 'SessionFactory', sessions)
    monkeypatch.setattr(runs, 'locked', lambda db, job: (run, None, allowed))
    monkeypatch.setattr(runs, 'event', lambda *args: None)
    monkeypatch.setattr(execution_policy, 'authorize_task', lambda *args: {'decision': 'allow'})
    monkeypatch.setattr(loop_tools, 'get_settings', lambda: SimpleNamespace(minio_bucket='memory'))
    data, delivered = {}, []

    def get_object(bucket, key):
        response = io.BytesIO(data[key])
        response.release_conn = lambda: None
        return response

    def put_object(bucket, key, content, size, **kwargs):
        data[key] = content.read()

    storage = SimpleNamespace(get_object=get_object, put_object=put_object)
    for module in (documents, loop_tools):
        monkeypatch.setattr(module, 'object_storage', lambda: storage)
    monkeypatch.setattr(workspace_scope, 'publish', lambda db, run, space, file, key: delivered.append(str(file.id)))
    word = Mock(wraps=document_export.docx_bytes)
    monkeypatch.setattr(document_export, 'docx_bytes', word)
    monkeypatch.setattr(document_export, 'pdf_bytes', lambda doc: b'%PDF-test')
    position = 0

    def start(tool, **values):
        nonlocal position
        position += 1
        action_id = uuid4()
        run.state['pending_action_id'] = str(action_id)
        arguments = dict(values, task_id=f'step-{position}', summary=f'动作 {position}')
        with sessions.begin() as db:
            db.add(TaskAction(id=action_id, org_id=run.org_id, owner_id=run.owner_id, run_id=run.id,
                              position=position, kind='tool', name=tool, arguments=arguments, status='running'))
        return {'id': action_id, 'arguments': arguments}

    def draft(content='# 核对记录\n\n仅批准一套目录。'):
        action = start('save_markdown', name='稿件.md', content=content)
        result = loop_tools.save_artifact(job, action['id'], action['arguments'])
        runs.finish_action(job, action['id'], result)
        return result['file']

    def export(source, fmt='docx', *, resume=None, finish=True):
        action = resume or start('export_document', file_id=source['id'], format=fmt)
        result = asyncio.run(documents.export_markdown(job, action))
        if finish:
            runs.finish_action(job, action['id'], result)
        return action, result

    yield SimpleNamespace(sessions=sessions, run=run, job=job, data=data, start=start, draft=draft, export=export,
                          word=word, delivered=delivered, allowed=allowed)
    engine.dispose()


def test_same_docx_before_and_after_review_reuses_first_file_and_delivery(task):
    source = task.draft()
    first, original = task.export(source)
    checked = {'file_id': source['id'], 'sha256': source['sha256']}
    task.run.state.update(reviewed=True, reviewed_file=checked)
    second, repeated = task.export(source)
    assert first['id'] != second['id'] and repeated == {**original, 'reused': True}
    assert task.word.call_count == 1 and len(task.data) == 2
    assert task.run.state['artifacts'] == [source, original['file']]
    assert task.run.state['reviewed'] and task.run.state['reviewed_file'] == checked
    with task.sessions.begin() as db:
        exports = list(documents._exports(db, task.run, source['id'], source['sha256']))
        assert [(str(file.id), fmt) for file, fmt in exports] == [(str(first['id']), 'docx')]
        assert runs.register_deliveries(db, task.run, task.run.state) == ['稿件.docx']
    assert task.run.state['final_file_ids'] == task.delivered == [source['id'], str(first['id'])]


def test_equal_content_different_source_and_format_do_not_collapse(task):
    old = task.draft()
    task.export(old)
    current = task.draft()
    assert old['sha256'] == current['sha256'] and old['id'] != current['id']
    word, _ = task.export(current)
    pdf, _ = task.export(current, 'pdf')
    assert task.word.call_count == 2 and len(task.data) == 5
    state = {'reviewed_file': {'file_id': current['id'], 'sha256': current['sha256']}}
    with task.sessions.begin() as db:
        assert runs.register_deliveries(db, task.run, state) == ['稿件.docx', '稿件.pdf']
    assert state['final_file_ids'] == [current['id'], str(word['id']), str(pdf['id'])]


def test_resume_after_storage_commit_does_not_render_again(task):
    source = task.draft()
    pending, saved = task.export(source, finish=False)
    _, restored = task.export(source, resume=pending)
    assert restored == {**saved, 'reused': True} and task.word.call_count == 1
    assert task.run.state['artifacts'] == [source, saved['file']]


def test_legacy_duplicate_files_are_listed_only_once_for_review_and_delivery(task):
    source = task.draft()
    first, original = task.export(source)
    # 模拟旧 Worker 已经落盘第二份文件，两个动作及文件都保留，仅交付首份。
    duplicate = task.start('export_document', file_id=source['id'], format='docx')
    second = loop_tools.save_artifact(task.job, duplicate['id'], {'name': '稿件'}, 'docx',
                                      markdown_text='# 核对记录\n\n仅批准一套目录。')
    runs.finish_action(task.job, duplicate['id'], {**original, **second})
    assert original['file']['id'] != second['file']['id']
    state = {'reviewed_file': {'file_id': source['id'], 'sha256': source['sha256']}}
    with task.sessions.begin() as db:
        assert [file.id for file, _ in documents._exports(db, task.run, source['id'], source['sha256'])] == [first['id']]
        assert runs.register_deliveries(db, task.run, state) == ['稿件.docx']
        assert db.get(FileAsset, duplicate['id']).status == 'ready'
    assert task.delivered == [source['id'], str(first['id'])]


def test_changed_source_digest_at_same_id_requires_new_export(task):
    source = task.draft()
    _, first = task.export(source)
    revised = '# 核对记录\n\n已修订，批准两套目录。'
    with task.sessions.begin() as db:
        file = db.get(FileAsset, UUID(source['id']))
        task.data[file.object_key] = revised.encode()
        file.sha256, file.size_bytes = documents.digest(revised), len(revised.encode())
        source = {**source, 'sha256': file.sha256, 'size_bytes': file.size_bytes}
        db.get(TaskAction, file.id).result = {'file': source}
    _, second = task.export(source)
    assert first['source_file_id'] == second['source_file_id']
    assert first['source_sha256'] != second['source_sha256'] == source['sha256']
    assert task.word.call_count == 2
    state = {'reviewed_file': {'file_id': source['id'], 'sha256': source['sha256']}}
    with task.sessions.begin() as db:
        runs.register_deliveries(db, task.run, state)
    assert task.delivered == [source['id'], second['file']['id']]


def test_reuse_rechecks_source_permissions_and_previous_output(task):
    source = task.draft()
    action, _ = task.export(source)
    task.allowed.remove('files:write')
    with pytest.raises(ModelCallError) as denied:
        task.export(source)
    assert denied.value.code == 'TASK_ACCESS_REVOKED'
    task.allowed.add('files:write')
    with task.sessions.begin() as db:
        db.get(FileAsset, action['id']).sha256 = '0' * 64
    with pytest.raises(ModelCallError) as invalid:
        task.export(source)
    assert invalid.value.code == 'TASK_DOCUMENT_CHANGED'
    with task.sessions.begin() as db:
        task.data[db.get(FileAsset, UUID(source['id'])).object_key] = b'changed'
    with pytest.raises(ModelCallError) as changed:
        task.export(source)
    assert changed.value.code == 'TASK_DOCUMENT_CHANGED' and task.word.call_count == 1
