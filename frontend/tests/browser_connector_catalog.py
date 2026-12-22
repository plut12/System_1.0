"""隔离接口下检查公开模板、GitHub 登录、回调关联、轮询、取消和管理范围。"""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = ns['BASE']
assert urlsplit(base).hostname in ('127.0.0.1', 'localhost')
external = 'https://github.com/login/oauth/authorize'
service = {
    'id': 'github', 'name': 'GitHub', 'kind': 'github', 'connection': None,
    'description': '查看仓库中开放的 PR。', 'revision': 'initial', 'approved_model_ids': ['model-1'],
    'actions': [{'key': 'list_open_prs', 'name': '查看 PR 列表', 'audience': '已选仓库', 'effect': 'read'}],
}
template = {
    'id': 'github', 'name': 'GitHub', 'category': '研发协作', 'availability': 'pending',
    'description': '查看开放 PR。', 'setup': '请管理员配置 GitHub App。',
    'examples': [{'action': 'get_pr_summary', 'draft': '查看变更规模'},
                 {'action': 'list_open_prs', 'draft': '按最近更新时间列出 PR'}],
}
other = dict(template, id='feishu', name='飞书', category='办公', examples=[], description='读取文档。',
             setup='请管理员配置飞书。')
state = {'started': 0, 'callbacks': 0, 'cancelled': 0, 'polls': 0, 'mode': 'popup', 'status': 'ready'}
errors = []


def connected():
    service['connection'] = {
        'id': 'account', 'status': 'connected', 'account_label': '测试身份', 'last_used_at': None,
    }
    state['status'] = 'done'


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    if request.url == external:
        route.fulfill(content_type='text/html; charset=utf-8', body='<button id="agree">模拟同意</button>'
                      '<button id="deny">拒绝</button><script>'
                      'agree.onclick=()=>location.replace("' + base + '/integrations/callback?code="+'
                      'crypto.randomUUID()+"&state="+crypto.randomUUID());'
                      'deny.onclick=()=>location.replace("' + base + '/integrations/callback?error=access_denied")'
                      '</script>')
        return
    if url.netloc != urlsplit(base).netloc:
        errors.append('unexpected external request')
        return route.abort()
    if not url.path.startswith('/api/v1/'):
        return route.continue_()
    path = url.path.removeprefix('/api/v1')
    operation = f"op-{state['started']}"
    if path == '/tools':
        route.fulfill(json=[])
    elif path in ('/integrations/catalog', '/integrations'):
        items = [service] if template['availability'] == 'available' else []
        route.fulfill(json={'templates': [template, other], 'items': items, 'devices': []})
    elif path == '/integrations/admin':
        details = {'key': 'get_pr_summary', 'name': '查看变更规模', 'effect': 'read', 'audience': '已选仓库'}
        row = dict(service, actions=service['actions'] + [details], enabled=False, stale=False,
                   approved_actions=[], member_ids=[], model_ids=[])
        route.fulfill(json={'items': [row], 'members': [], 'models': [{'id': 'model-1', 'name': '内部模型'}],
                            'configuration_issues': ['飞书云文档 尚未配置。']})
    elif path == '/integrations/github/connect':
        assert request.post_data_json == {'revision': 'initial'}
        state['started'] += 1
        state['status'] = 'ready'
        target = external if state['mode'] != 'bad' else external + '/elsewhere'
        if state['mode'] == 'local':
            target += '?redirect_uri=https%3A%2F%2Fhaigong.localhost%3A18443%2Fintegrations%2Fcallback'
        route.fulfill(json={'url': target, 'operation_id': f"op-{state['started']}"})
    elif path == '/integrations/callback':
        assert not url.query and set(request.post_data_json) == {'code', 'state'}
        state['callbacks'] += 1
        connected()
        route.fulfill(json={'id': 'github', 'operation_id': operation})
    elif path == '/integrations/operations/' + operation + '/cancel':
        assert request.method == 'POST'
        state['cancelled'] += 1
        state['status'] = 'cancelled'
        route.fulfill(json={'id': operation, 'service': 'github', 'status': state['status']})
    elif path == '/integrations/operations/' + operation:
        state['polls'] += 1
        if state['mode'] == 'poll':
            connected()
        route.fulfill(json={'id': operation, 'service': 'github', 'status': state['status']})
    else:
        ns['handle'](route)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1280, 'height': 840}, reduced_motion='reduce')
    context.route('**/*', handle)
    page = context.new_page()
    page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
    page.set_default_timeout(10000)
    page.set_default_navigation_timeout(45000)
    expect.set_options(timeout=15000)
    dialog = page.get_by_role('dialog')

    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    def oauth(trigger=None):
        started = state['started']
        with page.expect_popup() as child:
            (trigger if trigger is not None else button('连接')).click()
        expect(child.value.locator('#agree')).to_be_visible()
        expect(dialog.locator('input[type=password]')).to_have_count(0)
        expect(dialog).to_contain_text('等待GitHub授权')
        expect(button('前往GitHub授权')).to_have_count(0)
        assert state['started'] == started + 1
        return child.value

    page.goto(base + '/agents?tab=tools')
    expect(page.get_by_text('待管理员开通', exact=True)).to_have_count(2)
    expect(button('连接')).to_have_count(0)
    button('研发协作').click()
    expect(button('查看飞书详情')).to_have_count(0)
    button('查看GitHub详情').click()
    expect(dialog).to_contain_text(template['setup'])
    expect(dialog).to_contain_text('查看变更规模')
    expect(button('查看变更规模')).to_have_count(0)
    assert not state['started']
    page.set_viewport_size({'width': 320, 'height': 780})
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    assert dialog.evaluate('d=>d.scrollWidth<=d.clientWidth+1')
    page.keyboard.press('Escape')
    page.set_viewport_size({'width': 1280, 'height': 840})
    button('接入管理').click()
    page.get_by_text('部署配置检查', exact=False).click()
    expect(page.get_by_text('飞书云文档 尚未配置。')).to_be_visible()
    button('配置GitHub').click()
    page.get_by_label('启用此服务').check()
    page.get_by_label('全组织', exact=True).check()
    page.get_by_label('查看变更规模', exact=False).check()
    expect(button('核对变更')).to_be_disabled()
    page.get_by_label('查看 PR 列表', exact=False).check()
    expect(button('核对变更')).to_be_disabled()
    dialog.locator('.n-base-selection').click()
    page.locator('.n-base-select-option').get_by_text('内部模型').click()
    page.keyboard.press('Escape')
    expect(button('核对变更')).to_be_enabled()
    page.get_by_label('查看 PR 列表', exact=False).uncheck()
    expect(button('核对变更')).to_be_disabled()
    page.keyboard.press('Escape')

    template.update(availability='available', setup='')
    page.reload()
    button('查看GitHub详情').click()
    expect(dialog).not_to_contain_text('查看变更规模')
    button('按最近更新时间列出 PR').click()
    page.wait_for_url('**/?integration=github&example=1')
    expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('按最近更新时间列出 PR')
    assert state['started'] == 0
    page.goto(base + '/agents?tab=tools')
    state['mode'] = 'bad'
    button('连接').click()
    expect(dialog.get_by_role('alert')).to_contain_text('连接未完成')
    button('取消').click()
    state['mode'] = 'popup'
    button('查看GitHub详情').click()
    oauth(dialog.get_by_role('button', name='连接', exact=True)).locator('#deny').click()
    expect(dialog.get_by_role('alert')).to_contain_text('授权未完成')
    button('取消').click()
    page.evaluate('() => { window.savedOpen = window.open; window.open = () => null }')
    button('连接').click()
    expect(dialog.get_by_role('alert')).to_contain_text('浏览器阻止了授权窗口')
    assert state['started'] == 2
    page.evaluate('() => { window.open = window.savedOpen }')
    oauth(button('前往GitHub授权'))
    with page.expect_request('**/operations/op-3/cancel'):
        button('取消').click()
    expect(dialog).to_have_count(0)
    assert state['callbacks'] == 0 and state['cancelled'] == 3
    state['mode'] = 'poll'
    oauth().close()
    expect(button('去试试')).to_be_visible()
    assert state['polls'] >= 1
    service['connection'] = None
    state['mode'] = 'local'
    page.reload()
    with page.expect_request('**/operations/op-5/cancel'):
        button('连接').click()
    expect(dialog.get_by_role('link', name='本机 HTTPS 工作台')).to_have_attribute(
        'href', 'https://haigong.localhost:18443/agents?tab=tools')
    expect(button('前往GitHub授权')).to_have_count(0)
    button('取消').click()
    state['mode'] = 'popup'
    page.reload()
    oauth().locator('#agree').click()
    expect(button('去试试')).to_be_visible()
    assert state['callbacks'] == 1
    button('查看GitHub详情').click()
    button('按最近更新时间列出 PR').click()
    page.wait_for_url('**/?integration=github&example=1')
    assert parse_qs(urlsplit(page.url).query) == {'integration': ['github'], 'example': ['1']}
    assert not ns['STARTS'] and not ns['CREATES'] and not errors, errors
    browser.close()
    print('PASS: templates, policy, direct GitHub card/detail, blocked popup retry, denial, cancel, poll, draft routing, 320px.')
