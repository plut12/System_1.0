"""真实 Vue 文件页的延迟响应回归；HTTP 替身不代表存储集成验收。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'system-evaluation'
artifacts.mkdir(parents=True, exist_ok=True)
held, errors = [], []
requests = 0
file = {'id': 'race-file', 'name': '延迟响应.txt', 'owner_id': 'race-member', 'size_bytes': 4,
        'status': 'ready', 'created_at': '2026-10-23T00:00:00Z'}
report = {'mode': 'real_vue_controlled_api', 'result': 'running', 'checks': []}


# 按请求模拟文件列表与延迟响应，重现页面切换时的请求竞争。
def handle(route):
    global requests
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    if path == '/auth/refresh':
        result = {'access_token': 'file-race-token'}
    elif path == '/auth/me':
        result = {'id': 'race-user', 'membership_id': 'race-member', 'username': 'tester', 'display_name': '文件测试',
                  'org': {'id': 'race-org', 'name': '隔离组织'}, 'permissions': ['files:read', 'files:write'], 'is_system_admin': False}
    elif path == '/files' and route.request.method == 'POST':
        return route.fulfill(status=201, json=file)
    elif path == '/files':
        requests += 1
        if requests == 1:
            held.append(route)
            return
        result = {'items': [file], 'total': 1, 'page': 1, 'page_size': 20}
    else:
        raise AssertionError(f'Unexpected API: {path}')
    route.fulfill(json=result)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 960})
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/files')
        page.get_by_role('heading', name='文件空间', exact=True).wait_for()
        page.locator('input[type=file]').set_input_files({'name': file['name'], 'mimeType': 'text/plain', 'buffer': b'text'})
        expect(page.locator('.file-results')).to_contain_text('1 份完成')
        assert held and requests == 2
        held.pop().fulfill(json={'items': [{**file, 'status': 'pending'}], 'total': 1, 'page': 1, 'page_size': 20})
        page.wait_for_load_state('networkidle')
        expect(page.get_by_role('button', name=f'下载 {file["name"]}', exact=True)).to_be_enabled()
        expect(page.get_by_text('可下载', exact=True)).to_be_visible()
        assert not errors, errors
        report.update(result='passed', checks=['late_pending_file_list_cannot_overwrite_upload_ready_status', 'no_page_errors'])
        page.screenshot(path=str(artifacts / 'file-race-fixed.png'), full_page=True)
    except Exception:
        report['result'] = 'failed'
        raise
    finally:
        (artifacts / 'file-race-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
