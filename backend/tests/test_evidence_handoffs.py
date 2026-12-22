"""验证选定的问答引文经规划确认后可生成报告，并检查撤权与过期任务处理。"""
import asyncio
import io
import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import UUID, uuid4

import pytest
from docx import Document
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.entities import Conversation, FileAsset, Message, ModelConfig
from app.models.knowledge import KnowledgeDocument
from app.models.tasks import TaskRun
from app.workers import rag_worker, task_worker
from tests.test_autonomous_tasks import get, reply, respond
from tests.test_chat_runs import ask, events, mocked
from tests.test_knowledge_access import share
from tests.test_rag_pipeline import setup_rag as setup_rag, submit


# 将工作进程的领取范围限定为测试组织。
def scope_worker(monkeypatch, org_id):
    monkeypatch.setattr(task_worker, 'claim', partial(task_worker.claim, org_id=org_id))


# 准备包含真实引用的回答和来源，供后续证据移交流程共用。
@pytest.fixture
def cited(setup_rag, monkeypatch):
    env, admin, owner, kb, _, engine = setup_rag
    scope_worker(monkeypatch, env.org_ids[0])
    account = env.accounts['one_admin']
    grant = {'subject_type': 'member', 'subject_id': str(account.member_id), 'profile': 'reader_v1'}
    share(owner, kb, [grant])
    monkeypatch.setattr(get_settings(), 'rag_evidence_max_characters', 80)
    for name, fact in [('记录甲.txt', '试验甲在常温持续12小时。'), ('记录乙.txt', '试验乙在低温持续36小时。')]:
        upload = owner.post('/api/v1/files', files={'file': (name, (fact * 12 + '未选尾部').encode(), 'text/plain')})
        job = submit(owner, kb, upload.json())
        assert asyncio.run(rag_worker.process_one(engine, env.org_ids[0]))
        assert owner.get('/api/v1/rag/index-jobs/' + job['job_id']).json()['status'] == 'succeeded'
    model = admin.post('/api/v1/model-configs', json={'name': '报告测试', 'model_type': 'chat',
        'provider': 'api', 'base_url': 'http://chat.test/v1', 'model_name': 'test', 'max_tokens': 2048,
        'context_window_tokens': 32768}).json()
    conv = admin.post('/api/v1/conversations', json={'model_config_id': model['id'], 'knowledge_base_ids': [kb['id']]}).json()['id']
    mocked(monkeypatch, lambda request: reply('两份记录的时长不同[1][2]。'))
    answer = events(ask(admin, conv, '比较试验甲和试验乙的时长。'))[-1]['message']
    citations = answer['run']['rag']['citations']
    assert len({c['document_id'] for c in citations}) == 2
    body = {'target': 'plan', 'content': '比较两份试验记录的时长，标出未知的压力条件。',
        'client_request_id': str(uuid4()), 'citations': [
            {'message_id': answer['id'], 'chunk_id': c['chunk_id']} for c in citations]}
    return admin, owner, kb, grant, conv, citations, body


# 验证移交证据可生成报告，来源撤权后相应访问失效。
@pytest.mark.parametrize('fmt', ['docx', 'pdf'])
def test_report_and_revocation(cited, environment, owner_engine, monkeypatch, fmt):
    client, owner, kb, grant, conv, citations, body = cited
    route = f'/api/v1/conversations/{conv}/handoffs'
    body['format'] = fmt
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(client.post, route, json=body) for _ in range(2)]
        responses = [f.result() for f in futures]
    assert [r.status_code for r in responses] == [201, 201], [r.text for r in responses]
    receipt = responses[0].json()
    assert receipt == responses[1].json()
    assert client.get(route + '/' + body['client_request_id']).json()['run_id'] == receipt['run_id']
    with monkeypatch.context() as disabled:
        disabled.setattr(get_settings(), 'knowledge_plan_handoff_enabled', False)
        assert client.post(route, json={**body, 'client_request_id': str(uuid4())}).status_code == 409
        assert client.get(route + '/' + body['client_request_id']).json()['run_id'] == receipt['run_id']
    assert client.post(route, json={**body, 'content': '另一份要求'}).status_code == 409
    assert client.post(route, json={**body, 'citations': body['citations'][:1]}).status_code == 409
    outsider = environment.client('two_admin')
    assert outsider.post(route, json=body).status_code == 404
    assert outsider.get(route + '/' + body['client_request_id']).status_code == 404
    assert client.get('/api/v1/conversations/' + conv).json()['knowledge_base_ids'] == [kb['id']]
    assert asyncio.run(task_worker.process_one(owner_engine))
    waiting = get(client, receipt['run_id'])
    assert waiting['status'] == 'waiting_plan' and not waiting['actions']
    respond(client, waiting, 'approve')
    # 解析报告请求中的证据与上下文，返回可核对引用的模型结果。
    def provider(request):
        data = json.loads(request.content)['messages']
        payload = json.loads(data[1]['content'])
        if '章节撰写员' in data[0]['content']:
            supplied = sorted(payload['context']['sources'], key=lambda x: x['number'])
            assert [s['excerpt'] for s in supplied] == [c['text'] for c in citations]
            assert '未选尾部' not in str(payload)
            return reply('\n'.join(f"{s['excerpt'].split('。')[0]}[{s['number']}]。" for s in supplied) + '\n压力条件待核实。')
        assert '独立交付检查员' in data[0]['content'] and '引用资料' in str(payload)
        return reply({'passed': True, 'findings': [], 'next_action': '交付'})
    mocked(monkeypatch, provider)
    if fmt == 'docx':
        from app.services import task_runs
        from app.integrations.models import ModelCallError
        original_finish = task_runs.finish_action
        # 在文件已发布而动作尚未记为完成时模拟进程中断。
        def interrupt(job, ident, result, *args):
            if result.get('source_action_ids') and result.get('file'):
                raise ModelCallError('TASK_WORKER_LOST', '模拟文件发布后、完成动作前中断')
            return original_finish(job, ident, result, *args)
        with monkeypatch.context() as interrupted:
            interrupted.setattr(task_runs, 'finish_action', interrupt)
            assert asyncio.run(task_worker.process_one(owner_engine))
        failed = get(client, receipt['run_id'])
        assert failed['status'] == 'failed' and failed['last_error_code'] == 'TASK_WORKER_LOST'
        assert client.post('/api/v1/task-runs/' + receipt['run_id'] + '/retry').status_code == 200
    assert asyncio.run(task_worker.process_one(owner_engine))
    done = get(client, receipt['run_id'])
    assert done['status'] == 'completed', (done['last_error_code'], done['events'][-4:])
    assert len(done['state']['artifacts']) == 2
    reads = [a for a in done['actions'] if a['name'] == 'read_knowledge_excerpt' and a['status'] == 'completed']
    assert len(reads) == 2
    assert done['evidence_progress'] == {'selected': 2, 'read': 2, 'cited': 2}
    evidence_url = '/api/v1/task-runs/' + receipt['run_id'] + '/evidence'
    assert [i['excerpt'] for i in client.get(evidence_url).json()['items']] == [c['text'] for c in citations]
    export = next(f for f in done['state']['artifacts'] if f['name'].endswith('.' + fmt))
    url = '/api/v1/files/' + export['id']
    response = client.get(url + '/download')
    assert response.status_code == 200, response.text[:200] if response.status_code != 200 else ''
    file = io.BytesIO(response.content)
    content = ('\n'.join(p.text for p in Document(file).paragraphs) if fmt == 'docx'
               else '\n'.join(p.extract_text() for p in PdfReader(file).pages))
    for value in ('记录甲.txt', '记录乙.txt', '12小时', '36小时', '待核实', 'v1'):
        assert value in content
    with Session(owner_engine) as db:
        for artifact in done['state']['artifacts']:
            assert {d['document_id'] for d in db.get(FileAsset, UUID(artifact['id'])).knowledge_dependencies} == {c['document_id'] for c in citations}
    share(owner, kb, [{**grant, 'profile': 'retriever_v1'}])
    assert client.get(evidence_url).status_code == 200
    assert client.get('/api/v1/task-runs/' + receipt['run_id']).status_code == 404
    assert client.get(url + '/download').status_code == 404
    target_history = f"/api/v1/conversations/{receipt['conversation_id']}/messages"
    assert client.get(target_history).json()['items'][-1]['run']['knowledge_unavailable']
    assert client.get(f'/api/v1/conversations/{conv}/messages').json()['items'][-1]['run']['rag']['citations']
    share(owner, kb, [])
    assert client.get(evidence_url).status_code == 404
    assert client.get(url + '/preview').status_code == client.get(url + '/download').status_code == 404
    assert client.get('/api/v1/task-runs/' + receipt['run_id']).status_code == 404
    history = client.get('/api/v1/conversations/' + receipt['conversation_id'] + '/messages').json()['items']
    assert history[-1]['run']['knowledge_unavailable']
    assert client.post(route, json=body).status_code == 404


# 验证无效选择整体失败，过期队列工作不能继续提交。
def test_invalid_selection_atomic_and_stale_queue(cited, owner_engine):
    client, owner, kb, grant, conv, citations, body = cited
    route = f'/api/v1/conversations/{conv}/handoffs'
    with Session(owner_engine) as db, db.begin():
        message = db.get(Message, UUID(body['citations'][0]['message_id']))
        details = message.run_details
        message.run_details = {**details, 'rag': {**details['rag'], 'citations': citations[:1]}}
    assert client.post(route, json=body).status_code == 422
    with Session(owner_engine) as db:
        assert not db.scalar(select(TaskRun.id).where(TaskRun.client_request_id == UUID(body['client_request_id'])))
        source = db.get(Conversation, UUID(conv))
        assert not db.scalar(select(Conversation.id).where(Conversation.owner_id == source.owner_id, Conversation.chat_mode == 'plan'))
    body['citations'] = body['citations'][:1]
    share(owner, kb, [{**grant, 'profile': 'retriever_v1'}])
    assert client.post(route, json=body).status_code == 403
    share(owner, kb, [grant])
    receipt = client.post(route, json=body).json()
    with Session(owner_engine) as db, db.begin():
        document = db.get(KnowledgeDocument, UUID(citations[0]['document_id']))
        document.version += 1
        document.active_version = document.version
    assert asyncio.run(task_worker.process_one(owner_engine))
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(receipt['run_id']))
        assert run.last_error_code == 'HANDOFF_SOURCE_CHANGED' and not run.state['artifacts']
    assert client.post(route, json=body).status_code == 404


# 验证不同回答引用同一摘录时只需读取一次。
def test_same_excerpt_cited_across_answers_read_once(cited, owner_engine):
    client, _, _, _, conv, _, body = cited
    answer = events(ask(client, conv, '请再次比较试验甲和试验乙的时长。'))[-1]['message']
    first = body['citations'][0]
    assert any(item['chunk_id'] == first['chunk_id'] for item in answer['run']['rag']['citations'])
    receipt = client.post(f'/api/v1/conversations/{conv}/handoffs', json={**body, 'citations': [
        first, {'message_id': answer['id'], 'chunk_id': first['chunk_id']}]}).json()
    assert receipt['sources'] == 1
    with Session(owner_engine) as db:
        refs = db.get(TaskRun, UUID(receipt['run_id'])).request['handoff']['refs']
        assert len(refs) == 1 and refs[0]['message_ids'] == [first['message_id'], answer['id']]


# 验证超预算或没有有效引用的请求在创建移交前被拒绝。
def test_budget_and_uncited_answer_rejected_before_creation(cited, owner_engine):
    client, _, _, _, conv, _, body = cited
    route = f'/api/v1/conversations/{conv}/handoffs'
    with Session(owner_engine) as db, db.begin():
        source = db.get(Conversation, UUID(conv))
        db.get(ModelConfig, source.model_config_id).context_window_tokens = 8192
    oversized = client.post(route, json={**body, 'content': '比较资料。' * 1100})
    assert oversized.status_code == 422 and 'TASK_CONTEXT_TOO_LARGE' in oversized.text
    with Session(owner_engine) as db, db.begin():
        db.get(Message, UUID(body['citations'][0]['message_id'])).content = '回答未采用候选材料。'
    assert client.post(route, json=body).status_code == 422
    with Session(owner_engine) as db:
        assert not db.scalar(select(TaskRun.id).where(TaskRun.client_request_id == UUID(body['client_request_id'])))


# 验证模型撰写期间来源被撤权后不能发布报告。
def test_revoke_while_model_is_writing_blocks_publication(cited, owner_engine, monkeypatch):
    client, owner, kb, _, conv, _, body = cited
    receipt = client.post(f'/api/v1/conversations/{conv}/handoffs', json=body).json()
    assert asyncio.run(task_worker.process_one(owner_engine))
    respond(client, get(client, receipt['run_id']), 'approve')
    # 先撤回知识库共享再返回模型结果，制造发布前权限变化。
    def revoke_and_reply(request):
        share(owner, kb, [])
        return reply('两项资料的试验条件不同[1][2]。')
    mocked(monkeypatch, revoke_and_reply)
    assert asyncio.run(task_worker.process_one(owner_engine))
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(receipt['run_id']))
        assert run.status == 'failed' and run.last_error_code == 'HANDOFF_SOURCE_CHANGED'
        assert not run.state['artifacts']
        assert not db.scalar(select(FileAsset.id).where(FileAsset.org_id == run.org_id,
            FileAsset.object_key.contains(str(run.id))))


# 验证普通计划通过审批后会读取所选 PDF。
@pytest.mark.parametrize('damaged', [True, False])
def test_plain_plan_uses_selected_pdf_after_approval(environment, owner_engine, monkeypatch, damaged):
    from app.modules.agents.loop_contracts import LoopAction
    from app.services import task_runs
    from tests.test_autonomous_tasks import setup, PLAN
    from tests.test_workbuddy_attachments import pdf_bytes, start, upload
    scope_worker(monkeypatch, environment.org_ids[0])
    _, member, _, conv = setup(environment)
    file = upload(member, '测试.pdf', b'invalid pdf' if damaged else pdf_bytes())
    created = start(member, conv, [file]).json()
    job = task_worker.claim(owner_engine)
    task_runs.apply_action(job, LoopAction(action='plan', summary='读取原件后总结', tasks=PLAN))
    respond(member, get(member, created['id']), 'approve')
    # 核实已有实际读取进度后，再生成询问下一步交付的动作。
    async def finish(snapshot):
        assert snapshot['file_read_progress'][0]['covered_characters'] > 0
        return LoopAction(action='ask', summary='请确认后续交付', questions=[{'id': 'q', 'text': '需要哪种格式？'}])
    monkeypatch.setattr('app.modules.agents.loop_model.decide', finish)
    assert asyncio.run(task_worker.process_one(owner_engine))
    run = get(member, created['id'])
    assert run['status'] == ('failed' if damaged else 'waiting_input')
    read = next(a for a in run['actions'] if a['name'] == 'read_file')
    if damaged:
        assert run['last_error_code'] == 'TASK_FILE_PARSE_FAILED' and read['status'] == 'failed'
    else:
        assert read['status'] == 'completed' and 'FIRST-PAGE' in read['result']['content']
    history = member.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert history[0]['attachments'][0]['id'] == file['id'] and history[0]['content']
