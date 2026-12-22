"""在真实工作台页面检查目录选项、草稿恢复和本条提交，使用隔离的接口响应。"""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
tool = {'key': 'web_search', 'name': '公开资料检索', 'description': '检索公开文献', 'category': '规划执行',
        'icon': 'workflow', 'output_formats': ['来源'], 'available': True, 'direct_available': True,
        'direct_supported': True, 'invocation_mode': 'planner', 'version': '1.0'}


def handle(route):
    path = urlsplit(route.request.url).path
    if path == '/api/v1/tools':
        route.fulfill(json=[tool])
    elif path == '/api/v1/skills':
        route.fulfill(json=[])
    else:
        ns['handle'](route)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1280, 'height': 800})
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.route('**/api/v1/**', handle)
    page.goto(ns['BASE'] + '/chat/plain')
    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    draft.fill('评估循环载荷')
    page.goto(ns['BASE'] + '/agents?tab=tools&from=plain')
    page.get_by_role('button', name='查看公开资料检索工具').click()
    page.get_by_role('button', name='在对话中使用', exact=True).click()
    expect(draft).to_have_value('评估循环载荷')
    label = page.locator('.turn-selection')
    expect(label).to_contain_text('公开资料检索')
    page.reload()
    expect(label).to_contain_text('公开资料检索')
    expect(draft).to_have_value('评估循环载荷')
    label.get_by_role('button', name='移除').click()
    draft.fill('')
    draft.press('/')
    page.get_by_role('button', name='查看全部能力', exact=True).click()
    page.get_by_placeholder('搜索专家、技能或工具动作').fill('检索')
    page.get_by_role('button', name='公开资料检索 工具').click()
    assert not ns['STARTS'] and not ns['CREATES']
    submit = page.get_by_role('button', name='运行公开资料检索', exact=True)
    assert submit.evaluate('button => button.scrollWidth <= button.clientWidth + 1')
    page.set_viewport_size({'width': 375, 'height': 812})
    draft.fill('海洋平台')
    submit.click()
    expect(label).to_have_count(0)
    assert len(ns['STARTS']) == 1 and ns['STARTS'][0]['selection'] == {'kind': 'tool', 'key': 'web_search'}
    assert ns['STARTS'][0]['content'] == '海洋平台' and ns['CHATS']['plain']['chat_mode'] == 'ask'
    assert not errors, errors
    browser.close()
    print('PASS: catalog and composer select the same action, the draft survives reload, and only sending starts a task.')
