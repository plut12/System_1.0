"""Read an explicitly registered desktop folder on selection, scoped to the space owner."""
import os
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.workspaces import ProjectWorkspace
from app.services import local_desktop
from tests.authorization_helpers import member_body
from tests.test_connector_service import pair
from tests.test_project_workspace_conversations import data, make_space


def test_native_mention_scopes_versions_and_reads_only_one_file(environment, owner_engine, monkeypatch, tmp_path):
    base = tmp_path / 'managed'
    monkeypatch.setattr(local_desktop, 'managed_base', lambda: base)
    monkeypatch.setattr(local_desktop, 'registry_path', lambda: tmp_path / 'registry.sqlite3')
    monkeypatch.setattr(local_desktop, 'available', lambda _: False)
    member = environment.client('one_member')
    space = make_space(member, '工作目录')
    endpoint = f'/api/v1/workspaces/{space["id"]}/native-files'
    empty = {'items': [], 'has_more': False}
    assert data(member.get(endpoint)) == empty
    monkeypatch.setattr(local_desktop, 'available', lambda _: True)
    assert data(member.get(endpoint)) == empty
    assert not base.exists()
    with Session(owner_engine) as db:
        row = db.get(ProjectWorkspace, UUID(space['id']))
        local_desktop.register_created(row, 'managed')
        folder = local_desktop.registered_root(row)
    (folder / '资料').mkdir()
    document = folder / '资料' / '报告.txt'
    document.write_bytes(b'selected')
    (folder / 'other.md').write_bytes(b'untouched')
    (folder / 'script.exe').write_bytes(b'excluded')
    os.link(document, folder / 'linked.txt')
    assert not data(member.get(endpoint, params={'q': '报告'}))['items']
    (folder / 'linked.txt').unlink()
    disk = local_desktop.directory_files()
    opened = []
    reader = disk.regular_reader
    def track_reader(path):
        opened.append(path.name)
        return reader(path)
    monkeypatch.setattr(disk, 'regular_reader', track_reader)
    first = data(member.get(endpoint, params={'page_size': 1}))
    assert first['has_more'] and first['items'][0]['relative_path'] == 'other.md'
    second = data(member.get(endpoint, params={'page_size': 1, 'page': 2}))
    assert not second['has_more'] and second['items'][0]['relative_path'] == '资料/报告.txt'
    selected = second['items'][0]
    assert data(member.get(endpoint, params={'q': '资料/'}))['items'] == [selected]
    assert not opened
    for account in ['two_member', 'one_admin']:
        stranger = environment.client(account)
        assert stranger.get(endpoint).status_code == 404
        assert stranger.post(endpoint + '/read', json=selected).status_code == 404
    assert member.post(endpoint + '/read', json={**selected, 'relative_path': '../报告.txt'}).status_code == 409
    response = member.post(endpoint + '/read', json=selected)
    assert response.status_code == 200 and response.content == b'selected', response.content
    assert opened == ['报告.txt']
    document.write_bytes(b'changed version')
    assert member.post(endpoint + '/read', json=selected).status_code == 409
    folder.rename(folder.with_name('moved'))
    folder.mkdir()
    assert member.get(endpoint).status_code == 409


def test_connector_precedence_and_live_import_permission(environment, monkeypatch, tmp_path):
    monkeypatch.setattr(local_desktop, 'managed_base', lambda: tmp_path / 'managed')
    monkeypatch.setattr(local_desktop, 'registry_path', lambda: tmp_path / 'registry.sqlite3')
    monkeypatch.setattr(local_desktop, 'available', lambda _: True)
    member = environment.client('one_member')
    space = make_space(member, '设备与本机')
    target = next((tmp_path / 'managed').glob('*/设备与本机')) / '说明.txt'
    target.write_bytes(b'device independent desktop file')
    space_url = '/api/v1/workspaces/' + space['id']
    endpoint = space_url + '/native-files'
    selected = data(member.get(endpoint))['items'][0]
    _, binding = pair(member, space_url)
    assert data(member.get(endpoint)) == {'items': [], 'has_more': False}
    assert member.post(endpoint + '/read', json=selected).status_code == 404
    data(member.delete(space_url + '/connector', params={'binding_id': binding}))
    assert data(member.get(endpoint))['items'] == [selected]
    admin = environment.client('one_admin')
    role = data(admin.post('/api/v1/admin/roles', json={'code': 'mention-reader', 'name': '查看工作空间',
                                                        'permissions': ['chat:use', 'files:read']}))
    ident = environment.accounts['one_member'].member_id
    data(admin.patch('/api/v1/admin/users/' + str(ident), json=member_body(admin, ident, [role['id']])))
    assert member.get(endpoint).status_code == 403
    assert member.post(endpoint + '/read', json=selected).status_code == 403
