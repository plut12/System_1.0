"""在隔离接口上验证 GitHub 仓库选择、实时任务、失败重试和材料互斥。"""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = ns['BASE']
example = '按时间列出开放 PR，补充变更规模。'
service = {
    'id': 'github', 'name': 'GitHub', 'kind': 'github', 'revision': 'v1', 'description': '只读查询 PR。',
    'approved_model_ids': ['model-1'],
    'actions': [{'key': key, 'name': key, 'effect': 'read', 'audience': '本人'}
                for key in ('list_open_prs', 'get_pr_summary')],
    'connection': {'id': 'binding', 'account_label': '测试绑定', 'status': 'connected'},
}
templates = [{
    'id': 'github', 'availability': 'available',
    'examples': [{'action': 'list_open_prs', 'draft': '列出 PR。'},
                 {'action': 'get_pr_summary', 'draft': example}],
}]
ns['STATE']['start_status'] = 'completed'
errors, submissions, requests = [], [], []
state = {'case': 'normal'}
external = 'https://github.com/login/oauth/authorize'
auth_calls = []


def handle(route):
    url = urlsplit(route.request.url)
    if route.request.url == external:
        route.fulfill(content_type='text/html', body='<button id="agree">Mock GitHub</button>')
        return
    if url.netloc != urlsplit(base).netloc:
        errors.append('unexpected external request')
        route.abort()
        return
    if not url.path.startswith('/api/v1/'):
        route.continue_()
        return
    path = url.path.removeprefix('/api/v1')
    if path == '/integrations/catalog':
        route.fulfill(json={'items': [service], 'templates': templates, 'devices': []})
    elif path == '/integrations/github/connect':
        assert route.request.post_data_json == {'revision': 'v1'}
        auth_calls.append(path)
        route.fulfill(json={'url': external, 'operation_id': 'chat-op'})
    elif path == '/integrations/operations/chat-op':
        route.fulfill(json={'id': 'chat-op', 'service': 'github', 'status': 'done' if service['connection'] else 'ready'})
    elif path == '/integrations/github/resources':
        query = parse_qs(url.query)
        assert route.request.method == 'GET' and query['connection_id'] == ['binding']
        page = int(query['page'][0])
        requests.append(page)
        if state['case'] == 'empty':
            route.fulfill(json={'items': [], 'has_more': False})
        elif state['case'] == 'expired':
            route.fulfill(status=409, json={'error': {'code': 'INTEGRATION_EXPIRED', 'message': '过期'}})
        else:
            route.fulfill(json={'items': [{'id': str(page), 'name': 'team/project-' + str(page)}], 'has_more': page == 1})
    elif path.startswith('/integrations/'):
        errors.append('unexpected material request')
        route.fulfill(status=403, json={})
    elif path.endswith('/task-runs'):
        submissions.append(route.request.post_data_json)
        if len(submissions) == 1:
            route.fulfill(status=503, json={'error': {'message': '模拟任务提交失败'}})
        else:
            ns['handle'](route)
            ns['STATE']['messages_fail_next'] = False
            run = next(iter(ns['RUNS'].values()))
            run['actions'] = [{'id': 'step', 'name': 'github_list_open_prs', 'kind': 'tool', 'status': 'completed',
                               'result': {'repository': 'team/project-1', 'page': 1, 'has_more': False, 'items': [
                                   {'number': 13, 'title': '同步项目状态', 'author': 'test',
                                    'url': 'https://github.com/team/project-1/pull/13'}]}}]
            answer = ns['MESSAGES'][run['conversation_id']][-1]
            answer.update(status='complete', content='已列出开放 PR。')
            answer['run']['integration'] = {'id': 'grant', 'mode': 'live', 'service': 'github',
                                            'action': 'list_open_prs', 'resource': 'team/project-1'}
    elif path in ('/tools', '/skills'):
        route.fulfill(json=[])
    else:
        ns['handle'](route)


with sync_playwright() as playwright:
    expect.set_options(timeout=15000)
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1360, 'height': 840}, reduced_motion='reduce')
    context.route('**/*', handle)
    page = context.new_page()
    page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
    page.set_default_timeout(15000)
    page.set_default_navigation_timeout(45000)

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    def select_github():
        button('添加资料').click()
        page.get_by_role('menuitem', name='使用连接器', exact=True).click()
        page.get_by_label('选择服务').select_option('github')

    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    repo = page.get_by_label('本次使用的仓库')
    attach = button('用于本次任务')
    remove = button('移除本次外部来源')
    details = page.get_by_role('checkbox', name='允许查看 PR 详情及变更规模')
    page.goto(base + '/')
    draft.fill('保留原草稿')
    connected = service['connection']
    service['connection'] = None
    page.goto(base + '/?integration=github&example=1')
    button('切换到规划模式').click()
    expect(button('连接GitHub')).to_be_visible()
    expect(draft).to_have_value('保留原草稿\n' + example)
    assert not requests and not submissions and not auth_calls
    with page.expect_popup() as popup:
        button('连接GitHub').click()
    expect(popup.value.locator('#agree')).to_be_visible()
    expect(button('前往GitHub授权')).to_have_count(0)
    assert len(auth_calls) == 1
    service['connection'] = connected
    popup.value.close()
    expect(repo).to_be_visible()
    expect(draft).to_have_value('保留原草稿\n' + example)
    assert not submissions and not ns['CREATES']
    expect(attach).to_be_disabled()
    expect(details).to_be_checked()
    repo.select_option('1')
    button('下一页').click()
    expect(attach).to_be_disabled()
    repo.select_option('2')
    attach.click()
    expect(page.locator('.source-pill')).to_contain_text('team/project-2')
    assert requests == [1, 2] and not submissions
    page.wait_for_url(base + '/')
    page.reload()
    expect(page.locator('.source-pill')).to_contain_text('team/project-2')
    expect(page.locator('.sources')).to_have_count(0)
    assert requests == [1, 2]
    remove.click()
    state['case'] = 'empty'
    select_github()
    expect(page.locator('.sources')).to_contain_text('暂无可访问的仓库')
    button('返回草稿').click()
    state['case'] = 'expired'
    select_github()
    button('重新连接GitHub').click()
    expect(button('前往GitHub授权')).to_be_visible()
    expect(page.locator('.auth-info')).to_contain_text('原账号')
    assert len(auth_calls) == 1
    button('取消').click()
    button('返回草稿').click()
    state['case'] = 'normal'
    page.set_viewport_size({'width': 340, 'height': 770})
    select_github()
    expect(details).not_to_be_checked()
    repo.select_option('1')
    assert page.locator('.sources').evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
    attach.click()
    button('规划并执行').click()
    expect(page.get_by_text('模拟任务提交失败', exact=False).first).to_be_visible()
    expect(remove).to_be_visible()
    expect(draft).to_have_value('保留原草稿\n' + example)
    page.reload()
    expect(page.locator('.source-pill')).to_contain_text('team/project-1')
    button('规划并执行').click()
    expect(remove).to_have_count(0)
    assert len(ns['CREATES']) == 1 and len(submissions) == 2
    assert submissions[0]['client_request_id'] == submissions[1]['client_request_id']
    for body in submissions:
        assert body['connector_selections'] == [
            {'service': 'github', 'binding_id': 'binding', 'resource_ids': ['1'], 'actions': ['list_open_prs']}]
        assert 'integration_source_id' not in body
    page.reload()
    expect(page.locator('.live-repository')).to_contain_text('team/project-1')
    expect(button('登记或发送')).to_have_count(0)
    page.locator('.execution-toggle').click()
    link = page.get_by_role('link', name='#13 同步项目状态')
    expect(link).to_be_visible()
    expect(link).to_have_attribute('href', 'https://github.com/team/project-1/pull/13')
    assert not errors, errors
    browser.close()
    print('PASS GitHub example, scope, pagination, expiry, 340px, draft recovery and retry.')
