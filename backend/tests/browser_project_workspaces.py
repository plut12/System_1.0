"""工作空间的真实 Vue/Chromium 操作，API 使用同一测试组织的 FastAPI、PostgreSQL 与 MinIO。"""
import re
import socket
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles
from app.core.config import get_settings
from app.main import app


API = '/api/v1/workspaces'
ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / 'artifacts' / 'project-workspaces'


@pytest.fixture
def isolated_http(monkeypatch):
    # 以相同源提供前端构建与真实 API，保留浏览器 Cookie 和 multipart 文件字节。
    dist = ROOT / 'frontend' / 'dist'
    assert (dist / 'index.html').is_file(), '请在 frontend 下运行 npm run build'
    static = StaticFiles(directory=dist)
    async def web(scope, receive, send):
        path = scope['path']
        if path.startswith('/api/'):
            await app(scope, receive, send)
        elif path.startswith('/assets/') or '.' in path.rsplit('/', 1)[-1]:
            await static(scope, receive, send)
        else:
            await FileResponse(dist / 'index.html')(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        origin = f'http://127.0.0.1:{port}'
        settings = get_settings()
        monkeypatch.setattr(settings, 'allowed_origins', [*settings.allowed_origins, origin])
        server = uvicorn.Server(uvicorn.Config(web, host='127.0.0.1', port=port, log_level='error', lifespan='off'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        try:
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            assert server.started
            yield origin
        finally:
            server.should_exit = True
            thread.join(10)


@pytest.fixture
def workbench(environment, isolated_http):
    client = environment.client('one_member')
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 900}, reduced_motion='reduce')
        page.set_default_timeout(8000)
        page.context.add_cookies([{'name':'hg_refresh','value':client.cookies['hg_refresh'],'domain':'127.0.0.1','path':'/api/v1/auth'}])
        page.goto(isolated_http + '/', timeout=60000, wait_until='domcontentloaded')
        expect(page.locator('.chat-composer')).to_be_visible(timeout=40000)
        yield page, client
        browser.close()


def workspace(client, name):
    response = client.post(API, json={'client_request_id': str(uuid4()), 'name': name})
    assert response.status_code == 201, response.text
    return response.json()['id']


def test_exclusive_toolbar_draft_and_expert_inheritance(workbench):
    page, client = workbench
    a = workspace(client, '验收项目 A')
    b = workspace(client, '验收项目 B')
    plus = page.get_by_role('button', name='添加资料', exact=True)
    trigger = page.locator('.ws-trigger')
    mode = page.get_by_role('button', name=re.compile('^切换对话模式'))
    panels = [page.get_by_role('menu', name='添加内容'), page.get_by_role('dialog', name='选择工作空间'),
              page.get_by_role('dialog', name='选择模式'), page.get_by_role('dialog', name='执行权限设置')]
    permission = page.locator('.permission-mode')
    hint = page.get_by_text('可添加文件、切换模式、选择专家、技能、使用知识库', exact=True)

    def open_over_hover(button, panel):
        page.mouse.move(4, 4)
        plus.hover()
        # 保留光标并越过提示的 350ms 延迟，覆盖已显示提示和重新打开计时器两种情况。
        page.wait_for_timeout(450)
        button.focus()
        button.press('ArrowDown')
        expect(panel).to_be_visible()
        page.wait_for_timeout(500)
        expect(hint).to_be_hidden()
    for width, height in [(1440, 900), (375, 812)]:
        page.set_viewport_size({'width': width, 'height': height})
        for idx, button in [(0, plus), (1, trigger), (3, permission), (1, trigger), (2, mode)]:
            # The workspace popup opens above its trigger, in front of the upper mode button.
            if button is mode:
                button.focus()
                button.press('ArrowDown')
            else:
                button.click()
            for position, panel in enumerate(panels):
                if idx == position:
                    expect(panel).to_be_visible()
                else:
                    expect(panel).to_be_hidden()
        page.keyboard.press('Escape')
        expect(mode).to_be_focused()
        plus.focus()
        plus.press('ArrowDown')
        add_items = panels[0].get_by_role('menuitem')
        expect(add_items.first).to_be_focused()
        page.keyboard.press('ArrowDown')
        expect(add_items.nth(1)).to_be_focused()
        page.keyboard.press('Escape')
        expect(panels[0]).to_be_hidden()
        expect(plus).to_be_focused()
        for current, next_mode, key in [('仅问答 Ask', '规划 Plan', 'ArrowDown'), ('规划 Plan', '仅问答 Ask', 'ArrowUp')]:
            open_over_hover(mode, panels[2])
            expect(panels[2].get_by_role('button', name=current)).to_be_focused()
            page.keyboard.press(key)
            expect(panels[2].get_by_role('button', name=next_mode)).to_be_focused()
            page.keyboard.press('Enter')
            expect(mode).to_have_attribute('aria-label', '切换对话模式，当前'+next_mode.split()[0])
            expect(mode).to_be_focused()
        trigger.focus()
        trigger.press('ArrowDown')
        search = page.get_by_role('searchbox', name='搜索工作空间')
        expect(search).to_be_focused()
        search.fill('验收项目 A')
        target = panels[1].get_by_role('button', name='验收项目 A', exact=True)
        expect(target).to_be_visible()
        search.press('ArrowDown')
        expect(target).to_be_focused()
        page.keyboard.press('Enter')
        expect(trigger).to_have_attribute('aria-label', '选择工作空间，当前验收项目 A')
        expect(trigger).to_be_focused()
        open_over_hover(trigger, panels[1])
        expect(target).to_have_attribute('aria-pressed', 'true')
        expect(panels[1].get_by_role('button', name='不使用工作空间')).to_be_visible()
        bounds = panels[1].bounding_box()
        assert bounds and bounds['x'] >= -1 and bounds['x']+bounds['width'] <= width+1
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(ARTIFACTS / f'workspace-picker-{width}.png'))
        page.keyboard.press('Escape')
        expect(trigger).to_be_focused()
        page.reload()
        expect(trigger).to_have_attribute('aria-label', '选择工作空间，当前验收项目 A')
        # 下一轮再次验证从无绑定开始的快捷菜单与按键选择。
        trigger.click()
        panels[1].get_by_role('button', name='不使用工作空间', exact=True).click()
        expect(trigger).to_have_attribute('aria-label','选择工作空间，当前不使用工作空间')
    page.set_viewport_size({'width': 1440, 'height': 900})
    history = page.get_by_role('region', name='空间', exact=True)
    for ident, name in [(b, '验收项目 B'), (a, '验收项目 A')]:
        with page.expect_response(lambda res: res.url.endswith('/conversations') and res.request.method == 'POST') as reply:
            history.get_by_role('button', name='在 '+name+' 新建会话', exact=True).click()
        detail = reply.value.json()
        assert detail['project_workspace_id'] == ident
        page.wait_for_url('**/chat/'+detail['id'])
        expect(trigger).to_have_attribute('aria-label','选择工作空间，当前'+name)
    plus.click()
    page.get_by_role('menuitem', name='选择专家').click()
    with page.expect_response(lambda res: res.url.endswith('/conversations') and res.request.method == 'POST') as reply:
        page.get_by_role('option', name=re.compile('^召唤')).first.click()
    child = reply.value.json()
    assert child['agent_key'] and child['project_workspace_id'] == a
    page.wait_for_url('**/chat/'+child['id'])
    page.reload()
    expect(trigger).to_have_attribute('aria-label','选择工作空间，当前验收项目 A')


def test_directory_upload_and_original_download(workbench, tmp_path):
    page, client = workbench
    local = tmp_path / '海况'
    for name, content in [('实测', b'%PDF-data'), ('设计', b'%PDF-design')]:
        (local/name).mkdir(parents=True)
        (local/name/'说明.pdf').write_bytes(content)
    trigger = page.locator('.ws-trigger')
    trigger.click()
    page.get_by_role('button', name='新建工作空间').click()
    page.get_by_placeholder('例如：海上风机基础复核').fill('海况')
    page.get_by_role('button', name='创建', exact=True).click()
    expect(trigger).to_have_attribute('aria-label','选择工作空间，当前海况')
    trigger.click()
    page.get_by_role('button', name='查看空间文件与产物').click()
    page.get_by_role('button', name='导入文件夹', exact=True).click()
    page.locator('input[type=file][webkitdirectory]').set_input_files(str(local))
    upload = page.get_by_role('button', name='开始导入')
    expect(upload).to_be_enabled()
    upload.click()
    expect(page.get_by_text('实测/说明.pdf · 已完成', exact=False)).to_be_visible()
    expect(page.get_by_text('设计/说明.pdf · 已完成', exact=False)).to_be_visible()
    page.get_by_role('button', name='完成', exact=True).click()
    page.get_by_role('textbox', name='在项目中搜索文件').fill('说明')
    expect(page.get_by_text('实测/说明.pdf', exact=True)).to_be_visible()
    expect(page.get_by_text('设计/说明.pdf', exact=True)).to_be_visible()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS/'workspace-imported-files.png'))
    space = client.get(API,params={'q':'海况'}).json()['items'][0]
    rows = client.get(f"{API}/{space['id']}/entries",params={'q':'说明'}).json()['items']
    for row in rows:
        assert client.get('/api/v1/files/'+row['file_id']+'/download').content == (local/row['relative_path']).read_bytes()
    page.get_by_role('button', name='引用到输入框 说明.pdf').first.click()
    expect(page.locator('.draft-attachment')).to_contain_text('说明.pdf')


def test_browser_directory_reopen_and_reference_one_version(workbench):
    page, client = workbench
    # Chromium supplies real, persistable directory handles from its origin-private test filesystem.
    # Only the OS chooser is replaced. IndexedDB, directory traversal and the upload API are real.
    directory_fixture = """async name => {
      const parent = await (await navigator.storage.getDirectory()).getDirectoryHandle(name, {create: true})
      const dir = await parent.getDirectoryHandle('现场目录', {create: true})
      const docs = await dir.getDirectoryHandle('测量', {create: true})
      for (const [filename, data] of [['记录.txt', 'original reading'], ['未选.txt', 'private']]) {
        const writable = await (await docs.getFileHandle(filename, {create: true})).createWritable()
        await writable.write(data)
        await writable.close()
      }
      window.showDirectoryPicker = async opts => {
        if (opts.mode !== 'read') throw Error('unexpected directory grant')
        return dir
      }
    }"""
    panel = page.get_by_role('region', name='浏览器本地目录')
    trigger = page.locator('.ws-trigger')

    def open_folder():
        trigger.click()
        page.get_by_role('button', name='打开本地文件夹').click()

    def view_directory():
        trigger.click()
        page.get_by_role('button', name='查看空间文件与产物').click()
        expect(panel).to_be_visible()

    page.evaluate("""window.showDirectoryPicker = () => new Promise((_, reject) => {
      window.cancelDirectoryPicker = () => reject(new DOMException('cancel', 'AbortError'))
    }); true""")
    input_box = page.get_by_role('textbox', name='输入内容', exact=True)
    submit = page.locator('.composer-submit')
    input_box.fill('选择完成后再发送')
    expect(submit).to_be_enabled()
    submitted = []
    page.on('request', lambda req: submitted.append(req.url) if req.method == 'POST' and req.url.endswith('/conversations') else None)
    open_folder()
    expect(submit).to_be_disabled()
    input_box.press('Enter')
    expect(input_box).to_have_value('选择完成后再发送')
    assert submitted == []
    page.evaluate('window.cancelDirectoryPicker()')
    expect(submit).to_be_enabled()
    input_box.fill('')
    expect(trigger).to_have_attribute('aria-label', '选择工作空间，当前不使用工作空间')
    assert client.get(API).json()['total'] == 0
    page.evaluate(directory_fixture, 'first')
    open_folder()
    expect(trigger).to_have_attribute('aria-label', '选择工作空间，当前现场目录')
    expect(panel).to_be_hidden()
    expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_be_focused()
    first = client.get(API).json()['items'][0]['id']
    entries = f'{API}/{first}/entries'
    assert client.get(entries).json()['total'] == 0
    view_directory()
    panel.get_by_role('button', name='测量', exact=True).click()
    def lose_upload_response(route):
        assert route.fetch().ok
        route.abort()
    page.route('**/imports/*/items/*', lose_upload_response, times=1)
    panel.get_by_role('button', name='引用本地文件 记录.txt').click()
    expect(panel.get_by_role('alert')).to_be_visible()
    panel.get_by_role('button', name='引用本地文件 记录.txt').click()
    expect(page.locator('.draft-attachment')).to_contain_text('记录.txt')
    rows = client.get(entries, params={'q': '.txt'}).json()['items']
    assert [item['relative_path'] for item in rows] == ['测量/记录.txt']
    assert client.get('/api/v1/files/' + rows[0]['file_id'] + '/download').content == b'original reading'

    page.reload()
    view_directory()
    panel.get_by_role('button', name='测量', exact=True).click()
    panel.get_by_role('button', name='引用本地文件 记录.txt').click()
    expect(panel).to_be_hidden()
    assert client.get(entries, params={'q': '.txt'}).json()['total'] == 1
    removed = client.delete(entries + '/' + rows[0]['id'])
    assert removed.is_success
    view_directory()
    panel.get_by_role('button', name='测量', exact=True).click()
    panel.get_by_role('button', name='引用本地文件 记录.txt').click()
    expect(panel).to_be_hidden()
    restored = client.get(entries, params={'q': '.txt'}).json()['items']
    assert len(restored) == 1
    assert restored[0]['id'] != rows[0]['id'] and restored[0]['file_id'] == rows[0]['file_id']
    draft_sources = page.evaluate("""() => Object.keys(sessionStorage)
      .filter(key => key.startsWith('haigong:conversation-draft:'))
      .flatMap(key => JSON.parse(sessionStorage[key]).attachments || [])""")
    assert any(file.get('workspace_entry_id') == restored[0]['id'] for file in draft_sources)

    page.evaluate(directory_fixture, 'first')
    open_folder()
    expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_be_focused()
    assert client.get(API).json()['total'] == 1
    page.evaluate(directory_fixture, 'second')
    def lose_create_response(route):
        if route.request.method == 'POST' and ' · ' in route.request.post_data_json['name']:
            assert route.fetch().ok
            route.abort()
        else:
            route.continue_()
    page.route('**/api/v1/workspaces', lose_create_response)
    open_folder()
    expect(page.get_by_text('无法连接服务，请检查后端是否启动')).to_be_visible()
    assert client.get(API).json()['total'] == 2
    expect(trigger).to_have_attribute('aria-label', '选择工作空间，当前现场目录')
    page.unroute('**/api/v1/workspaces', lose_create_response)
    open_folder()
    expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_be_focused()
    assert client.get(API).json()['total'] == 2
    expect(trigger).not_to_have_attribute('aria-label', '选择工作空间，当前现场目录')
