"""隔离组织真实API验证专家更换/移除、项目不变与草稿附件交接；不调用模型。"""
import json
from pathlib import Path
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from tests.legacy_experts import seed_academic_experts
from tests.conftest import environment

out = Path(__file__).resolve().parents[2] / 'artifacts' / 'expert-selection-controls'
out.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'mode': 'real_api_postgres_minio_isolated_org_no_model', 'checks': []}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Expert-controls-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=20,
                   headers={'Origin': 'http://127.0.0.1:15173'})
errors, run_calls = [], []


# 校验真实接口响应状态并提取 JSON。
def checked(response):
    response.raise_for_status()
    return response.json()


try:
    env = next(fixture)
    account = env.accounts['one_admin']
    with Session(engine) as db, db.begin():
        seed_academic_experts(db, account.org_id)
    credentials = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + credentials['access_token']
    models = [checked(api.post('/model-configs', json={'name': f'专家调整模型{i}', 'model_type': 'chat', 'provider': 'ollama',
              'base_url': 'http://127.0.0.1:19999', 'model_name': f'not-called-{i}', 'max_tokens': 4096,
              'is_default': i == 1})) for i in (1, 2)]
    source = checked(api.post('/conversations', json={'title': '保留原论文项目', 'agent_key': 'academic-paper', 'model_config_id': models[1]['id']}))
    templates = checked(api.get('/academic/templates'))['items']
    template = next(item for item in templates if item['task'] == 'paper')
    project = checked(api.post('/academic/projects', json={'conversation_id': source['id'], 'agent_key': 'academic-paper',
              'template_version_id': template['version_id'], 'title': '原项目保持绑定', 'fields': {}, 'target_length': 6000}))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')

        # 将专家控件验收使用的登录请求限定到测试组织。
        def login_org(route):
            data = route.request.post_data_json
            data['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(data))

        page.route('**/api/v1/auth/login', login_org)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: run_calls.append(request.url) if request.method == 'POST' and request.url.endswith('/runs') else None)
        try:
            page.goto('http://127.0.0.1:15173/')
            page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.desktop-sidebar')).to_be_visible(timeout=30000)
            page.goto('http://127.0.0.1:15173/chat/' + source['id'])
            page.wait_for_load_state('networkidle')
            draft = '请保留当前草稿以及未发送的附件。'
            page.get_by_role('textbox', name='输入内容', exact=True).fill(draft)
            page.locator('input[type=file]').set_input_files({'name': '专家切换附件.txt', 'mimeType': 'text/plain', 'buffer': b'fixture source material'})
            expect(page.locator('.draft-attachment')).to_contain_text('专家切换附件.txt')
            page.locator('.composer-agent-label').click()
            page.get_by_role('menuitem', name='更换专家', exact=False).click()
            dialog = page.get_by_role('dialog', name='选择专家', exact=True)
            catalog = checked(api.get('/agents/catalog'))['items']
            target = next(item for item in catalog if item['key'] == 'academic-review')
            option = dialog.get_by_role('radio', name='选择专家 ' + target['name'], exact=True)
            option.locator('..').click()
            dialog.get_by_role('button', name='确认选择', exact=True).click()
            expect(dialog).not_to_be_visible()
            page.wait_for_url(lambda url: '/chat/' in url and not url.endswith(source['id']))
            expect(page.locator('.composer-agent-label')).to_contain_text(target['name'])
            expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(draft)
            expect(page.locator('.draft-attachment')).to_contain_text('专家切换附件.txt')
            target_id = page.url.rsplit('/', 1)[-1]
            target = checked(api.get('/conversations/' + target_id))
            assert target['agent_key'] == 'academic-review' and target['model_config_id'] == models[1]['id']
            report['checks'].append('real_expert_change_creates_matching_conversation_and_keeps_input_model_attachment')
            current = checked(api.get('/academic/conversations/' + source['id']))['project']
            assert current['id'] == project['id'] and current['template_version_id'] == project['template_version_id']
            assert checked(api.get('/conversations/' + source['id']))['agent_key'] == 'academic-paper'
            report['checks'].append('original_project_template_and_expert_binding_remain_unchanged')
            page.get_by_role('button', name='移除当前专家', exact=True).click()
            expect(page.locator('.composer-agent-badge')).to_have_count(0)
            expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(draft)
            expect(page.locator('.draft-attachment')).to_contain_text('专家切换附件.txt')
            ordinary_id = page.url.rsplit('/', 1)[-1]
            ordinary = checked(api.get('/conversations/' + ordinary_id))
            assert ordinary['agent_key'] is None and ordinary['chat_mode'] == 'ask' and ordinary['model_config_id'] == models[1]['id']
            report['checks'].append('real_remove_creates_ordinary_ask_with_selected_model_and_input')
            page.get_by_role('button', name='保存到会话', exact=True).click()
            expect(page.locator('.user-message')).to_contain_text(draft)
            stored = checked(api.get('/conversations/' + ordinary_id + '/messages'))['items']
            assert stored[-1]['content'] == draft and stored[-1]['attachments'][0]['name'] == '专家切换附件.txt'
            assert not errors and not run_calls
            report['checks'].append('transferred_attachment_can_be_committed_through_real_authorization_without_model_run')
            report['result'] = 'passed'
        finally:
            if report['result'] != 'passed':
                page.screenshot(path=str(out / 'live-failure.png'), full_page=True)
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
    (out / 'live-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
