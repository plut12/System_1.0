# 验证文稿 Agent 的运行与事件重放、导出文件、成员隔离和失败恢复。
import asyncio
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from docx import Document
from pypdf import PdfReader
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.integrations.document_export import render
from app.integrations.models import ModelCallError
from app.models.agents import AgentArtifact, AgentEvent, AgentJob, AgentRun
from app.models.entities import AuditLog, FileAsset, Membership
from app.modules.agents.manuscript.contracts import Manuscript
from app.services import agent_runs as runs
from app.workers.agent_worker import claim, process_one
from tests.test_chat_runs import configured, mocked
from tests.test_model_stream import ByteStream

SAMPLE = {'title': '海工项目阶段总结', 'introduction': '本稿说明当前工作与后续安排，供项目负责人复核。', 'sections': [
    {'heading': '当前进展', 'blocks': [{'type': 'paragraph', 'text': '已完成基础平台建设。关键数据尚需核实。'},
        {'type': 'list', 'items': ['整理原始资料', '核对阶段结果']}]},
    {'heading': '后续计划', 'blocks': [{'type': 'table', 'columns': ['事项', '安排'], 'rows': [['资料整理', '本周完成'], ['需求复核', '下周开展']]}]}]}


# 建立受限任务调度连接，用于验证领取权限而非读取私有业务正文。
@pytest.fixture
def dispatcher():
    engine = create_engine(get_settings().agent_worker_database_url, hide_parameters=True)
    yield engine
    engine.dispose()


# 构造当前测试模块的标准请求输入，各用例只覆盖相关差异字段。
def body(model, **extra):
    return {'client_request_id': str(uuid4()), 'model_config_id': model['id'], 'title': SAMPLE['title'],
        'requirements': '总结实际进展并说明下一步安排，不编造数据。', 'reference_text': '已完成基础平台建设。', **extra}


# 经真实业务接口提交本场景运行，保留请求幂等和归属检查。
def create(member, model, **extra):
    response = member.post('/api/v1/agents/manuscript/runs', json=body(model, **extra))
    assert response.status_code == 201, response.text
    return response.json()


# 提供可控模型协议结果以检查请求内容、流完成和持久状态。
def provider(monkeypatch, bodies, *, invalid_review=False, truncated=False):
    # 返回本场景的受控 HTTP 响应并捕获真实请求，避免用远程模型质量影响回归。
    def handler(request):
        data = json.loads(request.content); bodies.append(data)
        instruction = data['messages'][0]['content']
        value = {'sections': ['当前进展', '后续计划']} if '规划完整' in instruction else SAMPLE if '起草完整' in instruction else {'notes': ['关键数据尚需核实。'], 'document': SAMPLE}
        output = 'not-json' if invalid_review and '核对原始' in instruction else json.dumps(value, ensure_ascii=False)
        if request.url.path.endswith('/api/chat'):
            raw = json.dumps({'message': {'content': output}, 'done': True, 'done_reason': 'length' if truncated else 'stop'}, ensure_ascii=False).encode() + b'\n'
        else:
            raw = ('data: ' + json.dumps({'choices': [{'delta': {'content': output}, 'finish_reason': 'length' if truncated else 'stop'}]}, ensure_ascii=False) + '\n\ndata: [DONE]\n\n').encode()
        return httpx.Response(200, stream=ByteStream([raw[i:i+23] for i in range(0, len(raw), 23)]))
    mocked(monkeypatch, handler)


# 验证真实文稿阶段、DOCX/PDF 文件发布和持久事件重放可贯通。
@pytest.mark.parametrize('protocol', ['ollama', 'api'])
def test_agent_real_pipeline_files_and_replay(environment, owner_engine, dispatcher, monkeypatch, protocol):
    admin, member, model, _ = configured(environment, protocol)
    monkeypatch.setattr(get_settings(), 'ollama_num_ctx', 16384)
    saved = admin.patch('/api/v1/model-configs/' + model['id'], json={**model, 'context_window_tokens': 65536})
    assert saved.status_code == 200, saved.text
    bodies = []; provider(monkeypatch, bodies)
    options = member.get('/api/v1/agents/manuscript/options').json()
    assert options['export_ready'] and options['can_create'] and len(options['models']) == 1
    item = create(member, model)
    assert item['status'] == 'queued'
    assert asyncio.run(process_one(dispatcher))
    result = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert result['status'] == 'completed', result
    assert len(bodies) == 3
    if protocol == 'ollama':
        assert all(body['options']['num_ctx'] == 65536 for body in bodies)
    assert '当前进展' in bodies[1]['messages'][1]['content']
    assert '关键数据尚需核实' in bodies[2]['messages'][1]['content']
    assert all(s['status'] == 'completed' for s in result['steps'])
    assert {a['format'] for a in result['artifacts']} == {'docx', 'pdf'}
    for artifact in result['artifacts']:
        response = member.get('/api/v1/files/' + artifact['file_id'] + '/download')
        assert response.status_code == 200
        assert hashlib.sha256(response.content).hexdigest() == artifact['sha256']
        if artifact['format'] == 'docx':
            document = Document(io.BytesIO(response.content))
            assert document.paragraphs[0].style.name == 'Title'
            assert document.paragraphs[0].text == SAMPLE['title']
            assert document.tables[0].cell(1, 0).text == '资料整理'
        else:
            assert response.content.startswith(b'%PDF-')
            assert '关键数据尚需核实' in ''.join(p.extract_text() for p in PdfReader(io.BytesIO(response.content)).pages)
    response = member.get('/api/v1/agents/runs/' + item['run_id'] + '/events')
    values = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    numbers = [v['sequence'] for v in values]
    assert numbers == sorted(set(numbers)) and values[-1]['type'] == 'completed'
    replay = member.get(f'/api/v1/agents/runs/{item["run_id"]}/events?after_sequence={numbers[-2]}')
    assert sum(line.startswith('data: ') for line in replay.text.splitlines()) == 1
    assert admin.get('/api/v1/agents/runs/' + item['run_id']).status_code == 404
    with Session(owner_engine) as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.org_id == environment.org_ids[0], AuditLog.action.like('agent.%'))).all()
        assert '已完成基础平台建设' not in json.dumps([r.details for r in logs], ensure_ascii=False)


# 验证Agent 请求幂等、成员私有和同成员单活动任务限制生效。
def test_agent_idempotency_owner_isolation_and_one_active(environment):
    _, member, model, _ = configured(environment)
    auditor, other, other_org = environment.client('one_auditor'), environment.client('one_admin'), environment.client('two_admin')
    data = body(model)
    response = member.post('/api/v1/agents/manuscript/runs', json=data); assert response.status_code == 201
    ident = response.json()['run_id']
    assert member.post('/api/v1/agents/manuscript/runs', json=data).json()['run_id'] == ident
    assert member.post('/api/v1/agents/manuscript/runs', json={**data, 'requirements': '其他内容'}).status_code == 409
    assert member.post('/api/v1/agents/manuscript/runs', json=body(model)).status_code == 409
    for client in (other, other_org):
        assert client.get('/api/v1/agents/runs/' + ident).status_code == 404
        assert client.get('/api/v1/agents/runs/' + ident + '/events').status_code == 404
        assert client.post('/api/v1/agents/runs/' + ident + '/cancel').status_code == 404
        assert client.post('/api/v1/agents/runs/' + ident + '/retry').status_code == 404
    assert auditor.post('/api/v1/agents/manuscript/runs', json=body(model)).status_code == 403
    assert member.post('/api/v1/agents/manuscript/runs', json=body(model, owner_id=str(uuid4()))).status_code == 422
    assert member.post('/api/v1/agents/runs/' + ident + '/cancel').json()['status'] == 'cancelled'


# 验证无效阶段输出不会破坏前序检查点，重试仅继续未完成步骤。
def test_agent_invalid_output_resume_only_unfinished_step(environment, dispatcher, monkeypatch):
    _, member, model, _ = configured(environment)
    calls = []; provider(monkeypatch, calls, invalid_review=True)
    item = create(member, model)
    asyncio.run(process_one(dispatcher))
    result = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert result['status'] == 'failed' and result['error_code'] == 'AGENT_INVALID_OUTPUT'
    assert result['document_markdown'] and result['artifacts'] == [] and len(calls) == 4
    review = next(step for step in result['steps'] if step['name'] == 'reviewing')
    assert len([entry for entry in review['details']['history'] if entry['phase'] == 'repair_started']) == 1
    assert review['details']['failure']['issues'][0]['code'] == 'json_object_invalid'
    calls.clear(); provider(monkeypatch, calls)
    assert member.post('/api/v1/agents/runs/' + item['run_id'] + '/retry').status_code == 200
    asyncio.run(process_one(dispatcher))
    assert member.get('/api/v1/agents/runs/' + item['run_id']).json()['status'] == 'completed'
    assert len(calls) == 1 and '核对原始' in calls[0]['messages'][0]['content']


# 验证取消持久任务后，Worker 关闭正在生成的上游连接。
def test_agent_cancel_closes_upstream(environment, dispatcher, monkeypatch):
    _, member, model, _ = configured(environment)
    stream = ByteStream([b'{}\n'], delay=20)
    # 将受控字节流交给实际模型适配器，覆盖结构化文稿生成路径。
    connected = asyncio.Event()
    # 等实际打开上游连接再取消，避免把排队前取消误判为连接未关闭。
    def connected_response(request):
        connected.set()
        return httpx.Response(200, stream=stream)
    mocked(monkeypatch, connected_response)
    item = create(member, model)
    # 等受控生成真正开始后发出取消，保证覆盖运行中而非仅排队取消路径。 覆盖约束：取消持久任务后，Worker 关闭正在生成的上游连接。
    async def cancel_after_start():
        task = asyncio.create_task(process_one(dispatcher))
        await asyncio.wait_for(connected.wait(), timeout=10)
        response = await asyncio.to_thread(member.post, '/api/v1/agents/runs/' + item['run_id'] + '/cancel')
        assert response.status_code == 200
        await asyncio.wait_for(task, timeout=5)
    asyncio.run(cancel_after_start())
    result = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert result['status'] == 'cancelled' and not result['artifacts'] and stream.closed


# 过期运行先收尾并等待显式恢复；保留检查点，旧租约不能继续写回。
def test_agent_expired_lease_requires_review_then_explicit_checkpoint_retry(environment, owner_engine, dispatcher, monkeypatch):
    _, member, model, _ = configured(environment)
    item = create(member, model); job = claim(dispatcher)
    runs.start_step(job, 'planning'); runs.checkpoint(job, 'planning', {'sections': ['当前进展', '后续计划']}, {})
    with Session(owner_engine) as db, db.begin():
        row = db.get(AgentJob, job['id']); row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(ModelCallError) as expired:
        runs.checkpoint(job, 'planning', {'sections': ['过期内容']}, {})
    assert expired.value.code == 'AGENT_LEASE_LOST'
    newer = claim(dispatcher)
    assert newer['recovering'] and newer['lease_token'] != job['lease_token']
    with pytest.raises(ModelCallError):
        runs.checkpoint(job, 'planning', {'sections': ['旧内容']}, {})
    with Session(owner_engine) as db, db.begin():
        db.get(AgentJob, job['id']).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    calls = []; provider(monkeypatch, calls)
    asyncio.run(process_one(dispatcher))
    stopped = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert stopped['status'] == 'failed' and stopped['error_code'] == 'EXECUTION_RECOVERY_REQUIRED'
    assert not calls and stopped['outline']['sections'] == ['当前进展', '后续计划']
    assert member.post('/api/v1/agents/runs/' + item['run_id'] + '/retry').status_code == 200
    asyncio.run(process_one(dispatcher))
    assert member.get('/api/v1/agents/runs/' + item['run_id']).json()['status'] == 'completed'
    assert len(calls) == 2


# 验证调度账号不能读取私有正文，缺少成员作用域时 RLS 拒绝执行数据。
def test_agent_dispatcher_cannot_read_private_text_and_rls_denies_missing_member(environment, owner_engine, dispatcher):
    _, member, model, _ = configured(environment)
    item = create(member, model)
    with dispatcher.connect() as db:
        assert db.scalar(text('select count(*) from agent_jobs')) >= 1
        with pytest.raises(DBAPIError):
            db.execute(text('select brief from agent_runs'))
    runtime = create_engine(get_settings().database_url, hide_parameters=True)
    try:
        with runtime.connect() as db:
            db.execute(text("select set_config('app.org_id',:org,true)"), {'org': str(environment.org_ids[0])})
            assert db.scalar(text('select count(*) from agent_runs')) == 0
            assert db.scalar(text('select count(*) from agent_events')) == 0
    finally:
        runtime.dispose()


# 验证Agent 各执行边界复核权限和模型版本，不沿用已撤销配置。
@pytest.mark.parametrize('change', ['disabled_member', 'changed_model'])
def test_agent_rechecks_access_and_model_version(environment, owner_engine, dispatcher, monkeypatch, change):
    admin, member, model, _ = configured(environment)
    item = create(member, model); calls = []; provider(monkeypatch, calls)
    if change == 'disabled_member':
        with Session(owner_engine) as db, db.begin():
            db.get(Membership, environment.accounts['one_member'].member_id).status = 'disabled'
    else:
        from app.models.entities import ModelConfig
        with Session(owner_engine) as db, db.begin():
            db.get(ModelConfig, UUID(model['id'])).updated_at = datetime.now(UTC)
    asyncio.run(process_one(dispatcher))
    with Session(owner_engine) as db:
        row = db.get(AgentRun, UUID(item['run_id']))
        assert row.status == 'failed'
        assert row.last_error_code == ('AGENT_ACCESS_REVOKED' if change == 'disabled_member' else 'AGENT_MODEL_CHANGED')
    assert not calls


# 验证未收到完整生成终态时不会发布不完整文稿产物。
def test_agent_incomplete_generation_not_exported(environment, dispatcher, monkeypatch):
    _, member, model, _ = configured(environment)
    provider(monkeypatch, [], truncated=True)
    item = create(member, model); asyncio.run(process_one(dispatcher))
    result = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert result['status'] == 'failed' and result['error_code'] == 'AGENT_OUTPUT_TRUNCATED' and not result['artifacts']


# 验证长表格可分页，特殊 XML 字符在 DOCX/PDF 中正确转义。
def test_document_export_long_tables_and_xml_escaping():
    from zipfile import ZipFile
    from lxml import etree
    value = json.loads(json.dumps(SAMPLE))
    value['sections'][0]['blocks'][0]['text'] = '文本 <script> & 安全字符\x01。' * 90
    value['sections'][1]['blocks'][0]['rows'] = [['事项' + str(i), '说明文本 ' * 14] for i in range(40)]
    files = render(Manuscript.model_validate(value))
    doc = Document(io.BytesIO(files['docx']))
    with ZipFile(io.BytesIO(files['docx'])) as archive:
        for name in ('word/styles.xml', 'word/stylesWithEffects.xml'):
            assert not etree.fromstring(archive.read(name)).findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pBdr')
    assert '\x01' not in ''.join(p.text for p in doc.paragraphs)
    assert '<script> & 安全字符' in ''.join(p.text for p in doc.paragraphs)
    pdf = PdfReader(io.BytesIO(files['pdf']))
    assert len(pdf.pages) >= 3 and '事项39' in ''.join(p.extract_text() for p in pdf.pages)


# 验证中文字体不可用时导出明确失败，不能发布不可读的伪成功文件。
def test_agent_font_configuration_failure_is_explicit(environment, monkeypatch):
    _, member, model, _ = configured(environment)
    monkeypatch.setattr(get_settings(), 'document_cjk_font_path', 'Z:/missing-agent-font.ttf')
    response = member.post('/api/v1/agents/manuscript/runs', json=body(model))
    assert response.status_code == 503 and response.json()['error']['code'] == 'DOCUMENT_FONT_MISSING'


# 验证第二种格式上传失败时补偿已上传对象，防止半套产物泄漏。
def test_agent_second_upload_failure_compensates_first_object(environment, dispatcher, monkeypatch, owner_engine):
    _, member, model, _ = configured(environment)
    provider(monkeypatch, [])
    item = create(member, model)
    storage = runs.object_storage(); uploaded = []
    class BrokenStorage:
        # 模拟后续产物上传失败，触发首个已上传对象的补偿清理。 覆盖约束：第二种格式上传失败时补偿已上传对象，防止半套产物泄漏。
        def put_object(self, bucket, key, content, length, **kw):
            if uploaded:
                raise RuntimeError('synthetic object store failure')
            storage.put_object(bucket, key, content, length, **kw); uploaded.append((bucket, key))
        # 记录受控对象清理调用，证明发布失败时执行了补偿而非只改元数据。 覆盖约束：第二种格式上传失败时补偿已上传对象，防止半套产物泄漏。
        def remove_object(self, bucket, key):
            storage.remove_object(bucket, key)
    # 注入失败的对象存储客户端，验证产物发布失败能留下可恢复状态。
    monkeypatch.setattr(runs, 'object_storage', lambda: BrokenStorage())
    asyncio.run(process_one(dispatcher))
    result = member.get('/api/v1/agents/runs/' + item['run_id']).json()
    assert result['status'] == 'failed' and result['error_code'] == 'AGENT_STORAGE_FAILED'
    assert not result['artifacts'] and uploaded
    with pytest.raises(Exception):
        storage.stat_object(*uploaded[0])
    with Session(owner_engine) as db:
        assert db.scalar(select(func.count()).select_from(FileAsset).where(FileAsset.org_id == environment.org_ids[0])) == 0


# 验证输入超过预算或表格契约无效时不发布文件。
def test_agent_input_budget_and_malformed_table_do_not_publish(environment):
    admin, member, model, _ = configured(environment)
    assert member.post('/api/v1/agents/manuscript/runs', json=body(model, reference_text='资料' * 6000)).status_code == 422
    assert member.post('/api/v1/agents/manuscript/runs', json=body(model, requirements='非法\x00文本')).status_code == 422
    value = json.loads(json.dumps(SAMPLE)); value['sections'][1]['blocks'][0]['rows'] = [['缺少单元格']]
    with pytest.raises(ValueError):
        Manuscript.model_validate(value)
