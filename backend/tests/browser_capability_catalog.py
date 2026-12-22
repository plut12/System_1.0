"""使用隔离组织打开能力目录，检查不同身份下的专家、技能及个人收藏界面。

使用隔离组织的实际 API，不调用模型或修改用户数据。
"""
import json
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

root = Path(__file__).resolve().parents[2]
artifacts = root / 'artifacts'
artifacts.mkdir(exist_ok=True)
report = {'mode': 'real_api_isolated_org_no_model_calls', 'result': 'running', 'checks': []}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Catalog-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15,
                   headers={'Origin': 'http://127.0.0.1:15173'})


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status()
    return response.json()


# 用本用例账号完成认证并建立页面或 API 状态，不复用其他测试的登录会话。
def login(page, account):
    # 只为当前用例补充测试组织标识，不允许影响真实组织请求。
    def org(route):
        body = route.request.post_data_json
        body['org_slug'] = account.org_slug
        route.continue_(post_data=json.dumps(body))
    page.route('**/api/v1/auth/login', org)
    page.goto('http://127.0.0.1:15173/agents')
    page.wait_for_load_state('networkidle')
    page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
    page.get_by_role('textbox', name='密码', exact=True).fill(password)
    page.get_by_role('button', name='登录', exact=True).click()
    page.wait_for_url('http://127.0.0.1:15173/', timeout=15000)
    page.wait_for_load_state('networkidle')
    page.goto('http://127.0.0.1:15173/agents')
    page.wait_for_load_state('networkidle')


# 检查当前视口下页面和控件几何边界，发现横向溢出立即失败。
def fits(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'horizontal page overflow'


try:
    env = next(fixture)
    member, admin = env.accounts['one_member'], env.accounts['one_admin']
    assert api.get('/tools').status_code == 401
    token = checked(api.post('/auth/login', json={'username': admin.username, 'password': password, 'org_slug': admin.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + token['access_token']
    public_tools = checked(api.get('/tools'))
    assert {item['key'] for item in public_tools} == {
        'export-docx', 'export-pdf', 'web_search', 'list_files', 'read_file',
        'save_markdown', 'execute_skill', 'export_document', 'load_skill', 'read_package_resource'}
    check('authenticated_real_tool_catalog')
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        member_context = browser.new_context(viewport={'width': 1680, 'height': 1000}, reduced_motion='reduce')
        page = member_context.new_page()
        errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            login(page, member)
            expect(page.locator('.desktop-sidebar').get_by_role('link', name='Agent&Skill&Tool', exact=True)).to_be_visible()
            expect(page.get_by_role('tab')).to_have_count(3)
            expect(page.get_by_role('tab', name='Agent', exact=True)).to_have_attribute('aria-selected', 'true')
            expect(page.locator('.capability-card')).to_have_count(1)
            expect(page.get_by_role('button', name='管理', exact=True)).to_have_count(0)
            fits(page)
            page.screenshot(path=str(artifacts / 'capability-agent.png'), full_page=True)
            check('three_tabs_and_member_has_no_management_entry')

            page.get_by_role('button', name='添加文稿生成', exact=True).click()
            expect(page.get_by_role('button', name='移除文稿生成', exact=True)).to_be_visible()
            page.locator('.capability-header-actions').get_by_role('button', name='我的专家').click()
            expect(page.locator('.capability-card')).to_have_count(1)
            assert 'view=mine' in page.url
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.get_by_role('button', name='移除文稿生成', exact=True)).to_be_visible()
            page.get_by_role('button', name='移除文稿生成', exact=True).click()
            expect(page.get_by_role('heading', name='还没有添加内容')).to_be_visible()
            page.get_by_role('button', name='浏览专家', exact=True).click()
            expect(page.locator('.capability-card')).to_have_count(1)
            check('personal_agent_add_refresh_remove_and_empty_state')

            page.get_by_role('textbox', name='搜索 Agent').fill('不存在的助手')
            expect(page.get_by_role('heading', name='没有找到匹配内容')).to_be_visible()
            page.get_by_role('button', name='清除筛选').click()
            expect(page.locator('.capability-card')).to_have_count(1)
            check('search_empty_state_and_clear_filter')

            page.get_by_role('tab', name='Agent', exact=True).focus()
            page.keyboard.press('ArrowRight')
            expect(page.get_by_role('tab', name='Skill', exact=True)).to_have_attribute('aria-selected', 'true')
            expect(page.locator('.capability-card')).to_have_count(3)
            page.get_by_role('button', name='添加文稿提纲规划', exact=True).click()
            expect(page.get_by_role('button', name='移除文稿提纲规划', exact=True)).to_be_visible()
            page.locator('.capability-header-actions').get_by_role('button', name='已添加技能').click()
            expect(page.locator('.capability-card')).to_have_count(1)
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.capability-card')).to_have_count(1)
            page.screenshot(path=str(artifacts / 'capability-personal-skills.png'), full_page=True)
            page.get_by_role('button', name='查看文稿提纲规划技能', exact=True).click()
            page.get_by_role('button', name='在对话中使用', exact=True).click()
            expect(page.locator('.composer-skill-tag')).to_contain_text('文稿提纲规划')
            page.goto('http://127.0.0.1:15173/agents?tab=skills')
            page.wait_for_load_state('networkidle')
            expect(page.locator('.capability-card')).to_have_count(3)
            check('personal_skill_persistence_and_bound_conversation')
            page.get_by_label('目录排序').select_option('name')
            names = page.locator('.capability-card-copy strong').all_text_contents()
            assert len(names) == 3
            page.get_by_label('目录排序').select_option('newest')
            expect(page.locator('.capability-card')).to_have_count(3)
            page.get_by_label('目录排序').select_option('recommended')
            check('directory_sort_modes')
            page.get_by_role('button', name='提纲规划', exact=True).click()
            expect(page.locator('.capability-card')).to_have_count(1)
            page.get_by_role('textbox', name='搜索 Skill').fill('MANUSCRIPT-PLAN')
            expect(page.locator('.capability-card')).to_have_count(1)
            page.get_by_role('button', name='查看文稿提纲规划 Skill', exact=True).click()
            expect(page.locator('.catalog-skill-instructions')).to_contain_text('写作目的')
            expect(page.get_by_role('button', name='召唤', exact=True)).to_have_count(0)
            page.get_by_role('button', name='查看 Agent', exact=True).click()
            expect(page.get_by_role('tab', name='Agent', exact=True)).to_have_attribute('aria-selected', 'true')
            check('keyboard_tabs_skill_category_case_insensitive_search_and_details')

            page.get_by_role('tab', name='Skill', exact=True).click()
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.get_by_role('tab', name='Skill', exact=True)).to_have_attribute('aria-selected', 'true')
            expect(page.locator('.capability-card')).to_have_count(3)
            page.screenshot(path=str(artifacts / 'capability-skill.png'), full_page=True)
            check('tab_restored_after_reload')

            skill = checked(api.get('/admin/skills'))['items'][0]
            checked(api.patch('/admin/skills/' + skill['id'], json={'expected_version': skill['version'], 'is_visible': False}))
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.capability-card')).to_have_count(2)
            check('hidden_database_skill_is_not_exposed_in_directory')

            page.get_by_role('tab', name='Tool', exact=True).click()
            expect(page.locator('.capability-card')).to_have_count(len(public_tools))
            page.get_by_role('textbox', name='搜索 Tool').fill('PDF 文档导出')
            expect(page.locator('.capability-card')).to_have_count(1)
            page.get_by_role('button', name='查看PDF 文档导出工具', exact=True).click()
            expect(page.locator('.catalog-tool-state')).to_contain_text('已接入' if public_tools[1]['available'] else public_tools[1]['unavailable_reason'])
            expect(page.get_by_text('文件保存在会话中', exact=False)).to_be_visible()
            page.keyboard.press('Escape')
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.get_by_role('tab', name='Tool', exact=True)).to_have_attribute('aria-selected', 'true')
            expect(page.locator('.capability-card')).to_have_count(len(public_tools))
            page.screenshot(path=str(artifacts / 'capability-tool.png'), full_page=True)
            check('tool_search_state_details_and_refresh')

            # 受控返回目录服务故障，验证界面能展示错误并重试，而非误报空目录。
            page.route('**/api/v1/tools', lambda route: route.fulfill(status=503, content_type='application/json', body=json.dumps({'error': {'message': '工具目录暂不可用'}})))
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.get_by_role('alert')).to_contain_text('工具目录暂不可用')
            page.unroute('**/api/v1/tools')
            page.get_by_role('button', name='重试', exact=True).click()
            expect(page.get_by_role('alert')).to_have_count(0)
            expect(page.locator('.capability-card')).to_have_count(len(public_tools))
            check('loading_failure_and_retry')

            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844})
                fits(page)
                page.get_by_role('button', name='查看Word 文档导出工具', exact=True).click()
                expect(page.get_by_role('dialog')).to_be_visible()
                fits(page)
                page.keyboard.press('Escape')
                expect(page.locator('.n-modal-mask')).to_have_count(0)
            page.get_by_role('tab', name='Tool', exact=True).click()
            page.screenshot(path=str(artifacts / 'capability-mobile.png'), full_page=True)
            page.get_by_role('button', name='打开导航', exact=True).click()
            expect(page.locator('.n-drawer').get_by_role('link', name='Agent&Skill&Tool', exact=True)).to_be_visible()
            page.keyboard.press('Escape')
            check('narrow_mobile_tabs_search_details_and_navigation')

            page.set_viewport_size({'width': 1680, 'height': 1000})
            page.get_by_role('tab', name='Agent', exact=True).click()
            page.get_by_role('button', name='查看文稿生成智能体', exact=True).click()
            expect(page.get_by_role('button', name='召唤', exact=True)).to_be_visible()
            page.get_by_role('button', name='召唤', exact=True).click()
            expect(page.locator('.agent-chat')).to_be_visible()
            expect(page.locator('.composer-agent-badge')).to_contain_text('文稿生成')
            check('summon_still_opens_bound_agent_conversation')

            admin_context = browser.new_context(viewport={'width': 1680, 'height': 1000}, reduced_motion='reduce')
            admin_page = admin_context.new_page()
            # 为第二个浏览器上下文单独收集脚本异常，避免遗漏成员切换路径。
            admin_page.on('pageerror', lambda error: errors.append(str(error)))
            login(admin_page, admin)
            admin_page.get_by_role('tab', name='Skill', exact=True).click()
            admin_page.get_by_role('button', name='管理', exact=True).click()
            expect(admin_page.locator('.definition-tabs button.active')).to_have_text('Skill')
            expect(admin_page.get_by_role('button', name='新增Skill', exact=True)).to_be_visible()
            check('admin_management_opens_corresponding_skill_category')
            assert not errors, errors
            check('no_browser_javascript_errors')
            report['result'] = 'passed'
        except Exception:
            report['result'] = 'failed'
            page.screenshot(path=str(artifacts / 'capability-catalog-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    (artifacts / 'capability-catalog-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
