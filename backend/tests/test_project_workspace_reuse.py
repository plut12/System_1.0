"""从导入原始材料、问答、规划交付到另一场问答复用同一原件的完整业务流程。"""
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.models.entities import Message
from tests.test_ask_files import excerpts, record
from tests.test_autonomous_tasks import get, isolated_worker, reply, respond, work
from tests.test_chat_runs import configured, events, mocked
from tests.test_project_workspace_conversations import data, make_space, move


def test_project_deliverable_is_a_citable_original_in_a_new_conversation(environment, owner_engine, monkeypatch):
    _, member, _, analysis = configured(environment, 'api')
    ws = make_space(member, '海上风机基础复核')['id']
    root = f'/api/v1/workspaces/{ws}'
    tree = root + '/entries'
    moved = data(move(member, analysis, ws, 0))
    most_recent = make_space(member, '另一个项目')['id']
    assert data(member.get('/api/v1/workspaces'))['items'][0]['id'] == most_recent
    source = {
        '设计/载荷说明.pdf': record('Foundation displacement design limit is 35 mm.'),
        '实测/位移.csv': 'Reading,Displacement_mm\nField result,29\n'.encode(),
    }
    manifest = [{'item_id': str(uuid4()), 'relative_path': path, 'size_bytes': len(raw),
                 'sha256': sha256(raw).hexdigest()} for path, raw in source.items()]
    batch = data(member.post(root + '/imports', json={'client_request_id': str(uuid4()), 'items': manifest}))
    for item in manifest:
        path = item['relative_path']
        url = root + '/imports/' + batch['id'] + '/items/' + item['item_id']
        data(member.put(url, files={'file': (path.split('/')[-1], source[path])}))

    originals = [data(member.get(tree, params={'q': path}))['items'][0] for path in source]
    def cite_measurements(request):
        materials = [part for part in excerpts(request) if '35' in part['text'] or '29' in part['text']]
        assert '35' in str(materials) and '29' in str(materials)
        return reply(' '.join(part['text'] + part['ref'] for part in materials))
    mocked(monkeypatch, cite_measurements)
    def ask_files(conversation, revision, question, entries):
        result = events(member.post(f'/api/v1/conversations/{conversation}/runs', json={
            'client_request_id': str(uuid4()), 'content': question,
            'expected_workspace_revision': revision, 'attachment_ids': [e['file_id'] for e in entries],
            'attachment_entry_ids': {e['file_id']: e['id'] for e in entries}}))[-1]
        assert result['type'] == 'completed', result
        return result['message']
    analysis_message = ask_files(analysis, moved['workspace_revision'], '请比对设计限值与实测位移。', originals)
    assert {c['file_id'] for c in analysis_message['run']['file_sources']['citations']} == {e['file_id'] for e in originals}
    assert data(member.get('/api/v1/workspaces'))['items'][0]['id'] == ws

    report = '基础位移对照报告\n' + analysis_message['content']
    plan = data(member.post('/api/v1/conversations', json={'project_workspace_id': ws, 'chat_mode': 'plan'}))
    run = data(member.post(f'/api/v1/conversations/{plan["id"]}/task-runs', json={
        'client_request_id': str(uuid4()), 'content': report,
        'selection': {'kind': 'tool', 'key': 'save_markdown'}, 'expected_workspace_revision': plan['workspace_revision']}))
    isolated_worker(monkeypatch, environment)
    work(owner_engine)
    finished = get(member, run['id'])
    if finished['status'] == 'waiting_tool':
        respond(member, finished, 'allow_run')
        work(owner_engine)
        finished = get(member, run['id'])
    assert finished['status'] == 'completed', finished
    listing = data(member.get(tree, params={'artifacts': True}))
    assert listing['total'] == 1
    item = listing['items'][0]
    assert item['file_id'] in finished['state']['final_file_ids']
    assert (item['source_kind'], item['source_conversation_id'], item['source_message_id']) == ('artifact', plan['id'], run['id'])
    source_messages = data(member.get(f'/api/v1/conversations/{plan["id"]}/messages'))['items']
    assert any(m['id'] == item['source_message_id'] for m in source_messages)
    raw = member.get(f'/api/v1/files/{item["file_id"]}/download')
    assert raw.is_success and report.encode() in raw.content
    digest = sha256(raw.content).hexdigest()

    followup = data(member.post('/api/v1/conversations', json={'project_workspace_id': ws}))
    def cite_report(request):
        segment = next(p for p in excerpts(request) if '35' in p['text'] and '29' in p['text'])
        return reply('报告记录设计限值 35 mm、实测位移 29 mm。' + segment['ref'])
    mocked(monkeypatch, cite_report)
    message = ask_files(followup['id'], followup['workspace_revision'], '从正式报告追溯实测值与设计限值。', [item])
    citation = message['run']['file_sources']['citations'][0]
    assert (citation['file_id'], citation['sha256']) == (item['file_id'], digest)
    link = f'/api/v1/conversations/{followup["id"]}/messages/{message["id"]}/file-citations/{citation["n"]}'
    assert data(member.get(link)) == citation
    assert member.get(link + '/download').content == raw.content
    with Session(owner_engine) as db:
        snapshot = db.get(Message, UUID(message['id'])).run_details['_workspace_snapshot']
        assert snapshot['project_workspace_id'] == ws
        material = snapshot['materials'][0]
        assert (material['entry_id'], material['file_id'], material['sha256']) == (item['id'], item['file_id'], digest)
