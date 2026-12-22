"""通过管理页面编辑专家和技能，检查可见性、定义关联、角色限制及移动端布局。"""
import json
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

artifacts=Path(__file__).resolve().parents[2]/'artifacts'
report={'mode':'real_api_postgres_admin_catalog','result':'running','checks':[]}
engine=create_engine(get_settings().migration_database_url,hide_parameters=True)
password='Definition-browser-'+uuid4().hex
fixture=environment.__wrapped__(engine,password,hash_password(password))
api=httpx.Client(base_url='http://127.0.0.1:18000/api/v1',trust_env=False,timeout=15,headers={'Origin':'http://127.0.0.1:15173'})


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response): response.raise_for_status();return response.json()
# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name): report['checks'].append(name)


try:
    env=next(fixture);admin=env.accounts['one_admin'];member=env.accounts['one_member']
    token=checked(api.post('/auth/login',json={'username':admin.username,'password':password,'org_slug':admin.org_slug}))
    api.headers['Authorization']='Bearer '+token['access_token']
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(viewport={'width':1500,'height':1000},reduced_motion='reduce')
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page=context.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_default_timeout(12000)
        # 用本用例账号完成认证并建立页面或 API 状态，不复用其他测试的登录会话。
        def login(page,account):
            # 只为当前用例补充测试组织标识，不允许影响真实组织请求。
            def org(route):
                body=route.request.post_data_json;body['org_slug']=account.org_slug;route.continue_(post_data=json.dumps(body))
            page.route('**/api/v1/auth/login',org)
            page.goto('http://127.0.0.1:15173');page.wait_for_load_state('networkidle')
            page.get_by_role('textbox',name='账号',exact=True).fill(account.username)
            page.get_by_role('textbox',name='密码',exact=True).fill(password)
            page.get_by_role('button',name='登录',exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
        # 从账号入口进入有权访问的定义管理页，等待管理列表就绪。
        def management():
            page.goto('http://127.0.0.1:15173/admin/agents-skills')
            expect(page.get_by_role('heading',name='智能体与 Skill 管理',exact=True)).to_be_visible()
            expect(page.locator('.definition-table tbody tr')).to_have_count(1)
        try:
            login(page,admin)
            page.get_by_role('button',name='账号菜单',exact=True).click()
            page.get_by_role('menuitem',name='管理与运维',exact=True).click()
            expect(page.get_by_role('navigation',name='管理分类',exact=True)).to_be_visible()
            expect(page.get_by_role('switch',name='显示智能体 文稿生成',exact=True)).to_be_checked()
            page.wait_for_load_state('networkidle')
            page.screenshot(path=str(artifacts/'definition-agents-desktop.png'),full_page=True)
            check('administrator_management_menu_and_database_seed')
            page.get_by_role('switch',name='显示智能体 文稿生成',exact=True).click()
            expect(page.get_by_role('switch',name='显示智能体 文稿生成',exact=True)).not_to_be_checked()
            assert checked(api.get('/agents/catalog'))['items']==[]
            page.locator('.desktop-sidebar').get_by_role('link',name='Agent&Skill&Tool',exact=True).click()
            expect(page.get_by_role('button',name='查看文稿生成智能体',exact=True)).to_have_count(0)
            management()
            expect(page.get_by_role('switch',name='显示智能体 文稿生成',exact=True)).not_to_be_checked()
            page.get_by_role('switch',name='显示智能体 文稿生成',exact=True).click()
            expect(page.get_by_role('switch',name='显示智能体 文稿生成',exact=True)).to_be_checked()
            check('soft_visibility_persists_and_discovery_follows_database')
            page.get_by_role('button',name='编辑 文稿生成',exact=True).click()
            page.get_by_role('textbox',name='定义名称',exact=True).fill('团队文稿助手')
            page.get_by_role('textbox',name='定义指令',exact=True).fill('强调海工项目实施进展和待核实事实。')
            page.get_by_role('button',name='保存定义',exact=True).click()
            expect(page.get_by_role('button',name='编辑 团队文稿助手',exact=True)).to_be_visible()
            assert checked(api.get('/agents/catalog'))['items'][0]['name']=='团队文稿助手'
            check('edit_agent_metadata_and_instructions')
            page.locator('.definition-tabs').get_by_role('button',name='Skill',exact=True).click()
            expect(page.locator('.definition-table tbody tr')).to_have_count(3)
            page.get_by_role('switch',name='显示Skill 文稿提纲规划',exact=True).click()
            expect(page.get_by_role('switch',name='显示Skill 文稿提纲规划',exact=True)).not_to_be_checked()
            assert len(checked(api.get('/skills')))==2 and len(checked(api.get('/agents/catalog'))['items'])==1
            page.screenshot(path=str(artifacts/'definition-skills-desktop.png'),full_page=True)
            page.reload();page.locator('.definition-tabs').get_by_role('button',name='Skill',exact=True).click()
            expect(page.get_by_role('switch',name='显示Skill 文稿提纲规划',exact=True)).not_to_be_checked()
            page.get_by_role('switch',name='显示Skill 文稿提纲规划',exact=True).click()
            expect(page.get_by_role('switch',name='显示Skill 文稿提纲规划',exact=True)).to_be_checked()
            check('skill_visibility_independent_of_linked_agent_execution')
            page.get_by_role('button',name='新增Skill',exact=True).click()
            page.get_by_role('textbox',name='定义名称',exact=True).fill('流程整理 Skill')
            page.get_by_role('textbox',name='定义标识',exact=True).fill('process-outline')
            page.get_by_role('textbox',name='定义指令',exact=True).fill('整理已经确认的流程资料。')
            page.get_by_role('switch',name='编辑显示状态',exact=True).click()
            page.get_by_role('button',name='保存定义',exact=True).click()
            expect(page.locator('.definition-table tbody tr')).to_have_count(4)
            expect(page.get_by_role('switch',name='显示Skill 流程整理 Skill',exact=True)).not_to_be_checked()
            check('create_skill_with_soft_hidden_field')
            page.locator('.definition-tabs').get_by_role('button',name='智能体',exact=True).click()
            page.get_by_role('button',name='新增智能体',exact=True).click()
            page.get_by_role('textbox',name='定义名称',exact=True).fill('阶段总结助手')
            page.get_by_role('textbox',name='定义标识',exact=True).fill('stage-summary')
            page.get_by_role('combobox',name='关联 Skill',exact=True).click()
            for label in ['文稿提纲规划 · 规划提纲','文稿正文起草 · 起草正文','文稿审校修订 · 审校修订']:
                page.get_by_text(label,exact=True).click()
            page.locator('.definition-editor .n-card-header__main').click()
            page.get_by_role('switch',name='编辑启用状态',exact=True).click()
            page.get_by_role('button',name='保存定义',exact=True).click()
            expect(page.locator('.definition-table tbody tr')).to_have_count(2)
            assert any(a['key']=='stage-summary' for a in checked(api.get('/agents/catalog'))['items'])
            page.get_by_role('textbox',name='搜索定义',exact=True).fill('stage-summary')
            page.get_by_role('button',name='搜索',exact=True).click()
            expect(page.locator('.definition-table tbody tr')).to_have_count(1)
            expect(page.locator('.definition-table')).to_contain_text('阶段总结助手')
            check('create_enabled_agent_with_three_skill_associations_and_search')
            page.set_viewport_size({'width':390,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.screenshot(path=str(artifacts/'definition-management-mobile.png'),full_page=True)
            page.get_by_role('button',name='新增智能体',exact=True).click()
            expect(page.get_by_role('textbox',name='定义名称',exact=True)).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.screenshot(path=str(artifacts/'definition-editor-mobile.png'),full_page=True)
            page.get_by_role('button',name='取消',exact=True).click()
            check('mobile_management_table_and_editor')
            member_context=browser.new_context(viewport={'width':1400,'height':900})
            # 收集重新创建页面后的脚本异常，覆盖刷新和权限变化路径。
            member_page=member_context.new_page();member_page.on('pageerror',lambda e:errors.append(str(e)))
            login(member_page,member)
            expect(member_page.get_by_role('link',name='智能体与 Skill 管理',exact=True)).to_have_count(0)
            member_page.goto('http://127.0.0.1:15173/admin/agents-skills')
            expect(member_page.get_by_role('heading',name='智能体与 Skill 管理',exact=True)).to_have_count(0)
            member_page.wait_for_url('http://127.0.0.1:15173/')
            member_token=checked(api.post('/auth/login',json={'username':member.username,'password':password,'org_slug':member.org_slug}))
            denied=api.get('/admin/agents',headers={'Authorization':'Bearer '+member_token['access_token']})
            assert denied.status_code==403
            member_context.close()
            check('ordinary_member_has_no_entry_and_backend_denies_management')
            assert not errors,errors
            report.update(result='passed',page_errors=errors)
        except Exception:
            report['result']='failed'
            page.screenshot(path=str(artifacts/'definition-management-failure.png'),full_page=True)
            (artifacts/'definition-management-failure.html').write_text(page.content(),encoding='utf-8')
            raise
        finally:browser.close()
finally:
    api.close()
    try:next(fixture)
    except StopIteration:pass
    engine.dispose()
    (artifacts/'definition-management-browser-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=True))
