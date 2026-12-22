"""使用隔离测试数据打开工具目录和系统状态面板，检查可用性信息的展示。"""
import json
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

OUTPUT = Path(__file__).resolve().parents[2] / 'docs/optimization-implementation-2026-11-15/browser'
OUTPUT.mkdir(parents=True, exist_ok=True)
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Status-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
try:
    account = next(fixture).accounts['one_admin']
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 为状态页验收的登录请求补入测试组织。
        def org(route):
            body = route.request.post_data_json
            body['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', org)
        page.goto('http://127.0.0.1:15173/login')
        page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
        page.get_by_role('textbox', name='密码', exact=True).fill(password)
        page.get_by_role('button', name='登录', exact=True).click()
        page.wait_for_url('http://127.0.0.1:15173/')
        page.goto('http://127.0.0.1:15173/agents?tab=tools')
        page.get_by_role('tab', name='Tool', exact=True).click()
        expect(page.get_by_text('材料证据笔记', exact=True).first).to_be_visible()
        assert page.locator('.inline-error').count() == 0
        page.screenshot(path=str(OUTPUT / 'tools-final.png'))
        page.goto('http://127.0.0.1:15173/system')
        expect(page.get_by_role('heading', name='任务队列', exact=True)).to_be_visible()
        expect(page.get_by_text('暂不可用', exact=True).first).to_be_visible()
        expect(page.get_by_text('未配置模型', exact=True)).to_be_visible()
        page.get_by_role('heading', name='请求指标写入', exact=True).scroll_into_view_if_needed()
        page.wait_for_timeout(350)  # 等待加载时的透明度过渡结束。
        page.screenshot(path=str(OUTPUT / 'status-panels-final.png'))
        page.set_viewport_size({'width': 390, 'height': 844})
        page.get_by_role('heading', name='任务队列', exact=True).scroll_into_view_if_needed()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(OUTPUT / 'status-mobile-final.png'))
        assert not errors, errors
        browser.close()
    (OUTPUT / 'optimization-status-report.json').write_text(json.dumps({'result': 'passed',
        'checks': ['real_tool_catalog', 'material_note_card', 'queue_panels', 'unconfigured_model',
                   'offline_workers', 'metric_writer_panel', 'mobile_no_overflow', 'no_page_errors']}, indent=2), encoding='utf-8')
finally:
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
