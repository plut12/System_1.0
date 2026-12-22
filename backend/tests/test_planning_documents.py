"""验证长文分节写作、分段审阅、检查点恢复以及导出后内容的完整性。"""
import asyncio
import io
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.tasks import TaskAction
from app.modules.agents import document_workspace as documents
from app.modules.agents import loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import PLAN, get, reply, respond
from tests.test_chat_runs import mocked
from tests.test_planning_runtime import approved


# 提交指定文档动作并取得其当前运行、快照和动作记录。
def stage(member, engine, job, name, arguments, *, kind='tool'):
    runs.apply_action(job, LoopAction(action=kind, name=name, summary='执行受控文档操作', arguments=arguments))
    current = get(member, job['run_id'])
    if current['status'] == 'waiting_tool':
        respond(member, current, 'allow_run')
        job = task_worker.claim(engine, org_id=job['org_id'])
    snapshot = runs.snapshot(job)
    runs.start_action(job)
    return job, snapshot, snapshot['pending']


# 从已登记的动作执行工具，并将结果交回任务流程。
def perform(member, engine, job, name, arguments, *, kind='tool'):
    job, snapshot, action = stage(member, engine, job, name, arguments, kind=kind)
    result = asyncio.run(loop_tools.execute(job, snapshot, action))
    runs.finish_action(job, action['id'], result)
    return job, action, result


# 验证长文完整导出与分段评审均保留文末及内容哈希。
@pytest.mark.parametrize('bound', [False, True])
def test_complete_long_document_export_and_chunked_review_keep_tail_and_hash(environment, owner_engine, monkeypatch, bound):
    plan = [{**PLAN[0], 'acceptance': '交付至少10000字符的完整Markdown及PDF，全部正文与结尾经过独立审查'}]
    from tests.test_project_workspace_execution import space
    workspace = space(environment.client('one_member'), '报告归档') if bound else None
    member, created, job = approved(environment, owner_engine, goal='分节形成不少于10000字符的测试技术材料，保存Markdown并导出PDF', plan=plan, workspace=workspace)
    sections = [f'## 第{index}节\n\n' + ('受控技术材料与完整字节校验。' * 190) + f'\nSECTION-END-{index}' for index in range(1, 5)]
    sections[-1] += '\nTAIL-IMMUTABLE-END-XYZ'
    writes, reviewed_parts = [], []
    # 依据模型请求中的文稿段落返回受控评审或生成结果。
    def provider(request):
        body = json.loads(request.content)
        payload = json.loads(body['messages'][1]['content'])
        if '章节撰写员' in body['messages'][0]['content']:
            writes.append(payload)
            assert 'test-secret-key' not in json.dumps(payload)
            return reply(sections[len(writes) - 1])
        assert '独立交付检查员' in body['messages'][0]['content']
        assert payload['file']['characters'] >= 10000
        assert any(item['format'] == 'pdf' and item['source_sha256'] == payload['file']['sha256'] for item in payload['published_exports'])
        reviewed_parts.append(payload['part']['content'])
        return reply({'passed': True, 'findings': [], 'next_action': '交付'})
    mocked(monkeypatch, provider)
    section_ids = []
    for index in range(1, 5):
        job, action, result = perform(member, owner_engine, job, 'write_document_section', {
            'title': f'章节{index}', 'instructions': '仅写当前部分，保留本节尾部标记，不声称已核实外部事实', 'target_characters': 2600})
        assert result['characters'] == len(sections[index - 1])
        section_ids.append(str(action['id']))
    job, action, assembled = perform(member, owner_engine, job, 'assemble_document', {
        'title': '完整分节文稿', 'section_action_ids': section_ids})
    full_id = assembled['file']['id']
    markdown = member.get(f'/api/v1/files/{full_id}/download')
    assert markdown.status_code == 200
    whole = markdown.content.decode('utf-8')
    assert len(whole) > 10000 and all(part in whole for part in sections)
    assert assembled['sha256'] == documents.digest(whole)
    with pytest.raises(ModelCallError) as bypass:
        runs.apply_action(job, LoopAction(action='reflect', summary='仅检查摘要', arguments={'candidate': '文稿全部完成'}))
    assert bypass.value.code == 'TASK_REFLECTION_ARGUMENTS'
    job, _, exported = perform(member, owner_engine, job, 'export_document', {'file_id': full_id, 'format': 'pdf'})
    pdf = member.get(f'/api/v1/files/{exported["file"]["id"]}/download')
    assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF-')
    extracted = ''.join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages)
    assert 'TAIL-IMMUTABLE-END-XYZ' in extracted
    job, snapshot, review_action = stage(member, owner_engine, job, '', {'candidate_file_id': full_id}, kind='reflect')
    reviewed = asyncio.run(loop_tools.execute(job, snapshot, review_action))
    assert reviewed['passed'] and reviewed['reviewed_file']['parts'] >= 2
    assert ''.join(reviewed_parts) == whole and reviewed_parts[-1].endswith('TAIL-IMMUTABLE-END-XYZ\n')
    assert len(reviewed['candidate']) < 500 and 'file:' not in reviewed['candidate']
    # 元数据与内容不一致时，不得复用缓存中已通过审阅的分块。
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(full_id)).sha256 = '0' * 64
    with pytest.raises(ModelCallError) as changed:
        asyncio.run(loop_tools.execute(job, snapshot, review_action))
    assert changed.value.code == 'TASK_DOCUMENT_CHANGED'
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(full_id)).sha256 = assembled['sha256']
    calls = len(reviewed_parts)
    again = asyncio.run(loop_tools.execute(job, snapshot, review_action))
    assert len(reviewed_parts) == calls and again['reviewed_file'] == reviewed['reviewed_file']
    runs.finish_action(job, review_action['id'], again)
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(full_id)).sha256 = '0' * 64
    completion = LoopAction(action='update_tasks', summary='实际文件与审查均已完成',
        changes=[{'task_id': PLAN[0]['id'], 'status': 'completed', 'evidence_action_ids': [str(action['id']), str(review_action['id'])]}])
    with pytest.raises(ModelCallError) as wrong_version:
        runs.apply_action(job, completion)
    assert wrong_version.value.code == 'TASK_DOCUMENT_CHANGED'
    assert get(member, created['id'])['status'] != 'completed'
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(full_id)).sha256 = assembled['sha256']
    runs.apply_action(job, completion)
    current = get(member, created['id'])
    assert current['status'] == 'completed' and current['state']['reviewed_file']['sha256'] == assembled['sha256']
    assert len(writes) == 4 and len(current['state']['artifacts']) == 6
    if workspace:
        official = member.get(f'/api/v1/workspaces/{workspace}/entries', params={'artifacts': 'true'}).json()['items']
        assert {entry['file_id'] for entry in official} == {full_id, exported['file']['id']} == set(current['state']['final_file_ids'])
        assert all(entry['source_message_id'] == created['id'] for entry in official)
    assert 'test-secret-key' not in json.dumps(current)


# 验证恢复已发布章节时复用文件及生成检查点。
def test_published_section_recovery_reuses_file_and_generation_checkpoint(environment, owner_engine, monkeypatch):
    member, created, job = approved(environment, owner_engine)
    calls = []
    # 记录调用并返回完整章节，供核对恢复时是否重复生成。
    def provider(request):
        calls.append(request)
        return reply('## 已生成章节\n\n' + '完整保存的段落。' * 100)
    mocked(monkeypatch, provider)
    job, snapshot, action = stage(member, owner_engine, job, 'write_document_section', {
        'title': '可恢复章节', 'instructions': '写一个可恢复的真实章节', 'target_characters': 800})
    first = asyncio.run(loop_tools.execute(job, snapshot, action))
    # 模拟产物已发布而 finish_action 尚未完成的中断。
    runs.finish_error(job, 'TASK_TIMEOUT')
    assert member.post(f'/api/v1/task-runs/{created["id"]}/retry').status_code == 200
    job = task_worker.claim(owner_engine, org_id=job['org_id'])
    snapshot = runs.snapshot(job)
    runs.start_action(job)
    second = asyncio.run(loop_tools.execute(job, snapshot, snapshot['pending']))
    runs.finish_action(job, action['id'], second)
    assert len(calls) == 1 and second['file']['id'] == first['file']['id']
    with Session(owner_engine) as db:
        assert len(list(db.scalars(select(FileAsset).where(FileAsset.id == action['id'])))) == 1


# 验证章节输出截断时不发布残缺文件。
def test_truncated_section_never_publishes_an_artifact(environment, owner_engine, monkeypatch):
    member, _, job = approved(environment, owner_engine)
    # 模拟已收到部分章节后因长度限制结束的流式响应。
    def provider(request):
        data = 'data: ' + json.dumps({'choices': [{'delta': {'content': '不完整章节'}, 'finish_reason': 'length'}]}) + '\n\ndata: [DONE]\n\n'
        import httpx
        from tests.test_model_stream import ByteStream
        return httpx.Response(200, stream=ByteStream([data.encode()]))
    mocked(monkeypatch, provider)
    job, snapshot, action = stage(member, owner_engine, job, 'write_document_section', {
        'title': '不得发布残稿', 'instructions': '完整返回本节', 'target_characters': 800})
    with pytest.raises(ModelCallError) as caught:
        asyncio.run(loop_tools.execute(job, snapshot, action))
    assert caught.value.code == 'TASK_OUTPUT_TRUNCATED'
    with Session(owner_engine) as db:
        assert db.get(FileAsset, action['id']) is None
        assert 'document_section' not in db.get(TaskAction, action['id']).result


# 验证产物读取拒绝其他运行的文件及个人上传文件。
def test_artifact_reader_rejects_other_run_and_personal_upload(environment, owner_engine):
    member, _, job = approved(environment, owner_engine)
    job, action, saved = perform(member, owner_engine, job, 'save_markdown', {'name': '本次结果', 'content': '本任务的完整正文'})
    upload = member.post('/api/v1/files', files={'file': ('个人文件.md', b'private upload', 'text/markdown')}).json()
    with Session(owner_engine) as db:
        scoped = SimpleNamespace(id=job['run_id'], org_id=job['org_id'], owner_id=job['owner_id'])
        other = SimpleNamespace(id=uuid4(), org_id=job['org_id'], owner_id=job['owner_id'])
        assert documents.artifact_metadata(db, scoped, saved['file']['id'])['sha256']
        for run, ident in [(other, action['id']), (scoped, upload['id'])]:
            with pytest.raises(ModelCallError) as caught:
                documents.artifact_metadata(db, run, ident)
            assert caught.value.code == 'TASK_DOCUMENT_UNAVAILABLE'


# 验证 Markdown 转换保留表格单元格与最后一段。
def test_markdown_adapter_keeps_table_cells_and_final_paragraph():
    text = '# 完整文稿\n\n## 核对表\n\n| 项目 | 说明 |\n| --- | --- |\n| 证据 | a\\|b |\n\n尾部原文不可丢失。'
    document = documents.markdown_document(text, '默认标题')
    blocks = [block for section in document.sections for block in section.blocks]
    table = next(block for block in blocks if block.type == 'table')
    assert table.columns == ['项目', '说明'] and table.rows == [['证据', 'a|b']]
    assert blocks[-1].text == '尾部原文不可丢失。'
