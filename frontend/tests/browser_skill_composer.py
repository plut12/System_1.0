"""通过本机 Vue 页面及内存接口验证聊天技能，运行方法同 browser_turn_capabilities.py。"""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
base = urlsplit(ns['BASE'])
assert base.hostname in ('127.0.0.1', 'localhost', '::1')

sources = ['crossref', 'arxiv', 'wikipedia', 'github']
review = {
    'id': 'review', 'key': 'manuscript-review', 'name': '文稿审校修订', 'description': '检查措辞和错别字',
    'chat_available': True, 'chat_unavailable_reason': None, 'version': 1, 'stage': 'reviewing',
}
search = {
    'id': 'search', 'key': 'multi-search-engine', 'name': '多引擎搜索', 'description': '按资料源查找公开文献',
    'chat_available': True, 'chat_unavailable_reason': None, 'version': 5, 'stage': 'custom',
    'release_id': 'search-release-2', 'release_no': 2,
    'runtime': {
        'mode': 'tool_guided', 'message_argument': 'query', 'min_attachments': 0, 'max_attachments': 0,
        'required_tool_keys': ['read_package_resource'], 'optional_tool_keys': ['web_search'],
        'resources': [], 'output': {'kind': 'markdown'},
        'input_schema': {'required': ['query'], 'properties': {
            'query': {'type': 'string', 'title': '公开检索词', 'maxLength': 300},
            'primary_source': {'type': 'string', 'title': '主要资料源', 'enum': sources, 'default': 'crossref'},
            'secondary_source': {'type': 'string', 'title': '补充资料源', 'enum': [*sources, 'none'], 'default': 'arxiv'},
            'external_search': {'type': 'boolean', 'title': '允许申请公开资料检索', 'default': False},
        }},
    },
}
report = {
    **review, 'id': 'report', 'key': 'report-check', 'name': '技术报告证据核对', 'description': '核对报告中的依据',
    'release_id': 'report-release', 'release_no': 1,
    'runtime': {
        'mode': 'tool_guided', 'min_attachments': 1, 'max_attachments': 1, 'required_tool_keys': ['read_file'],
        'optional_tool_keys': ['web_search'], 'resources': [], 'output': {'kind': 'markdown'},
        'input_schema': {'required': ['focus'], 'properties': {
            'focus': {'type': 'string', 'title': '核对重点'}, 'external_search': search['runtime']['input_schema']['properties']['external_search'],
        }},
    },
}
skills = [review, search, report]
patches, submissions, runs = [], [], []


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    if (url.scheme, url.netloc) != (base.scheme, base.netloc):
        return route.abort()
    if not url.path.startswith('/api/'):
        return route.continue_()
    path = url.path.removeprefix('/api/v1')
    if path == '/skills/catalog':
        return route.fulfill(json={'items': skills, 'next_cursor': None})
    if path == '/skills/market/recommended':
        return route.fulfill(json={'items': [{**s, 'category': '常用技能', 'featured': False, 'use_count': 1,
                                              'install_count': 1, 'updated_at': ns['NOW']} for s in skills]})
    if path == '/skills/market/suites':
        return route.fulfill(json={'items': []})
    if path == '/skills/review':
        return route.fulfill(json={**review, 'examples': ['审校这份文稿']})
    if path == '/tools':
        return route.fulfill(json=[])
    if path == '/conversations/options':
        return route.fulfill(json={
            'models': ns['MODELS'], 'skills': skills, 'knowledge': {'available': False, 'items': []},
            'max_attachments': 10, 'ask_file_qa': True, 'generation_available': True, 'chat_timeout_seconds': 300,
        })
    if path == '/conversations/plain/skill' and request.method == 'PATCH':
        body = request.post_data_json
        patches.append(body)
        chat = ns['CHATS']['plain']
        chosen = next((s for s in (review, search) if s['id'] == body['skill_id']), None)
        chat.update(skill_id=body['skill_id'], selected_skill=chosen, skill_release_id=body.get('skill_release_id'))
        return route.fulfill(json=chat)
    if path.endswith('/runs') and request.method == 'POST':
        runs.append(request.post_data_json)
        return route.fulfill(content_type='text/event-stream', body='data: {"type":"accepted","run_id":"turn-1"}\n\n')
    if path == '/conversations/plain/task-runs' and request.method == 'POST':
        submissions.append(request.post_data_json)
        if len(submissions) == 1:
            return route.fulfill(status=503, json={'error': {'message': '模拟技能任务暂不可用'}})
    ns['handle'](route)


def check_width(control):
    expect(control).to_be_visible()
    assert control.evaluate('''el => {
        const box = el.getBoundingClientRect()
        return box.left >= -1 && box.right <= innerWidth + 1
            && document.documentElement.scrollWidth <= innerWidth + 1
    }''')


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1280, 'height': 800}, service_workers='block', reduced_motion='reduce')
    page.set_default_timeout(8000)
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.route('**/*', handle)
    page.goto(ns['BASE'].rstrip('/') + '/chat/plain')
    draft = page.get_by_role('textbox', name='输入内容', exact=True)
    tag = page.locator('.composer-skill-tag')
    review_settings = page.get_by_role('button', name='技能设置 文稿审校修订', exact=True)
    search_settings = page.get_by_role('button', name='技能设置 多引擎搜索', exact=True)
    permission = page.get_by_role('checkbox', name='允许申请公开资料检索')
    query = page.get_by_role('textbox', name='公开检索词')
    primary = page.get_by_role('combobox', name='主要资料源')
    secondary = page.get_by_role('combobox', name='补充资料源')
    submit = page.get_by_role('button', name='运行多引擎搜索', exact=True)

    # Escape 不丢字，按描述匹配后 Enter 仅替换命令，正文中的退格仍然编辑文字。
    expect(page.get_by_role('button', name='添加资料', exact=True)).to_be_enabled()
    draft.fill('参考 https://example.org/ship')
    expect(page.locator('.slash-menu')).to_have_count(0)
    draft.fill('请核对 /文稿 载荷')
    draft.evaluate("e => {e.setSelectionRange(7, 7); e.dispatchEvent(new Event('click'))}")
    expect(page.locator('.slash-options')).to_be_visible()
    draft.evaluate("e => e.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', isComposing:true, bubbles:true}))")
    expect(draft).to_have_value('请核对 /文稿 载荷')
    draft.press('Enter')
    expect(draft).to_have_value('请核对 载荷')
    assert draft.evaluate('el => el.selectionStart') == 4
    draft.press('Shift+Enter')
    expect(draft).to_have_value('请核对 \n载荷')
    draft.fill('测量值' * 1000)
    expect(page.locator('.skill-input')).to_have_class('skill-input skill-stacked')
    page.get_by_role('button', name='移除本条技能').click()
    draft.fill('核对报告 /文稿')
    option = page.get_by_role('option').filter(has_text=review['name'])
    expect(option).to_be_visible()
    draft.press('Escape')
    expect(option).not_to_be_visible()
    expect(draft).to_have_value('核对报告 /文稿')
    draft.fill('核对报告 /错别字')
    expect(option).to_be_visible()
    draft.press('Enter')
    expect(draft).to_have_value('核对报告 ')
    expect(draft).to_be_focused()
    draft.press('Backspace')
    expect(draft).to_have_value('核对报告')
    expect(review_settings).to_be_visible()
    draft.fill('')
    draft.press('Backspace')
    expect(tag).to_have_count(0)
    assert not patches and not submissions and not runs

    # 能力中心的示例不覆盖已有正文，返回会话时与输入框共用一份选中状态。
    draft.fill('保留已填写的要求')
    page.goto(ns['BASE'] + '/agents?tab=skills&from=plain')
    page.get_by_role('button', name='查看文稿审校修订技能', exact=True).click()
    page.get_by_role('button', name='审校这份文稿', exact=True).click()
    expect(review_settings).to_be_visible()
    expect(draft).to_have_value('保留已填写的要求')
    page.get_by_role('button', name='移除本条技能').click()
    assert not patches and not submissions and not runs

    # 从全部能力返回不吞正文。加号菜单的输入框可编辑、可用方向键选中，选择后只向 /runs 传结构化信息。
    draft.fill('检查甲板 /没有匹配')
    page.get_by_role('button', name='查看全部能力').click()
    page.get_by_placeholder('搜索专家、技能或工具动作').fill('措辞')
    expect(page.locator('.turn-options button')).to_have_count(1)
    page.keyboard.press('Escape')
    expect(draft).to_have_value('检查甲板 /没有匹配')
    draft.fill('检查甲板')
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='选择技能').click()
    field = page.get_by_role('textbox', name='搜索对话技能')
    field.fill('措辞')
    field.press('ArrowLeft')
    expect(field).to_be_focused()
    field.press('ArrowDown')
    expect(page.get_by_role('option').filter(has_text=review['name'])).to_be_focused()
    page.keyboard.press('Enter')
    expect(review_settings).to_be_visible()
    expect(draft).to_be_focused()
    expect(draft).to_have_value('检查甲板')
    assert not runs
    draft.press('Enter')
    expect(tag).to_have_count(0)
    expect(draft).to_have_value('')
    assert len(runs) == 1 and runs[0]['content'] == '检查甲板' and runs[0]['skill_id'] is None
    assert runs[0]['selection'] == {'kind': 'skill', 'key': review['key'], 'definition_id': 'review', 'version': 1}
    expect(page.locator('.composer-add')).to_be_enabled()
    draft.fill('请核实 /技术报告')
    draft.press('Enter')
    expect(page.get_by_role('textbox', name='核对重点')).to_be_visible()
    expect(permission).to_be_visible()
    expect(page.get_by_text('需要 1 份附件')).to_be_visible()
    page.get_by_role('button', name='移除本条技能').click()

    # 只有显式固定和取消才可更改会话默认，空输入退格不能清除固定技能。
    draft.fill('/manuscript-review')
    expect(option).to_be_visible()
    draft.press('Enter')
    review_settings.click()
    expect(page.get_by_text('仅本条', exact=True)).to_be_visible()
    page.get_by_role('button', name='设为会话默认', exact=True).click()
    cancel = page.get_by_role('button', name='取消会话默认技能', exact=True)
    expect(cancel).to_have_count(1)
    assert patches == [{'skill_id': 'review', 'skill_version': 1}]
    page.reload()
    expect(review_settings).to_be_visible()
    draft.press('Backspace')
    expect(review_settings).to_be_visible()
    assert len(patches) == 1
    # 同一技能显式选择与默认偏好仍分开，重选不会重复画标签或解除默认绑定。
    draft.fill('再次审校 /文稿')
    draft.press('Enter')
    expect(tag).to_have_count(1)
    expect(cancel).to_have_count(0)
    draft.press('Enter')
    expect(cancel).to_have_count(1)
    expect(page.locator('.composer-add')).to_be_enabled()
    assert len(runs) == 2 and runs[1]['selection'] == runs[0]['selection'] and runs[1]['skill_id'] == 'review'
    draft.fill('/')
    draft.press('ArrowDown')
    draft.press('Tab')
    expect(search_settings).to_be_visible()
    expect(cancel).to_have_count(0)
    draft.press('Backspace')
    expect(review_settings).to_be_visible()
    expect(cancel).to_have_count(1)
    tag.hover()
    cancel.click()
    expect(tag).to_have_count(0)
    assert len(patches) == 2 and patches[-1]['skill_id'] is None

    # 新建对话时固定搜索技能，刷新仍使用规划模式。取消默认之后重新选择不得恢复旧勾选。
    page.goto(ns['BASE'] + '/?mode=plan')
    expect(page.locator('.composer-mode-context')).to_contain_text('规划')
    draft.fill('/搜索')
    expect(page.get_by_role('option').filter(has_text=search['name'])).to_be_visible()
    draft.press('Enter')
    permission.check()
    search_settings.click()
    query.fill('独立检索词')
    page.get_by_role('button', name='设为会话默认').click()
    expect(cancel).to_be_visible()
    page.goto(ns['BASE'] + '/')
    expect(page.locator('.composer-mode-context')).to_contain_text('规划')
    expect(permission).to_be_checked()
    cancel.click()
    draft.fill('/搜索')
    expect(page.get_by_role('option').filter(has_text=search['name'])).to_be_visible()
    draft.press('Enter')
    expect(permission).not_to_be_checked()
    draft.fill('海' * 301)
    draft.press('Enter')
    expect(query).to_be_visible()
    expect(query).to_have_value('')
    page.keyboard.press('Escape')
    page.goto(ns['BASE'] + '/chat/plain')
    expect(page.locator('.composer-add')).to_be_enabled()

    # 窄屏检索权限默认关闭。移除之后重新选择，前一份未提交的授权和参数不得继承。
    for attempt in range(2):
        page.set_viewport_size({'width': 375 if attempt else 320, 'height': 812})
        draft.fill('整理船舶资料 /搜索')
        expect(page.get_by_role('option').filter(has_text=search['name'])).to_be_visible()
        draft.press('Enter')
        expect(draft).to_have_value('整理船舶资料 ')
        check_width(tag)
        check_width(permission)
        expect(permission).not_to_be_checked()
        expect(query).not_to_be_visible()
        permission.check()
        search_settings.click()
        check_width(page.get_by_role('dialog', name='多引擎搜索设置'))
        expect(page.get_by_text('发布 v2', exact=True)).to_be_visible()
        for field in (query, primary, secondary):
            check_width(field)
        expect(query).to_have_value('')
        query.fill('船舶疲劳载荷')
        primary.select_option(label='Wikipedia')
        secondary.select_option(label='不使用')
        page.keyboard.press('Escape')
        expect(query).not_to_be_visible()
        if not attempt:
            tag.hover()
            page.get_by_role('button', name='移除本条技能', exact=True).click()
            expect(tag).to_have_count(0)
            expect(draft).to_have_value('整理船舶资料 ')
    assert not ns['STARTS'] and not ns['CREATES'] and not submissions and len(runs) == 2

    # 失败后刷新，再显式重试。技术版本与发布号不同，请求号、选择和参数应原样恢复。
    submit.click()
    expect(page.get_by_text('模拟技能任务暂不可用', exact=True)).to_be_visible()
    expect(submit).to_be_enabled()
    page.reload()
    expect(draft).to_have_value('整理船舶资料 ')
    expect(permission).to_be_checked()
    search_settings.click()
    expect(query).to_have_value('船舶疲劳载荷')
    expect(primary.locator('option:checked')).to_have_text('Wikipedia')
    expect(secondary.locator('option:checked')).to_have_text('不使用')
    page.keyboard.press('Escape')
    assert len(submissions) == 1
    submit.click()
    expect(tag).to_have_count(0)
    expect(draft).to_have_value('')
    assert len(submissions) == 2 and submissions[0] == submissions[1]
    body = submissions[1]
    assert body['client_request_id'] and body['content'] == '整理船舶资料'
    assert body['selection'] == {
        'kind': 'skill', 'key': search['key'], 'definition_id': search['id'],
        'version': 5, 'release_id': search['release_id'],
    }
    assert body['skill_arguments'] == {
        'external_search': True, 'query': '船舶疲劳载荷', 'primary_source': 'wikipedia', 'secondary_source': 'none',
    }
    assert len(ns['STARTS']) == 1 and len(patches) == 2 and len(runs) == 2
    assert not errors, errors
    browser.close()
    print('PASS: skill selection, default scope, narrow-screen search settings and retry with a frozen release.')
