"""用本地隔离接口验证单份授权资料在目录、草稿、预览与规划提交之间的状态。"""
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = ns['BASE']
service = {'id': 'feishu', 'name': '飞书云文档', 'kind': 'feishu', 'description': '读取指定的一篇文档。',
           'revision': 'first', 'actions': [{'key': 'doc', 'name': '读取文档', 'effect': 'read', 'audience': '本人'}],
           'connection': {'id': 'binding', 'status': 'connected', 'account_label': '测试账号', 'last_used_at': None}}
send_only = dict(service, id='board', name='项目台账', kind='openapi',
                 actions=[{'key': 'new', 'name': '新增待办', 'effect': 'create', 'audience': '项目组'}])
state = {'failure': '', 'fail_start': False, 'mode_changes': [], 'reads': [], 'submissions': [], 'refs': []}
pending = []
link = 'https://example.feishu.cn/docx/Project123456'
excerpt = '模拟评审材料片段，仅供当前任务核对。'
draft_text = '提取以下评审纪要中的待办和截止日期。'
errors = []
ns['STATE']['start_status'] = 'completed'


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    if url.netloc != urlsplit(base).netloc:
        errors.append('unexpected external request')
        route.abort()
        return
    if not url.path.startswith('/api/v1/'):
        route.continue_()
        return
    path = url.path.removeprefix('/api/v1')
    if path in ('/tools', '/skills'):
        route.fulfill(json=[])
    elif path in ('/integrations', '/integrations/catalog'):
        if state['failure'] == 'directory':
            route.fulfill(status=503, json={'error': {'message': '连接列表暂不可用'}})
        else:
            route.fulfill(json={'items': [send_only, service], 'devices': [], 'templates': []})
    elif path == '/integrations/feishu/read':
        assert request.method == 'POST'
        state['reads'].append(request.post_data_json)
        if state['failure'] == 'slow':
            pending.append(route)
        elif state['failure'] == 'expired':
            route.fulfill(status=409, json={'error': {'code': 'INTEGRATION_EXPIRED', 'message': '原账号授权已过期'}})
        elif state['failure'] == 'read':
            route.fulfill(status=503, json={'error': {'message': '文档服务暂不可用'}})
        else:
            ref = str(uuid4())
            state['refs'].append(ref)
            ttl = -1 if state['failure'] == 'expired_preview' else 59
            route.fulfill(json={'id': ref, 'title': '评审纪要', 'source': link, 'text': excerpt,
                                'truncated': True, 'expires_at': (datetime.now(UTC) + timedelta(minutes=ttl)).isoformat()})
    elif path == '/conversations/plain/mode':
        assert request.method == 'PATCH'
        mode = request.post_data_json['chat_mode']
        state['mode_changes'].append(mode)
        ns['CHATS']['plain']['chat_mode'] = mode
        route.fulfill(json=ns['CHATS']['plain'])
    elif path == '/conversations/plain/task-runs':
        state['submissions'].append(request.post_data_json)
        if state['fail_start']:
            route.fulfill(status=503, json={'error': {'message': '未接收任务，请重试'}})
        else:
            ns['handle'](route)
    else:
        ns['handle'](route)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1366, 'height': 880}, reduced_motion='reduce')
    context.route('**/*', handle)
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(type(error).__name__))
    page.set_default_timeout(12000)
    page.set_default_navigation_timeout(45000)

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    def open_source():
        button('添加资料').click()
        page.get_by_role('menuitem', name='使用连接器', exact=True).click()
        expect(page.locator('.sources')).to_be_visible()

    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    scope = page.locator('.sources')
    resource = scope.locator('input')
    pill = page.get_by_role('button', name='移除本次外部来源')
    page.goto(base + '/chat/plain')
    expect(draft).to_be_visible()
    draft.fill(draft_text)
    open_source()
    expect(button('切换到规划模式')).to_be_visible()
    button('返回草稿').click()
    expect(draft).to_have_value(draft_text)
    assert not state['mode_changes'] and not state['reads']

    page.locator('input[type=file]').first.set_input_files(
        {'name': '记录.txt', 'mimeType': 'text/plain', 'buffer': b'local fixture'})
    expect(page.locator('.draft-attachment')).to_be_visible()
    open_source()
    expect(scope).to_contain_text('请先移除附件')
    expect(button('仅读取此资料')).to_have_count(0)
    button('返回草稿').click()
    page.get_by_role('button', name='移除附件', exact=False).first.click()

    open_source()
    button('切换到规划模式').click()
    expect(resource).to_be_visible()
    assert state['mode_changes'] == ['plan']
    expect(draft).to_have_value(draft_text)
    expect(scope.locator('select').first.locator('option')).to_have_count(2)
    expect(scope).not_to_contain_text('项目台账')
    expect(scope).to_contain_text('测试账号')
    expect(button('仅读取此资料')).to_be_disabled()
    resource.fill(link)
    state['failure'] = 'read'
    button('仅读取此资料').click()
    expect(scope).to_contain_text('文档服务暂不可用')
    expect(resource).to_have_value(link)
    expect(button('用于本次任务')).to_have_count(0)
    state['failure'] = 'expired'
    button('仅读取此资料').click()
    expect(button('重新连接飞书云文档')).to_be_visible()
    button('返回草稿').click()
    expect(draft).to_have_value(draft_text)

    state['failure'] = 'directory'
    open_source()
    expect(scope).to_contain_text('连接列表暂不可用')
    button('返回草稿').click()
    state['failure'] = ''
    assert not state['submissions']
    assert len(state['reads']) == 2

    draft.fill(draft_text + ' ' + link)
    button('检测到飞书文档链接，选择读取范围').click()
    expect(resource).to_have_value(link)
    assert len(state['reads']) == 2
    button('仅读取此资料').click()
    expect(scope).to_contain_text(excerpt)
    expect(scope).to_contain_text('仅使用上方片段')
    button('返回草稿').click()
    expect(pill).to_have_count(0)
    expect(draft).to_have_value(draft_text + ' ' + link)
    assert not state['submissions']

    draft.fill(draft_text)
    state['failure'] = 'slow'
    open_source()
    resource.fill(link)
    with page.expect_request('**/integrations/feishu/read'):
        button('仅读取此资料').click()
    button('返回草稿').click()
    assert len(pending) == 1
    pending.pop().fulfill(json={'id': str(uuid4()), 'title': '迟到结果', 'text': excerpt,
                                'source': link, 'expires_at': ns['NOW'], 'truncated': False})
    expect(scope).to_have_count(0)
    expect(pill).to_have_count(0)
    state['failure'] = 'expired_preview'
    open_source()
    resource.fill(link)
    button('仅读取此资料').click()
    button('用于本次任务').click()
    button('规划并执行').click()
    expect(page.get_by_text('资料选择已过期', exact=False).first).to_be_visible()
    assert not state['submissions']
    pill.click()
    state['failure'] = ''
    page.set_viewport_size({'width': 320, 'height': 760})
    for remove in (True, False):
        open_source()
        resource.fill(link)
        button('仅读取此资料').click()
        expect(scope).to_contain_text(excerpt)
        assert scope.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
        button('用于本次任务').click()
        expect(pill).to_be_visible()
        expect(draft).to_have_value(draft_text)
        if remove:
            pill.click()
            expect(pill).to_have_count(0)
    assert not ns['STARTS'] and not ns['CREATES']
    assert all(r == {'connection_id': 'binding', 'action': 'doc', 'resource': link} for r in state['reads'])
    assert len(state['reads']) == 7
    assert not page.evaluate('text=>JSON.stringify(sessionStorage).includes(text)', excerpt)
    assert not page.evaluate('text=>JSON.stringify(localStorage).includes(text)', excerpt)
    page.reload()
    expect(pill).to_be_visible()
    expect(draft).to_have_value(draft_text)
    assert len(state['reads']) == 7
    state['fail_start'] = True
    button('规划并执行').click()
    expect(page.get_by_text('未接收任务，请重试', exact=False).first).to_be_visible()
    expect(pill).to_be_visible()
    expect(draft).to_have_value(draft_text)
    state['fail_start'] = False
    button('规划并执行').click()
    expect(pill).to_have_count(0)
    assert len(state['submissions']) == 2 and len(ns['STARTS']) == 1
    assert state['submissions'][0]['client_request_id'] == state['submissions'][1]['client_request_id']
    for body in state['submissions']:
        assert body['integration_source_id'] == state['refs'][-1]
        assert body['content'] == draft_text
        serialized = json.dumps(body, ensure_ascii=False)
        assert excerpt not in serialized and link not in serialized and 'binding' not in serialized

    page.set_viewport_size({'width': 1340, 'height': 850})
    page.goto(base + '/?integration=feishu')
    expect(scope).to_be_visible()
    button('返回草稿').click()
    assert len(state['reads']) == 7 and len(state['submissions']) == 2
    page.goto(base + '/?integration=board')
    expect(scope).to_contain_text('此服务用于新增或发送')
    button('返回草稿').click()
    assert not errors, errors
    browser.close()
    print('PASS: explicit read, cancellation, recovery, failures, request isolation, approved source, 320px.')
