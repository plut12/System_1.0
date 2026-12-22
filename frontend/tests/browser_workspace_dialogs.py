"""直接进入能力中心，在隔离接口下验证工作空间侧栏、文件抽屉和嵌套弹窗。"""
from argparse import ArgumentParser
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def verify(base, screenshots=None):
    assert urlsplit(base).hostname in ('127.0.0.1', 'localhost', 'haigong.localhost')
    fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
    ns = {'__file__': str(fixture)}
    exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
    space = dict(id='sample', name='补丁验证 · R09 · 20261216', revision=1, archived_at=None,
                 conversation_count=1, last_used_at=ns['NOW'])
    doc = dict(id='report', name='阶段报告.md', size_bytes=1200, status='ready')
    entry = dict(id='entry', kind='file', file=doc, name=doc['name'], relative_path=doc['name'])
    ns['MESSAGES']['plain'] = [dict(id='m', content='项目资料', role='user', status='complete',
                                    created_at=ns['NOW'], attachments=[])]
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)

    def route_request(route):
        req = route.request
        if not req.url.startswith(base + '/'):
            return route.abort()
        url = urlsplit(req.url)
        if not url.path.startswith('/api/') and req.method == 'GET':
            return route.continue_()
        path = url.path.removeprefix('/api/v1')
        if path == '/conversations' and 'project_workspace_id=' in url.query:
            return route.fulfill(json=dict(items=[ns['CHATS']['expert']], total=1))
        responses = {
            '/workspaces/local-desktop': dict(available=native, base_path='D:/工作空间'),
            '/workspaces': dict(items=[space], total=1),
            '/workspaces/sample': space,
            '/workspaces/sample/local-folder': dict(status='unbound'),
            '/workspaces/sample/open-local-folder': dict(status='needs_binding', source='unknown'),
            '/workspaces/sample/entries': dict(items=[entry], total=1, page=1, page_size=30),
            '/workspaces/sample/connector': dict(writable=True, binding=dict(
                id='binding', status='connected', device_name='工作电脑', root_name='项目', online=True)),
            '/workspaces/sample/connector/files': dict(items=[], total=0, page=1, page_size=20),
            '/workspaces/import-options': dict(formats=['.md', '.pdf'], max_upload_bytes=10485760),
            '/conversations/plain/workspace-artifacts': dict(items=[dict(doc, name='B'*120+'.md')]),
            '/files': dict(items=[dict(doc, name='A'*120+'.md')], total=1, page=1, page_size=20),
            '/files/report/preview': dict(doc, content='# 阶段报告\n\n' + '进度记录\n\n'*60),
        }
        if path in responses:
            return route.fulfill(json=responses[path])
        return ns['handle'](route)

    def button(text, root):
        return root.get_by_role('button', name=text, exact=True)

    def menu_item(text):
        button(space['name'], page).hover()
        button(space['name'] + ' 的更多操作', page).click()
        page.get_by_role('menuitem', name=text, exact=True).click()

    def check(title, close='取消', limit=480, *, label=None):
        dialog = page.locator('.n-modal:is(.n-card, .n-dialog)').filter(has_text=title)
        expect(dialog).to_be_visible()
        dialog.hover(trial=True)
        box = dialog.bounding_box()
        footer = dialog.locator('.n-card__footer button')
        buttons = [b.bounding_box() for b in footer.all()]
        if screenshots:
            page.mouse.move(1, 1)
            dialog.screenshot(path=screenshots / f'{width}-{label or title}.png')
        print(width, title, round(box['width']), round(box['height']), flush=True)
        assert box['width'] <= min(limit, width-24) and box['height'] <= height-20, box
        assert abs(2*box['x'] + box['width'] - width) < 2 and abs(2*box['y'] + box['height'] - height) < 2
        assert dialog.evaluate("""el => [el, ...el.querySelectorAll('.n-card-content, .n-card__footer')]
            .every(node => node.scrollWidth <= node.clientWidth + 1)""")
        if buttons:
            last = buttons[-1]
            assert 12 <= box['x'] + box['width'] - last['x'] - last['width'] <= 26
            assert last['y'] + last['height'] <= box['y'] + box['height']
            for a, b in zip(buttons, buttons[1:]):
                assert b['x'] >= a['x'] + a['width'] + 8 or b['y'] >= a['y'] + a['height'] + 8
        if close is False:
            return dialog
        if close:
            button(close, dialog).click()
        else:
            dialog.locator('.n-card-header__close').click()
        expect(dialog).to_be_hidden()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width, height in [(1865, 949), (390, 844), (320, 480)]:
            for native in (True, False):
                page = browser.new_page(viewport=dict(width=width, height=height), reduced_motion='reduce',
                                        service_workers='block')
                page.set_default_timeout(6000)
                page.route('**/*', route_request)
                page.on('pageerror', lambda e: ns['ERRORS'].append(str(e)))
                page.goto(base + '/agents', wait_until='networkidle')
                if width < 760:
                    button('打开导航', page).click()
                if native:
                    menu_item('从列表中移除')
                    check('从列表中移除')
                    menu_item('重命名')
                    check('重命名空间')
                    page.locator('.ws-heading:visible').hover()
                    button('新建工作空间', page).click()
                    check('新建工作空间')
                    menu_item('打开文件夹')
                    check('关联空间文件夹')
                else:
                    menu_item('打开文件夹')
                    drawer = page.locator('.n-drawer').filter(has=button('空间文件', page))
                    expect(button('归档空间', drawer)).to_be_visible()
                    for trigger, title, close in [
                        ('改名', '重命名空间', '取消'), ('归档空间', '归档空间', '取消'),
                        ('新建目录', '新建目录', '取消'), ('从文件空间添加', '从文件空间添加', '取消'),
                        ('导入文件夹', '导入本地文件夹', '关闭'), ('移除 阶段报告.md', '从空间移除', '取消'),
                    ]:
                        button(trigger, drawer).click()
                        check(title, close, label='文件抽屉-' + title)
                    drawer.get_by_text(doc['name'], exact=True).click()
                    check(doc['name'], None, 820)
                    space['archived_at'] = ns['NOW']
                    button('刷新', drawer).click()
                    button('恢复空间', drawer).click()
                    check('恢复空间')
                    space['archived_at'] = None
                    button('本地目录', drawer).click()
                    button('解除目录绑定', drawer).click()
                    check('解除目录绑定')

                    page.goto(base + '/', wait_until='networkidle')
                    page.evaluate('window.showDirectoryPicker = undefined')
                    page.locator('.ws-trigger').click()
                    button('打开本地文件夹', page.locator('.ws-menu')).click()
                    check('连接本地文件夹')

                    page.goto(base + '/chat/plain', wait_until='networkidle')
                    if width < 760:
                        button('打开导航', page).click()
                    page.get_by_role('link', name='普通问答', exact=True).hover()
                    button('普通问答 的更多操作', page).click()
                    page.get_by_role('menuitem', name='移入工作空间').click()
                    picker = check('选择工作空间', False)
                    button(space['name'], picker).click()
                    switch = check('切换到', False)
                    button('移动当前会话', switch).click()
                    expect(button('确认移动', switch)).to_be_enabled()
                    check('切换到', label='确认移动')
                    if width < 760:
                        button('打开导航', page).click()
                    menu_item('从列表中移除')
                    check('从列表中移除', label='聊天页-从列表中移除')
                page.close()
        assert not ns['UNEXPECTED'] and not ns['ERRORS'], (ns['UNEXPECTED'], ns['ERRORS'])
        browser.close()


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    verify(args.base_url.rstrip('/'), args.screenshots)
