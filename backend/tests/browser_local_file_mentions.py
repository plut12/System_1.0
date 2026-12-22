"""从 @ 候选直接引用浏览器原目录和桌面连接器的真实文件。"""
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from playwright.sync_api import expect
from sqlalchemy.orm import Session

from app.models.connectors import ConnectorBinding
from tests.browser_project_workspaces import isolated_http, workbench, workspace
from tests.test_local_directory_flow import invoke
from tests.test_project_workspace_conversations import data


def test_browser_directory_mention_reads_only_selected_version(workbench):
    page, member = workbench
    page.evaluate("""async () => {
      const root = await (await navigator.storage.getDirectory()).getDirectoryHandle('项目原目录', {create: true})
      const folder = await root.getDirectoryHandle('观测', {create: true})
      for (const [name, text] of [['读数.txt', 'reading 18.2'], ['未引用.txt', 'other']]) {
        const writable = await (await folder.getFileHandle(name, {create: true})).createWritable()
        await writable.write(text)
        await writable.close()
      }
      window.showDirectoryPicker = async () => root
    }""")
    page.locator('.ws-trigger').click()
    page.get_by_role('button', name='打开本地文件夹', exact=True).click()
    expect(page.locator('.ws-trigger')).to_contain_text('项目原目录')
    space_id = data(member.get('/api/v1/workspaces'))['items'][0]['id']
    entries = f'/api/v1/workspaces/{space_id}/entries'

    # A previously chosen directory may no longer be readable after reopening the browser.
    page.evaluate("""() => {
      window.directoryGrant = 'prompt'
      window.directoryPrompts = 0
      Object.defineProperty(FileSystemDirectoryHandle.prototype, 'queryPermission', {
        value: async () => window.directoryGrant, configurable: true,
      })
      Object.defineProperty(FileSystemDirectoryHandle.prototype, 'requestPermission', {
        value: async () => { window.directoryPrompts++; return 'denied' }, configurable: true,
      })
    }""")
    box = page.get_by_role('textbox', name='输入内容', exact=True)
    box.fill('@')
    options = page.get_by_role('listbox', name='可引用文件')
    allow = page.get_by_role('button', name='授权读取原目录', exact=True)
    expect(page.get_by_text('当前对话中暂无文件', exact=True)).to_be_visible()
    expect(allow).to_have_count(0)
    expect(options.get_by_role('option')).to_have_count(0)
    expect(page.locator('.file-mention-menu button')).to_have_count(0)
    assert page.evaluate('window.directoryPrompts') == 0
    box.press('Escape')
    # Hosted files remain available when the browser directory is inaccessible.
    hosted = data(member.post('/api/v1/files', files={'file': ('已有文件.txt', b'hosted')}))
    data(member.post(entries, json={'kind': 'file', 'file_id': hosted['id']}))
    page.evaluate("window.directoryGrant = 'denied'")
    box.fill('@已有')
    expect(options.get_by_role('option', name=re.compile('已有文件.txt'))).to_be_visible()
    expect(allow).to_have_count(0)
    box.press('Escape')
    page.evaluate("window.directoryGrant = 'granted'")
    box.fill('@')
    expect(options.get_by_role('option', name=re.compile('未引用.txt'))).to_be_visible()
    assert data(member.get(entries))['total'] == 1
    options.get_by_role('option', name=re.compile('读数.txt')).click()
    expect(page.locator('.draft-attachment')).to_contain_text('读数.txt')
    selected = data(member.get(entries, params={'q': '观测/'}))['items']
    assert [row['relative_path'] for row in selected] == ['观测/读数.txt']
    assert member.get('/api/v1/files/' + selected[0]['file_id'] + '/download').content == b'reading 18.2'
    assert page.evaluate('window.directoryPrompts') == 0


def test_connector_mention_waits_for_selected_version(workbench, isolated_http, tmp_path, owner_engine):
    page, member = workbench
    project = workspace(member, '连接器原目录')
    root, state = tmp_path / '原目录', tmp_path / '设备'
    (root / '观测').mkdir(parents=True)
    (root / '观测' / '读数.txt').write_bytes(b'reading 29')
    (root / '未引用.txt').write_bytes(b'other')
    endpoint = f'/api/v1/workspaces/{project}/connector'
    ticket = data(member.post(endpoint + '/pairing'))
    invoke(state, 'pair', '--server', isolated_http, '--code', ticket['pairing_code'], '--folder', root)
    invoke(state, 'run', '--once')
    with Session(owner_engine) as db, db.begin():
        db.get(ConnectorBinding, UUID(ticket['binding_id'])).last_seen_at = datetime.now(UTC) - timedelta(minutes=2)
    assert not data(member.get(endpoint))['binding']['online']
    page.locator('.ws-trigger').click()
    picker = page.get_by_role('dialog', name='选择工作空间')
    picker.get_by_role('button', name='连接器原目录', exact=True).click()
    expect(page.locator('.ws-trigger')).to_contain_text('连接器原目录')
    box = page.get_by_role('textbox', name='输入内容', exact=True)
    box.fill('@读数')
    options = page.get_by_role('listbox', name='可引用文件')
    choice = options.get_by_role('option', name=re.compile('读数.txt'))
    expect(choice).to_be_visible()
    assert all(not node['file_id'] for node in data(member.get(endpoint + '/files'))['items'])
    with page.expect_response(lambda r: r.url.endswith('/read') and r.request.method == 'POST') as read:
        choice.click()
    assert read.value.json()['status'] == 'pending'
    expect(page.get_by_text(re.compile('设备离线时，请在该设备上启动连接器'))).to_be_visible()
    invoke(state, 'run', '--once')
    expect(page.locator('.draft-attachment')).to_contain_text('读数.txt', timeout=15000)
    nodes = data(member.get(endpoint + '/files'))['items']
    chosen = next(node for node in nodes if node['relative_path'] == '观测/读数.txt')
    assert chosen['entry_id'] and member.get('/api/v1/files/' + chosen['file_id'] + '/download').content == b'reading 29'
    assert not next(node for node in nodes if node['relative_path'] == '未引用.txt')['file_id']

    box.fill('@未引用')
    with page.expect_response(lambda r: r.url.endswith('/read') and r.request.method == 'POST') as cancelled:
        options.get_by_role('option', name=re.compile('未引用.txt')).click()
    assert cancelled.value.json()['status'] == 'pending'
    box.press('Escape')
    expect(options).to_be_hidden()
    invoke(state, 'run', '--once')
    expect(page.locator('.draft-attachment')).to_have_count(1)
    expect(page.locator('.draft-attachment')).to_contain_text('读数.txt')
