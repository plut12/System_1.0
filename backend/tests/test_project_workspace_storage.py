"""真实项目目录、MinIO 导入恢复、成员隔离以及交付登记的并发回归。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Barrier
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.integrations.storage import object_storage
from app.models.entities import FileAsset
from app.models.workspaces import WorkspaceEntry
from app.services.project_workspaces import publish_file


API = '/api/v1/workspaces'


def response_ok(response):
    assert response.status_code in (200, 201), response.text
    return response.json()


def test_space_crud_owner_rls_and_directory_references(environment):
    member, admin, foreign = [environment.client(who) for who in ('one_member', 'one_admin', 'two_member')]
    body = {'name': '结构复核', 'client_request_id': str(uuid4())}
    space = response_ok(member.post(API, json=body))
    url = API + '/' + space['id']
    assert response_ok(member.post(API, json=body))['id'] == space['id']
    assert member.post(API, json={**body, 'name': '另一空间'}).status_code == 409
    assert member.post(API, json={**body, 'client_request_id': str(uuid4())}).status_code == 409
    response_ok(member.patch(url, json={'name': '海上风机', 'expected_revision': 1}))
    assert response_ok(member.post(API, json=body))['id'] == space['id']
    assert member.patch(url, json={'archived': True, 'expected_revision': 1}).status_code == 409
    folder = response_ok(member.post(url + '/entries', json={'kind': 'folder', 'name': '设计'}))
    asset = response_ok(member.post('/api/v1/files', files={'file': ('资料.md', '原件'.encode())}))
    payload = {'kind': 'file', 'file_id': asset['id'], 'parent_id': folder['id']}
    entry = response_ok(member.post(url + '/entries', json=payload))
    assert response_ok(member.post(url + '/entries', json=payload))['id'] == entry['id']
    assert entry['relative_path'] == '设计/资料.md'
    assert response_ok(member.get(url + '/entries?q=资料'))['total'] == 1
    assert member.delete(url + '/entries/' + folder['id']).status_code == 409
    for other in (foreign, admin):
        assert other.get(url).status_code == 404
        assert other.get(url + '/entries').status_code == 404
    account = environment.accounts['one_admin']
    with SessionFactory.begin() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        assert db.get(WorkspaceEntry, UUID(entry['id'])) is None
    response_ok(member.delete(url + '/entries/' + entry['id']))
    assert member.get('/api/v1/files/' + asset['id'] + '/download').content == '原件'.encode()
    response_ok(member.delete(url + '/entries/' + folder['id']))
    archived = response_ok(member.patch(url, json={'archived': True, 'expected_revision': 2}))
    assert archived['archived_at'] and response_ok(member.get(API))['total'] == 0
    assert member.post(url + '/entries', json={'kind': 'folder', 'name': '归档中'}).status_code == 409
    response_ok(member.patch(url, json={'archived': False, 'expected_revision': 3}))


def test_batch_resume_concurrent_replay_compensates_objects(environment, owner_engine, monkeypatch):
    member = environment.client('one_member')
    from app.core.config import get_settings
    options = response_ok(member.get(API + '/import-options'))
    assert '.pdf' in options['formats'] and options['max_upload_bytes'] == get_settings().max_upload_bytes
    space = response_ok(member.post(API, json={'name': '导入', 'client_request_id': str(uuid4())}))
    url = API + '/' + space['id']
    materials = {'设计/说明.pdf': b'%PDF-design', '实测/说明.pdf': b'%PDF-observations'}
    items = [{'item_id': str(uuid4()), 'relative_path': path, 'size_bytes': len(data), 'sha256': sha256(data).hexdigest()}
             for path, data in materials.items()]
    manifest = {'client_request_id': str(uuid4()), 'items': items}
    batch = response_ok(member.post(url + '/imports', json=manifest))
    assert batch['id'] == response_ok(member.post(url + '/imports', json=manifest))['id']
    assert member.post(url + '/imports', json={**manifest, 'items': items[:1]}).status_code == 409
    base = url + '/imports/' + batch['id']
    def upload(item):
        return member.put(base + '/items/' + item['item_id'],
            files={'file': ('说明.pdf', materials[item['relative_path']], 'application/pdf')})
    # 首项成功后丢弃其响应，另一项在真实对象写入前发生断连。
    response_ok(upload(items[0]))
    archived = response_ok(member.patch(url, json={'archived': True, 'expected_revision': space['revision']}))
    response_ok(upload(items[0]))
    assert upload(items[1]).status_code == 409
    response_ok(member.patch(url, json={'archived': False, 'expected_revision': archived['revision']}))
    original_put = object_storage().put_object
    def disconnected(*args, **kwargs):
        raise ConnectionError('injected temporary network disconnect')
    monkeypatch.setattr(object_storage(), 'put_object', disconnected)
    assert upload(items[1]).status_code == 503
    states = {i['relative_path']: i['status'] for i in response_ok(member.get(base))['items']}
    assert states == {'设计/说明.pdf': 'completed', '实测/说明.pdf': 'failed'}
    monkeypatch.setattr(object_storage(), 'put_object', original_put)
    # 第二次在实际写对象与元数据提交之间故障，补偿并复用同一预留 ID。
    from app.services import project_workspaces as service
    original_add = service.add_entry
    def interrupt_after_put(*args, **kwargs):
        if kwargs.get('asset') is not None:
            from app.core.errors import fail
            fail(503, 'TEST_INTERRUPTED', '模拟对象写入后中断')
        return original_add(*args, **kwargs)
    monkeypatch.setattr(service, 'add_entry', interrupt_after_put)
    assert upload(items[1]).status_code == 503
    monkeypatch.setattr(service, 'add_entry', original_add)
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(upload, [items[0], items[1], items[1]]))
    assert all(reply.status_code == 200 for reply in replies), [r.text for r in replies]
    result = response_ok(member.get(base))
    assert result['status'] == 'completed'
    entries = response_ok(member.get(url + '/entries?q=说明'))['items']
    assert {entry['relative_path'] for entry in entries} == set(materials)
    for entry in entries:
        assert member.get('/api/v1/files/' + entry['file_id'] + '/download').content == materials[entry['relative_path']]
    with Session(owner_engine) as db:
        assert db.scalar(select(func.count()).select_from(FileAsset).where(FileAsset.org_id == environment.org_ids[0])) == 2
    wrong = member.put(base+'/items/'+items[0]['item_id'], files={'file': ('说明.pdf', b'changed')})
    assert wrong.status_code == 409


def test_parallel_publication_same_name_and_replay(environment):
    member = environment.client('one_member')
    workspace_id = response_ok(member.post(API, json={'name': '并发交付', 'client_request_id': str(uuid4())}))['id']
    ids = [response_ok(member.post('/api/v1/files', files={'file': ('报告.md', f'版本{i}'.encode())}))['id'] for i in (1, 2)]
    who = environment.accounts['one_member']
    barrier = Barrier(2)
    def publish(i):
        with SessionFactory.begin() as db:
            set_memory_scope(db, who.org_id, who.member_id)
            asset = db.get(FileAsset, UUID(ids[i]))
            barrier.wait(10)
            return str(publish_file(db, workspace_id, asset, None, None, 'test:'+ids[i]).id)
    with ThreadPoolExecutor(2) as pool:
        entry_ids = list(pool.map(publish, (0, 1)))
    url = API + '/' + workspace_id + '/entries'
    results = response_ok(member.get(url, params={'artifacts': True}))
    assert {r['name'] for r in results['items']} == {'报告.md', '报告 (2).md'}
    assert len(set(entry_ids)) == 2
    response_ok(member.delete(url+'/'+entry_ids[0]))
    with SessionFactory.begin() as db:
        set_memory_scope(db, who.org_id, who.member_id)
        asset = db.get(FileAsset, UUID(ids[0]))
        assert str(publish_file(db, workspace_id, asset, None, None, 'test:'+ids[0]).id) == entry_ids[0]
    assert response_ok(member.get(url, params={'artifacts': True}))['total'] == 1
