"""从浏览器切换执行权限，验证确认步骤、版本冲突保护和历史运行的权限快照。

通过真实浏览器、API 和带版本比较的持久化接口验证权限快照，无需调用模型。
"""
import json

from playwright.sync_api import expect, sync_playwright

from tests.test_autonomous_tasks import get, setup
from tests.test_execution_permissions import enable_full
from tests.browser_project_workspaces import isolated_http


# 验证默认和完整模式的确认、持久化、活动运行限制及历史展示。
def test_browser_default_full_confirmation_persistence_active_guard_and_history(environment, owner_engine, password, isolated_http, tmp_path):
    _, member, _, conv = setup(environment, 'api')
    enable_full(owner_engine, environment)
    output = tmp_path
    account = environment.accounts['one_member']
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
        page = context.new_page()
        page.set_default_timeout(20000)
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 在浏览器登录时指定执行权限场景的组织。
        def login(route):
            payload = route.request.post_data_json
            route.continue_(post_data=json.dumps({**payload, 'org_slug': account.org_slug}))
        page.route('**/api/v1/auth/login', login)
        try:
            page.goto(isolated_http)
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.goto(f'{isolated_http}/chat/{conv}')
            control = page.get_by_role('button', name='执行权限：默认权限', exact=True)
            expect(control).to_be_enabled()
            control.click()
            switch = page.get_by_role('switch', name='允许完全访问', exact=True)
            expect(switch).not_to_be_checked()
            switch.click()
            confirm = page.get_by_role('button', name='确认开启', exact=True)
            expect(confirm).to_be_disabled()
            page.get_by_text('我已了解并确认以上范围', exact=True).click()
            confirm.click()
            expect(page.get_by_role('button', name='执行权限：完全访问', exact=True)).to_be_enabled()
            page.reload()
            expect(page.get_by_role('button', name='执行权限：完全访问', exact=True)).to_be_enabled()
            page.locator('#chat-input').fill('默认权限功能验收：保留任务检查点，不访问外部模型。')
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/task-runs')) as submitted:
                page.locator('.composer-submit').click()
            assert submitted.value.status == 201
            assert submitted.value.request.post_data_json['expected_permission_revision'] == 1
            run = submitted.value.json()
            assert run['permission_snapshot']['mode'] == 'full_access'
            expect(page.get_by_role('button', name='执行权限：完全访问', exact=True)).to_be_disabled()
            card = page.locator('.task-run')
            card.get_by_text('运行详情', exact=True).click()
            expect(card.get_by_text('完全访问（当前授权范围）', exact=False)).to_be_visible()
            card.get_by_role('button', name='停止任务', exact=True).click()
            expect(page.get_by_role('button', name='执行权限：完全访问', exact=True)).to_be_enabled()
            page.get_by_role('button', name='执行权限：完全访问', exact=True).click()
            expect(switch).to_be_checked()
            switch.click()
            expect(page.get_by_role('button', name='执行权限：默认权限', exact=True)).to_be_enabled()
            assert get(member, run['id'])['permission_snapshot']['mode'] == 'full_access'
            expect(card.get_by_text('完全访问（当前授权范围）', exact=False)).to_be_visible()
            # 版本比较失败后不能悄悄更改标签，也不能用不确定的修订号提交。
            def conflict(route):
                if route.request.method == 'PATCH':
                    route.fulfill(status=409, content_type='application/json', body=json.dumps({
                        'error': {'code': 'PERMISSION_REVISION_CHANGED', 'message': '权限设置已改变，请刷新后重试'}}))
                else:
                    route.continue_()
            page.route('**/permission-mode', conflict)
            page.get_by_role('button', name='执行权限：默认权限', exact=True).click()
            switch.click()
            page.get_by_text('我已了解并确认以上范围', exact=True).click()
            page.get_by_role('button', name='确认开启', exact=True).click()
            expect(page.get_by_role('button', name='执行权限：权限需刷新', exact=True)).to_be_enabled()
            page.locator('#chat-input').fill('不应在权限同步失败时发送')
            expect(page.locator('.composer-submit')).to_be_disabled()
            page.get_by_role('button', name='执行权限：权限需刷新', exact=True).click()
            expect(page.get_by_role('alert').filter(has_text='权限设置已改变')).to_be_visible()
            page.unroute('**/permission-mode', conflict)
            page.get_by_role('button', name='重新读取', exact=True).click()
            expect(page.get_by_role('button', name='执行权限：默认权限', exact=True)).to_be_enabled()
            expect(page.locator('.composer-submit')).to_be_enabled()
            page.locator('#chat-input').fill('')
            page.screenshot(path=str(output / 'desktop.png'), full_page=True)
            page.set_viewport_size({'width': 320, 'height': 844})
            page.wait_for_function('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(output / 'mobile.png'), full_page=True)
            assert not errors, errors
        finally:
            browser.close()
