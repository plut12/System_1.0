"""仅使用本机 Vue 与模拟接口验证飞书连接、四个示例和独立写入确认。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = ns['BASE']
assert urlsplit(base).hostname in ('127.0.0.1', 'localhost')
artifacts = ns['ROOT'] / 'artifacts' / 'feishu-connector'
artifacts.mkdir(exist_ok=True, parents=True)
manifest = ns['ROOT'] / 'backend' / 'app' / 'integrations' / 'catalog' / 'feishu' / 'manifest.json'
template = {**json.loads(manifest.read_text(encoding='utf-8')), 'availability': 'available'}
examples = [item['draft'] for item in template['examples']]
actions = [
    {'key': key, 'name': name, 'effect': effect, 'audience': label}
    for key, name, effect, label in [
        ('read_document', '读取指定文档', 'read', '仅链接指向的新版云文档'),
        ('read_calendar', '查看日程', 'read', '本人主日历指定一天的日程，按北京时间显示'),
        ('read_tasks', '查看待办', 'read', '本人负责的未完成任务，最多 100 条'),
        ('read_wiki', '读取知识库文档', 'read', '仅指定知识库节点中的新版云文档'),
        ('read_sheet', '读取电子表格', 'read', '仅指定工作表的 A1:T100 区域'),
        ('read_drive', '查看云空间文件夹', 'read', '仅指定文件夹的前 50 项，不读取文件内容或子目录'),
        ('read_meeting', '查看会议详情', 'read', '本人近 90 天内指定会议的主题、状态和时间'),
        ('read_mail', '查看收件箱邮件标题', 'read', '仅本人收件箱前 5 封邮件的标题，不读取正文'),
        ('search_contact', '按姓名搜索通讯录', 'read', '仅组织内匹配的姓名，最多 10 项'),
        ('send_self', '给自己发送消息', 'send', '仅发给当前飞书账号本人'),
        ('append_record', '在多维表格中追加记录', 'create', '在链接指定的数据表新增一行，表内有权限的成员可见'),
    ]
]
binding = {'id': 'binding', 'account_label': '演示账号', 'status': 'connected', 'last_used_at': None}
service = {'id': 'feishu', 'name': '飞书', 'kind': 'feishu', 'description': template['description'],
           'revision': 'fixture', 'actions': actions, 'connection': binding, 'approved_model_ids': ['model-1']}
catalog = {'items': [service], 'templates': [template], 'devices': []}
oauth = 'https://accounts.feishu.cn/open-apis/authen/v1/authorize'
reads, runs, previews, confirms, disconnects, errors = [], [], [], [], [], []
preview_binding = binding['id']


def handle(route):
    url = urlsplit(route.request.url)
    if url.scheme + '://' + url.netloc + url.path == oauth:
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
    if path in ('/integrations', '/integrations/catalog'):
        route.fulfill(json=catalog)
    elif path == '/integrations/feishu/disconnect':
        disconnects.append(route.request.post_data_json)
        service['connection'] = None
        route.fulfill(json={'ok': True})
    elif path == '/integrations/feishu/connect':
        route.fulfill(json={'url': oauth, 'operation_id': 'op-test'})
    elif path == '/integrations/callback':
        service['connection'] = binding
        route.fulfill(json={'id': 'feishu', 'operation_id': 'op-test'})
    elif path == '/integrations/operations/op-test':
        route.fulfill(json={'service': 'feishu', 'id': 'op-test', 'status': 'done' if service['connection'] else 'ready'})
    elif path == '/integrations/feishu/read':
        data = route.request.post_data_json
        reads.append(data)
        route.fulfill(json={'id': 'selection', 'title': '日程预览', 'source': data['resource'], 'text': '09:00 项目讨论',
                            'expires_at': '2099-01-01T00:00:00Z', 'truncated': False})
    elif path.startswith('/conversations/') and path.endswith('/runs'):
        payload = route.request.post_data_json
        runs.append(payload)
        user = {'role': 'user', 'id': 'u', 'content': payload['content'], 'created_at': ns['NOW'],
                'status': 'complete', 'attachments': []}
        answer = {**user, 'role': 'assistant', 'id': 'a', 'content': '项目进展待核对。', 'reply_to_id': 'u'}
        ns['MESSAGES'][path.split('/')[2]] = [user, answer]
        parts = [{'type': 'started', 'run_id': 'a', 'user_message': user, 'model_name': '模型1'},
                 {'type': 'completed', 'message': answer}]
        route.fulfill(content_type='text/event-stream', body=''.join('data: ' + json.dumps(p) + '\n\n' for p in parts))
    elif path == '/integrations/feishu/preview':
        data = route.request.post_data_json
        previews.append(data)
        action = next(a for a in actions if a['key'] == data['action'])
        route.fulfill(json={**data, 'service': 'feishu', 'connection_id': preview_binding,
                            'effect': action['effect'], 'audience': action['audience'],
                            'id': 'write', 'account_label': binding['account_label'], 'digest': 'a' * 64,
                            'expires_at': '2099-01-01T00:00:00Z'})
    elif path == '/integrations/operations/write/confirm':
        confirms.append(route.request.post_data_json)
        route.fulfill(json={'id': 'write', 'service': 'feishu', 'action': previews[-1]['action'],
                            'status': 'done', 'receipt': '模拟回执', 'created_at': ns['NOW']})
    elif path in ('/tools', '/skills'):
        route.fulfill(json=[])
    else:
        ns['handle'](route)


with sync_playwright() as playwright:
    expect.set_options(timeout=15000)
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1430, 'height': 884}, reduced_motion='reduce')
    context.route('**/*', handle)
    page = context.new_page()
    page.set_default_timeout(15000)
    page.set_default_navigation_timeout(45000)
    page.on('pageerror', lambda error: errors.append(type(error).__name__))
    detail = page.locator('.feishu-dialog')
    source = page.locator('.sources')
    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    write = page.locator('.write-form')

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    def open_detail():
        page.goto(base + '/agents?tab=tools')
        button('查看飞书详情').click()
        expect(detail).to_be_visible()

    def shot(name):
        page.wait_for_timeout(400)
        page.screenshot(path=artifacts / f'{name}.png')

    open_detail()
    expect(detail.locator('.examples button')).to_have_count(4)
    shot('detail-light')
    page.emulate_media(color_scheme='dark')
    shot('detail-dark')
    page.set_viewport_size({'width': 320, 'height': 750})
    assert detail.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
    shot('detail-mobile')
    button('解绑').click()
    button('取消').click()
    assert not disconnects
    button('解绑').click()
    button('确认解绑').click()
    expect(button('连接')).to_be_visible()
    assert disconnects == [{'connection_id': 'binding'}]
    page.set_viewport_size({'width': 1340, 'height': 840})
    page.emulate_media(color_scheme='light')
    button('查看飞书详情').click()
    with page.expect_popup() as popup:
        detail.get_by_text(examples[1]).click()
    assert not reads and not runs
    popup.value.locator('#grant').click()
    expect(draft).to_have_value(examples[1])
    assert urlsplit(page.url).query.endswith('action=read_calendar')
    expect(source.locator('select').last).to_have_value('read_calendar')
    button('切换到规划模式').click()
    date = source.locator('input[type=date]')
    expect(date).to_be_visible()
    assert date.input_value() == page.evaluate('() => new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai"}).format(new Date())')
    date.fill('2026-12-14')
    assert not reads
    expect(page.locator('.n-message').first).to_be_hidden()
    date.blur()
    shot('calendar')
    button('仅读取此资料').click()
    expect(source).to_contain_text('09:00 项目讨论')
    assert reads == [{'connection_id': 'binding', 'action': 'read_calendar', 'resource': '2026-12-14'}]
    button('用于本次任务').click()
    page.wait_for_url(base + '/')
    page.reload()
    button('移除本次外部来源').click()
    expect(draft).to_have_value(examples[1])
    draft.fill('')
    open_detail()
    detail.get_by_text(examples[2]).click()
    expect(draft).to_have_value(examples[2])
    button('切换到规划模式').click()
    expect(source.locator('select').last).to_have_value('read_document')
    expect(source.locator('input')).to_have_attribute('placeholder', 'https://…feishu.cn/docx/…')
    source.locator('select').last.select_option('read_wiki')
    expect(source.locator('input')).to_have_attribute('placeholder', 'https://…feishu.cn/wiki/…')
    source.locator('select').last.select_option('read_sheet')
    expect(source.locator('input')).to_have_attribute('placeholder', 'https://…feishu.cn/sheets/…?sheet=…')
    source.locator('select').last.select_option('read_tasks')
    expect(source.locator('input')).to_have_count(0)
    button('仅读取此资料').click()
    expect(source.locator('.excerpt')).to_be_visible()
    assert reads[-1]['resource'] == 'mine'
    button('返回草稿').click()
    page.wait_for_url(base + '/')
    draft.fill('保留原草稿')
    page.goto(base + '/?integration=feishu&example=0&action=read_document')
    expect(source).to_contain_text('该示例当前不可用')
    expect(source.locator('select').last).to_have_value('')
    expect(draft).to_have_value('保留原草稿')
    button('返回草稿').click()
    page.wait_for_url(base + '/')
    open_detail()
    detail.get_by_role('button', name='去试试').click()
    button('切换到规划模式').click()
    operations = source.locator('select').last
    operations.select_option('read_drive')
    expect(source.locator('input')).to_have_attribute('placeholder', 'https://…feishu.cn/drive/folder/…')
    operations.select_option('read_meeting')
    source.locator('input').fill('错误会议号')
    expect(button('仅读取此资料')).to_be_disabled()
    source.locator('input').fill('7612345678901234567')
    expect(button('仅读取此资料')).to_be_enabled()
    operations.select_option('search_contact')
    source.locator('input').fill('长' * 51)
    expect(button('仅读取此资料')).to_be_disabled()
    source.locator('input').fill('测试姓名')
    expect(button('仅读取此资料')).to_be_enabled()
    operations.select_option('read_mail')
    expect(source.locator('input')).to_have_count(0)
    button('仅读取此资料').click()
    expect(source.locator('.excerpt')).to_be_visible()
    assert reads[-1]['resource'] == 'inbox'
    button('返回草稿').click()
    page.wait_for_url(base + '/')
    open_detail()
    detail.get_by_text(examples[0]).click()
    expect(draft).to_have_value('保留原草稿\n' + examples[0])
    page.wait_for_url(base + '/')
    page.reload()
    expect(page.locator('.source-pill')).to_contain_text('回复后确认发送给自己')
    expect(page.locator('.source-pill')).to_contain_text('不会自动联网搜索')
    shot('message-draft')
    assert not runs and not previews and not confirms and not ns['CREATES']
    # 选定后即使换绑为同名账号或授权失效，也不能把原回复填给新账号。
    service['connection'] = {**binding, 'id': 'another'}
    button('发送消息').click()
    for replacement in [service['connection'], {**binding, 'status': 'expired'}, None]:
        service['connection'] = replacement
        button('预览飞书消息').click()
        expect(write).to_contain_text('原飞书绑定或权限已变化')
        expect(write.get_by_label('选择服务')).to_have_value('')
        expect(write.get_by_label('待提交正文')).to_have_count(0)
        expect(button('预览操作')).to_be_disabled()
        button('取消并保留回复').click()
        assert not previews and not confirms
    service['connection'] = binding
    button('预览飞书消息').click()
    expect(write).to_contain_text('本人（演示账号）')
    assert not previews and not confirms
    expect(write.get_by_label('待提交正文')).to_have_value('项目进展待核对。')
    preview_binding = 'another'
    button('预览操作').click()
    expect(write).to_contain_text('服务、权限或内容发生变化')
    expect(button('仅本次确认发送')).to_have_count(0)
    assert not confirms
    preview_binding = binding['id']
    button('预览操作').click()
    expect(button('仅本次确认发送')).to_be_visible()
    shot('message-preview')
    assert previews[-1]['target'] == 'self' and not confirms
    button('取消并保留回复').click()
    page.reload()
    button('预览飞书消息').click()
    button('预览操作').click()
    button('仅本次确认发送').click()
    expect(write).to_contain_text('模拟回执')
    assert len(confirms) == 1
    open_detail()
    detail.get_by_text(examples[3]).click()
    expect(draft).to_have_value(examples[3])
    page.wait_for_url(base + '/')
    button('发送消息').click()
    button('填写飞书多维表格').click()
    page.set_viewport_size({'width': 320, 'height': 750})
    table = write.get_by_label('飞书多维表格链接')
    target = 'https://sample.feishu.cn/base/SampleTable01?table=tblExample&view=vew123'
    table.fill(target)
    expect(button('预览操作')).to_be_disabled()
    write.get_by_label('待提交正文').fill('{"项目":"测试","进度":50}')
    button('预览操作').click()
    expect(write).to_contain_text(target)
    assert write.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
    shot('table-preview-mobile')
    assert previews[-1]['target'] == target and previews[-1]['action'] == 'append_record' and len(confirms) == 1
    button('仅本次确认新增').click()
    expect(write).to_contain_text('模拟回执')
    assert len(confirms) == len(runs) == 2 and not ns['STARTS']
    assert all(r['chat_mode'] == 'ask' and 'feishuWrite' not in r for r in runs)
    service['actions'] = [actions[1]]
    open_detail()
    expect(detail.locator('.examples button')).to_have_count(1)
    expect(detail.locator('.examples')).to_contain_text(examples[1])
    detail.get_by_role('button', name='去试试').click()
    expect(source.locator('select').last.locator('option')).to_have_count(2)
    assert len(reads) == 3
    # GitHub 排在前面时可以先选飞书，准备普通问答稿件无需切换到规划模式。
    service['actions'] = actions
    github = dict(service, id='github', kind='github', name='GitHub', actions=[
        {'key': 'list_open_prs', 'name': '列出 PR', 'effect': 'read', 'audience': '本人'}])
    catalog['items'] = [github, service]
    page.goto(base + '/')
    button('添加资料').click()
    page.get_by_role('menuitem', name='使用连接器', exact=True).click()
    expect(source.locator('select').first).to_have_value('')
    source.locator('select').first.select_option('feishu')
    source.locator('select').last.select_option('send_self')
    button('用于本次回复').click()
    expect(page.locator('.source-pill')).to_contain_text('不会自动联网搜索')
    expect(button('发送消息')).to_be_visible()
    # 恢复首页草稿时，不得在互斥模式、已选来源或已有操作提示上追加另一个示例。
    draft_key = 'haigong:conversation-draft:v1:["org","member","new"]'
    conflicts = [
        ({'entryScene': 'expert'}, '当前处于专家模式', ''),
        ({'entryScene': 'expert'}, '当前处于专家模式', '&example=0&action=send_self'),
        ({'capability': {'label': '沙箱编程', 'codeMode': 'requested',
                         'selection': {'kind': 'tool', 'key': 'sandbox_code'}}}, '当前已选择沙箱编程', '&example=2&action=read_document'),
        ({'source': {'id': 'old', 'service': '旧来源', 'expires': '2099-01-01T00:00:00Z'}},
         '草稿已选择只读来源', '&example=1&action=read_calendar'),
        ({'feishuWrite': {'action': 'send_self', 'binding_id': 'binding'}},
         '草稿已选择飞书操作', '&example=3&action=append_record'),
    ]
    for conflict, notice, query in conflicts:
        original = {'text': '保留这份原稿', 'attachments': [], **conflict}
        page.evaluate('([k,d]) => sessionStorage.setItem(k,JSON.stringify(d))', [draft_key, original])
        page.goto(base + '/?integration=feishu' + query)
        expect(source.get_by_role('alert')).to_contain_text(notice)
        expect(source.locator('select')).to_have_count(0)
        button('返回草稿').click()
        page.wait_for_url(base + '/')
        expect(draft).to_have_value(original['text'])
        stored = page.evaluate('k => JSON.parse(sessionStorage.getItem(k))', draft_key)
        assert all(stored[key] == value for key, value in original.items())
    assert len(confirms) == len(runs) == 2 and len(reads) == 3
    assert not errors, errors
    browser.close()
    print('PASS: Feishu examples, draft and reply scopes, mocked authorization, explicit preview/confirm, dark mode and 320px.')
