"""本机模式使用临时目录；桌面选择和资源管理器启动在 API 回归中可观测。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app
from app.services import local_desktop


API = '/api/v1/workspaces'
LOCAL = 'http://127.0.0.1:18000'
ORIGIN = 'http://127.0.0.1:15173'


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    base = tmp_path / '海工工作空间'
    default_base = local_desktop.managed_base
    opened, choices = [], []
    monkeypatch.setattr(get_settings(), 'local_desktop_enabled', True)
    monkeypatch.setattr(local_desktop, 'interactive_desktop', lambda: True)
    monkeypatch.setattr(local_desktop, 'managed_base', lambda: base)
    monkeypatch.setattr(local_desktop, 'registry_path', lambda: tmp_path / 'registry.sqlite3')
    monkeypatch.setattr(local_desktop, 'connector_state_path', lambda: tmp_path / 'connector.sqlite3')
    monkeypatch.setattr(local_desktop, 'choose_directory', lambda name: choices.pop(0))
    monkeypatch.setattr(local_desktop, 'reveal_directory', opened.append)
    return SimpleNamespace(base=base, default_base=default_base, opened=opened, choices=choices)


@pytest.fixture
def local_client(environment):
    clients = []

    def make(who='one_member', *, host='127.0.0.1', origin=ORIGIN):
        authenticated = environment.client(who)
        client = TestClient(app, base_url=LOCAL, client=(host, 44000), headers={
            'Authorization': authenticated.headers['Authorization'], 'Origin': origin,
        })
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


def create(client, name, source='managed', request_id=None):
    return client.post(API, json={'name': name, 'client_request_id': request_id or str(uuid4()), 'directory_source': source})


def open_folder(client, space_id, **params):
    return client.post(f'{API}/{space_id}/open-local-folder', json=params)


def pick(client, request_id=None):
    return client.post(API + '/pick-local-folder', json={'client_request_id': request_id or str(uuid4())})


def folder_status(client, ident):
    return client.get(f'{API}/{ident}/local-folder')


def test_default_root_uses_project_assets_and_preserves_registered_folders(desktop, local_client, tmp_path, monkeypatch):
    client = local_client()
    previous = create(client, '旧项目').json()['id']
    original, = desktop.base.rglob('旧项目')

    project = tmp_path / '项目根'
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(local_desktop, 'ROOT', project)
    monkeypatch.setattr(local_desktop, 'managed_base', desktop.default_base)
    expected = project / 'workspace-assets'
    assert client.get(API + '/local-desktop').json()['base_path'] == str(expected)

    current = create(client, '新项目').json()['id']
    created, = expected.rglob('新项目')
    assert created.is_dir() and folder_status(client, current).json()['path'] == str(created)
    assert open_folder(client, previous).json()['status'] == 'opened'
    assert desktop.opened == [original] and not list(expected.rglob('旧项目'))


def test_concurrent_pickers_share_one_physical_registration(desktop, local_client, tmp_path, monkeypatch):
    clients = [local_client(), local_client()]
    requests = [str(uuid4()), str(uuid4())]
    folder = tmp_path / '共享目录'
    folder.mkdir()
    both_open = Barrier(2, timeout=10)

    def choose(name):
        both_open.wait()
        return folder

    monkeypatch.setattr(local_desktop, 'choose_directory', choose)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(pick, clients, requests))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    ident, = {reply.json()['space']['id'] for reply in replies}
    assert clients[0].get(API).json()['total'] == 1
    with local_desktop._registry() as conn:
        assert conn.execute('SELECT COUNT(*) FROM folders').fetchone()[0] == 1
    for client, request_id in zip(clients, requests):
        assert pick(client, request_id).json()['space']['id'] == ident
        assert folder_status(client, ident).json()['path'] == str(folder)


def test_pick_keeps_actual_location_across_rename_archive_and_duplicate_names(desktop, local_client, tmp_path):
    client = local_client()
    first, second = tmp_path / '一组' / 'RAG', tmp_path / '二组' / 'RAG'
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    desktop.choices.extend([None, first, second, first, first])
    assert pick(client).json() == {'status': 'cancelled'}
    assert client.get(API).json()['total'] == 0
    request_id = str(uuid4())
    response = pick(client, request_id)
    assert response.status_code == 200, response.text
    space = response.json()['space']
    assert space['name'] == 'RAG'
    assert pick(client, request_id).json()['space'] == space
    ident = space['id']
    assert folder_status(client, ident).json() == {'status': 'bound', 'source': 'chosen', 'path': str(first)}
    another_id = str(uuid4())
    other = pick(client, another_id).json()['space']
    assert other['name'] == 'RAG · ' + another_id[:8] and other['id'] != ident
    assert folder_status(client, other['id']).json()['path'] == str(second)
    assert not desktop.base.exists() and not desktop.opened
    assert client.patch(f'{API}/{ident}', json={'name': '新显示名', 'expected_revision': 1}).status_code == 200
    replay = str(uuid4())
    reuse = pick(client, replay).json()['space']
    assert reuse['name'] == '新显示名' and reuse['id'] == ident
    assert pick(client, replay).json()['space'] == reuse
    for space_id in [other['id'], ident]:
        assert open_folder(client, space_id).json() == {'status': 'opened'}
    assert desktop.opened == [second, first]
    assert client.patch(f'{API}/{ident}', json={'archived': True, 'expected_revision': 2}).status_code == 200
    archived = pick(client).json()['space']
    assert archived['id'] == ident and archived['archived_at']
    assert not desktop.choices
    assert folder_status(local_client('one_admin'), ident).status_code == 404
    remote = local_client(host='192.0.2.20')
    assert folder_status(remote, ident).json() == {'status': 'unavailable'}
    assert pick(remote).status_code == 403


def test_legacy_open_is_passive_and_same_name_cannot_steal_another_binding(desktop, local_client, tmp_path):
    client = local_client()
    original = tmp_path / 'RAG'
    original.mkdir()
    desktop.choices.append(original)
    taken = pick(client).json()['space']['id']
    legacy = create(client, 'RAG · 12ab34cd', 'browser').json()['id']
    assert folder_status(client, legacy).json() == {'status': 'unbound', 'source': 'browser'}
    assert open_folder(client, legacy, browser_folder='RAG').json() == {
        'status': 'needs_binding', 'source': 'browser', 'reason': 'unbound'}
    assert not desktop.opened
    desktop.choices.append(original)
    response = open_folder(client, legacy, browser_folder='RAG', action='choose')
    assert response.status_code == 409 and response.json()['error']['code'] == 'LOCAL_FOLDER_IN_USE'
    assert folder_status(client, taken).json()['path'] == str(original)
    assert folder_status(client, legacy).json()['status'] == 'unbound'


def test_repair_after_disk_rename_checks_identity_without_automatic_picker(desktop, local_client, tmp_path):
    client = local_client()
    original = tmp_path / '原文件夹'
    original.mkdir()
    desktop.choices.append(original)
    ident = pick(client).json()['space']['id']
    moved = original.rename(tmp_path / '已移动')
    assert open_folder(client, ident).json() == {'status': 'needs_binding', 'source': 'chosen', 'reason': 'missing'}
    assert open_folder(client, ident, action='create').status_code == 409
    unrelated = tmp_path / '其他目录'
    unrelated.mkdir()
    desktop.choices.extend([unrelated, moved])
    assert open_folder(client, ident, action='choose').status_code == 409
    assert not desktop.opened
    assert open_folder(client, ident, action='choose').json()['status'] == 'opened'
    assert folder_status(client, ident).json()['path'] == str(moved)
    assert desktop.opened == [moved]


def test_picker_rechecks_permissions_after_return(desktop, local_client, environment, tmp_path, monkeypatch):
    from tests.authorization_helpers import member_body

    client, admin = local_client(), environment.client('one_admin')
    role = admin.post('/api/v1/admin/roles', json={
        'code': 'folder-reader', 'name': '仅打开工作空间', 'permissions': ['chat:use', 'files:read']}).json()
    member_id = environment.accounts['one_member'].member_id

    def revoke_before_return(name):
        response = admin.patch('/api/v1/admin/users/' + str(member_id), json=member_body(admin, member_id, [role['id']]))
        assert response.is_success
        return tmp_path

    monkeypatch.setattr(local_desktop, 'choose_directory', revoke_before_return)
    assert pick(client).status_code == 403
    assert client.get(API).json()['total'] == 0
    assert not desktop.opened and not local_desktop.registry_path().exists()


def test_managed_creation_replay_rename_and_member_scope(desktop, local_client):
    client = local_client()
    assert client.get(API + '/local-desktop').json()['available']
    request_id = str(uuid4())
    first = create(client, '结构复核', request_id=request_id)
    assert first.status_code == 201, first.text
    ident = first.json()['id']
    directory, = desktop.base.rglob('结构复核')
    assert directory.is_dir()
    (directory / '设计.txt').write_text('设计说明', encoding='utf-8')
    assert client.patch(f'{API}/{ident}', json={'expected_revision': 1, 'name': '设计复核'}).status_code == 200
    assert create(client, '结构复核', request_id=request_id).json()['id'] == ident
    assert open_folder(client, ident).json()['status'] == 'opened'
    assert desktop.opened == [directory]
    assert (directory / '设计.txt').is_file()
    assert not list(desktop.base.rglob('设计复核'))
    other = local_client('one_admin')
    assert open_folder(other, ident).status_code == 404
    different = create(other, '结构复核').json()['id']
    assert open_folder(other, different).json()['status'] == 'opened'
    assert desktop.opened[-1] != directory


def test_imported_directory_uses_selected_original_and_remembers_it(desktop, local_client, tmp_path):
    client = local_client()
    ident = create(client, '测试原件 · 12345678', 'browser').json()['id']
    assert not desktop.base.exists() or not list(desktop.base.rglob('测试原件*'))
    original = tmp_path / '测试原件'
    original.mkdir()
    params = {'browser_folder': original.name}
    assert open_folder(client, ident, **params).json()['status'] == 'needs_binding'
    desktop.choices.extend([None, original])
    assert open_folder(client, ident, action='choose', **params).json()['status'] == 'cancelled'
    assert not desktop.opened
    assert open_folder(client, ident, action='choose', **params).json()['status'] == 'opened'
    assert open_folder(client, ident).json()['status'] == 'opened'
    assert desktop.opened == [original, original]
    original.rename(tmp_path / '已移动')
    result = open_folder(client, ident)
    assert result.json() == {'status': 'needs_binding', 'reason': 'missing', 'source': 'browser'}
    assert folder_status(client, ident).json() == {'status': 'missing', 'source': 'browser'}
    assert len(desktop.opened) == 2 and not original.exists()


def test_existing_online_space_only_builds_on_explicit_choice(desktop, local_client, environment):
    legacy = create(environment.client('one_member'), '早期空间').json()['id']
    client = local_client()
    assert open_folder(client, legacy).json()['status'] == 'needs_binding'
    assert not desktop.opened
    assert open_folder(client, legacy, action='create').json()['status'] == 'opened'
    root, = desktop.opened
    assert root.is_dir() and root.is_relative_to(desktop.base)


def test_remote_creation_does_not_touch_desktop(desktop, local_client):
    for client in [local_client(host='192.0.2.20'), local_client(origin='https://example.invalid')]:
        assert client.get(API + '/local-desktop').json().get('available') is not True
    client = local_client(host='192.0.2.20')
    response = create(client, '远程项目')
    assert response.status_code == 201, response.text
    assert open_folder(client, response.json()['id']).status_code >= 400
    assert not desktop.opened
    assert not desktop.base.exists()
