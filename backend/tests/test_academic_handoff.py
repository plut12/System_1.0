"""从问答引文运行学术写作，检查章节引用、文件下载和撤权后的访问限制。"""
import asyncio
import csv
import io
import json
import re
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from docx import Document
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.academic import WritingEvidence, WritingProject
from app.models.entities import FileAsset, Message
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
from tests.legacy_experts import seed_academic_experts
from app.workers.agent_worker import process_one
from tests.test_academic_writing import detail, run
from tests.test_autonomous_tasks import reply
from tests.test_chat_runs import mocked
from tests.test_evidence_handoffs import cited as cited
from tests.test_knowledge_access import share
from tests.test_rag_pipeline import setup_rag as setup_rag


# 为测试组织初始化学术模板，并选取海工写作模板。
def marine_template(client, org, engine):
    with Session(engine) as db, db.begin():
        seed_academic_experts(db, org)
    return next(t for t in client.get('/api/v1/academic/templates').json()['items'] if t['key'] == 'marine-report')


# 以所有者身份更新文档限制，模拟写作期间来源被撤回。
def revoke_document(owner, document_id):
    route = '/api/v1/rag/access/documents/' + document_id + '/restriction'
    response = owner.put(route, json={'expected_acl_version': 1, 'acl_mode': 'restricted', 'grants': []})
    assert response.status_code == 200, response.text


# 先确认预检未通过，再携带项目修订号补齐必填信息。
def complete_fields(client, path, project):
    assert not client.post(path + '/preflight').json()['ready']
    response = client.patch(path, json={'expected_revision': project['revision'], 'target_length': 1000,
        'fields': {**project['fields'], 'conditions': '仅依据所选试验记录。适用条件和时长须注明出处；试验压力缺失时注明待核实。'}})
    assert response.status_code == 200, response.text
    return response.json()


# 依次提交准备、撰写和导出命令，检查每一阶段进入预期状态。
def deliver(client, project, model, engine, *, interrupt_export=None, output_dir=None):
    path = '/api/v1/academic/projects/' + project['id']
    for cmd, state in [('prepare', 'awaiting_outline'), ('compose', 'review_required'), ('export', 'ready')]:
        job, _ = run(client, project, model, cmd)
        if cmd == 'export' and interrupt_export:
            from app.modules.academic.workflow import object_storage
            storage = object_storage()
            put = storage.put_object
            writes = []
            # 让第一次写入成功、第二次写入抛错，以检查部分发布的处理。
            def fail_second(bucket, key, *args, **kwargs):
                if writes:
                    raise OSError('synthetic storage failure')
                writes.append(key)
                return put(bucket, key, *args, **kwargs)
            with interrupt_export.context() as interrupted:
                interrupted.setattr(storage, 'put_object', fail_second)
                assert asyncio.run(process_one(engine))
            failed = detail(client, project)
            assert failed['state'] == 'failed' and not failed['exports'] and len(writes) == 1
            with Session(engine) as db:
                assert not db.scalar(select(FileAsset.id).where(FileAsset.object_key == writes[0]))
            retry = client.post('/api/v1/agents/runs/' + job['run_id'] + '/retry')
            assert retry.status_code == 200, retry.text
        assert asyncio.run(process_one(engine))
        project = detail(client, project)
        assert project['state'] == state, (cmd, project['run'].get('error_code'), project['run'].get('error_message'))
        if cmd == 'prepare':
            response = client.patch(path + '/outline', json={'expected_revision': project['revision'],
                'outline': project['outline'], 'confirmed': True})
        elif cmd == 'compose':
            response = client.post(path + '/acceptance', json={'expected_revision': project['revision'],
                'document_revision': project['document_revision']})
        else:
            break
        assert response.status_code == 200, response.text
        project = response.json()
    outputs = {}
    for item in project['exports']:
        response = client.get('/api/v1/files/' + item['file_id'] + '/download')
        assert response.status_code == 200
        if output_dir and item['format'] in ('docx', 'pdf', 'csv'):
            (output_dir / ('海工学术交接样例.' + item['format'])).write_bytes(response.content)
        raw = io.BytesIO(response.content)
        if item['format'] == 'docx':
            word = Document(raw)
            outputs['docx'] = '\n'.join([p.text for p in word.paragraphs] +
                [c.text for t in word.tables for row in t.rows for c in row.cells])
        elif item['format'] == 'pdf':
            outputs['pdf'] = '\n'.join(page.extract_text() for page in PdfReader(raw).pages)
        elif item['format'] == 'csv':
            outputs['csv'] = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
    return project, outputs


# 解析模型输入并构造阶段输出，同时核对未选材料没有进入上下文。
def model_output(request):
    payload = json.loads(json.loads(request.content)['messages'][1]['content'])
    assert '未选尾部' not in str(payload)
    if 'passages' in payload:
        return reply({'items': [{'passage_id': p['id'], 'quote': p['text'].split('。')[0] + '。',
            'finding': p['text'].split('。')[0], 'limitation': '以所选记录为限'} for p in payload['passages']], 'gaps': []})
    if 'required_sections' in payload:
        return reply({'sections': [{'id': s['id'], 'heading': s['heading'], 'purpose': '对照原文'}
                                  for s in payload['required_sections']], 'gaps': ['试验压力待核实']})
    if 'target_characters' in payload:
        evidence = payload['evidence']
        return reply({'id': payload['section']['id'], 'heading': payload['section']['heading'],
            'blocks': [{'type': 'paragraph', 'text': ''.join(e['quote'] + '[[evidence:' + e['id'] + ']]' for e in evidence) + '压力待核实。'}],
            'evidence_ids': [e['id'] for e in evidence], 'locked': False})
    if 'section' in payload:
        return reply({'summary': '已按原件核对', 'findings': []})
    return reply({'themes': ['试验条件'], 'agreements': [], 'disagreements': [], 'gaps': ['压力待核实']})


# 验证摘录移交后的项目内容与来源撤权后的访问结果。
@pytest.mark.parametrize('invalidate', ['revoke', 'new_version'])
def test_excerpt_project_and_revocation(cited, setup_rag, environment, owner_engine, monkeypatch, invalidate):
    client, owner, kb, grant, conv, citations, body = cited
    from tests.test_project_workspace_execution import space, move, ok
    workspace = space(client, '知识交接') if invalidate == 'revoke' else None
    if workspace:
        ok(move(client, conv, workspace, 0))
    template = marine_template(client, environment.org_ids[0], owner_engine)
    url = '/api/v1/conversations/' + conv + '/handoffs'
    model = {'id': client.get('/api/v1/conversations/' + conv).json()['model_config_id']}
    # 在受控回答中追加第一份文档的另一段限长引文。
    with Session(owner_engine) as db, db.begin():
        for c in citations:
            doc = db.get(KnowledgeDocument, UUID(c['document_id']))
            db.get(FileAsset, doc.file_id).name = '同名试验记录.txt'
        chunk = db.get(KnowledgeChunk, UUID(citations[0]['chunk_id']))
        extra = KnowledgeChunk(org_id=chunk.org_id, document_id=chunk.document_id, document_version=1,
            knowledge_base_id=chunk.knowledge_base_id, position=77, page=7, locator='校验附注',
            content='样件均已记录试验温度。未选尾部')
        db.add(extra); db.flush()
        c = {**citations[0], 'n': 7, 'chunk_id': str(extra.id), 'text': '样件均已记录试验温度。'}
        m = db.get(Message, UUID(body['citations'][0]['message_id']))
        rag = m.run_details['rag']
        m.run_details = {**m.run_details, 'rag': {**rag, 'citations': [*rag['citations'], c],
            'candidates': [*rag['candidates'], c]}}
        m.content += '附注[7]。'
        body['citations'].append({'message_id': str(m.id), 'chunk_id': str(extra.id)})
    body.update(target='academic', template_version_id=template['version_id'])
    share(owner, kb, [{**grant, 'profile': 'retriever_v1'}])
    assert client.post(url, json=body).status_code == 404
    share(owner, kb, [grant])
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: client.post(url, json=body), range(2)))
    assert all(r.status_code == 201 for r in replies), replies[0].text
    receipt = replies[0].json()
    if workspace:
        assert ok(client.get('/api/v1/conversations/' + receipt['conversation_id']))['project_workspace_id'] == workspace
    assert replies[1].json() == receipt
    recover = url + '/' + body['client_request_id']
    assert client.get(recover).json() == receipt
    assert client.post(url, json={**body, 'citations': body['citations'][:1]}).status_code == 409
    assert environment.client('two_admin').get(recover).status_code == 404
    path = '/api/v1/academic/projects/' + receipt['project_id']
    project = client.get(path).json()
    sources = project['sources']
    assert len({s['title'] for s in sources}) == 1 and sorted(s['selected_count'] for s in sources) == [1, 2]
    wanted = {c['chunk_id'] for c in body['citations']}
    selected = [p for s in sources for p in client.get(path + '/sources/' + s['id']).json()['passages']]
    assert {p['chunk_id'] for p in selected} == wanted and all('未选尾部' not in p['text'] for p in selected)
    with monkeypatch.context() as disabled:
        disabled.setattr(get_settings(), 'knowledge_academic_handoff_enabled', False)
        assert client.post(url, json={**body, 'client_request_id': str(uuid4())}).status_code == 409
        assert client.get(recover).json() == receipt
    project = complete_fields(client, path, project)
    citation_attempts = []
    # 构造包含一个无效引用的模型答复，供写作流程校验来源。
    def model_with_one_bad_citation(request):
        messages = json.loads(request.content)['messages']
        payload = json.loads(messages[1]['content'])
        if invalidate == 'revoke' and 'target_characters' in payload and len(citation_attempts) < 2:
            citation_attempts.append(len(messages))
            if len(citation_attempts) == 1:
                wrong = str(uuid4())
                return reply({'id': payload['section']['id'], 'heading': payload['section']['heading'],
                    'blocks': [{'type': 'paragraph', 'text': '不可用引文[[evidence:' + wrong + ']]'}],
                    'evidence_ids': [wrong], 'locked': False})
            assert 'validation_errors' in messages[-1]['content']
        return model_output(request)
    mocked(monkeypatch, model_with_one_bad_citation)
    project, outputs = deliver(client, project, model, owner_engine, interrupt_export=monkeypatch if invalidate == 'revoke' else None)
    if workspace:
        artifacts_url = f'/api/v1/workspaces/{workspace}/entries?artifacts=true'
        entries = ok(client.get(artifacts_url))['items']
        assert {e['file_id'] for e in entries} == {f['file_id'] for f in project['exports']}
        assert all(e['source_conversation_id'] == receipt['conversation_id'] and e['source_message_id'] == project['run']['run_id'] for e in entries)
    if invalidate == 'revoke':
        assert len(citation_attempts) == 2
    evidence = client.get(path + '/evidence').json()['items']
    assert {e['chunk_id'] for e in evidence} == wanted
    by_chunk = {p['chunk_id']: p for p in selected}
    for e in evidence:
        original = by_chunk[e['chunk_id']]
        assert e['quote'] in original['text'] and (e['locator'], e['page']) == (original['locator'], original['page'])
    by_id = {e['id']: e for e in evidence}
    for section in project['document']['sections']:
        cited_facts = re.findall(r'([^。]+。)\[\[evidence:([\w-]+)\]\]', section['blocks'][0]['text'])
        assert len(cited_facts) == len(wanted)
        assert all(by_id[eid]['quote'] == quote for quote, eid in cited_facts)
        assert set(section['evidence_ids']) == set(by_id)
    assert {r['切片ID'] for r in outputs['csv']} == wanted
    for fmt in ('docx', 'pdf'):
        compact = ''.join(outputs[fmt].split())
        assert all(c in compact for c in [*wanted, 'v1', '校验附注', '12小时', '36小时'])
        main, refs = compact.rsplit('参考文献与证据范围', 1)
        for e in evidence:
            num = re.search(re.escape(e['quote']) + r'\[(\d+)\]', main).group(1)
            entry = refs.split('[' + num + ']', 1)[1].split('[', 1)[0]
            csv_row = next(row for row in outputs['csv'] if row['证据ID'] == e['id'])
            assert csv_row['正文引用编号'] == num and csv_row['切片ID'] == e['chunk_id']
            assert e['chunk_id'] in entry and e['locator'].replace(' ', '') in entry
            assert csv_row['知识文档ID'] == e['knowledge_document_id'] and csv_row['文档版本'] == str(e['document_version'])
            if e['page']:
                assert csv_row['页码'] == str(e['page']) and f"第{e['page']}页" in entry
    if invalidate == 'revoke':
        revoke_document(owner, citations[0]['document_id'])
        assert client.get('/api/v1/rag/documents/' + citations[1]['document_id'] + '/chunks').status_code == 200
    else:
        with Session(owner_engine) as db, db.begin():
            doc = db.get(KnowledgeDocument, UUID(citations[0]['document_id']))
            doc.version += 1
            doc.active_version = doc.version
    for resource in [path, recover, path + '/evidence', path + '/versions/' + str(project['document_revision']),
                     path + '/sources/' + sources[0]['id'], '/api/v1/agents/runs/' + project['run']['run_id'],
                     '/api/v1/agents/runs/' + project['run']['run_id'] + '/events']:
        assert client.get(resource).status_code == 404, resource
    if workspace:
        assert not ok(client.get(artifacts_url))['items']
    for f in project['exports']:
        for action in ('preview', 'download'):
            assert client.get('/api/v1/files/' + f['file_id'] + '/' + action).status_code == 404
    history = client.get('/api/v1/conversations/' + receipt['conversation_id'] + '/messages').json()['items']
    assert all(m['run'].get('knowledge_unavailable') for m in history if m['role'] == 'assistant')

    # 独立的问答轮次仍可使用已授权的替代来源创建新项目。
    from app.workers import rag_worker
    from tests.test_chat_runs import ask, events
    from tests.test_rag_pipeline import submit
    fresh_kb = client.post('/api/v1/rag/knowledge-bases', json={'name': '替换试验资料',
        'embedding_model_id': kb['embedding_model_id']}).json()
    file = client.post('/api/v1/files', files={'file': ('替换记录.txt', '替换样件试验8小时。'.encode(), 'text/plain')}).json()
    submit(client, fresh_kb, file)
    assert asyncio.run(rag_worker.process_one(setup_rag[-1], environment.org_ids[0]))
    source = client.post('/api/v1/conversations', json={'model_config_id': model['id'],
        'knowledge_base_ids': [fresh_kb['id']]}).json()['id']
    mocked(monkeypatch, lambda request: reply('替换样件试验8小时[1]。'))
    answer = events(ask(client, source, '替换样件试验时长？'))[-1]['message']
    selected = answer['run']['rag']['citations'][0]
    replacement = client.post(f'/api/v1/conversations/{source}/handoffs', json={**body,
        'client_request_id': str(uuid4()), 'citations': [{'message_id': answer['id'], 'chunk_id': selected['chunk_id']}]})
    assert replacement.status_code == 201, replacement.text
    fresh = client.get('/api/v1/academic/projects/' + replacement.json()['project_id']).json()
    assert [s['knowledge_document_id'] for s in fresh['sources']] == [selected['document_id']]
    assert fresh['id'] != receipt['project_id'] and client.get(path).status_code == 404


# 验证来源失效后学术任务停止使用旧材料。
@pytest.mark.parametrize('during', [False, True])
@pytest.mark.parametrize('invalidate', ['revoke', 'new_version'])
def test_invalidated_source_stops_academic_work(cited, owner_engine, environment, monkeypatch, during, invalidate):
    client, owner, _, _, conv, citations, body = cited
    template = marine_template(client, environment.org_ids[0], owner_engine)
    url = f'/api/v1/conversations/{conv}/handoffs'
    body.update(target='academic', template_version_id=template['version_id'])
    receipt = client.post(url, json=body).json()
    path = '/api/v1/academic/projects/' + receipt['project_id']
    project = complete_fields(client, path, client.get(path).json())
    run(client, project, {'id': client.get('/api/v1/conversations/' + conv).json()['model_config_id']}, 'prepare')
    # 按测试参数撤销文档权限或修改原始记录，使已选证据失效。
    def change():
        if invalidate == 'revoke':
            revoke_document(owner, citations[0]['document_id'])
            return
        with Session(owner_engine) as db, db.begin():
            doc = db.get(KnowledgeDocument, UUID(citations[0]['document_id']))
            doc.version += 1; doc.active_version = doc.version
    if during:
        # 在模型返回前改变来源状态，再生成答复以触发发布前复核。
        def handler(request):
            change()
            return model_output(request)
        mocked(monkeypatch, handler)
    else:
        change()
    assert asyncio.run(process_one(owner_engine))
    assert client.get(path).status_code == 404 and client.post(url, json=body).status_code == 404
    with Session(owner_engine) as db:
        project = db.get(WritingProject, UUID(receipt['project_id']))
        assert project.state == 'failed' and not project.document_revision and not project.outline


# 验证学术资料批量提交时对不可读附件的处理。
def test_academic_batch_and_unreadable_file(environment, owner_engine, monkeypatch):
    from tests.test_academic_writing import setup
    from tests.test_workbuddy_attachments import pdf_bytes, upload
    _, client, model, project, _ = setup(environment, owner_engine, protocol='api', template='marine-report')
    path = '/api/v1/academic/projects/' + project['id']
    first = upload(client, '同名.pdf', pdf_bytes())
    broken = upload(client, '同名.pdf', b'broken PDF')
    batch = {'attachment_ids': [first['id'], broken['id']], 'expected_revision': project['revision']}
    assert client.post(path + '/attachments', json={**batch, 'attachment_ids': [first['id'], str(uuid4())]}).status_code == 404
    assert not detail(client, project)['sources']
    added = client.post(path + '/attachments', json=batch)
    assert added.status_code == 200, added.text
    project = added.json()
    assert {s['file_id'] for s in project['sources']} == {first['id'], broken['id']} and not project['run']
    assert client.post(path + '/attachments', json=batch).status_code == 409
    replay = client.post(path + '/attachments', json={**batch, 'expected_revision': project['revision']})
    assert replay.json()['revision'] == project['revision']
    text = '依据原件说明试验适用条件'
    job, _ = run(client, project, model, 'prepare', message=text)
    assert asyncio.run(process_one(owner_engine))
    failed = client.get('/api/v1/agents/runs/' + job['run_id']).json()
    assert failed['error_code'] == 'ACADEMIC_ATTACHMENT_PARSE_FAILED' and '同名.pdf' in failed['error_message']
    project = detail(client, project)
    item = next(s for s in project['sources'] if s['file_id'] == broken['id'])
    files = failed['steps'][0]['details']['failure']['unreadable_files']
    assert [f['source_id'] for f in files] == [item['id']]
    history = client.get('/api/v1/conversations/' + project['conversation_id'] + '/messages').json()['items']
    assert history[0]['content'] == text and len(history[0]['attachments']) == 2
    keep = client.patch(path + '/sources/' + item['id'], json={'expected_revision': project['revision'],
        'included': False, 'exclusion_reason': '损坏的附件'})
    assert keep.status_code == 200
    from tests.test_academic_writing import provider
    calls = []
    provider(monkeypatch, calls)
    run(client, keep.json(), model, 'prepare', message=text)
    assert asyncio.run(process_one(owner_engine))
    assert detail(client, project)['state'] == 'awaiting_outline'
    assert any('FIRST-PAGE' in p['text'] and p['page'] == 1 for c in calls for p in c.get('passages', []))


# 验证读取存储失败时，错误能指出具体附件。
def test_storage_read_failure_identifies_the_attachment(monkeypatch):
    from types import SimpleNamespace
    from app.integrations.models import ModelCallError
    from app.modules.academic import materials, workflow

    # 模拟对象存储读取失败，让上层负责关联出错的附件。
    def missing(bucket, key):
        raise OSError(key)

    monkeypatch.setattr(materials, 'object_storage', lambda: SimpleNamespace(get_object=missing))
    source = {'id': str(uuid4()), 'title': '记录.pdf', 'object': {'bucket': 'test', 'key': 'hidden-key'}}
    with pytest.raises(ModelCallError) as failure:
        workflow.parse_materials({'sources': [source]})
    assert failure.value.code == 'ACADEMIC_ATTACHMENT_PARSE_FAILED'
    details = failure.value.details['unreadable_files']
    assert [item['source_id'] for item in details] == [source['id']]
    assert '无法读取' in details[0]['reason'] and 'hidden-key' not in str(details)


# 验证附件在解析过程中被删除后不能继续作为有效材料。
def test_academic_attachment_deleted_while_reading(environment, owner_engine, monkeypatch):
    from app.modules.academic import materials
    from tests.test_academic_writing import setup
    from tests.test_workbuddy_attachments import pdf_bytes, upload
    _, client, model, project, _ = setup(environment, owner_engine, protocol='api', template='marine-report')
    path = '/api/v1/academic/projects/' + project['id']
    attached = upload(client, '读取中的附件.pdf', pdf_bytes())
    project = client.post(path + '/attachments', json={'expected_revision': project['revision'],
        'attachment_ids': [attached['id']]}).json()
    goal = '依据指定附件核实现场条件'
    run(client, project, model, 'prepare', message=goal)
    parse = materials.parse_file
    removed = []
    # 先解析并取得段落，再删除原文件，重现读取期间的状态变化。
    def remove_after_reading(value):
        passages = parse(value)
        assert passages and client.delete('/api/v1/files/' + attached['id']).is_success
        removed.append(attached['id'])
        return passages
    monkeypatch.setattr(materials, 'parse_file', remove_after_reading)
    assert asyncio.run(process_one(owner_engine))
    project = detail(client, project)
    assert removed == [attached['id']] and project['state'] == 'failed'
    assert not project['outline'] and not project['exports'] and not project['document_revision']
    assert client.get(path + '/evidence').status_code == 404
    with Session(owner_engine) as db:
        assert not db.scalar(select(WritingEvidence.id).where(WritingEvidence.project_id == UUID(project['id'])))
    history = client.get('/api/v1/conversations/' + project['conversation_id'] + '/messages').json()['items']
    assert history[0]['content'] == goal
