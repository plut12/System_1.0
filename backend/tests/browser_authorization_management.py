"""真实 API 与隔离组织的管理页面、版本冲突、身份同步和移动布局。"""
import json
from pathlib import Path
from uuid import UUID, uuid4

from playwright.sync_api import expect, sync_playwright
from tests.authorization_helpers import member_body

BASE = 'http://127.0.0.1:15173'
ARTIFACTS = Path(__file__).resolve().parents[2] / 'artifacts' / 'permission-management-implementation'


# 以组织管理员身份在浏览器走通成员与角色管理流程。
def test_management_full_flow(environment, password):
    admin = environment.client('one_admin'); account = environment.accounts['one_admin']
    member = environment.accounts['one_member']; errors = []; checks = []
    ARTIFACTS.mkdir(exist_ok=True)
    # 把通过的管理页面检查追加到验收结果。
    def check(name):
        checks.append(name)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
        page = context.new_page(); page.set_default_timeout(15000)
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 将管理页面登录请求定向到测试组织。
        def org(route):
            body = route.request.post_data_json; body['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', org)
        try:
            page.goto(BASE); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.goto(BASE + '/admin/roles'); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='新建角色', exact=True).click()
            modal = page.locator('.authorization-modal')
            expect(modal).to_be_visible()
            code = 'browser_role_' + uuid4().hex[:8]
            modal.get_by_placeholder('例如：项目资料员', exact=True).fill('浏览器资料员')
            modal.get_by_placeholder('document_manager，创建后不可修改', exact=True).fill(code)
            modal.get_by_role('checkbox', name='使用个人会话', exact=True).check()
            modal.get_by_role('button', name='预览变更', exact=True).click()
            expect(modal.get_by_role('heading', name='核对本次变更')).to_be_visible()
            modal.get_by_role('button', name='确认保存角色', exact=True).click()
            expect(modal).to_be_hidden()
            card = page.locator('.role-card').filter(has_text=code)
            expect(card).to_contain_text('1 项权限')
            card.get_by_role('button', name='编辑', exact=True).click()
            modal.get_by_role('checkbox', name='使用个人会话', exact=True).uncheck()
            modal.get_by_role('button', name='预览变更', exact=True).click()
            expect(modal).to_contain_text('移除权限 · 1')
            modal.get_by_role('button', name='确认保存角色', exact=True).click()
            expect(modal).to_be_hidden(); expect(card).to_contain_text('0 项权限')
            card.get_by_role('button', name='删除', exact=True).click()
            page.get_by_role('button', name='删除角色', exact=True).click()
            expect(card).to_have_count(0)
            check('role_create_preview_edit_safe_delete_real_api')

            page.goto(BASE + '/admin/users'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='搜索成员', exact=True).fill(member.username)
            page.get_by_role('button', name='查询', exact=True).click()
            expect(page.locator('tbody tr')).to_have_count(1)
            page.locator('tbody tr').get_by_role('button', name='编辑', exact=True).click()
            expect(modal.get_by_role('heading', name='有效权限 · 9')).to_be_visible()
            expect(modal.get_by_role('checkbox', name='使用账号姓名（不设置组织别名）')).to_be_checked()
            modal.get_by_role('checkbox', name='使用账号姓名（不设置组织别名）').uncheck()
            alias = modal.get_by_placeholder('仅在当前组织生效', exact=True)
            alias.fill('保留的编辑草稿')
            # 用独立 API 会话形成真实版本竞争，页面继续保留自己的草稿。
            response = admin.patch(f'/api/v1/admin/users/{member.member_id}',
                json=member_body(admin, member.member_id, [member.role_id], display_name='服务端新版本'))
            assert response.status_code == 200
            modal.get_by_role('button', name='预览变更', exact=True).click()
            expect(modal.get_by_role('alert')).to_contain_text('已更新')
            expect(alias).to_have_value('保留的编辑草稿')
            modal.get_by_role('button', name='重新加载最新数据并核对', exact=True).click()
            expect(alias).to_have_value('服务端新版本')
            alias.fill('浏览器组织别名')
            modal.get_by_role('button', name='预览变更', exact=True).click()
            modal.get_by_role('button', name='确认保存成员', exact=True).click()
            expect(modal).to_be_hidden(); expect(page.locator('tbody tr')).to_contain_text('浏览器组织别名')
            check('member_search_effective_sources_alias_conflict_preserves_draft')

            page.get_by_role('button', name='添加成员', exact=True).click()
            modal.get_by_placeholder('至少 12 位，请通过安全方式交付', exact=True).fill('Closed-password-' + uuid4().hex)
            modal.get_by_role('button', name='取消', exact=True).click()
            page.get_by_role('button', name='添加成员', exact=True).click()
            expect(modal.get_by_placeholder('至少 12 位，请通过安全方式交付', exact=True)).to_have_value('')
            username = 'browser_user_' + uuid4().hex[:10]
            modal.get_by_placeholder('小写字母开头，至少 3 位', exact=True).fill(username)
            modal.get_by_placeholder('仅在当前组织生效', exact=True).fill('浏览器新成员')
            modal.get_by_placeholder('至少 12 位，请通过安全方式交付', exact=True).fill(password)
            modal.get_by_role('button', name='预览变更', exact=True).click()
            modal.get_by_role('button', name='确认保存成员', exact=True).click()
            expect(modal).to_be_hidden()
            created = admin.get('/api/v1/admin/users', params={'q': username}).json()['items'][0]
            environment.cleanup_user_ids.append(UUID(created['user_id']))
            check('member_creation_role_revision_and_password_cleanup')

            page.get_by_role('textbox', name='搜索成员', exact=True).fill('does-not-exist')
            page.get_by_role('button', name='查询', exact=True).click()
            expect(page.get_by_text('没有符合条件的成员', exact=True)).to_be_visible()
            page.get_by_role('textbox', name='搜索成员', exact=True).fill('')
            page.get_by_role('button', name='查询', exact=True).click()
            page.screenshot(path=str(ARTIFACTS / 'members-desktop.png'), full_page=True)
            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844}); page.wait_for_load_state('networkidle')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'outer horizontal overflow'
                page.get_by_role('button', name='添加成员', exact=True).click()
                expect(modal).to_be_visible()
                assert modal.bounding_box()['width'] <= width
                page.screenshot(path=str(ARTIFACTS / f'member-modal-{width}.png'), full_page=True)
                page.keyboard.press('Escape'); expect(modal).to_be_hidden()
                check(f'mobile_{width}_layout_modal_escape')

            # 同一浏览器的两个标签页同时恢复失效 Access Token，Cookie 轮换不能互相触发重放撤销。
            page.set_viewport_size({'width': 1440, 'height': 1000})
            sibling = context.new_page(); sibling.set_default_timeout(15000)
            sibling.on('pageerror', lambda error: errors.append(str(error)))
            sibling.goto(BASE + '/admin/users'); sibling.wait_for_load_state('networkidle')
            expect(sibling.locator('.app-shell')).to_be_visible()
            for tab in (page, sibling):
                tab.evaluate("""() => {
                  window.runAuthTest = async () => {
                    try { const client = await import('/src/api/client.ts'); client.setToken('expired-test-token');
                      const me = await client.api('/auth/me'); window.authTest = { ok: true, id: me.id };
                    } catch (error) { window.authTest = { ok: false, code: error.code }; }
                  };
                  window.authTestChannel = new BroadcastChannel('authorization-browser-test');
                  window.authTestChannel.onmessage = () => { void window.runAuthTest(); };
                }""")
            page.evaluate("() => { window.authTestChannel.postMessage('go'); void window.runAuthTest(); }")
            for tab in (page, sibling):
                tab.wait_for_function('window.authTest !== undefined')
                assert tab.evaluate('window.authTest.ok'), tab.evaluate('window.authTest')
            check('two_tabs_refresh_cookie_rotation_without_session_replay')
            assert admin.patch(f'/api/v1/admin/users/{account.member_id}', json=member_body(admin,
                account.member_id, [account.role_id], display_name='多标签同步别名')).status_code == 200
            page.evaluate("async () => { const state = (await import('/src/stores/auth.ts')).useAuth(); await state.refreshUser(); state.notifyAuthorizationChange(); }")
            expect(sibling.get_by_role('button', name='账号菜单', exact=True)).to_contain_text('多标签同步别名')
            check('broadcast_invalidation_refetches_identity_without_passing_permissions')
            sibling.close()

            # 独立浏览器上下文保持成员原登录；服务端撤权后回焦同步并离开文件页。
            member_context = browser.new_context(viewport={'width': 1280, 'height': 900})
            member_page = member_context.new_page(); member_page.set_default_timeout(15000)
            member_page.on('pageerror', lambda error: errors.append(str(error)))
            member_page.route('**/api/v1/auth/login', org)
            member_page.goto(BASE); member_page.wait_for_load_state('networkidle')
            member_page.get_by_role('textbox', name='账号', exact=True).fill(member.username)
            member_page.get_by_role('textbox', name='密码', exact=True).fill(password)
            member_page.get_by_role('button', name='登录', exact=True).click()
            expect(member_page.locator('.app-shell')).to_be_visible()
            member_page.goto(BASE + '/files'); member_page.wait_for_load_state('networkidle')
            changed = admin.patch(f'/api/v1/admin/users/{member.member_id}',
                json=member_body(admin, member.member_id, [member.roles['auditor'].id]))
            assert changed.status_code == 200
            member_page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(member_page).to_have_url(BASE + '/logs')
            expect(member_page.get_by_role('heading', name='日志中心', exact=True)).to_be_visible()
            check('focus_refresh_revocation_leaves_protected_route')
            member_context.close()
            assert not errors, errors
            check('no_page_javascript_errors')
        except BaseException:
            page.screenshot(path=str(ARTIFACTS / 'browser-failure.png'), full_page=True)
            raise
        finally:
            (ARTIFACTS / 'browser-report.json').write_text(json.dumps({'checks': checks, 'page_errors': errors}, ensure_ascii=False, indent=2), encoding='utf-8')
            context.close(); browser.close()
