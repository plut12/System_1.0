"""本机模拟 CLI 技能选择、规划任务和单次命令授权。不会启动真实 CLI 或访问飞书。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_feishu_connector.py')
fx = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('\nwith sync_playwright() as playwright:')[0], fx)
base, ns, service = fx['base'], fx['ns'], fx['service']
assert urlsplit(base).hostname in ('127.0.0.1', 'localhost')
catalog = ns['ROOT'] / 'backend/app/integrations/lark_skills/manifest.json'
manifest = json.loads(catalog.read_text(encoding='utf-8'))['skills']
skills = [dict(key=key, title=item['title'], description=item['description']) for key, item in manifest.items()]
assert len(skills) == 28
description = '飞书官方 CLI 套件，提供消息、邮件、文档、表格、日程、会议等 28 个技能。按官方推荐范围授权，在管理员开放的范围内使用。'
actions = fx['actions'] + [dict(key=s['key'], name=s['title'], effect='read', audience=s['description']) for s in skills]
service.update(auth_mode='cli', cli_ready=True, cli_skills=skills, actions=actions, description=description)
reads, responses, errors = [], [], []
ns['STATE']['start_status'] = 'waiting_tool'
message = '查看明天下午的日程，若有空闲，安排一次项目讨论。'


def pending(write):
    argv = ['calendar', '+create', '--summary', '项目讨论', '--start', '2026-12-15T14:00:00+08:00',
            '--end', '2026-12-15T14:30:00+08:00'] if write else ['calendar', '+agenda']
    effect = 'write' if write else 'read'
    return {'summary': '创建项目讨论日程' if write else '查看明天下午的日程', 'name': 'lark_cli',
            'arguments': {'argv': argv}, 'authorization': {'restricted': True,
            'scope': {'account_label': '演示账号', 'skill': 'lark-calendar', 'effect': effect, 'risk': effect},
            'arguments_sha256': ('b' if write else 'a') * 64}}


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    if url.netloc != urlsplit(base).netloc:
        errors.append('unexpected external request')
        route.abort()
        return
    path = url.path.removeprefix('/api/v1')
    if path == '/integrations/admin':
        row = dict(**service, stale=False, enabled=True, approved_actions=['read_calendar'],
                   member_ids=['member'], model_ids=['model-1'])
        route.fulfill(json={'items': [row], 'members': [{'id': 'member', 'name': '测试成员'}],
                            'models': [{'id': 'model-1', 'name': '内部模型'}]})
    elif path == '/integrations/feishu/read':
        payload = request.post_data_json
        reads.append(payload)
        item = manifest[payload['action']]
        route.fulfill(json={'id': 'cli-selection', 'title': item['title'], 'source': '飞书官方 CLI · ' + payload['action'],
                            'text': item['description'] + '\n本次需求：' + payload['resource'],
                            'expires_at': '2099-01-01T00:00:00Z', 'truncated': False})
    elif path.startswith('/integrations/') and request.method != 'GET':
        errors.append('unexpected operation')
        route.fulfill(status=403, json={})
    elif path.endswith('/task-runs'):
        ns['handle'](route)
        ns['STATE']['messages_fail_next'] = False
        run = ns['RUNS']['task-1']
        run['state']['pending'] = pending(False)
        run['model_name'] = '内部模型'
        result = ns['MESSAGES'][run['conversation_id']][-1]
        result['id'] = run['id']
        result['created_at'] = ns['NOW'].replace('Z', '.000001Z')
        result['run']['integration'] = {'service': 'feishu', 'action': 'lark-calendar', 'id': 'cli-selection'}
    elif path.endswith('/respond'):
        responses.append(request.post_data_json)
        run = ns['RUNS']['task-1']
        if len(responses) == 1:
            run.update(revision=2, event_sequence=2)
            run['state']['pending'] = pending(True)
        else:
            ns['finish'](run, 'cancelled')
        route.fulfill(json=run)
    else:
        fx['handle'](route)


with sync_playwright() as playwright:
    expect.set_options(timeout=15000)
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1420, 'height': 940}, reduced_motion='reduce',
                                  service_workers='block', color_scheme='dark')
    context.route('**/*', handle)
    page = context.new_page()
    page.on('pageerror', lambda err: errors.append(type(err).__name__))
    page.set_default_timeout(15000)
    page.set_default_navigation_timeout(45000)
    detail = page.locator('.feishu-dialog')
    source = page.locator('.sources')
    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    task = page.get_by_label('飞书任务要求')

    def button(name):
        return page.get_by_role('button', name=name, exact=True)

    def shot(name):
        page.wait_for_timeout(400)
        page.screenshot(path=fx['artifacts'] / ('cli-' + name + '.png'))

    def open_detail():
        page.goto(base + '/agents?tab=tools')
        button('查看飞书详情').click()
        expect(detail).to_contain_text('飞书官方 CLI 套件')

    open_detail()
    expect(detail.locator('.examples button')).to_have_count(4)
    shot('detail')
    button('官方技能 · 28').click()
    expect(detail.locator('.results button')).to_have_count(28)
    shot('skills')
    page.set_viewport_size({'width': 320, 'height': 750})
    assert detail.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    button('自动选择飞书技能').click()
    expect(source).to_contain_text('自动选择飞书技能')
    assert source.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    button('更换技能').click()
    expect(source.locator('.results button')).to_have_count(28)
    assert source.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    button('常用操作').click()
    expect(source.locator('select').last).to_have_value('read_document')
    button('返回草稿').click()
    page.wait_for_url(base + '/')
    page.set_viewport_size({'width': 1420, 'height': 900})
    page.emulate_media(color_scheme='light')
    draft.fill('请使用北京时间。')

    # 可见技能同时由获批动作和清单决定，过期链接不得替换原草稿或降级到其他技能。
    service['actions'] = [a for a in actions if a['key'] not in ('lark-shared', 'lark-calendar')]
    page.goto(base + '/?integration=feishu&action=lark-calendar')
    expect(source).to_contain_text('尚未获批')
    expect(source.locator('.results button')).to_have_count(26)
    expect(button('自动选择飞书技能')).to_have_count(0)
    expect(task).to_have_count(0)
    expect(draft).to_have_value('请使用北京时间。')
    assert not reads
    service['actions'] = actions
    service['cli_ready'] = False
    open_detail()
    expect(detail).to_contain_text('CLI 未就绪')
    expect(detail.get_by_role('button', name='去试试', exact=True)).to_be_disabled()
    page.goto(base + '/?integration=feishu&action=lark-calendar')
    expect(source).to_contain_text('CLI 未就绪')
    expect(task).to_have_count(0)
    service['cli_ready'] = True

    open_detail()
    button('解绑').click()
    expect(page.get_by_text('解绑将移除此海工账号的飞书 CLI 配置。')).to_be_visible()
    button('取消').click()
    # 旧专家草稿与飞书任务分开存放。打开、编辑和刷新均不得提交。
    root = 'haigong:conversation-draft:v1:["org","member","new"]'
    original = {'entryScene': 'expert', 'text': '毕业论文怎么选题', 'attachments': [],
                'expert': {'key': 'writer', 'name': '论文写作专家', 'releaseId': 'writer-release'}}
    page.evaluate('([k,d]) => sessionStorage.setItem(k,JSON.stringify(d))', [root, original])
    service['approved_model_ids'] = []
    detail.get_by_role('button', name='去试试', exact=True).click()
    page.wait_for_url(base + '/?draft=feishu-*')
    expect(button('移除飞书连接器')).to_be_visible()
    expect(source).to_have_count(0)
    expect(draft).to_be_focused()
    assert draft.input_value() in fx['examples']
    assert page.evaluate('k=>JSON.parse(sessionStorage.getItem(k))', root) == original
    assert not reads and not ns['STARTS']
    shot('try')
    draft.fill('已修改的飞书问题')
    page.reload()
    expect(draft).to_have_value('已修改的飞书问题')
    expect(button('移除飞书连接器')).to_be_visible()
    button('规划并执行').click()
    expect(page.get_by_text('选择允许处理读取结果的模型', exact=False)).to_be_visible()
    assert not reads and not ns['STARTS']
    page.get_by_role('link', name='返回原草稿').click()
    page.wait_for_url(base + '/')
    expect(draft).to_have_value(original['text'])
    expect(button('移除飞书连接器')).to_have_count(0)
    service['approved_model_ids'] = ['model-1']
    open_detail()
    detail.locator('.examples button').first.click()
    expect(draft).to_have_value(fx['examples'][0])
    expect(button('移除飞书连接器')).to_be_visible()
    expect(source).to_have_count(0)
    assert not reads and not ns['STARTS']
    page.set_viewport_size({'width': 390, 'height': 844})
    expect(button('移除飞书连接器')).to_be_in_viewport()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
    shot('try-mobile')
    button('移除飞书连接器').click()
    expect(draft).to_have_value(fx['examples'][0])
    expect(button('移除飞书连接器')).to_have_count(0)
    page.set_viewport_size({'width': 1420, 'height': 900})
    page.evaluate('k=>sessionStorage.setItem(k,JSON.stringify({text:"请使用北京时间。",attachments:[]}))', root)
    page.goto(base + '/')
    page.wait_for_url(base + '/')
    button('添加资料').click()
    page.get_by_role('menuitem', name='使用连接器', exact=True).click()
    expect(source.locator('.results button')).to_have_count(28)
    button('自动选择飞书技能').click()
    button('切换到规划模式').click()
    button('预览飞书技能').click()
    expect(source).to_contain_text('lark-shared')
    assert reads == [{'connection_id': 'binding', 'action': 'lark-shared', 'resource': ''}]
    button('返回草稿').click()
    open_detail()
    button('官方技能 · 28').click()
    page.get_by_label('搜索飞书技能').fill('lark-calendar')
    expect(detail.locator('.results button')).to_have_count(1)
    button('选择日历').click()
    expect(task).to_be_visible()
    assert urlsplit(page.url).query.endswith('action=lark-calendar')
    task.fill(message)
    button('切换到规划模式').click()
    expect(task).to_have_value(message)
    expect(draft).to_have_value('请使用北京时间。')
    task.fill('字' * 501)
    expect(button('预览飞书技能')).to_be_disabled()
    task.fill(message)
    task.blur()
    shot('task')
    button('预览飞书技能').click()
    expect(source).to_contain_text(message)
    assert reads[-1] == {'connection_id': 'binding', 'action': 'lark-calendar', 'resource': message}
    button('用于本次任务').click()
    page.wait_for_url(base + '/')
    page.reload()
    expect(page.locator('.source-pill')).to_contain_text('飞书 · 日历')
    expect(draft).to_have_value('请使用北京时间。\n' + message)
    assert not ns['STARTS'] and not responses
    button('规划并执行').click()
    approval = page.get_by_role('article', name='助手回答').get_by_role('group', name='飞书操作确认')
    expect(approval).to_contain_text('演示账号')
    expect(page.get_by_role('group', name='飞书操作确认')).to_have_count(1)
    expect(button('查看本次飞书技能')).to_be_visible()
    expect(approval).to_contain_text('+agenda')
    expect(approval).to_contain_text('lark-calendar')
    expect(button('本任务允许此工具')).to_have_count(0)
    assert len(ns['STARTS']) == 1 and ns['STARTS'][0]['integration_source_id'] == 'cli-selection'
    assert ns['STARTS'][0]['content'] == '请使用北京时间。\n' + message and not responses
    approval.get_by_role('button', name='仅允许这次').click()
    expect(approval).to_contain_text('对外发送')
    expect(approval).to_contain_text('项目讨论')
    expect(approval).to_contain_text('--as')
    approval.scroll_into_view_if_needed()
    allow = approval.get_by_role('button', name='仅允许这次')
    allow.hover()
    assert allow.evaluate('el => getComputedStyle(el).color !== getComputedStyle(el).backgroundColor')
    shot('confirm')
    assert len(responses) == 1 and responses[0]['decision'] == 'allow_once'
    assert responses[0]['confirmation_digest'] == 'a' * 64
    approval.get_by_role('button', name='拒绝').click()
    expect(approval).to_have_count(0)
    assert len(responses) == 2 and responses[1]['decision'] == 'deny'
    assert responses[1]['confirmation_digest'] == 'b' * 64

    page.goto(base + '/agents?tab=tools')
    button('接入管理').click()
    button('配置飞书').click()
    panel = page.locator('.admin')
    expect(panel).to_contain_text('--recommend')
    expect(panel.locator('.skill-options input')).to_have_count(28)
    expect(panel.locator('.skill-options input:checked')).to_have_count(0)
    panel.locator('input[value="lark-calendar"]').check()
    button('核对变更').click()
    expect(panel).to_contain_text('技能 · 日历')
    expect(panel).to_contain_text('范围可能大于所选技能')
    assert not errors and not fx['errors']
    browser.close()
    print('PASS: 28 Feishu CLI skills, selection, model task, read/write approval, denial, restricted catalog and admin preview.')
