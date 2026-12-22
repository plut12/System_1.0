"""在隔离的 Vue 页面验证工具发现、账号授权回调和组织审批，不访问任何真实服务。"""
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = ns['BASE']
service = {'id': 'docs', 'name': '飞书云文档', 'description': '从一篇云文档中提取待办事项。',
           'revision': 'first', 'kind': 'feishu', 'connection': None,
           'actions': [{'key': 'read', 'name': '读取指定文档', 'effect': 'read', 'audience': '本人'}]}
tracker = {'id': 'ledger', 'name': '项目台账', 'kind': 'mcp', 'description': '核对记录后将待办登记到当前项目。',
           'revision': 'second', 'connection': {'id': 'old', 'status': 'expired', 'account_label': '测试用户', 'last_used_at': None},
           'actions': [{'key': 'add', 'name': '新建待办', 'effect': 'create', 'audience': '项目成员'}]}
space = {'id': 'project', 'name': '近海风电项目', 'revision': 1, 'archived_at': None}
device = {'space': space, 'binding': {'id': 'device', 'status': 'connected', 'online': False,
          'pending_writes': 2, 'conflicts': 1, 'device_name': '勘测电脑', 'root_name': '图纸'}}
tools = [dict(key=key, name=name, direct_supported=direct, direct_available=direct, available=True,
              description=name, output_formats=[]) for key, name, direct in [
    ('web_search', '公开资料检索', True), ('read_file', '资料文件读取', True),
    ('csv_statistics', 'CSV 统计', True), ('export-docx', 'Word 文档导出', True),
    ('load_skill', '加载技能规程', False)]]
state = {'policy': None, 'callbacks': 0, 'disconnections': 0, 'forbidden': False, 'attempts': 0,
         'extra': False, 'member': False, 'stale': False}
errors = []
external = 'https://accounts.feishu.cn/open-apis/authen/v1/authorize'


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    if request.url == external:
        # 凭据及登录参数均不出示。由受控页面临时生成一次性占位数据。
        route.fulfill(content_type='text/html; charset=utf-8', body='<button id="grant">模拟同意</button>'
                      '<script>document.querySelector("button").onclick=()=>location.replace("'
                      + base + '/integrations/callback?code="+crypto.randomUUID()+"&state="+crypto.randomUUID())</script>')
        return
    if url.netloc != urlsplit(base).netloc:
        errors.append('unexpected external request')
        route.abort()
        return
    if not url.path.startswith('/api/v1/'):
        route.continue_()
        return
    path = url.path.removeprefix('/api/v1')
    if path == '/auth/me' and state['member']:
        route.fulfill(json={'id': 'normal', 'membership_id': 'other', 'username': 'ordinary', 'display_name': '普通成员',
                            'org': {'id': 'org', 'name': '测试项目组'}, 'is_system_admin': False,
                            'permissions': ['chat:use', 'agents:use']})
    elif path == '/tools':
        route.fulfill(json=tools)
    elif path in ('/integrations', '/integrations/catalog'):
        if state['forbidden']:
            route.fulfill(status=503, json={'error': {'message': '连接目录暂不可用'}})
        else:
            route.fulfill(json={'items': [service, tracker] if state['extra'] else [service], 'devices': [device], 'templates': []})
    elif path == '/integrations/ledger/connect':
        assert request.method == 'POST' and request.post_data_json['revision'] == 'second'
        assert bool(request.post_data_json.get('credential'))
        tracker['connection'].update(id='current', status='connected')
        route.fulfill(json={'id': 'ledger'})
    elif path == '/integrations/docs/connect':
        assert request.post_data_json == {'revision': 'first'}
        route.fulfill(json={'url': external})
    elif path == '/integrations/callback':
        assert not url.query and set(request.post_data_json) == {'code', 'state'}
        state['callbacks'] += 1
        service['connection'] = {'id': 'account', 'status': 'connected', 'account_label': '测试成员', 'last_used_at': None}
        route.fulfill(json={'id': 'docs'})
    elif path == '/integrations/docs/disconnect':
        assert request.post_data_json == {'connection_id': 'account'}
        service['connection'] = None
        state['disconnections'] += 1
        route.fulfill(json={'ok': True})
    elif path == '/integrations/admin':
        row = dict(**service, stale=False, enabled=False, approved_actions=[], member_ids=[], model_ids=[])
        if state['stale']:
            row.update(stale=True, enabled=True, approved_actions=['read'], model_ids=['model'])
        if state['attempts'] > 1:
            row.update(state['policy'])
            row.update(revision='updated', stale=False)
        route.fulfill(json={'items': [row], 'members': [{'id': 'member', 'name': '测试成员'}],
                           'models': [{'id': 'model', 'name': '内部模型'}]})
    elif path == '/integrations/docs/policy':
        state['attempts'] += 1
        state['policy'] = request.post_data_json
        if state['attempts'] == 1:
            route.fulfill(status=409, json={'error': {'message': '服务版本已变化'}})
        else:
            route.fulfill(json={'revision': 'updated'})
    elif path == '/workspaces/project':
        route.fulfill(json=space)
    elif path == '/workspaces/project/connector':
        route.fulfill(json={'binding': device['binding'], 'writable': True})
    elif path in ('/workspaces/project/connector/files', '/workspaces/project/entries'):
        route.fulfill(json={'items': [], 'total': 0, 'page': 1, 'page_size': 30})
    else:
        ns['handle'](route)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1366, 'height': 840})
    context.route('**/*', handle)
    page = context.new_page()
    page.on('pageerror', lambda e: errors.append(type(e).__name__))
    page.set_default_timeout(12000)

    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    def fits():
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        assert page.locator('[role=dialog]').evaluate_all('(xs)=>xs.every(x=>x.getBoundingClientRect().width<=window.innerWidth+1)')

    page.goto(base + '/agents?tab=tools')
    expect(button('连接')).to_be_visible()
    expect(page.get_by_text('加载技能规程')).to_have_count(0)
    expect(page.locator('.shortcut-grid button')).to_have_count(4)
    page.locator('.capability-header input').fill('会议纪要')
    expect(button('连接')).to_be_visible()
    expect(page.locator('.shortcut-grid button')).to_have_count(0)
    page.locator('.capability-header input').fill('')
    button('连接').click()
    button('取消').click()
    expect(page.get_by_role('dialog')).to_have_count(0)
    assert not state['callbacks']
    button('连接').click()
    with page.expect_popup() as popup:
        button('前往飞书授权').click()
    child = popup.value
    page.evaluate("window.postMessage({type:'haigong:integration-result',ok:true,id:'docs'},location.origin)")
    expect(page.get_by_text('等待飞书授权', exact=False)).to_be_visible()
    child.locator('#grant').click(timeout=10000)
    expect(button('去试试')).to_be_visible()
    assert state['callbacks'] == 1
    page.get_by_role('button', name='我的连接', exact=False).click()
    expect(page.get_by_text('测试成员', exact=False)).to_be_visible()
    expect(page.get_by_text('2 项待写回', exact=False)).to_be_visible()
    for width in (390, 320):
        page.set_viewport_size({'width': width, 'height': 780})
        fits()
        button('管理').click()
        expect(button('断开账号')).to_be_visible()
        fits()
        page.keyboard.press('Escape')
        expect(page.get_by_role('dialog')).to_have_count(0)
    button('管理').click()
    button('断开账号').click()
    button('取消').click()
    assert not state['disconnections']
    button('断开账号').click()
    button('确认断开').click()
    expect(button('管理')).to_have_count(0)
    assert state['disconnections'] == 1
    button('查看空间').click()
    expect(page.get_by_label('本地目录连接')).to_be_visible()
    page.keyboard.press('Escape')
    expect(page.locator('.n-drawer')).to_have_count(0)
    button('发现').click()
    fits()
    button('接入管理').click()
    button('配置飞书云文档').click()
    page.get_by_label('启用此服务').check()
    page.get_by_label('读取指定文档', exact=False).check()
    expect(button('核对变更')).to_be_disabled()
    page.get_by_label('全组织', exact=True).check()
    button('核对变更').click()
    expect(page.get_by_text('禁止将资料带入模型', exact=False)).to_be_visible()
    fits()
    assert not state['attempts']
    button('确认开放范围').click()
    expect(page.get_by_text('服务版本已变化', exact=False)).to_be_visible()
    expect(button('核对变更')).to_be_disabled()
    assert state['attempts'] == 1
    assert state['policy'] == {'enabled': True, 'revision': 'first', 'approved_actions': ['read'], 'model_ids': [], 'member_ids': []}
    state['stale'] = True
    button('重新加载').click()
    button('配置飞书云文档').click()
    expect(page.get_by_label('全组织', exact=True)).not_to_be_checked()
    expect(page.get_by_label('读取指定文档', exact=False)).not_to_be_checked()
    page.get_by_label('读取指定文档', exact=False).check()
    page.get_by_role('dialog').locator('.n-base-selection').first.click()
    page.locator('.n-base-select-option').get_by_text('测试成员').click()
    page.keyboard.press('Escape')
    button('核对变更').click()
    expect(page.get_by_text('禁止将资料带入模型', exact=False)).to_be_visible()
    button('确认开放范围').click()
    expect(button('配置飞书云文档')).to_be_visible()
    assert state['policy']['member_ids'] == ['member'] and not state['policy']['model_ids']
    page.keyboard.press('Escape')
    state['forbidden'] = True
    page.reload()
    expect(page.get_by_text('连接目录暂不可用', exact=False)).to_be_visible()
    expect(page.locator('.shortcut-grid button')).to_have_count(4)
    state['forbidden'] = False
    button('重试').click()
    expect(button('连接')).to_be_visible()
    page.goto(base + '/integrations/callback?error=access_denied')
    expect(page.get_by_text('连接未完成', exact=False)).to_be_visible()
    assert page.url == base + '/integrations/callback'
    assert state['callbacks'] == 1
    state['extra'] = True
    page.set_viewport_size({'width': 1450, 'height': 930})
    page.goto(base + '/agents?tab=tools')
    button('重新连接').click()
    expect(button('确认连接')).to_be_disabled()
    password = page.locator('input[type=password]')
    password.evaluate('(el)=>{ el.value=crypto.randomUUID(); el.dispatchEvent(new Event("input",{bubbles:true})) }')
    button('确认连接').click()
    expect(button('去试试')).to_be_visible()
    expect(password).to_have_count(0)
    if destination := os.environ.get('TOOL_TEST_ARTIFACTS'):
        folder = Path(destination)
        folder.mkdir(exist_ok=True, parents=True)
        page.wait_for_timeout(3500)
        page.screenshot(path=folder / 'catalog.png', full_page=True)
        page.set_viewport_size({'width': 320, 'height': 820})
        page.wait_for_timeout(300)
        fits()
        page.screenshot(path=folder / 'catalog-narrow.png', full_page=True)
    state['member'] = True
    page.reload()
    expect(button('去试试')).to_be_visible()
    expect(button('接入管理')).to_have_count(0)
    expect(button('查看空间')).to_have_count(0)
    assert not errors, errors
    browser.close()
    print('PASS: discovery, private connections, OAuth callback, disconnect, devices, policy review, retry, 320px.')
