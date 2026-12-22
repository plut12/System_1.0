import asyncio
import hashlib
import json
from uuid import UUID, uuid4

import pymupdf
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.entities import FileAsset, Membership, RolePermission
from app.models.knowledge import KnowledgeDocument
from app.services import chat_modes
from tests.test_autonomous_tasks import reply
from tests.test_chat_runs import ask, configured, events, mocked
from tests.test_workbuddy_attachments import upload
from tests.test_rag_pipeline import setup_rag as setup_rag, submit
from tests.test_evidence_handoffs import cited as cited


def record(fact):
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((60, 60), 'Marine trials. General index and contact information.')
        pdf.new_page().insert_text((60, 60), fact)
        return pdf.tobytes()


def files(client):
    return [upload(client, '海试记录.pdf', record(fact)) for fact in
            ['Group A was tested at ambient temperature for 12 hours.',
             'Group B was tested at low temperature for 36 hours.']]


def excerpts(request):
    messages = json.loads(request.content)['messages']
    return next(json.loads(m['content']) for m in messages if m['content'].startswith('[{"ref"'))


def answer(request):
    entries = [p for p in excerpts(request) if p['page'] == 2]
    return reply(' '.join(p['text'] + p['ref'] for p in entries) + ' 试验压力待核实。')


def test_chat_upload_destination_is_scoped_to_member_and_applied_at_upload(environment):
    admin, member, _, conv = configured(environment)
    prefs = '/api/v1/auth/me/attachment-preferences'
    upload_url = '/api/v1/files/chat-attachments'
    def upload_chat(name):
        response = member.post(upload_url, files={'file': (name, b'attachment', 'text/plain')})
        assert response.status_code == 201, response.text
        return response.json()['id']
    def listed(client):
        return {item['id'] for item in client.get('/api/v1/files').json()['items']}
    private = upload_chat('only-in-chat.txt')
    assert private not in listed(member) and private not in listed(admin)
    assert admin.get(f'/api/v1/files/{private}/download').status_code == 404
    assert member.post(f'/api/v1/conversations/{conv}/messages', json={'attachment_ids': [private]}).is_success
    assert member.get(f'/api/v1/files/{private}/download').content == b'attachment'
    assert member.put(prefs, json={'chat_upload_to_space': True, 'chat_read_attachments': False}).is_success
    assert not admin.get('/api/v1/auth/me').json()['chat_upload_to_space']
    workspace = upload_chat('also-in-space.txt')
    assert workspace in listed(member) and private not in listed(member)


@pytest.mark.parametrize('reason', ['delete', 'revoke', 'replace'])
def test_file_answer_scope_and_regeneration(environment, owner_engine, monkeypatch, reason):
    admin, client, _, conv = configured(environment, 'api')
    docs = files(client)
    ids = [f['id'] for f in docs]
    question = '请比较两组试验条件与时长，压力有记录吗？'
    file_suffix = chat_modes.POLICIES['ask']['file_answer_suffix']

    def file_answer(request):
        assert json.loads(request.content)['messages'][-1] == {'role': 'user', 'content': question + file_suffix}
        return answer(request)

    mocked(monkeypatch, file_answer)
    route = '/api/v1/conversations/' + conv
    def send(**body):
        return client.post(route + '/runs', json={'client_request_id': str(uuid4()), **body})
    stream = events(send(content=question, attachment_ids=ids))
    assert stream[-1]['type'] == 'completed', stream[-1]
    user = stream[0]['user_message']
    assert user['content'] == question
    assert [f['id'] for f in user['attachments']] == ids
    message = stream[-1]['message']
    report = message['run']['file_sources']
    assert [c['file_id'] for c in report['citations']] == ids
    assert all(c['page'] == 2 and '2' in c['locator'] for c in report['citations'])
    routes = [route + '/messages/' + message['id'] + '/file-citations/' + str(c['n']) for c in report['citations']]
    for url, c in zip(routes, report['citations']):
        assert client.get(url).json() == c
        assert c['text'] + '[F' + str(c['n']) + ']' in message['content']
        raw = client.get(url + '/download').content
        assert hashlib.sha256(raw).hexdigest() == c['sha256']
        with pymupdf.open(stream=raw, filetype='pdf') as pdf:
            assert c['text'] in pdf[c['page'] - 1].get_text()
        assert admin.get(url).status_code == 404
    from app.core.config import get_settings
    with monkeypatch.context() as paused:
        paused.setattr(get_settings(), 'ask_file_qa_enabled', False)
        assert not client.get('/api/v1/conversations/options').json()['ask_file_qa']
        assert send(content=question, attachment_ids=ids).status_code == 409
        assert events(send(user_message_id=user['id']))[-1]['type'] == 'completed'
    account = environment.accounts['one_member']
    if reason == 'delete':
        assert client.delete('/api/v1/files/' + ids[0]).is_success
    else:
        with Session(owner_engine) as db, db.begin():
            if reason == 'revoke':
                db.execute(delete(RolePermission).where(RolePermission.role_id == account.role_id,
                    RolePermission.permission_code == 'files:read'))
                db.get(Membership, account.member_id).authz_version += 1
            else:
                db.get(FileAsset, UUID(ids[0])).sha256 = '0' * 64
    history = client.get(route + '/messages')
    assert history.is_success and 'ambient temperature' not in history.text
    assert all(m['run'].get('file_unavailable') for m in history.json()['items'] if m['role'] == 'assistant')
    for url in routes:
        assert client.get(url).status_code == 404
        assert client.get(url + '/download').status_code == (403 if reason == 'revoke' else 404)
    assert send(user_message_id=user['id']).status_code == 404
    calls = []
    def plain(request):
        calls.append(json.loads(request.content)['messages'])
        return reply('普通问答正常')
    mocked(monkeypatch, plain)
    assert events(send(content='一个独立问题'))[-1]['type'] == 'completed'
    assert calls[-1][-1]['content'] == '一个独立问题' + chat_modes.POLICIES['ask']['answer_suffix']
    assert 'ambient temperature' not in str(calls) and question not in str(calls)
    with Session(owner_engine) as db:
        assert not db.scalar(select(KnowledgeDocument.id).where(KnowledgeDocument.org_id == account.org_id))


def test_file_failure_retry_and_midrun_delete(environment, monkeypatch):
    _, client, _, conv = configured(environment, 'api')
    good = upload(client, '样件.pdf', record('Group A was tested for 12 hours.'))
    bad = upload(client, '样件.pdf', b'unreadable')
    calls = []
    def provider(request):
        calls.append(1)
        return answer(request)
    mocked(monkeypatch, provider)
    q = '样件的试验时长？'
    first = events(ask(client, conv, q, attachment_ids=[good['id'], bad['id']]))
    assert first[-1]['type'] == 'failed' and first[-1]['code'] == 'ASK_FILE_PARSE_FAILED'
    assert '第 2 个文件' in first[-1]['message']['run']['error_message'] and not calls
    assert first[0]['user_message']['content'] == q and len(first[0]['user_message']['attachments']) == 2
    assert events(ask(client, conv, q, attachment_ids=[good['id']]))[-1]['type'] == 'completed'
    mocked(monkeypatch, lambda request: reply('无效来源[F999]'))
    invalid = events(ask(client, conv, q, attachment_ids=[good['id']]))
    assert invalid[-1]['code'] == 'ASK_FILE_CITATION_INVALID' and not invalid[-1]['message']['content']
    def remove(request):
        assert client.delete('/api/v1/files/' + good['id']).is_success
        return answer(request)
    mocked(monkeypatch, remove)
    stopped = events(ask(client, conv, q, attachment_ids=[good['id']]))
    assert stopped[-1]['type'] == 'failed' and not stopped[-1]['message']['content']
    assert not any(e['type'] == 'delta' for e in stopped)


def test_knowledge_managed_file_obeys_source_acl(setup_rag, owner_engine, monkeypatch):
    from app.workers import rag_worker
    from tests.test_knowledge_access import share
    env, admin, owner, kb, _, engine = setup_rag
    raw = record('Group A was tested for 12 hours.')
    f = owner.post('/api/v1/files?custodian_kb_id=' + kb['id'], files={'file': ('管控.pdf', raw, 'application/pdf')}).json()
    submit(owner, kb, f)
    assert asyncio.run(rag_worker.process_one(engine, env.org_ids[0]))
    grant = {'subject_type': 'member', 'subject_id': str(env.accounts['one_admin'].member_id), 'profile': 'reader_v1'}
    share(owner, kb, [grant])
    _, _, model, _ = configured(env, 'api')
    conv = admin.post('/api/v1/conversations', json={'model_config_id': model['id']}).json()['id']
    mocked(monkeypatch, answer)
    first = events(ask(admin, conv, '试验时长？', attachment_ids=[f['id']]))
    assert first[-1]['type'] == 'completed', first[-1]
    user = first[0]['user_message']['id']
    route = '/api/v1/conversations/' + conv
    share(owner, kb, [{**grant, 'profile': 'retriever_v1'}])
    assert ask(admin, conv, '旧原件', attachment_ids=[f['id']]).status_code == 404
    assert admin.post(route + '/runs', json={'client_request_id': str(uuid4()), 'user_message_id': user}).status_code == 404
    assert '12 hours' not in admin.get(route + '/messages').text
    assert admin.get(route + '/messages/' + first[-1]['message']['id'] + '/file-citations/2').status_code == 404


def test_partial_question_relevant_windows_and_legacy_digest(environment, owner_engine, monkeypatch):
    _, client, _, conv = configured(environment, 'api')
    raw = ('Z' * 12000 + '\npressure valve reference: HOLD 41 minutes.\n' + 'Z' * 12000).encode()
    f = upload(client, 'log.txt', raw)
    with Session(owner_engine) as db, db.begin():
        db.get(FileAsset, UUID(f['id'])).sha256 = None
    def provider(request):
        p = next(e for e in excerpts(request) if 'HOLD' in e['text'])
        return reply('41 minutes ' + p['ref'])
    mocked(monkeypatch, provider)
    result = events(ask(client, conv, 'pressure valve reference?', attachment_ids=[f['id']]))[-1]
    assert result['type'] == 'completed', result
    sources = result['message']['run']['file_sources']
    coverage = sources['coverage'][0]
    assert coverage['selected'] == sum(r['length'] for r in coverage['ranges']) < coverage['total']
    matched = sources['citations'][0]
    assert any(r['locator'] == matched['locator'] and r['offset'] == matched['offset'] for r in coverage['ranges'])
    assert sources['citations'][0]['sha256'] == hashlib.sha256(raw).hexdigest()
    assert '段落' in sources['citations'][0]['locator']


@pytest.mark.parametrize('long_caption', [False, True])
def test_pdf_targets_keep_title_and_both_ends_of_requested_tables(monkeypatch, long_caption):
    from app.modules.rag.parsing import Block
    from app.services import ask_files
    from app.services.context_builder import estimate

    title = 'Reflection for Retrieval-Augmented Generation'
    table_one = 'Type\nInput\nOutput\nRetrieve\nx / x, y\nyes/no/continue\nISREL\nx, d\nrelevant/irrelevant\nTable 1: Reflection tokens.'
    columns = 'PopQA (acc)\nTQA (acc)'
    rows = 'Proposed 7B\n54.9\n66.4\nProposed 13B\n55.8\n69.3'
    caption_line = ('Caption context for experiments and benchmarks evaluated in this study.\n' if long_caption
                    else 'Caption context for the experiments.\n')
    table_two = ('Table 2: Evaluation results.\n' + caption_line * (8 if long_caption else 12) + columns + '\n'
                 + 'Baseline row\n54.5\n50.5\n' * 64 + rows + '\nFigure 3: Analysis.')
    blocks = [Block(text, page, f'第 {page} 页') for page, text in enumerate([
        title + '\n' + 'Background paragraph.\n' * 160, 'Table 20: Decoy.\n' + 'Other facts.\n' * 150,
        table_one + '\n' + 'Method paragraph.\n' * 160, table_two,
    ], 1)]
    monkeypatch.setattr(ask_files, 'parse_document', lambda *_: blocks)
    monkeypatch.setattr(ask_files, 'check_live', lambda _: {'pdf': ('bucket', 'key')})
    monkeypatch.setattr(ask_files.task_files, 'read_verified_object', lambda *_: (b'pdf', 'digest'))
    ref = {'id': 'pdf', 'name': '论文.pdf', 'size_bytes': 3, 'sha256': 'digest'}
    question = '请精读论文，核对标题、表 1 和 Table 2 的数据。'
    budget = 2500 if long_caption else 2800
    messages, evidence = ask_files.prepare({'ask_files': [ref]}, question, budget)

    assert estimate(messages) <= budget
    excerpts = evidence['excerpts']
    assert [e['page'] for e in excerpts[:3]] == [1, 3, 4]
    assert title in excerpts[0]['text'] and table_one in excerpts[1]['text']
    assert columns in excerpts[2]['text']
    if long_caption:
        assert excerpts[2]['offset'] > 0 and rows in excerpts[2]['text']
    else:
        assert excerpts[3]['page'] == 4 and rows in excerpts[3]['text']
    for excerpt, item in zip(excerpts, json.loads(messages[1]['content'])):
        offset = excerpt['offset']
        assert item['text'] == excerpt['text'] == blocks[excerpt['page'] - 1].text[offset:offset + len(item['text'])]
    coverage = evidence['coverage'][0]
    assert coverage['selected'] == sum(len(e['text']) for e in excerpts)
    assert coverage['total'] == sum(len(b.text) for b in blocks)


def test_unicode_excerpts_are_trimmed_to_budget_for_every_file(monkeypatch):
    from app.modules.rag.parsing import Block
    from app.services import ask_files
    from app.services.context_builder import estimate

    refs = [{'id': str(i), 'name': f'海试记录{i}.txt', 'size_bytes': 3, 'sha256': 'digest'} for i in range(2)]
    raw_text = '试验温度、时间和仪器压力均有逐项记录。' * 180
    monkeypatch.setattr(ask_files, 'parse_document', lambda *_: [Block(raw_text)])
    monkeypatch.setattr(ask_files, 'check_live', lambda _: {ref['id']: ('bucket', 'key') for ref in refs})
    monkeypatch.setattr(ask_files.task_files, 'read_verified_object', lambda *_: (b'txt', 'digest'))
    budget = 1700
    messages, report = ask_files.prepare({'ask_files': refs}, '试验温度', budget)
    assert estimate(messages) <= budget
    assert [e['file_id'] for e in report['excerpts']] == [ref['id'] for ref in refs]
    assert all(50 < e['selected'] < e['total'] for e in report['coverage'])


def test_numeric_pdf_table_preserves_column_alignment_and_raw_citation(monkeypatch):
    from app.services import ask_files

    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((55, 60), 'Table 2: Results of the experiment.')
        # Insert in column order, as happens in the text layer of published PDFs.
        for center, label in [(178, 'PopQA'), (268, 'TQA'), (415, 'ASQA')]:
            page.insert_text((center - pymupdf.get_text_length(label) / 2, 88), label)
        page.insert_text((170, 113), 'Baselines with retrieval')
        for x, cells in [(55, ['Model', 'A', 'B']), (190, ['(acc)', '54.9', '55.8']),
                         (280, ['(acc)', '66.4', '69.3']), (380, ['(em)', '30.0', '31.7']),
                         (470, ['(rg)', '35.7', '37.0'])]:
            for y, text in zip([100, 130, 150], cells):
                page.insert_text((x - pymupdf.get_text_length(text), y), text)
        raw = pdf.tobytes()
    monkeypatch.setattr(ask_files, 'check_live', lambda _: {'pdf': ('bucket', 'key')})
    monkeypatch.setattr(ask_files.task_files, 'read_verified_object', lambda *_: (raw, 'digest'))
    ref = {'id': 'pdf', 'name': 'paper.pdf', 'size_bytes': len(raw), 'sha256': 'digest'}
    messages, evidence = ask_files.prepare({'ask_files': [ref]}, '核对表 2 的数据', 2900)

    item, = json.loads(messages[1]['content'])
    assert item['row_count'] == 2
    assert item['text'].splitlines() == ['Model|PopQA (acc)|TQA (acc)|ASQA (em)|ASQA (rg)',
        '---|---|---|---|---', 'Baselines with retrieval||||', 'A|54.9|66.4|30.0|35.7', 'B|55.8|69.3|31.7|37.0']
    assert evidence['table_scope'] == {('pdf', 1, 2): True}
    source, = evidence['excerpts']
    original, = ask_files.parse_document(ref['name'], raw)
    assert source['text'] == original.text[source['offset']:source['offset'] + len(source['text'])]

    focused, focus_evidence = ask_files.prepare({'ask_files': [ref]}, '比较表 2 的 TQA（acc）和 ASQA (rg)', 2900)
    focused_item, = json.loads(focused[1]['content'])
    assert focused_item['row_count'] == item['row_count']
    assert focused_item['text'].splitlines() == ['Model|TQA (acc)|ASQA (rg)', '---|---|---',
                                                'Baselines with retrieval||', 'A|66.4|35.7', 'B|69.3|37.0']
    assert focus_evidence['excerpts'] == evidence['excerpts']


def test_file_scope_rejects_only_absence_contradicted_by_the_sent_table():
    from app.services import ask_files

    evidence = {'coverage': [{'file_id': 'pdf'}], 'table_scope': {('pdf', 8, 2): True}}
    answer = ('表 2 的比较见 [F1]。\n\n'
              '- **证据缺口**：当前参考材料未包含作者信息，也未包含表 2 中的其他模型数据行。\n'
              '- **证据范围**：摘录没有包含表 2 的基线行。\n'
              '- **证据缺口**：未包含表 2 的全部基线行。\n'
              '- **证据缺口**：未包含基线模型 Nomad 的结果。\n'
              '- **证据缺口**：未提供表 3 的基线行。\n'
              '本轮摘录未提供表 2 的基线。\n')
    expected = answer.replace('，也未包含表 2 中的其他模型数据行', '').replace(
        '- **证据范围**：摘录没有包含表 2 的基线行。\n', '').replace('本轮摘录未提供表 2 的基线。\n', '')
    assert ask_files.remove_false_scope_claims(answer, evidence) == expected
    # A raw or unadmitted projection gives the server no verified basis to remove a claim.
    assert ask_files.remove_false_scope_claims(answer, {**evidence, 'table_scope': {}}) == answer


def test_deleted_during_parse_never_calls_model(environment, monkeypatch):
    from app.services import ask_files
    _, client, _, conv = configured(environment, 'api')
    f = upload(client, '撤回.pdf', record('Controlled original.'))
    parse = ask_files.parse_document
    def remove(name, raw):
        blocks = parse(name, raw)
        assert client.delete('/api/v1/files/' + f['id']).is_success
        return blocks
    monkeypatch.setattr(ask_files, 'parse_document', remove)
    calls = []
    mocked(monkeypatch, lambda request: calls.append(1))
    result = events(ask(client, conv, attachment_ids=[f['id']]))[-1]
    assert result['type'] == 'failed' and result['message']['content'] == '' and not calls


def test_mixed_file_and_knowledge_citations_keep_independent_scope(cited, monkeypatch):
    client, _, _, _, conv, _, _ = cited
    doc = upload(client, '补充记录.pdf', record('Supplement mentions pressure is unknown.'))
    question = '核对试验条件和补充记录中的压力，请详细解释'
    calls = []
    def respond(request):
        calls.append(json.loads(request.content)['messages'][-1]['content'])
        return reply('试验条件见知识资料[1]。补充记录说明压力未知[F2]。')
    mocked(monkeypatch, respond)
    result = events(ask(client, conv, question, attachment_ids=[doc['id']]))[-1]
    assert result['type'] == 'completed', result
    policy = chat_modes.freeze('ask')
    assert calls == [question + policy['file_answer_suffix'] + policy['knowledge_answer_suffix']]
    msg = result['message']
    assert len(msg['run']['rag']['citations']) == 1
    assert msg['run']['file_sources']['citations'][0]['file_id'] == doc['id']
    kb_ref = msg['run']['rag']['citations'][0]
    assert client.delete('/api/v1/files/' + doc['id']).is_success
    history = client.get('/api/v1/conversations/' + conv + '/messages').json()['items']
    assert next(m for m in history if m['id'] == msg['id'])['run'] == {'file_unavailable': True}
    handoff = client.post('/api/v1/conversations/' + conv + '/handoffs', json={'client_request_id': str(uuid4()),
        'target': 'plan', 'content': '比较资料', 'citations': [{'message_id': msg['id'], 'chunk_id': kb_ref['chunk_id']}]})
    assert handoff.status_code == 404
