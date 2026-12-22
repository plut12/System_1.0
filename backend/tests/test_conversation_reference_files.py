"""文件引用的候选范围、目录来源和分页。"""
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.entities import Message, MessageAttachment
from tests.authorization_helpers import member_body
from tests.test_chat_runs import ask, configured
from tests.test_conversation_composer import conversation, upload
from tests.test_project_workspace_conversations import API, data, make_space, move


def test_task_references_include_private_upload_and_completed_artifact(environment, owner_engine):
    member = environment.client('one_member')
    ident = conversation(member)
    url = f'{API}/conversations/{ident}'
    private = data(member.post(API + '/files/chat-attachments', files={'file': ('input.txt', b'input', 'text/plain')}))
    output = upload(member, 'report.md')
    other = upload(member, 'unrelated.txt')
    data(member.post(url + '/messages', json={'attachment_ids': [private['id']]}))
    data(member.post(url + '/messages', json={'attachment_ids': [private['id'], output['id']]}))
    data(member.post(f'{API}/conversations/{conversation(member)}/messages', json={'attachment_ids': [other['id']]}))
    with Session(owner_engine) as db, db.begin():
        org = environment.accounts['one_member'].org_id
        for status, file in [('complete', output), ('failed', other)]:
            message = Message(org_id=org, conversation_id=UUID(ident), role='assistant', status=status, content='')
            db.add(message)
            db.flush()
            db.add(MessageAttachment(org_id=org, message_id=message.id, file_id=UUID(file['id']), position=0))
        db.add_all(Message(org_id=org, conversation_id=UUID(ident), role='user', content=str(n)) for n in range(60))

    endpoint = url + '/reference-files'
    listing = data(member.get(endpoint))
    assert {r['id']: r['source_kind'] for r in listing['items']} == {private['id']: 'upload', output['id']: 'artifact'}
    assert listing['total'] == 2
    assert [data(member.get(endpoint, params={'page': p, 'page_size': 1}))['items'][0]
            for p in (1, 2)] == listing['items']
    assert data(member.get(endpoint, params={'q': 'REPORT'}))['items'][0]['relative_path'] == 'report.md'
    assert data(member.get(endpoint, params={'q': '%'}))['total'] == 0
    assert environment.client('one_admin').get(endpoint).status_code == 404
    assert environment.client('two_member').get(endpoint).status_code == 404
    data(member.delete(f'{API}/files/{private["id"]}'))
    assert [r['id'] for r in data(member.get(endpoint))['items']] == [output['id']]
    data(member.delete(url))
    assert member.get(endpoint).status_code == 404


def test_space_references_follow_binding_and_search_nested_aliases(environment):
    _, member, _, ident = configured(environment, 'api')
    a, b = (make_space(member, name) for name in ('项目甲', '项目乙'))
    file = upload(member, 'original.md')
    task_input = upload(member, 'conversation-only.md')
    url = f'{API}/conversations/{ident}'
    data(member.post(url + '/messages', json={'attachment_ids': [task_input['id']]}))
    base = f'{API}/workspaces/{a["id"]}'
    entry_url = base + '/entries'
    entry_ids = []
    for folder_name in ('one', 'two'):
        folder = data(member.post(entry_url, json={'kind': 'folder', 'name': folder_name}))
        entry_ids.append(data(member.post(entry_url, json={'kind': 'file', 'name': 'alias.md',
                              'parent_id': folder['id'], 'file_id': file['id']}))['id'])
    other = data(member.post(f'{API}/workspaces/{b["id"]}/entries', json={'kind': 'file', 'file_id': file['id']}))
    revision = data(move(member, ident, a['id'], 0))['workspace_revision']
    draft_url = base + '/reference-files'
    bound_url = url + '/reference-files'
    listing = data(member.get(draft_url))
    assert listing == data(member.get(bound_url))
    assert [row['workspace_entry_id'] for row in listing['items']] == entry_ids
    assert [row['relative_path'] for row in listing['items']] == ['one/alias.md', 'two/alias.md']
    assert {(row['id'], row['source_kind'], row['name'], row['workspace_source_id'], row['workspace_source_name'])
            for row in listing['items']} == {(file['id'], 'workspace', 'alias.md', a['id'], a['name'])}
    assert data(member.get(draft_url, params={'q': 'TWO/'}))['items'] == listing['items'][1:]
    assert data(member.get(bound_url, params={'page': 2, 'page_size': 1}))['items'] == listing['items'][1:]
    # The same underlying file has a valid entry in a different space.
    invalid = ask(member, ident, attachment_ids=[file['id']], attachment_entry_ids={file['id']: other['id']})
    assert invalid.status_code == 409 and invalid.json()['error']['code'] == 'WORKSPACE_ENTRY_CHANGED'
    data(member.delete(entry_url + '/' + entry_ids[0]))
    assert data(member.get(bound_url))['items'] == listing['items'][1:]
    data(move(member, ident, b['id'], revision))
    assert [row['workspace_entry_id'] for row in data(member.get(bound_url))['items']] == [other['id']]
    for account in ('one_admin', 'two_member'):
        assert environment.client(account).get(draft_url).status_code == 404
    data(member.patch(base, json={'expected_revision': a['revision'], 'archived': True}))
    assert member.get(draft_url).status_code == 409


def test_academic_uploaded_original_is_referenceable_before_first_message(environment, owner_engine):
    from tests.test_academic_writing import setup
    _, member, _, project, _ = setup(environment, owner_engine, template='marine-report')
    file = upload(member, '材料.txt')
    data(member.post(f'{API}/academic/projects/{project["id"]}/attachments', json={
        'attachment_ids': [file['id']], 'expected_revision': project['revision']}))
    url = f'{API}/conversations/{project["conversation_id"]}'
    assert data(member.get(url + '/messages'))['total'] == 0
    items = data(member.get(url + '/reference-files'))['items']
    assert [(r['id'], r['source_kind']) for r in items] == [(file['id'], 'upload')]


def test_reference_files_require_live_file_read_permission(environment):
    member = environment.client('one_member')
    admin = environment.client('one_admin')
    chat = conversation(member)
    space = make_space(member, '权限回归')
    role = data(admin.post(API + '/admin/roles', json={
        'code': 'chat-only', 'name': '仅会话', 'permissions': ['chat:use']}))
    account = environment.accounts['one_member']
    data(admin.patch(f'{API}/admin/users/{account.member_id}', json=member_body(
        admin, account.member_id, [role['id']], display_name='仅会话用户')))
    for path in (f'/conversations/{chat}', f'/workspaces/{space["id"]}'):
        assert member.get(API + path).is_success
        assert member.get(API + path + '/reference-files').status_code == 403
