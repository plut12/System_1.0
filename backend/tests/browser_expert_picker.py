"""专家弹窗的真实 Vue 交互、键盘和竞争验收；受控 API，不访问用户数据或模型。"""
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright, Error as PlaywrightError

expect.set_options(timeout=20000)
artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'expert-picker'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'mode': 'real_vue_controlled_api', 'checks': []}
now = '2026-10-21T04:00:00Z'
model = {'id': 'picker-model', 'name': '项目问答模型', 'model_name': 'fixture-chat', 'provider': 'api', 'is_default': True, 'is_available': True}
names = ['文稿生成', '海工技术顾问', '项目规划专家'] + [f'项目资料专家 {index}' for index in range(4, 16)]
agents = [{'id': f'agent-{index}', 'key': 'manuscript' if index == 0 else f'project-expert-{index}', 'name': name,
           'subtitle': '项目工作助手', 'description': '梳理项目资料与实施步骤，结合技术规范分析问题，形成可追溯的工作建议。',
           'version': '1', 'version_id': 'fixture', 'category': ['内容创作', '技术工程', '项目管理'][index % 3],
           'icon': 'file' if index == 0 else 'bot', 'tags': ['资料整理', '实施建议'], 'abilities': [], 'examples': [], 'steps': []}
          for index, name in enumerate(names)]
conversations = [{'id': key, 'title': title, 'agent_key': None, 'model_config_id': model['id'], 'selected_model': model,
                  'chat_mode': 'ask', 'created_at': now, 'updated_at': now} for key, title in [('picker-chat', '保留当前报告和草稿'), ('picker-other', '另一段对话')]]
created, calls, errors, unexpected, held = [], [], [], [], []
catalog_mode = 'ready'
library_failure = False
permission = True
draft = '请保留这份海工项目阶段汇报草稿，并核对图纸版本。'


# 只处理本验收定义的接口，未知调用和运行请求直接记录，不用空成功响应掩盖。
def handle(route):
    parts = urlsplit(route.request.url)
    path = parts.path.removeprefix('/api/v1')
    method = route.request.method
    calls.append((method, path))
    if path == '/auth/refresh': result = {'access_token': 'picker-fixture'}
    elif path == '/auth/me':
        result = {'id': 'picker-user', 'membership_id': 'picker-member', 'username': 'picker-tester', 'display_name': '工作台管理员',
                  'org': {'id': 'picker-org', 'name': '海工项目组'}, 'is_system_admin': True,
                  'permissions': ['chat:use', 'files:read', 'files:write', 'memory:manage_self'] + (['agents:use'] if permission else [])}
    elif path == '/conversations/options': result = {'models': [model], 'skills': [], 'knowledge': {'available': False}, 'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/agents/catalog':
        if catalog_mode == 'hold': held.append(route); return
        if catalog_mode == 'failed': return route.fulfill(status=503, json={'error': {'code': 'CATALOG_UNAVAILABLE', 'message': '专家目录暂时不可用，请稍后重试'}})
        result = {'items': [] if catalog_mode == 'empty' else agents}
    elif path == '/capability-library':
        if library_failure: return route.fulfill(status=503, json={'error': {'code': 'LIBRARY_UNAVAILABLE', 'message': '个人专家列表暂时不可用'}})
        result = {'items': [{'kind': 'agents', 'definition_id': agents[1]['id'], 'added_version': 1, 'created_at': now}]}
    elif path == '/agents/manuscript/options':
        key = parse_qs(parts.query).get('agent_key', ['manuscript'])[0]
        agent = next(item for item in agents if item['key'] == key)
        result = {'agent_key': key, 'agent_name': agent['name'], 'agent_enabled': True, 'agent_version_id': 'fixture', 'version': 1,
                  'models': [{**model, 'max_tokens': 2048}], 'kinds': [], 'worker_online': True, 'export_ready': True, 'can_create': True}
    elif path == '/agents/runs' and method == 'GET': result = {'items': [], 'total': 0}
    elif path == '/files/picker-report/preview':
        result = {'id': 'picker-report', 'name': '原有报告.md', 'content': '# 原有报告\n\n专家弹窗关闭后保留这份报告。'}
    elif path == '/conversations':
        if method == 'POST':
            data = route.request.post_data_json
            result = {**conversations[0], **data, 'id': f'picked-{len(created)}'}
            created.append(result); conversations.append(result)
        else: result = {'items': conversations, 'total': len(conversations), 'page': 1, 'page_size': 50}
    elif path.startswith('/conversations/'):
        key = path.split('/')[2]
        if path.endswith('/messages'):
            items = [{'id': 'existing-answer', 'role': 'assistant', 'content': '# 原有报告\n\n专家弹窗关闭后保留这份报告。', 'created_at': now,
                      'attachments': [{'id': 'picker-report', 'name': '原有报告.md', 'size_bytes': 100, 'status': 'ready'}], 'status': 'complete'}] if key == 'picker-chat' else []
            result = {'items': items, 'total': len(items), 'page': 1, 'page_size': 30}
        elif path.endswith('/memory'): result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        else: result = next(item for item in conversations if item['id'] == key)
    else:
        unexpected.append((method, path)); return route.fulfill(status=500, json={})
    route.fulfill(status=200, json=result)


# 从真实输入区路径打开弹窗；浏览阶段绝不应跳转到 /agents 页面。
def open_picker(page):
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='选择专家', exact=True).click()
    page.get_by_role('button', name='浏览全部专家', exact=True).click()
    modal = page.get_by_role('dialog', name='选择专家', exact=True)
    expect(modal).to_be_visible()
    return modal


# 点击可见卡片标签，使用原生 radio 语义与键盘行为。
def choose(modal, name):
    modal.get_by_role('radio', name=f'选择专家 {name}', exact=True).locator('..').click()


# 同时检查外层视口和浮窗边界，避免仅用 overflow:hidden 掩盖被裁剪的按钮。
def fits(page, modal):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 2')
    box = modal.bounding_box()
    viewport = page.viewport_size
    assert box['x'] >= 0 and box['y'] >= 0
    assert box['x'] + box['width'] <= viewport['width'] + 1
    assert box['y'] + box['height'] <= viewport['height'] + 1
    footer = modal.get_by_role('button', name='确认选择', exact=True).bounding_box()
    assert footer['y'] + footer['height'] <= viewport['height']


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1000}, reduced_motion='reduce')
    context.route('**/api/v1/**', handle)
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/chat/picker-chat', timeout=60000)
        page.wait_for_load_state('networkidle', timeout=60000)
        expect(page.locator('.document-preview-body')).to_contain_text('原有报告')
        page.get_by_role('textbox', name='输入内容', exact=True).fill(draft)
        source = page.url
        modal = open_picker(page)
        expect(modal.get_by_role('radio')).to_have_count(15)
        expect(modal.get_by_role('button', name='确认选择', exact=True)).to_be_disabled()
        assert page.url == source and not created
        assert modal.evaluate('el => getComputedStyle(el).backgroundColor') == 'rgb(255, 255, 255)'
        assert modal.locator('.expert-picker-grid').evaluate('el => getComputedStyle(el).gridTemplateColumns.split(" ").length') == 3
        fits(page, modal)
        page.screenshot(path=str(artifacts / 'desktop-expert-picker.png'), full_page=True)
        modal.get_by_role('textbox', name='搜索全部专家').fill('海工技术')
        expect(modal.get_by_role('radio')).to_have_count(1)
        choose(modal, '海工技术顾问')
        expect(modal.get_by_role('radio', name='选择专家 海工技术顾问')).to_be_checked()
        assert not created and page.url == source
        modal.get_by_role('button', name='取消', exact=True).click()
        expect(modal).to_have_count(0)
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(draft)
        expect(page.locator('.document-preview-body')).to_contain_text('原有报告')
        expect(page.get_by_role('button', name='添加资料', exact=True)).to_be_focused()
        report['checks'].append('white_three_column_modal_search_selection_cancel_preserves_route_draft_model_and_report')

        modal = open_picker(page)
        modal.get_by_role('button', name='技术工程', exact=True).click()
        expect(modal.get_by_role('radio')).to_have_count(5)
        modal.get_by_role('tab', name=re.compile('我的专家')).click()
        expect(modal.get_by_role('radio')).to_have_count(1)
        choose(modal, '海工技术顾问')
        modal.get_by_role('textbox', name='搜索全部专家').fill('没有这样的专家')
        expect(modal.get_by_text('没有找到匹配的专家')).to_be_visible()
        expect(modal.locator('.expert-picker-selection')).to_contain_text('海工技术顾问')
        modal.get_by_role('textbox', name='搜索全部专家').fill('')
        page.screenshot(path=str(artifacts / 'personal-experts-selected.png'), full_page=True)
        modal.get_by_role('button', name='确认选择', exact=True).click()
        expect(page.locator('.agent-chat')).to_be_visible()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(draft)
        expect(page.locator('.composer-model-select')).to_contain_text(model['name'])
        assert len(created) == 1 and created[0]['agent_key'] == agents[1]['key'] and created[0]['model_config_id'] == model['id']
        report['checks'].append('categories_real_personal_library_confirm_creates_once_preserving_draft_and_model_no_run')

        source = page.url
        modal = open_picker(page)
        expect(modal.get_by_role('radio', name='选择专家 海工技术顾问')).to_be_checked()
        modal.get_by_role('button', name='确认选择', exact=True).click()
        expect(modal).to_have_count(0)
        assert len(created) == 1 and page.url == source
        modal = open_picker(page)
        modal.get_by_role('tab', name=re.compile('专家')).first.focus()
        page.keyboard.press('End')
        expect(modal.get_by_role('tab', name=re.compile('我的专家'))).to_have_attribute('aria-selected', 'true')
        page.keyboard.press('Escape')
        expect(modal).to_have_count(0)
        modal = open_picker(page)
        page.mouse.click(5, 5)
        expect(modal).to_have_count(0)
        report['checks'].append('current_expert_preselected_confirm_no_duplicate_keyboard_tabs_escape_and_mask_cancel')

        library_failure = True
        modal = open_picker(page)
        expect(modal.get_by_role('radio')).to_have_count(15)
        modal.get_by_role('tab', name=re.compile('我的专家')).click()
        expect(modal.get_by_role('alert')).to_contain_text('个人专家列表暂时不可用')
        library_failure = False
        modal.get_by_role('button', name='重新加载专家').click()
        expect(modal.get_by_role('radio')).to_have_count(1)
        modal.get_by_role('button', name='取消', exact=True).click()
        catalog_mode = 'failed'
        modal = open_picker(page)
        expect(modal.get_by_role('alert')).to_contain_text('专家目录暂时不可用')
        expect(modal.get_by_role('button', name='确认选择', exact=True)).to_be_disabled()
        catalog_mode = 'ready'; modal.get_by_role('button', name='重新加载专家').click()
        expect(modal.get_by_role('radio')).to_have_count(15)
        modal.get_by_role('button', name='关闭专家选择').click()
        catalog_mode = 'empty'
        modal = open_picker(page)
        expect(modal.get_by_text('暂无可用专家', exact=True)).to_be_visible()
        expect(modal.get_by_role('button', name='确认选择', exact=True)).to_be_disabled()
        modal.get_by_role('button', name='取消', exact=True).click(); catalog_mode = 'ready'
        report['checks'].append('catalog_failure_retry_empty_and_independent_personal_library_failure')

        for width, height in [(390, 844), (320, 640), (844, 390)]:
            page.set_viewport_size({'width': width, 'height': height})
            modal = open_picker(page)
            expect(modal.get_by_role('radio')).to_have_count(15)
            fits(page, modal)
            modal.get_by_role('button', name='确认选择', exact=True).focus()
            page.keyboard.press('Tab')
            assert modal.evaluate('el => el.contains(document.activeElement)')
            page.screenshot(path=str(artifacts / f'mobile-{width}.png'), full_page=True)
            page.keyboard.press('Escape'); expect(modal).to_have_count(0)
        report['checks'].append('mobile_390_320_landscape_footer_visible_scroll_and_focus_trap')

        page.set_viewport_size({'width': 1600, 'height': 1000})
        catalog_mode = 'hold'
        modal = open_picker(page)
        expect(modal.get_by_role('status')).to_contain_text('正在加载专家')
        page.goto('http://127.0.0.1:15173/chat/picker-other', timeout=60000)
        expect(page.locator('.conversation-header h2')).to_have_text('另一段对话')
        for route in held:
            try: route.fulfill(status=200, json={'items': agents})
            except PlaywrightError: pass
        catalog_mode = 'ready'
        expect(page.get_by_role('dialog', name='选择专家', exact=True)).to_have_count(0)
        modal = open_picker(page)
        expect(modal.get_by_role('radio')).to_have_count(15)
        expect(modal.get_by_role('button', name='确认选择', exact=True)).to_be_disabled()
        modal.get_by_role('button', name='取消', exact=True).click()
        report['checks'].append('route_change_aborts_old_catalog_response_and_does_not_restore_old_selection')

        permission = False
        page.reload(); page.wait_for_load_state('networkidle')
        page.get_by_role('button', name='添加资料', exact=True).click()
        expect(page.get_by_role('menuitem', name='选择专家', exact=True)).to_be_disabled()
        expect(page.get_by_role('dialog', name='选择专家', exact=True)).to_have_count(0)
        assert not any(method == 'POST' and path in ['/agents/runs', '/agents/manuscript/runs'] for method, path in calls)
        assert not errors, errors
        assert not unexpected, unexpected
        report['checks'].append('missing_permission_disables_entry_no_unexpected_requests_or_javascript_errors')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
        raise
    finally:
        report['page_errors'] = errors; report['unexpected_requests'] = unexpected
        (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
