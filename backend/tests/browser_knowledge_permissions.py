"""在隔离账号中通过浏览器管理项目组和知识授权，检查文档权限及移动端界面。"""
import asyncio
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from tests.test_rag_pipeline import setup_rag as _rag_fixture, submit
from app.workers import rag_worker

setup_rag = _rag_fixture
ARTIFACTS = Path(__file__).resolve().parents[2] / 'artifacts' / 'knowledge-permission-design'
BASE = 'http://127.0.0.1:15173'


# 验证用户组授权、文档级可见性以及移动端的权限展示。
def test_browser_group_acl_document_and_mobile(setup_rag, password):
    env, admin, owner, kb, file, dispatcher = setup_rag
    model_id = kb['embedding_model_id']
    created = admin.post('/api/v1/rag/knowledge-bases', json={'name': '项目组浏览器验收', 'embedding_model_id': model_id})
    assert created.status_code == 201, created.text
    library = created.json()
    uploaded = admin.post('/api/v1/files?custodian_kb_id='+library['id'], files={'file': ('受控资料.txt','救生艇浏览器验收资料'.encode(),'text/plain')})
    assert uploaded.status_code == 201
    submit(admin, library, uploaded.json())
    assert asyncio.run(rag_worker.process_one(dispatcher, env.org_ids[0]))
    errors, checks = [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width':1440,'height':1000}, reduced_motion='reduce')
        page = context.new_page()
        page.set_default_timeout(15000)
        page.on('pageerror',lambda error:errors.append(str(error)))
        account=env.accounts['one_admin']
        # 将登录提交限定到知识权限验收使用的组织。
        def org(route):
            payload=route.request.post_data_json
            payload['org_slug']=account.org_slug
            route.continue_(post_data=json.dumps(payload))
        page.route('**/api/v1/auth/login',org)
        try:
            page.goto(BASE)
            page.wait_for_load_state('networkidle', timeout=30000)
            page.get_by_role('textbox',name='账号',exact=True).fill(account.username)
            page.get_by_role('textbox',name='密码',exact=True).fill(password)
            page.get_by_role('button',name='登录',exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.goto(BASE+'/knowledge')
            expect(page.get_by_role('heading',name=library['name'],exact=True)).to_be_visible()
            page.get_by_role('button',name='上传并处理',exact=True).click()
            initial=page.get_by_role('checkbox',name='新文档首次发布仅我可见，之后再设置文档共享',exact=True)
            expect(initial).not_to_be_checked()
            initial.check()
            expect(initial).to_be_checked()
            page.keyboard.press('Escape')
            checks.append('owner_can_choose_restricted_scope_before_upload')
            page.get_by_role('button',name='项目组管理',exact=True).click()
            form=page.locator('.groups-form')
            expect(form).to_be_visible()
            form.locator('.n-input input').first.fill('浏览器结构组')
            form.locator('.n-base-selection').nth(2).click()
            page.get_by_text(f"测试member ({env.accounts['one_member'].username})",exact=True).click()
            form.locator('.n-input input').first.click()
            form.get_by_role('button',name='保存项目组',exact=True).click()
            expect(form.locator('.n-input input').first).to_have_value('')
            checks.append('create_project_group_with_real_member')
            page.keyboard.press('Escape')
            page.get_by_role('button',name='共享与权限',exact=True).click()
            access=page.locator('.access-form')
            access.locator('.n-base-selection').first.click()
            page.get_by_text('指定成员或项目组',exact=True).click()
            access.get_by_role('button',name='添加项目组或成员',exact=True).click()
            access.locator('.access-grant .n-base-selection').first.click()
            page.get_by_text('项目组 · 浏览器结构组',exact=True).click()
            access.get_by_role('button',name='预览并保存',exact=True).click()
            page.get_by_role('button',name='保存变更',exact=True).click()
            expect(access).to_be_hidden()
            allowed=env.client('one_member').get('/api/v1/rag/knowledge-bases').json()['items']
            assert any(row['id']==library['id'] for row in allowed)
            checks.append('grant_group_library_and_member_receives_scope')
            page.get_by_role('button',name='共享与权限',exact=True).click()
            access=page.locator('.access-form')
            expect(access.locator('.access-grant')).to_have_count(1)
            route=f"/api/v1/rag/access/knowledge-bases/{library['id']}/acl"
            current=admin.get(route).json()
            current['grants'][0]['profile']='editor_v1'
            assert admin.put(route,json={'expected_acl_version':current['acl_version'],'access_mode':current['access_mode'],'grants':current['grants']}).status_code==200
            access.get_by_role('button',name='预览并保存',exact=True).click()
            expect(access.get_by_role('alert')).to_contain_text('权限已被修改')
            expect(access.locator('.access-grant')).to_have_count(1)
            page.keyboard.press('Escape')
            checks.append('concurrent_acl_conflict_preserves_browser_draft')
            page.locator('tbody tr').filter(has_text='受控资料.txt').get_by_role('button',name='文档权限',exact=True).click()
            access=page.locator('.access-form')
            access.locator('.n-base-selection').first.click()
            page.get_by_text('限制为指定成员或项目组',exact=True).click()
            access.get_by_role('button',name='预览并保存',exact=True).click()
            page.get_by_role('button',name='保存变更',exact=True).click()
            expect(access).to_be_hidden()
            assert env.client('one_member').get('/api/v1/rag/knowledge-bases/'+library['id']+'/documents').json()['total']==0
            checks.append('restrict_document_empty_list_owner_retained')
            for width in (390,320):
                page.set_viewport_size({'width':width,'height':850})
                page.get_by_role('button',name='共享与权限',exact=True).click()
                expect(page.locator('.access-form')).to_be_visible()
                expect(page.locator('.access-form').get_by_text('指定成员或项目组',exact=True)).to_be_visible()
                expect(page.locator('.knowledge-modal .n-spin-body:visible')).to_have_count(0)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
                page.screenshot(path=str(ARTIFACTS/f'access-{width}.png'),full_page=True)
                page.keyboard.press('Escape')
                checks.append(f'mobile_{width}_usable')
            assert not errors,errors
        except BaseException:
            page.screenshot(path=str(ARTIFACTS/'browser-failure.png'),full_page=True)
            raise
        finally:
            (ARTIFACTS/'browser-report.json').write_text(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
            browser.close()
