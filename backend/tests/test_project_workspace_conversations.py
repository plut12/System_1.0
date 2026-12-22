"""项目工作空间的真实会话 API、文件引用、迁移旧记录与范围隔离。"""
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Conversation, Message, MessageAttachment
from tests.test_ask_files import answer, files
from tests.test_chat_runs import configured, events, mocked
from tests.test_workbuddy_attachments import upload

API = '/api/v1'


def data(response):
    assert response.is_success, response.text
    return response.json()


def make_space(client, name):
    return data(client.post(API + '/workspaces', json={'name': name, 'client_request_id': str(uuid4())}))


def move(client, ident, target, revision, artifacts=()):
    return client.patch(f'{API}/conversations/{ident}/workspace', json={
        'project_workspace_id': target, 'expected_workspace_revision': revision, 'artifact_ids': list(artifacts)})


def test_sidebar_groups_follow_space_and_conversation_archives(environment):
    client = environment.client('one_member')
    active = make_space(client, '活动项目')
    older = make_space(client, '往期项目')

    def add_chat(space=None):
        item = data(client.post(API + '/conversations', json={'project_workspace_id': space}))
        data(client.post(f'{API}/conversations/{item["id"]}/messages', json={'content': '分组验收问题'}))
        return item['id']

    def ids(**params):
        result = data(client.get(API + '/conversations', params=params))
        assert result['total'] == len(result['items'])
        return {item['id'] for item in result['items']}

    unbound = add_chat()
    grouped = add_chat(active['id'])
    previous = add_chat(older['id'])
    archived_chat = add_chat(active['id'])
    data(client.delete(f'{API}/conversations/{archived_chat}'))
    data(client.post(API + '/conversations', json={'project_workspace_id': active['id']}))
    assert ids(standalone=True) == {unbound}
    archived_space = data(client.patch(f'{API}/workspaces/{older["id"]}', json={
        'expected_revision': older['revision'], 'archived': True}))
    assert ids(standalone=True) == {unbound, previous}
    assert ids(ungrouped=True) == {unbound}
    assert ids(project_workspace_id=active['id']) == {grouped}
    assert ids() == {unbound, grouped, previous}
    assert ids(q='分组验收', archived=True) == {archived_chat}
    rows = data(client.get(API + '/workspaces'))
    assert rows['total'] == 1 and rows['items'][0]['conversation_count'] == 1
    for who in ('one_admin', 'two_member'):
        other = environment.client(who)
        assert data(other.get(API + '/conversations', params={'standalone': True}))['total'] == 0
        assert other.get(API + '/conversations', params={'project_workspace_id': active['id']}).status_code == 404
    for params in ({'standalone': True, 'project_workspace_id': active['id']}, {'standalone': True, 'ungrouped': True}):
        assert client.get(API + '/conversations', params=params).status_code == 422
    data(client.patch(f'{API}/workspaces/{older["id"]}', json={
        'expected_revision': archived_space['revision'], 'archived': False}))
    assert ids(standalone=True) == {unbound}
    assert ids(project_workspace_id=older['id']) == {previous}


def test_sidebar_first_five_and_add_twenty_across_both_categories(environment, owner_engine):
    from app.models.workspaces import ProjectWorkspace

    client = environment.client('one_member')
    actor = environment.accounts['one_member']
    scope = dict(org_id=actor.org_id, owner_id=actor.member_id)
    # 同事务的时间戳完全一样，以 ID 次排序验证跨页切片稳定。
    with Session(owner_engine) as db, db.begin():
        spaces = [ProjectWorkspace(**scope, name=str(n), name_key=str(n), creation_name=str(n),
                                   client_request_id=uuid4()) for n in range(68)]
        db.add_all(spaces)
        db.flush()
        space_id = spaces[0].id
        for project in (None, space_id):
            chats = [Conversation(**scope, project_workspace_id=project, title=f'任务 {n}') for n in range(68)]
            db.add_all(chats)
            db.flush()
            db.add_all(Message(org_id=actor.org_id, conversation_id=chat.id, role='user', content='已发送') for chat in chats)
    for route, filters in (('/workspaces', {}), ('/conversations', {'standalone': True}),
                           ('/conversations', {'project_workspace_id': str(space_id)})):
        def listing(**params):
            return data(client.get(API + route, params={**filters, **params}))

        expected = [row['id'] for row in listing(page_size=100)['items']]
        assert len(set(expected)) == 68
        for offset, size in ((0, 5), (5, 20), (25, 20), (45, 20), (65, 20), (68, 20)):
            result = listing(offset=offset, page_size=size)
            assert result['total'] == 68
            assert [row['id'] for row in result['items']] == expected[offset:offset + size]
        assert [row['id'] for row in listing(page=2, page_size=5)['items']] == expected[5:10]


def test_create_replay_group_history_and_membership(environment, owner_engine):
    client = environment.client('one_member')
    same_account = environment.client('one_member')
    a, b = make_space(client, '结构复核'), make_space(client, '疲劳分析')
    body = {'title': '结构核算', 'client_request_id': str(uuid4()), 'project_workspace_id': a['id']}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: data(c.post(API + '/conversations', json=body)), (client, same_account)))
    ident = results[0]['id']
    assert results[1]['id'] == ident and results[0]['project_workspace_name'] == '结构复核'
    assert client.post(API + '/conversations', json={**body, 'project_workspace_id': b['id']}).status_code == 409
    one = f'{API}/conversations/{ident}'
    note = {'client_request_id': str(uuid4()), 'content': '复核荷载', 'expected_workspace_revision': 0}
    saved = data(client.post(one + '/messages', json=note))
    empty_b = data(client.post(API + '/conversations', json={'project_workspace_id': b['id']}))
    assert data(client.get(API + '/conversations', params={'project_workspace_id': b['id']}))['total'] == 0
    assert data(client.get(API + '/conversations', params={'project_workspace_id': a['id']}))['total'] == 1
    assert [c['id'] for c in data(client.get(API + '/conversations'))['items']] == [ident]
    assert data(move(client, ident, b['id'], 0))['workspace_revision'] == 1
    assert data(client.post(one + '/messages', json=note))['id'] == saved['id']
    assert client.post(one + '/messages', json={**note, 'client_request_id': str(uuid4())}).status_code == 409
    assert move(client, ident, None, 0).status_code == 409
    assert data(client.get(one))['project_workspace_name'] == '疲劳分析'
    assert data(client.get(API + '/conversations', params={'project_workspace_id': b['id']}))['total'] == 1
    assert data(client.get(API + '/conversations', params={'ungrouped': True}))['total'] == 0
    for account in ('one_admin', 'two_member'):
        other = environment.client(account)
        assert data(other.get(API + '/workspaces'))['items'] == []
        for url in (f'/workspaces/{a["id"]}', f'/workspaces/{a["id"]}/entries', f'/conversations/{ident}'):
            assert other.get(API + url).status_code == 404
        assert other.post(API + '/conversations', json={'project_workspace_id': a['id']}).status_code == 404
    with Session(owner_engine) as db:
        assert db.scalar(select(Conversation.id).where(Conversation.create_request_id == UUID(body['client_request_id']))) == UUID(ident)
    assert data(client.get(f'{API}/conversations/{empty_b["id"]}'))['workspace_revision'] == 0


def test_legacy_delivery_selection_and_archived_conversation(environment, owner_engine):
    client = environment.client('one_member')
    old = data(client.post(API + '/conversations', json={'title': '历史项目'}))
    assert old['project_workspace_id'] is None
    ident = old['id']
    url = f'{API}/conversations/{ident}'
    data(client.post(url + '/messages', json={'content': '保存文稿'}))
    files_ = [upload(client, name, name.encode()) for name in ('version.md', 'accepted.md', 'other.md')]
    # Reproduce a historical assistant delivery using its original attachment records.
    member = environment.accounts['one_member']
    with Session(owner_engine) as db, db.begin():
        msg = Message(org_id=member.org_id, conversation_id=UUID(ident), role='assistant', status='complete', content='交付完成')
        db.add(msg)
        db.flush()
        db.add_all([MessageAttachment(org_id=member.org_id, message_id=msg.id, file_id=UUID(file['id']), position=i)
                    for i, file in enumerate(files_[:2])])
    assert {f['id'] for f in data(client.get(url + '/workspace-artifacts'))['items']} == {f['id'] for f in files_[:2]}
    space = make_space(client, '历史交付')
    assert move(client, ident, space['id'], 0, [files_[2]['id']]).status_code == 404
    assert data(client.get(url))['project_workspace_id'] is None
    result = data(move(client, ident, space['id'], 0, [files_[1]['id']]))
    assert result['project_workspace_id'] == space['id']
    listing = data(client.get(f'{API}/workspaces/{space["id"]}/entries', params={'artifacts': True}))
    assert [e['file_id'] for e in listing['items']] == [files_[1]['id']]
    assert listing['items'][0]['source_conversation_id'] == ident and listing['items'][0]['source_message_id']
    assert listing['items'][0]['source_conversation_title'] == '历史项目'
    admin = environment.client('one_admin')
    assert files_[1]['id'] in {f['id'] for f in data(admin.get(API + '/files'))['items']}
    assert not data(admin.get(API + '/files', params={'owned_only': True}))['items']
    data(client.patch(f'{API}/workspaces/{space["id"]}', json={'expected_revision': space['revision'], 'archived': True}))
    assert data(client.get(url))['project_workspace_archived']
    assert client.post(url + '/messages', json={'content': '不应写入'}).status_code == 409
    data(move(client, ident, None, result['workspace_revision']))
    data(client.post(url + '/messages', json={'content': '继续独立会话'}))
    data(client.delete(url))
    data(client.post(url + '/restore'))
    assert data(client.get(url))['project_workspace_id'] is None


def test_workspace_ask_reuses_real_file_and_rechecks_citations(environment, monkeypatch, owner_engine):
    _, client, _, ident = configured(environment, 'api')
    space = make_space(client, '海试资料')
    revised = data(move(client, ident, space['id'], 0))
    docs = files(client)
    for group, doc in zip(('常温组.pdf', '低温组.pdf'), docs):
        data(client.post(f'{API}/workspaces/{space["id"]}/entries', json={
            'kind': 'file', 'name': group, 'file_id': doc['id']}))
    rows = data(client.get(f'{API}/workspaces/{space["id"]}/entries'))['items']
    ids = [row['file_id'] for row in rows]
    mocked(monkeypatch, answer)
    url = f'{API}/conversations/{ident}'
    request = {'content': '请比对两组试验条件与时长', 'attachment_ids': ids,
               'attachment_entry_ids': {row['file_id']: row['id'] for row in rows}, 'client_request_id': str(uuid4()),
               'expected_workspace_revision': revised['workspace_revision']}
    assert client.post(url + '/runs', json={**request, 'attachment_entry_ids': {ids[0]: rows[1]['id']}}).status_code == 409
    first = events(client.post(url + '/runs', json=request))
    completed = first[-1]
    assert completed['type'] == 'completed', completed
    message = completed['message']
    citations = message['run']['file_sources']['citations']
    assert {row['file_id'] for row in citations} == set(ids)
    with Session(owner_engine) as db:
        materials = db.get(Message, UUID(message['id'])).run_details['_workspace_snapshot']['materials']
        assert {r['file_id']: r['entry_id'] for r in materials} == request['attachment_entry_ids']
        assert {r['sha256'] for r in materials} == {r['sha256'] for r in citations}
    replay = events(client.post(url + '/runs', json=request))
    assert replay == [{'type': 'accepted', 'run_id': message['id']}]
    source = f'{url}/messages/{message["id"]}/file-citations/{citations[0]["n"]}'
    assert data(client.get(source))['file_id'] in ids and client.get(source+'/download').is_success
    other = data(client.post(API + '/conversations', json={'project_workspace_id': space['id']}))
    second = events(client.post(f'{API}/conversations/{other["id"]}/runs', json={
        **request, 'client_request_id': str(uuid4()), 'expected_workspace_revision': other['workspace_revision']}))[-1]
    assert second['type'] == 'completed' and second['message']['id'] != message['id']
    assert {c['file_id'] for c in second['message']['run']['file_sources']['citations']} == set(ids)
    current = data(move(client, ident, None, revised['workspace_revision']))
    retry = {'user_message_id': first[0]['user_message']['id'], 'client_request_id': str(uuid4()),
             'expected_workspace_revision': current['workspace_revision']}
    regenerated = events(client.post(url + '/runs', json=retry))[-1]
    assert regenerated['type'] == 'completed'
    with Session(owner_engine) as db:
        pinned = db.get(Message, UUID(regenerated['message']['id'])).run_details['_workspace_snapshot']
        assert pinned['project_workspace_id'] == space['id'] and pinned['workspace_revision'] == revised['workspace_revision']
    data(client.patch(f'{API}/workspaces/{space["id"]}', json={'expected_revision': space['revision'], 'archived': True}))
    assert client.post(url + '/runs', json={**retry, 'client_request_id': str(uuid4())}).status_code == 409
    data(client.delete(f'{API}/files/{citations[0]["file_id"]}'))
    assert client.get(source+'/download').status_code == 404
    assert client.post(url + '/runs', json=request).status_code == 404
    assert data(client.get(f'{API}/workspaces/{space["id"]}/entries'))['total'] == 1
