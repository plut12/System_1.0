"""隔离组织中验证知识库批量选择的真实API和数据库持久化；不调用模型。"""
import json
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'knowledge-picker'
artifacts.mkdir(parents=True, exist_ok=True)
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Picker-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=20,
                   headers={'Origin': 'http://127.0.0.1:15173'})
report = {'mode': 'real_api_postgres_isolated_org_no_model', 'result': 'running', 'checks': []}
patches, calls, errors = [], [], []


# 校验接口调用成功后返回解码的数据。
def require(response):
    response.raise_for_status()
    return response.json()


try:
    env = next(fixture)
    for name in ('one_admin', 'one_member'):
        account = env.accounts[name]
        credentials = require(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
        api.headers['Authorization'] = 'Bearer ' + credentials['access_token']
        if name == 'one_admin':
            model = require(api.post('/model-configs', json={'name': '多选验收嵌入模型', 'provider': 'api', 'model_type': 'embedding',
                'base_url': 'http://127.0.0.1:19999/v1', 'model_name': 'not-called', 'max_tokens': 1024}))
    bases = [require(api.post('/rag/knowledge-bases', json={'name': name, 'embedding_model_id': model['id']})) for name in ('RAG验收', '海工验收', '项目规范验收')]
    conv = require(api.post('/conversations', json={'title': '知识库批量选择验收', 'knowledge_base_ids': [bases[0]['id']]}))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')

        # 把知识库选择器的登录请求定向到本轮组织。
        def org_login(route):
            data = route.request.post_data_json
            data['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(data))

        # 仅记录更新会话知识库的请求，以核对实际提交的绑定。
        def record(request):
            if request.method == 'PATCH' and request.url.endswith('/knowledge'):
                patches.append(request.post_data_json)
            if request.method == 'POST' and request.url.endswith('/runs'):
                calls.append(request.url)

        page.route('**/api/v1/auth/login', org_login)
        page.on('request', record)
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.goto('http://127.0.0.1:15173/')
            page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.desktop-sidebar')).to_be_visible(timeout=30000)
            page.goto(f'http://127.0.0.1:15173/chat/{conv["id"]}')
            page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='使用知识库', exact=True).click()
            dialog = page.get_by_role('dialog', name='选择知识库', exact=True)
            expect(dialog.get_by_role('checkbox', name='选择知识库 RAG验收', exact=True)).to_be_checked()
            for base in bases[1:]:
                dialog.get_by_role('checkbox', name='选择知识库 ' + base['name'], exact=True).check()
            assert not patches
            dialog.get_by_role('button', name='应用选择（3）', exact=True).click()
            expect(dialog).not_to_be_visible()
            stored = require(api.get('/conversations/' + conv['id']))['knowledge_base_ids']
            assert set(stored) == {base['id'] for base in bases} and len(patches) == 1
            report['checks'].append('three_selections_one_real_patch_and_database_commit')
            page.reload()
            page.wait_for_load_state('networkidle')
            expect(page.locator('.composer-skill-chip')).to_have_count(3)
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='使用知识库', exact=True).click()
            for base in bases:
                expect(dialog.get_by_role('checkbox', name='选择知识库 ' + base['name'], exact=True)).to_be_checked()
            report['checks'].append('page_reload_restores_all_committed_ids')
            dialog.get_by_role('button', name='清空全部').click()
            dialog.get_by_role('button', name='取消', exact=True).click()
            assert set(require(api.get('/conversations/' + conv['id']))['knowledge_base_ids']) == set(stored)
            report['checks'].append('cancel_does_not_mutate_persistent_selection')
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='使用知识库', exact=True).click()
            dialog.get_by_role('button', name='清空全部').click()
            dialog.get_by_role('button', name='应用选择（0）', exact=True).click()
            expect(dialog).not_to_be_visible()
            assert require(api.get('/conversations/' + conv['id']))['knowledge_base_ids'] == [] and len(patches) == 2
            assert not errors and not calls
            report['checks'].append('empty_selection_commits_without_chat_run_or_javascript_error')
            report['result'] = 'passed'
        finally:
            if report['result'] != 'passed':
                page.screenshot(path=str(artifacts / 'live-failure.png'), full_page=True)
            browser.close()
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    if report['result'] != 'passed':
        report['result'] = 'failed'
    (artifacts / 'live-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
