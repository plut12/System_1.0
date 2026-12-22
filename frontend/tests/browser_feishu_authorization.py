"""用本机 Vue 和拦截的弹窗页面验证个人应用两步授权及企业网页授权。"""
import json
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = ns['BASE'].rstrip('/')
origin = urlsplit(base)
assert origin.scheme in ('http', 'https') and origin.hostname in ('127.0.0.1', 'localhost')
manifest = ns['ROOT'] / 'backend/app/integrations/catalog/feishu/manifest.json'
template = {**json.loads(manifest.read_text(encoding='utf-8')), 'availability': 'available'}
template['examples'] = [e for e in template['examples'] if e['action'] == 'read_calendar']
service = {
    'id': 'feishu', 'kind': 'feishu', 'name': '飞书', 'description': template['description'],
    'auth_mode': 'personal', 'revision': 'fixture', 'connection': None,
    'actions': [{'key': 'read_calendar', 'name': '查看日程', 'audience': '本人', 'effect': 'read'}],
}
register = 'https://open.feishu.cn/page/cli?user_code=' + uuid4().hex
login = 'https://accounts.feishu.cn/oauth/v1/device/verify?user_code=' + uuid4().hex
oauth = 'https://accounts.feishu.cn/open-apis/authen/v1/authorize'
attempts, cancelled, errors = [], [], []
state = {'case': '', 'callbacks': 0, 'polls': 0}


def challenge(ident, stage):
    return {'operation_id': ident, 'stage': stage, 'url': register if stage == 'register' else login,
            'interval': 2, 'status': 'ready'}


def connected(ident):
    service['connection'] = {'id': ident, 'status': 'connected', 'account_label': '测试成员', 'last_used_at': None}


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    if request.url in (register, login, oauth):
        assert request.method == 'GET'
        if request.url == oauth:
            body = ('<button id="grant">模拟同意</button><script>document.querySelector("button").onclick=()=>'
                    'location.replace("' + base + '/integrations/callback?code="+crypto.randomUUID()+'
                    '"&state="+crypto.randomUUID())</script>')
        else:
            body = '<p>确认个人应用</p>' if request.url == register else '<p>核对用户授权</p>'
        route.fulfill(content_type='text/html; charset=utf-8', body=body)
        return
    if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
        errors.append('unexpected external request')
        route.abort()
        return
    if not url.path.startswith('/api/'):
        route.continue_()
        return
    path = url.path.removeprefix('/api/v1')
    if path == '/tools':
        route.fulfill(json=[])
    elif path == '/integrations/catalog':
        route.fulfill(json={'items': [service], 'templates': [template], 'devices': []})
    elif path == '/integrations/feishu/connect':
        personal = service['auth_mode'] in ('personal', 'cli')
        assert request.method == 'POST' and request.post_data_json == (
            {'revision': 'fixture', 'personal_app': True} if personal else {'revision': 'fixture'})
        attempts.append(str(uuid4()))
        state['polls'] = 0
        if personal:
            route.fulfill(json=challenge(attempts[-1], 'login' if service['connection'] else 'register'))
        else:
            route.fulfill(json={'operation_id': attempts[-1], 'url': oauth})
    elif path == '/integrations/callback':
        assert request.method == 'POST' and not url.query and set(request.post_data_json) == {'code', 'state'}
        state['callbacks'] += 1
        if state['case'] == 'stale-callback':
            route.fulfill(json={'id': 'feishu', 'operation_id': attempts[-2]})
        else:
            connected(attempts[-1])
            route.fulfill(json={'id': 'feishu', 'operation_id': attempts[-1]})
    elif path.startswith('/integrations/operations/'):
        ident = attempts[-1]
        operation = '/integrations/operations/' + ident
        receipt = {'id': ident, 'service': 'feishu'}
        assert not url.query and request.post_data is None
        if path == operation + '/cancel':
            assert request.method == 'POST'
            cancelled.append(ident)
            if state['case'] == 'cancel-error':
                route.fulfill(status=503, json={})
            else:
                route.fulfill(json={**receipt, 'status': 'cancelled'})
        elif path == operation + '/feishu':
            assert request.method == 'POST' and service['auth_mode'] in ('personal', 'cli')
            state['polls'] += 1
            if state['case'] == 'stale-stage':
                route.fulfill(json=challenge(attempts[-2], 'login'))
            elif state['case'] == 'stale-done':
                route.fulfill(json={**receipt, 'id': attempts[-2], 'status': 'done'})
            elif state['case'] == 'denied':
                route.fulfill(json={**receipt, 'status': 'expired', 'reason': 'denied'})
            elif state['case'] == 'retry' and state['polls'] == 1:
                route.fulfill(status=503, json={})
            elif state['case'] == 'done':
                connected(ident)
                route.fulfill(json={**receipt, 'status': 'done'})
            else:
                route.fulfill(json=challenge(ident, 'login'))
        else:
            assert path == operation and request.method == 'GET' and service['auth_mode'] == 'oauth'
            route.fulfill(json={**receipt, 'status': 'done' if service['connection'] else 'ready'})
    elif path.startswith('/integrations/') or request.method != 'GET' and path != '/auth/refresh':
        errors.append('unexpected operation')
        route.fulfill(status=403, json={})
    else:
        ns['handle'](route)


with sync_playwright() as playwright:
    expect.set_options(timeout=12000)
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(service_workers='block', reduced_motion='reduce')
    context.route('**/*', handle)
    context.on('page', lambda p: p.on('pageerror', lambda err: errors.append(type(err).__name__)))
    page = context.new_page()
    page.set_default_timeout(15000)
    auth = page.locator('.auth-info')
    detail = page.locator('.feishu-dialog')

    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    def open_popup(label, marker):
        with page.expect_popup() as popup:
            button(label).click()
        expect(popup.value.get_by_text(marker)).to_be_visible()
        return popup.value

    page.goto(base + '/agents?tab=tools')
    button('连接').click()
    first = '前往飞书确认个人应用'
    expect(button(first)).to_be_visible()
    assert not attempts
    state['case'] = 'cancel-error'
    child = open_popup(first, '确认个人应用')
    button('取消').click()
    expect(page.get_by_text('暂时无法确认取消结果', exact=False)).to_be_visible()
    assert cancelled == attempts and child.is_closed()

    # 窗口仍开时复用同一窗口进入第二步。主动取消只撤销当前操作。
    state['case'] = 'cancel'
    button('连接').click()
    child = open_popup(first, '确认个人应用')
    expect(child.get_by_text('核对用户授权')).to_be_visible()
    with page.expect_response('**/operations/*/cancel') as response:
        button('取消').click()
    expect(auth).to_have_count(0)
    assert response.value.ok and cancelled == attempts and child.is_closed() and not service['connection']

    # 在同一弹窗重试。中途进度和终态都不得接收另一操作号的结果。
    button('连接').click()
    for case in ('stale-stage', 'stale-done'):
        state['case'] = case
        child = open_popup(first, '确认个人应用')
        with page.expect_response('**/operations/*/cancel') as response:
            expect(auth.get_by_role('alert')).to_contain_text('无法核对本次授权')
        expect(button(first)).to_be_visible()
        assert response.value.ok and child.is_closed() and cancelled == attempts and not service['connection']
    cancelled_before_retry = cancelled.copy()
    state['case'] = 'denied'
    open_popup(first, '确认个人应用')
    expect(auth.get_by_role('alert')).to_contain_text('未获得所需权限')
    assert not service['connection']
    state['case'] = 'retry'
    child = open_popup(first, '确认个人应用')
    child.close()
    expect(auth).to_contain_text('正在重试')
    expect(button('继续飞书授权')).to_be_visible()
    before = attempts.copy()
    child = open_popup('继续飞书授权', '核对用户授权')
    assert attempts == before and state['polls'] >= 2
    state['case'] = 'done'
    expect(detail).to_contain_text('测试成员')
    assert child.is_closed() and not state['callbacks']

    # 原绑定过期后只申请用户授权，确认前不创建新操作。
    service['connection']['status'] = 'expired'
    page.reload()
    button('重新连接').click()
    expect(auth).to_contain_text('原账号')
    assert attempts == before
    child = open_popup('前往飞书授权', '核对用户授权')
    expect(detail).to_contain_text('测试成员')
    assert child.is_closed() and service['connection']['id'] != before[-1]

    # 官方 CLI 需用户阅读权限范围并主动勾选，完成两步确认后回到原技能。
    cli = {'key': 'lark-calendar', 'title': '日历', 'description': '查看日程空闲时间'}
    service.update(auth_mode='cli', cli_ready=True, connection=None, cli_skills=[cli])
    service['actions'].append({'key': cli['key'], 'name': cli['title'], 'effect': 'read', 'audience': '本人'})
    state['case'] = 'cli'
    before = attempts.copy()
    page.reload()
    button('查看飞书详情').click()
    button('官方技能 · 1').click()
    button('选择日历').click()
    expect(auth).to_contain_text('--recommend')
    expect(auth).to_contain_text('读取、写入和发送')
    expect(button(first)).to_be_disabled()
    assert attempts == before
    auth.get_by_role('checkbox').check()
    child = open_popup(first, '确认个人应用')
    expect(child.get_by_text('核对用户授权')).to_be_visible()
    state['case'] = 'done'
    expect(page.get_by_label('飞书任务要求')).to_be_visible()
    assert child.is_closed() and len(attempts) == len(before) + 1
    assert urlsplit(page.url).query.endswith('action=lark-calendar')
    service['connection']['status'] = 'expired'
    page.goto(base + '/agents?tab=tools')
    button('重新连接').click()
    expect(auth).to_contain_text('原有的飞书 CLI 配置')
    expect(button('前往飞书授权')).to_be_disabled()
    button('取消').click()
    service['actions'].pop()

    # 企业应用首次连接直接打开网页。原窗口忽略错误回调并可凭本人操作号继续查验。
    service.update(auth_mode='oauth', connection=None)
    page.reload()
    state['case'] = 'stale-callback'
    child = open_popup('连接', '模拟同意')
    child.locator('#grant').click()
    expect(child.get_by_role('status')).to_contain_text('连接完成')
    assert child.url == base + '/integrations/callback'
    child.close()
    expect(auth).to_contain_text('仍在等待授权结果')
    connected(attempts[-1])
    expect(detail).to_contain_text('测试成员')
    service['connection'] = None
    page.reload()
    state['case'] = 'oauth'
    child = open_popup('连接', '模拟同意')
    child.locator('#grant').click()
    expect(detail).to_contain_text('测试成员')
    assert child.is_closed() and state['callbacks'] == 2 and cancelled == cancelled_before_retry
    assert not errors, errors
    browser.close()
    print('PASS: Feishu registration, resume, matching, cancellation, retry, reconnect, CLI consent and OAuth.')
