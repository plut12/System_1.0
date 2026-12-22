"""只访问本地前端，拦截所有 API 验证外部操作预览、确认与结果核对。"""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
assert urlsplit(ns['BASE']).hostname in ('127.0.0.1', 'localhost')
reply = {'id': 'a-1', 'role': 'assistant', 'status': 'complete', 'content': '核查记录。不要发送附注。',
         'created_at': ns['NOW'], 'attachments': []}
ns['MESSAGES']['plain'] = [reply]
service = {'id': 'ledger', 'name': '项目台账', 'description': '登记或通知', 'kind': 'openapi', 'revision': '1',
           'connection': {'id': 'member', 'account_label': '测试成员', 'status': 'connected', 'last_used_at': None},
           'actions': [{'name': label, 'key': key, 'effect': key, 'audience': '项目组成员'}
                       for key, label in [('read', '查阅'), ('create', '登记'), ('send', '通知')]]}
operations = {}
previews, sent, lookups, external = [], [], [], []


def handle(route):
    parts = urlsplit(route.request.url)
    if parts.hostname not in ('127.0.0.1', 'localhost'):
        external.append(parts.hostname)
        return route.abort()
    path = parts.path
    if not path.startswith('/api/v1/'):
        return route.continue_()
    if path == '/api/v1/integrations':
        route.fulfill(json={'items': [service, {**service, 'id': 'unused', 'name': '未连接台账', 'connection': None}],
                            'devices': []})
    elif path == '/api/v1/tools':
        route.fulfill(json=[])
    elif path == '/api/v1/integrations/ledger/preview':
        data = route.request.post_data_json
        previews.append(data)
        assert data['message_id'] == 'a-1' and data['connection_id'] == 'member'
        ident = str(len(previews))
        operations[ident] = {'id': ident, 'service': 'ledger', 'action': data['action'],
                             'receipt': None, 'created_at': ns['NOW'], 'status': 'ready'}
        route.fulfill(json={**operations[ident], 'content': data['content'], 'target': data['target'],
                            'account_label': '测试成员', 'audience': '项目组成员', 'effect': data['action'],
                            'message_id': data['message_id'], 'digest': ident * 64,
                            'expires_at': '2099-01-01T00:00:00Z'})
    elif path == '/api/v1/integrations/operations':
        route.fulfill(json={'items': list(operations.values())})
    elif path.startswith('/api/v1/integrations/operations/'):
        ident = path.split('/')[5]
        operation = operations[ident]
        if path.endswith('/confirm'):
            assert route.request.method == 'POST'
            assert route.request.post_data_json == {'digest': ident * 64}
            sent.append(ident)
            if operation['action'] == 'send':
                operation.update(status='unknown')
                route.abort()
                return
            operation.update(status='done', receipt='记录编号 712')
        else:
            assert route.request.method == 'GET'
            lookups.append(ident)
        route.fulfill(json=operation)
    else:
        ns['handle'](route)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 390, 'height': 844}, reduced_motion='reduce')
    page.set_default_timeout(10000)
    page.set_default_navigation_timeout(45000)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.route('**/*', handle)
    page.goto(ns['BASE'] + '/chat/plain')
    dialog = page.get_by_role('dialog').filter(has=page.locator('.write-form'))
    button = lambda label: page.get_by_role('button', name=label, exact=True)

    def open_write(action):
        button('分享').click()
        button('通过连接器登记或发送').click()
        dialog.get_by_label('选择服务').select_option('unused')
        expect(dialog).to_contain_text('尚未连接账号')
        dialog.get_by_label('选择服务').select_option('ledger')
        expect(dialog.get_by_label('选择操作').locator('option')).to_have_count(3)
        dialog.get_by_label('选择操作').select_option(action)
        expect(dialog.get_by_label('待提交正文')).to_have_value('')
        dialog.get_by_label('目标标识').fill('invalid target')
        dialog.get_by_label('原回复').evaluate('(field) => field.setSelectionRange(0,4)')
        button('使用选中段落').click()
        expect(dialog.get_by_label('待提交正文')).to_have_value('核查记录')
        expect(button('预览操作')).to_be_disabled()
        dialog.get_by_label('目标标识').fill('project-102')
        button('预览操作').click()
        expect(dialog).to_contain_text('项目组成员')
        expect(dialog).to_contain_text('测试成员')
        expect(dialog).to_contain_text('project-102')
        expect(dialog).not_to_contain_text('不要发送附注')
        assert previews[-1]['content'] == '核查记录'
        assert not dialog.evaluate('(d) => d.scrollWidth > d.clientWidth + 1')

    open_write('create')
    button('取消并保留回复').click()
    expect(dialog).to_have_count(0)
    assert not sent
    open_write('create')
    button('返回修改').click()
    dialog.get_by_label('待提交正文').fill('补充记录')
    button('预览操作').click()
    expect(dialog).to_contain_text('补充记录')
    assert not sent
    button('仅本次确认新增').click()
    expect(dialog).to_contain_text('记录编号 712')
    expect(button('仅本次确认新增')).to_have_count(0)
    assert sent == ['3']
    dialog.get_by_role('button', name='关闭', exact=True).last.click()
    expect(dialog).to_have_count(0)
    open_write('send')
    button('仅本次确认发送').click()
    expect(dialog).to_contain_text('暂时无法确认')
    expect(button('仅本次确认发送')).to_have_count(0)
    button('查询回执').click()
    expect(dialog).to_contain_text('结果待核对')
    assert sent == ['3', '4'] and lookups == ['4']
    button('操作记录').click()
    expect(page.locator('.write-history')).to_contain_text('记录编号 712')
    expect(page.locator('.write-history')).to_contain_text('结果待核对')
    ns['MESSAGES']['plain'] = [{**reply, 'run': {'file_unavailable': True}}]
    page.reload()
    button('分享').click()
    expect(page.get_by_role('dialog')).to_contain_text('分享回答')
    expect(button('通过连接器登记或发送')).to_have_count(0)
    assert not external and not errors, (external, errors)
    browser.close()
    print('PASS: explicit excerpts, cancellation, new preview on edit, single confirm, history and unknown-result lookup')
