"""用实际上传的附件验证导入专家的文档解析、分页读取和成员间文件隔离。"""
import io
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from app.services import task_runs as runs
from app.workers import task_worker
from tests.test_autonomous_tasks import get, isolated_worker, reply, work
from tests.test_chat_runs import configured, mocked
from tests.test_workbuddy_runtime import expert_conversation, import_archive, team_archive


# 配置模型并导入测试专家，供专家附件场景使用。
def expert(environment):
    admin, member, model, _ = configured(environment, 'api')
    package = import_archive(admin, team_archive(), 'attachment-expert')
    key = next(item['key'] for item in package['agents'] if item['source_name'] == 'lead')
    return admin, member, expert_conversation(member, model, key)


# 以成员身份按原始字节上传附件并核对创建状态。
def upload(member, name, raw):
    response = member.post('/api/v1/files', files={'file': (name, raw, 'application/octet-stream')})
    assert response.status_code == 201, response.text
    return response.json()


# 用指定请求标识、内容与附件向会话提交任务运行。
def start(member, conversation, files, request_id=None):
    return member.post(f'/api/v1/conversations/{conversation}/task-runs', json={
        'client_request_id': str(request_id or uuid4()), 'content': '阅读附件全文，按材料给出具体审阅意见',
        'attachment_ids': [file['id'] for file in files]})


# 构造当前测试成员的组织及所有者范围。
def snapshot(environment):
    account = environment.accounts['one_member']
    return {'org_id': account.org_id, 'owner_id': account.member_id}


# 生成带可识别正文的 PDF，供检查附件解析顺序和页码。
def pdf_bytes(encrypted=False):
    import pymupdf
    with pymupdf.open() as document:
        document.new_page().insert_text((60, 60), 'FIRST-PAGE: Results require evidence and a valid baseline.')
        document.new_page().insert_text((60, 60), 'SECOND-PAGE-TAIL: Major revision needs an ablation study.')
        document.set_metadata({'keywords': 'X' * 70000})
        return document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw='owner', user_pw='locked') if encrypted else document.tobytes()


# 验证专家在调用模型前读取 PDF，附件绑定同时保存到消息。
def test_pdf_attachment_is_read_before_expert_model_and_saved_in_message(environment, owner_engine, monkeypatch):
    _, member, conversation = expert(environment)
    raw = pdf_bytes()
    assert len(raw) > 65536
    file = upload(member, 'paper.pdf', raw)
    isolated_worker(monkeypatch, environment)
    parents = []
    final = '材料第二页要求补充消融实验，建议Major revision。'
    # 解析专家实际收到的上下文，核实已包含附件读取结果。
    def provider(request):
        body = json.loads(request.content)
        context = json.loads(body['messages'][1]['content'])
        if '独立交付检查员' in body['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        parents.append(context)
        assert context['request']['attachments'][0]['id'] == file['id']
        parsed = json.loads(next(item['result'] for item in context['observations'] if item.get('name') == 'read_file'))
        assert 'FIRST-PAGE' in parsed['content'] and 'SECOND-PAGE-TAIL' in parsed['content']
        assert '[第 2 页]' in parsed['content'] and parsed['next_offset'] is None
        if len(parents) == 1:
            return reply({'action': 'update_tasks', 'summary': '已按原文形成意见',
                          'tasks': [{**context['tasks'][0], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '核对意见', 'arguments': {'candidate': final}})
    mocked(monkeypatch, provider)
    created = start(member, conversation, [file])
    assert created.status_code == 201, created.text
    work(owner_engine)
    result = get(member, created.json()['id'])
    assert result['status'] == 'completed' and result['state']['final'] == final, (result['last_error_code'], result['events'][-3:])
    assert [action['name'] for action in result['actions']].count('read_file') == 1
    assert len(parents) == 2
    messages = member.get(f'/api/v1/conversations/{conversation}/messages').json()['items']
    assert messages[0]['attachments'][0]['id'] == file['id']
    with Session(owner_engine) as db:
        row = db.get(TaskRun, UUID(result['id']))
        assert row.request['attachments'][0]['sha256'] == db.get(FileAsset, UUID(file['id'])).sha256
    assert 'object_key' not in json.dumps(result) and 'bucket' not in json.dumps(result)


# 验证办公附件解析保留原文位置。
@pytest.mark.parametrize('extension', ['docx', 'xlsx', 'pptx'])
def test_office_attachment_is_parsed_with_location(environment, extension):
    member = environment.client('one_member')
    output = io.BytesIO()
    if extension == 'docx':
        from docx import Document
        document = Document()
        document.add_paragraph('OFFICE-EVIDENCE: 中文段落与实际材料。')
        document.add_table(rows=1, cols=1).cell(0, 0).text = 'TABLE-RESULT'
        document.save(output)
    elif extension == 'xlsx':
        from openpyxl import Workbook
        document = Workbook()
        document.active.append(['OFFICE-EVIDENCE', 'TABLE-RESULT'])
        document.save(output)
        document.close()
    else:
        from pptx import Presentation
        document = Presentation()
        slide = document.slides.add_slide(document.slide_layouts[1])
        slide.shapes.title.text = 'OFFICE-EVIDENCE'
        slide.placeholders[1].text = 'TABLE-RESULT'
        document.save(output)
    file = upload(member, 'material.' + extension, output.getvalue())
    result = loop_tools.read_file(snapshot(environment), {'file_id': file['id']})
    assert 'OFFICE-EVIDENCE' in result['content'] and 'TABLE-RESULT' in result['content']
    assert result['content'].startswith('[') and not result['truncated']


# 验证长文档分页阅读覆盖全部字符，并产生有效观察结果。
def test_long_document_paging_preserves_all_characters_and_valid_observation(environment):
    member = environment.client('one_member')
    file = upload(member, 'long.txt', ('LARGE-EVIDENCE ' * 7000 + 'LAST-PAGE-MARKER').encode())
    offset, chunks = 0, []
    while True:
        result = loop_tools.read_file(snapshot(environment), {'file_id': file['id'], 'offset': offset, 'max_characters': 12000})
        from app.modules.agents.loop_model import observation_context
        observation = observation_context({'name': 'read_file', 'result': json.dumps(result)})
        assert json.loads(observation['result']) == result
        assert result['offset'] == offset and len(result['content']) <= 12000
        chunks.append(result['content'])
        if result['next_offset'] is None:
            assert not result['truncated']
            break
        assert result['next_offset'] == offset + len(result['content'])
        offset = result['next_offset']
    assert len(''.join(chunks)) == result['total_characters']
    assert ''.join(chunks).endswith('LAST-PAGE-MARKER')
    with pytest.raises(ModelCallError) as caught:
        loop_tools.read_file(snapshot(environment), {'file_id': file['id'], 'offset': result['total_characters'] + 1})
    assert caught.value.code == 'TASK_FILE_RANGE'


# 验证重放同一请求必须携带相同附件，且不会重复建立关联。
def test_same_request_requires_same_attachments_and_links_are_not_duplicated(environment):
    _, member, conversation = expert(environment)
    file = upload(member, 'first.txt', b'first evidence')
    other = upload(member, 'second.txt', b'second evidence')
    ident = uuid4()
    first = start(member, conversation, [file], ident)
    assert first.status_code == 201
    again = start(member, conversation, [file], ident)
    assert again.status_code == 201 and again.json()['id'] == first.json()['id']
    different = start(member, conversation, [other], ident)
    assert different.status_code == 409 and different.json()['error']['code'] == 'TASK_REQUEST_CONFLICT'
    messages = member.get(f'/api/v1/conversations/{conversation}/messages').json()['items']
    assert len(messages) == 2 and len(messages[0]['attachments']) == 1
    duplicate = start(member, conversation, [file, file])
    assert duplicate.status_code == 422


# 验证其他所有者及其他组织的附件无法绑定或读取。
def test_foreign_owner_and_foreign_org_attachments_cannot_be_bound_or_read(environment):
    admin, member, conversation = expert(environment)
    foreign_owner = upload(admin, 'admin.txt', b'PRIVATE-ADMIN')
    foreign_org = upload(environment.client('two_member'), 'foreign.txt', b'PRIVATE-FOREIGN')
    for file in (foreign_owner, foreign_org):
        response = start(member, conversation, [file])
        assert response.status_code == 404 and response.json()['error']['code'] == 'ATTACHMENT_UNAVAILABLE'
        with pytest.raises(ModelCallError) as caught:
            loop_tools.read_file(snapshot(environment), {'file_id': file['id']})
        assert caught.value.code == 'TASK_FILE_UNAVAILABLE'


# 验证知识派生文件不能借个人任务绕过其来源限制。
def test_knowledge_derived_file_is_not_laundered_into_personal_task(environment, owner_engine):
    _, member, conversation = expert(environment)
    file = upload(member, 'controlled.txt', b'controlled source')
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(file['id'])).knowledge_dependencies = [{'knowledge_base_id': str(uuid4())}]
    response = start(member, conversation, [file])
    assert response.status_code == 404


# 验证删除附件后在下一执行边界停止。
def test_deleted_attachment_blocks_next_execution_boundary(environment, owner_engine):
    _, member, conversation = expert(environment)
    file = upload(member, 'source.txt', b'original source')
    assert start(member, conversation, [file]).status_code == 201
    job = task_worker.claim(owner_engine, org_id=environment.accounts['one_member'].org_id)
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(file['id'])).status = 'deleted'
    with pytest.raises(ModelCallError) as caught:
        runs.snapshot(job)
    assert caught.value.code == 'TASK_ATTACHMENT_UNAVAILABLE'


# 验证使用附件时重新检查读取权限及内容哈希。
def test_attachment_read_permission_and_content_hash_are_rechecked(environment, owner_engine):
    from app.integrations.storage import object_storage
    from app.modules.agents import task_files
    _, member, conversation = expert(environment)
    file = upload(member, 'source.txt', b'original source')
    created = start(member, conversation, [file]).json()
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(created['id']))
        with pytest.raises(ModelCallError) as caught:
            task_files.validate(db, run, {'chat:use', 'agents:use'})
        assert caught.value.code == 'TASK_ACCESS_REVOKED'
        stored = db.get(FileAsset, UUID(file['id']))
        object_storage().put_object(stored.bucket, stored.object_key, io.BytesIO(b'tampered source'), 15)
    with pytest.raises(ModelCallError) as caught:
        loop_tools.read_file(snapshot(environment), {'file_id': file['id']})
    assert caught.value.code == 'TASK_ATTACHMENT_UNAVAILABLE'


# 验证压缩后的附件上下文仍是有效 JSON，无法容纳时停止。
def test_attachment_context_compaction_remains_valid_json_and_stops_if_it_cannot_fit():
    from app.modules.agents.loop_model import context
    from tests.test_planning_runtime import synthetic_snapshot
    value = synthetic_snapshot()
    value['state']['protocol_version'] = 1
    value['state']['observations'] = [{'name': 'read_file', 'result': json.dumps({
        'file_id': str(uuid4()), 'name': 'X' * 250, 'content': 'EVIDENCE ' * 4000,
        'offset': 0, 'next_offset': 32000, 'total_characters': 64000})}]
    value['window'] = 8192
    # 仅剩的预留量不足以容纳输入。读取结果压缩后仍超过 1500
    # 个字符时应停止，避免反复压缩同一段内容。
    with pytest.raises(ModelCallError) as caught:
        context(value, '只按真实材料分析')
    assert caught.value.code == 'TASK_CONTEXT_TOO_LARGE'


# 验证解析失败有记录，专家可请求更换附件。
def test_parse_failure_is_recorded_and_expert_can_request_replacement(environment, owner_engine, monkeypatch):
    _, member, conversation = expert(environment)
    file = upload(member, 'locked.pdf', pdf_bytes(encrypted=True))
    isolated_worker(monkeypatch, environment)
    # 读取最后一次工具观察中的失败结果，生成请求更换附件的决策。
    def provider(request):
        context = json.loads(json.loads(request.content)['messages'][1]['content'])
        result = json.loads(context['observations'][-1]['result'])
        assert result['code'] == 'TASK_FILE_PARSE_FAILED' and '密码' in result['error']
        return reply({'action': 'ask', 'summary': '需要可读原件',
                      'questions': [{'id': 'unlock', 'text': '请提供已移除密码的PDF。'}]})
    mocked(monkeypatch, provider)
    created = start(member, conversation, [file]).json()
    work(owner_engine)
    result = get(member, created['id'])
    assert result['status'] == 'waiting_input'
    assert len(result['actions']) == 1 and result['actions'][0]['status'] == 'failed'


# 验证非法窗口参数不能突破文档读取上限。
def test_invalid_read_window_cannot_override_document_limits():
    from pydantic import ValidationError
    from app.modules.agents.loop_tools import ReadFile
    for values in ({'offset': -1}, {'max_characters': 999999}, {'offset': True}):
        with pytest.raises(ValidationError):
            ReadFile(file_id=uuid4(), **values)
