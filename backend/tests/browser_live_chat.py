"""用已保存配置的隔离副本验证真实 SSE 对话，不修改真实用户会话。"""
import argparse
import json
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.secrets import decrypt_api_key
from app.core.security import hash_password
from app.models.entities import ModelConfig
from tests.conftest import environment

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--config-id', type=UUID, required=True)
args = parser.parse_args()
artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
artifacts.mkdir(exist_ok=True)
report = {'mode': 'real_model_real_sse_browser_isolated_org', 'result': 'running', 'model_call_succeeded': False}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True, connect_args={'connect_timeout': 5})
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15,
    headers={'Origin': 'http://127.0.0.1:15173'})
fixture = None
try:
    with Session(engine) as db:
        source = db.get(ModelConfig, args.config_id)
        if not source or not source.is_enabled or source.model_type != 'chat':
            raise ValueError('需要已启用的对话模型配置')
        body = {key: getattr(source, key) for key in ('provider', 'model_type', 'model_name', 'base_url', 'temperature')}
        body.update(name='真实对话验收', is_default=True, max_tokens=min(source.max_tokens, 128))
        if source.api_key_encrypted:
            body['api_key'] = decrypt_api_key(source.api_key_encrypted, source.org_id, source.id)
        report.update(provider=source.provider, model_name=source.model_name, source_config_id=str(source.id))
    password = 'Live-chat-' + uuid4().hex
    fixture = environment.__wrapped__(engine, password, hash_password(password))
    env = next(fixture)
    account = env.accounts['one_admin']
    login = api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug})
    login.raise_for_status(); api.headers['Authorization'] = 'Bearer ' + login.json()['access_token']
    created = api.post('/model-configs', json=body)
    body.pop('api_key', None); created.raise_for_status()
    budget = get_settings().chat_request_timeout_seconds
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 将浏览器认证请求指向隔离组织，账号和密码仍由正常登录接口校验。
        def org_login(route):
            data = route.request.post_data_json; data['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(data))
        page.route('**/api/v1/auth/login', org_login)
        try:
            page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='输入内容', exact=True).fill('请只用一句话介绍你自己。')
            # 等待实际提交普通问答的 POST 响应，区分请求被接受与界面按钮点击。
            with page.expect_response(lambda response: response.url.endswith('/runs') and response.request.method == 'POST', timeout=15000) as pending:
                page.get_by_role('button', name='发送消息', exact=True).click()
            assert pending.value.status == 200 and pending.value.headers.get('content-type', '').startswith('text/event-stream')
            expect(page.locator('.assistant-message')).to_have_count(1)
            page.screenshot(path=str(artifacts / 'live-chat-pending.png'), full_page=True)
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0, timeout=(budget + 30) * 1000)
            page.wait_for_load_state('networkidle')
            conversation_id = page.url.rsplit('/', 1)[1]
            response = api.get(f'/conversations/{conversation_id}/messages'); response.raise_for_status()
            answer = response.json()['items'][-1]
            report.update(model_call_succeeded=answer['role'] == 'assistant' and answer['status'] == 'complete' and bool(answer['content']),
                status=answer['status'], reply=answer['content'], run=answer['run'])
            page.screenshot(path=str(artifacts / ('live-chat-success.png' if report['model_call_succeeded'] else 'live-chat-failed.png')), full_page=True)
            assert report['model_call_succeeded'], answer['run'].get('error_message', answer['status'])
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.assistant-markdown')).to_contain_text(answer['content'])
            assert not errors, errors
            report.update(result='passed', checks=['real_provider_via_sse', 'answer_and_metrics_persisted', 'refresh_restore', 'no_page_errors'])
        finally:
            browser.close()
except Exception:
    report['result'] = 'failed'
    raise
finally:
    api.close()
    try:
        if fixture:
            try:
                next(fixture)
            except StopIteration:
                pass
    finally:
        engine.dispose()
        (artifacts / 'live-chat-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))
