"""在构建后的工作台验证桌面目录的配对、状态和引用交互，设备响应由测试控制。"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
SPACE = {'id': 'space-a', 'name': '海试项目', 'revision': 1, 'archived_at': None}
WORKSPACE = '/workspaces/space-a'
CONNECTOR = WORKSPACE + '/connector'
PATH = '设计/载荷说明.pdf'
FILE = {'id': 'file-a', 'name': '载荷说明.pdf', 'size_bytes': 2083, 'status': 'ready'}
NODE = {'id': 'node-a', 'relative_path': PATH, 'size_bytes': FILE['size_bytes'], 'sha256': 'a' * 64,
        'entry_id': None, 'file_id': None}
DEVICE = {'id': 'binding-a', 'status': 'connected', 'device_name': '现场电脑', 'root_name': '风机试验',
          'online': False, 'last_sync_at': '2026-12-03T03:00:00Z', 'pending_writes': 1, 'conflicts': 0}


def collection(items):
    return {'items': items, 'page': 1, 'total': len(items), 'page_size': 20}


@contextmanager
def serve_dist():
    dist = ROOT / 'frontend' / 'dist'
    assert (dist / 'index.html').exists(), '请先在 frontend 目录运行 npm run build'

    class QuietFiles(SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietFiles, directory=str(dist)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def check(browser, base, width, readonly=False):
    context = browser.new_context(viewport={'width': width, 'height': 850}, reduced_motion='reduce')
    context.grant_permissions(['clipboard-read', 'clipboard-write'], origin=base)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    state = {'binding': dict(DEVICE) if readonly else None, 'ready': False, 'reads': [], 'unlinked': False,
             'write_state': 'pending'}
    now = datetime.now(timezone.utc)
    artifact = {'id': 'output-entry', 'kind': 'file', 'source_kind': 'artifact', 'name': '复核报告.md',
                'relative_path': '复核报告.md', 'file': {**FILE, 'id': 'output', 'name': '复核报告.md'}}

    def handle(route):
        url = urlsplit(route.request.url)
        path = url.path.removeprefix('/api/v1')
        method = route.request.method
        write = {'status': state['write_state'], 'actual_path': '复核报告（冲突副本）.md'
                 if state['write_state'] == 'conflict' else None, 'error_code': None}
        if path == '/auth/refresh':
            value = {'access_token': 'ui-fixture'}
        elif path == '/auth/me':
            value = {'id': 'user-a', 'org': {'id': 'tenant', 'name': '海试'}, 'membership_id': 'member-a',
                     'username': 'test', 'display_name': '验收成员', 'authz_version': 1,
                     'permissions': ['chat:use', 'files:read'] + ([] if readonly else ['files:write'])}
        elif path == '/conversations/options':
            value = {'models': [], 'skills': [], 'knowledge': {'available': False, 'items': []},
                     'generation_available': False, 'max_attachments': 10, 'ask_file_qa': True}
        elif path == '/workspaces':
            value = collection([SPACE])
        elif path == WORKSPACE:
            value = SPACE
        elif path == WORKSPACE + '/entries':
            value = collection([{**artifact, 'writeback': write}] if state['binding'] else [])
        elif path == CONNECTOR and method == 'GET':
            value = {'binding': state['binding'], 'writable': not readonly}
        elif path == CONNECTOR + '/pairing' and method == 'POST':
            state['binding'] = {**DEVICE, 'status': 'pairing'}
            value = {'pairing_code': 'TEST-8123', 'expires_at': (now + timedelta(minutes=10)).isoformat()}
        elif path == CONNECTOR and method == 'DELETE':
            assert parse_qs(url.query)['binding_id'] == ['binding-a']
            state.update(binding=None, unlinked=True)
            value = {'ok': True}
        elif path == CONNECTOR + '/files':
            value = collection([{**NODE, **({'file_id': 'file-a', 'entry_id': 'entry-a'} if state['ready'] else {})}])
        elif path == CONNECTOR + '/files/node-a/read' and method == 'POST':
            assert not readonly and route.request.post_data_json == {'sha256': NODE['sha256']}
            state['reads'].append('node-a')
            value = {'status': 'synced', 'file_id': 'file-a', 'entry_id': 'entry-a', 'file': FILE} if state['ready'] else {'status': 'pending'}
        elif path == CONNECTOR + '/writes':
            value = collection([{**write, 'id': 'job-a', 'relative_path': artifact['name'], 'updated_at': now.isoformat()}])
        else:
            assert not path.startswith(CONNECTOR), (path, method)
            value = collection([])
        route.fulfill(json=value)

    page.route('**/api/v1/**', handle)
    page.goto(base)
    trigger = page.locator('.ws-trigger')
    if width == 1440:
        sidebar = page.locator('#desktop-navigation')
        disclosure = sidebar.get_by_role('button', name=SPACE['name'], exact=True)
        chats = sidebar.get_by_role('region', name=SPACE['name'] + '的会话')
        disclosure.focus()
        disclosure.press('Enter')
        expect(disclosure).to_have_attribute('aria-expanded', 'true')
        expect(chats).to_be_visible()
        disclosure.press('Enter')
        expect(disclosure).to_have_attribute('aria-expanded', 'false')
        expect(chats).to_be_hidden()
        expect(disclosure).to_be_focused()
    trigger.click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=SPACE['name'], exact=True).click()

    def open_files():
        trigger.click()
        page.get_by_role('button', name='查看空间文件与产物').click()

    def local_tab():
        page.get_by_role('button', name='本地目录', exact=True).click()
        return page.get_by_role('region', name='本地目录连接')

    open_files()
    panel = local_tab()
    if readonly:
        expect(panel.get_by_text(PATH)).to_be_visible()
        expect(panel.get_by_role('button', name='引用本机文件 '+PATH)).to_have_count(0)
        expect(panel.get_by_role('button', name='解除目录绑定')).to_have_count(0)
        expect(panel.get_by_role('button', name='生成配对码')).to_have_count(0)
    else:
        panel.get_by_role('button', name='生成配对码').click()
        expect(panel.get_by_text('TEST-8123')).to_be_visible()
        panel.get_by_role('button', name='复制配对码').click()
        assert page.evaluate('navigator.clipboard.readText()') == 'TEST-8123'
        expect(panel.get_by_role('link', name='下载桌面连接器')).to_have_attribute('href', '/downloads/haigong-directory-connector.pyz')
        if width == 1440:
            bundle = page.request.get(base + '/downloads/haigong-directory-connector.pyz')
            assert bundle.ok and bundle.body() == (ROOT / 'frontend/public/downloads/haigong-directory-connector.pyz').read_bytes()
        state['binding'] = dict(DEVICE)
        expect(panel.get_by_text('离线', exact=True)).to_be_visible(timeout=10000)
        panel.get_by_role('button', name='回写记录').click()
        expect(panel.get_by_text('已生成，待写回')).to_be_visible()
        state['write_state'] = 'conflict'
        state['binding'].update(online=True, conflicts=1, pending_writes=0)
        panel.get_by_role('button', name='刷新目录状态').click()
        expect(panel.get_by_text('有冲突，已保留两份')).to_be_visible()
        expect(panel.get_by_text('本机副本：复核报告（冲突副本）.md')).to_be_visible()
        panel.get_by_role('button', name='本机文件').click()
        expect(panel.get_by_text(PATH)).to_be_visible()
        assert state['reads'] == []
        panel.get_by_role('button', name='引用本机文件 '+PATH).click()
        expect(panel.get_by_role('button', name='取消自动引用')).to_be_visible()
        state['ready'] = True
        expect(page.locator('.draft-attachment')).to_contain_text('载荷说明.pdf', timeout=12000)
        assert len(state['reads']) >= 2
        open_files()
        page.get_by_role('button', name='产物', exact=True).click()
        expect(page.get_by_text('有冲突，已保留两份', exact=False)).to_be_visible()
        local_tab()
        expect(panel.get_by_text('在线', exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        output = ROOT / 'artifacts' / 'workspace-directory'
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / f'local-directory-{width}.png'))
        panel.get_by_role('button', name='解除目录绑定').click()
        page.get_by_role('button', name='取消', exact=True).click()
        assert not state['unlinked']
        panel.get_by_role('button', name='解除目录绑定').click()
        page.get_by_role('button', name='确认解除').click()
        expect(panel.get_by_role('button', name='生成配对码')).to_be_visible()
        assert state['unlinked']
    assert not errors, errors
    context.close()


if __name__ == '__main__':
    with serve_dist() as base, sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        for width in (1440, 375):
            check(browser, base, width)
        check(browser, base, 375, readonly=True)
        browser.close()
    print('PASS: desktop + 375px pairing, clipboard, offline queue, conflict paths, on-demand reference, unlink and read-only access')
