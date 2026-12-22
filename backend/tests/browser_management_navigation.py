"""使用隔离账号检查账户菜单中的管理入口、分类导航和移动端选中状态。"""
import json
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment


BASE = 'http://127.0.0.1:15173'
ARTIFACTS = Path(__file__).resolve().parents[2] / 'artifacts'
SECTIONS = [
    ('智能体与 Skill 管理', '/admin/agents-skills', '/admin/agents'),
    ('专家评测', '/admin/evaluations', '/evaluations/runs'),
    ('成员管理', '/admin/users', '/admin/users'),
    ('角色权限', '/admin/roles', '/admin/roles'),
    ('日志中心', '/logs', '/logs/audit'),
    ('使用统计', '/stats', '/stats/overview'),
    ('系统状态', '/system', '/system/health'),
]
report = {'mode': 'real_api_isolated_org', 'result': 'running', 'checks': []}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Navigation-test-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
ARTIFACTS.mkdir(exist_ok=True)


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 用本用例账号完成认证并建立页面或 API 状态，不复用其他测试的登录会话。
def login(browser, account, errors):
    context = browser.new_context(viewport={'width': 1500, 'height': 1000}, reduced_motion='reduce')
    page = context.new_page()
    page.set_default_timeout(12000)
    # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
    page.on('pageerror', lambda error: errors.append(str(error)))

    # 把受控登录请求绑定到本用例组织，覆盖多组织身份恢复。
    def organization(route):
        body = route.request.post_data_json
        body['org_slug'] = account.org_slug
        route.continue_(post_data=json.dumps(body))

    page.route('**/api/v1/auth/login', organization)
    page.goto(BASE)
    page.wait_for_load_state('networkidle')
    page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
    page.get_by_role('textbox', name='密码', exact=True).fill(password)
    page.get_by_role('button', name='登录', exact=True).click()
    expect(page.locator('.app-shell')).to_be_visible()
    page.wait_for_load_state('networkidle')
    return context, page


# 通过账号菜单进入管理容器，不直接绕过导航与路由权限。
def open_management(page):
    page.get_by_role('button', name='账号菜单', exact=True).click()
    expect(page.get_by_role('menu', name='账号设置')).to_be_visible()
    # 筛选管理分类对应的 API 响应，验证导航确实加载正确模块。
    with page.expect_response(lambda response: any(response.url.split('?')[0].endswith('/api/v1' + endpoint)
                                                  for _, _, endpoint in SECTIONS)) as loaded:
        page.get_by_role('menuitem', name='管理与运维', exact=True).click()
    assert loaded.value.status == 200
    expect(page.get_by_role('heading', name='管理与运维', level=1, exact=True)).to_be_visible()
    page.wait_for_load_state('networkidle')


# 核对当前管理分类处于选中状态，并与路由和展示内容一致。
def selected(page, title, path):
    page.wait_for_url(BASE + path)
    expect(page.get_by_role('navigation', name='管理分类', exact=True).get_by_role('link', name=title, exact=True)) \
        .to_have_attribute('aria-current', 'page')
    expect(page.get_by_role('heading', name=title, level=2, exact=True)).to_be_visible()
    page.wait_for_load_state('networkidle')
    expect(page.locator('.management-content .n-spin-body')).to_be_hidden()
    expect(page.locator('.inline-error')).to_have_count(0)


try:
    env = next(fixture)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context, page = login(browser, env.accounts['one_admin'], errors)
        responses = []
        # 记录去掉查询串后的端点和状态码，供管理权限隔离断言使用。
        page.on('response', lambda response: responses.append((response.url.split('?')[0], response.status)))
        try:
            expect(page.locator('.desktop-sidebar').get_by_role('navigation', name='管理导航')).to_have_count(0)
            for title, _, _ in SECTIONS:
                expect(page.locator('.desktop-sidebar').get_by_role('link', name=title, exact=True)).to_have_count(0)
            page.get_by_role('button', name='账号菜单', exact=True).click()
            expect(page.get_by_role('menuitem', name='管理与运维', exact=True)).to_be_visible()
            expect(page.get_by_role('menuitem', name='模型配置', exact=True)).to_be_visible()
            expect(page.get_by_role('menuitem', name='记忆管理', exact=True)).to_be_visible()
            page.screenshot(path=str(ARTIFACTS / 'management-account-menu.png'), full_page=True)
            page.keyboard.press('Escape')
            check('management_moved_to_account_menu_and_sidebar_freed')

            open_management(page)
            nav = page.get_by_role('navigation', name='管理分类', exact=True)
            expect(nav.get_by_role('link')).to_have_text([entry[0] for entry in SECTIONS])
            selected(page, *SECTIONS[0][:2])
            check('account_entry_opens_first_authorized_category')

            for index, (title, path, endpoint) in enumerate(SECTIONS):
                if index:
                    # 只等待当前分类的目标端点，避免前一分类残留请求造成误判。
                    with page.expect_response(lambda response: response.url.split('?')[0].endswith('/api/v1' + endpoint)) as loaded:
                        nav.get_by_role('link', name=title, exact=True).click()
                    assert loaded.value.status == 200, endpoint
                selected(page, title, path)
                assert any(url.endswith('/api/v1' + endpoint) and status == 200 for url, status in responses), endpoint
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            expect(page.get_by_text('基础服务连接正常', exact=True)).to_be_visible()
            expect(page.locator('.dependency-grid article')).to_have_count(4)
            page.screenshot(path=str(ARTIFACTS / 'management-system-desktop.png'), full_page=True)
            check('all_management_categories_render_real_api_data')

            page.reload()
            selected(page, '系统状态', '/system')
            page.go_back()
            selected(page, '使用统计', '/stats')
            page.go_forward()
            selected(page, '系统状态', '/system')
            check('direct_url_refresh_and_browser_history_preserve_category')

            nav.get_by_role('link', name='成员管理', exact=True).focus()
            page.keyboard.press('Enter')
            selected(page, '成员管理', '/admin/users')
            page.get_by_role('button', name='添加成员', exact=True).click()
            expect(page.get_by_placeholder('仅在当前组织生效', exact=True)).to_be_visible()
            page.get_by_role('button', name='取消', exact=True).click()
            nav.get_by_role('link', name='角色权限', exact=True).click()
            selected(page, '角色权限', '/admin/roles')
            page.get_by_role('button', name='新建角色', exact=True).click()
            expect(page.get_by_placeholder('例如：项目资料员', exact=True)).to_be_visible()
            page.get_by_role('button', name='取消', exact=True).click()
            check('keyboard_navigation_and_existing_member_role_dialogs')

            page.get_by_role('button', name='收起侧栏', exact=True).click()
            expect(page.locator('.desktop-sidebar')).to_be_hidden()
            assert page.locator('.management-page').bounding_box()['width'] > 1400
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(ARTIFACTS / 'management-collapsed-desktop.png'), full_page=True)
            page.get_by_role('button', name='展开侧栏', exact=True).click()
            check('collapsed_sidebar_preserves_full_width_management')

            page.set_viewport_size({'width': 390, 'height': 844})
            page.goto(BASE)
            page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='打开导航', exact=True).click()
            open_management(page)
            expect(page.locator('.n-drawer')).to_be_hidden()
            for title, path, _ in reversed(SECTIONS):
                nav.get_by_role('link', name=title, exact=True).click()
                selected(page, title, path)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            nav.get_by_role('link', name='系统状态', exact=True).click()
            selected(page, '系统状态', '/system')
            assert nav.evaluate('element => element.scrollLeft > 0')
            page.screenshot(path=str(ARTIFACTS / 'management-mobile.png'), full_page=True)
            check('mobile_account_entry_closes_drawer_and_categories_scroll')

            auditor_context, auditor = login(browser, env.accounts['one_auditor'], errors)
            open_management(auditor)
            auditor_nav = auditor.get_by_role('navigation', name='管理分类', exact=True)
            expect(auditor_nav.get_by_role('link')).to_have_text(['日志中心', '使用统计', '系统状态'])
            selected(auditor, '日志中心', '/logs')
            auditor.goto(BASE + '/admin/users')
            auditor.wait_for_url(BASE + '/')
            check('auditor_sees_only_three_authorized_categories_and_deep_link_denied')
            auditor_context.close()

            member_context, member = login(browser, env.accounts['one_member'], errors)
            member.get_by_role('button', name='账号菜单', exact=True).click()
            expect(member.get_by_role('menuitem', name='管理与运维', exact=True)).to_have_count(0)
            member.keyboard.press('Escape')
            member.goto(BASE + '/management')
            member.wait_for_url(BASE + '/')
            member.goto(BASE + '/admin/agents-skills')
            member.wait_for_url(BASE + '/')
            check('ordinary_member_has_no_management_entry_or_route_access')
            member_context.close()
            assert not errors, errors
            assert not [(url, status) for url, status in responses if status >= 500]
            check('no_javascript_errors_or_failed_management_requests')
            report.update(result='passed', page_errors=errors)
        except Exception:
            report['result'] = 'failed'
            report['page_errors'] = errors
            report['responses'] = responses
            page.screenshot(path=str(ARTIFACTS / 'management-navigation-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
finally:
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    (ARTIFACTS / 'management-navigation-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
