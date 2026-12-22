"""通过受控模型制造无效输出，在浏览器检查校验反馈、技能轨迹、恢复和导出。"""
import io
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import httpx
from docx import Document
from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment
from tests.test_manuscript_agent import SAMPLE

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / 'artifacts'
report = {'mode': 'real_api_worker_browser_controlled_http', 'result': 'running', 'checks': []}
calls = []


class Provider(BaseHTTPRequestHandler):
    # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
    def log_message(self, *_):
        pass

    # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：文稿契约与纠正记录。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        calls.append(body)
        instruction = body['messages'][0]['content']
        if '规划完整' in instruction:
            value = {'sections': [123]} if len(calls) == 1 else {'sections': [
                {'heading': '当前进展', 'points': ['基础平台建设', '关键数据待核实']}, {'title': '后续计划', 'content': '列出安排'}]}
        elif '起草完整' in instruction:
            value = SAMPLE
        else:
            value = {'notes': ['关键数据尚需核实。'], 'document': SAMPLE}
        output = json.dumps(value, ensure_ascii=False)
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-ndjson')
        self.end_headers()
        try:
            time.sleep(.3)
            for index in range(0, len(output), 45):
                self.wfile.write((json.dumps({'message': {'content': output[index:index+45]}, 'done': False}, ensure_ascii=False) + '\n').encode())
                self.wfile.flush()
                time.sleep(.07)
            self.wfile.write(b'{"message":{"content":""},"done":true,"done_reason":"stop"}\n')
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Harness-browser-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15,
                   headers={'Origin': 'http://127.0.0.1:15173'})


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status()
    return response.json()


try:
    env = next(fixture)
    account = env.accounts['one_admin']
    result = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + result['access_token']
    model = checked(api.post('/model-configs', json={'name': 'Harness 验收模型', 'model_type': 'chat', 'provider': 'ollama',
        'base_url': f'http://127.0.0.1:{server.server_port}', 'model_name': 'harness-writer', 'max_tokens': 4096, 'is_default': True}))
    conversation = checked(api.post('/conversations', json={'title': 'Harness 执行验收', 'agent_key': 'manuscript', 'model_config_id': model['id']}))
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1100}, reduced_motion='reduce', accept_downloads=True)
        errors, phases = [], []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 把受控登录请求绑定到本用例组织，覆盖多组织身份恢复。
        def organization(route):
            body = route.request.post_data_json; body['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', organization)
        try:
            page.goto('http://127.0.0.1:15173')
            page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.goto('http://127.0.0.1:15173/chat/' + conversation['id'])
            expect(page.locator('.agent-chat')).to_be_visible()
            page.get_by_role('textbox', name='输入内容', exact=True).fill('写一份实际项目进展总结，缺失数字待核实。')
            page.get_by_role('button', name='运行智能体', exact=True).click()
            expect(page.locator('.agent-step-trace')).not_to_have_count(0, timeout=15000)
            expect(page.get_by_role('button', name='下载 DOCX', exact=True)).to_be_visible(timeout=45000)
            expect(page.get_by_role('button', name='下载 PDF', exact=True)).to_be_visible()
            run = checked(api.get('/agents/runs?conversation_id=' + conversation['id']))['items'][0]
            detail = checked(api.get('/agents/runs/' + run['run_id']))
            assert detail['status'] == 'completed' and len(calls) == 4 and detail['harness_version'] == '2.0'
            assert all('format' in body for body in calls)
            report['checks'].append('structured_http_generation_and_one_automatic_repair')
            first = detail['steps'][0]['details']
            assert first['attempts'] == 2 and first['repairs'] == 1
            assert first['normalizations'] == ['outline_section_object']
            assert first['skill']['name'] == 'manuscript-plan'
            assert len(first['skill']['sha256']) == 64
            phases = [record['phase'] for record in first['history']]
            assert 'repair_started' in phases and phases[-1] == 'validated'
            report['checks'].append('skill_hash_and_validation_trace_persisted')
            execution = page.locator('.agent-execution')
            execution.locator(':scope > summary').click()
            page.locator('.agent-step-trace').first.locator(':scope > summary').click()
            expect(page.locator('.agent-trace-entry.repair_started')).to_be_visible()
            expect(page.locator('.agent-trace-entry code').first).to_contain_text('sections.0')
            page.screenshot(path=str(ARTIFACTS / 'agent-harness-trace-desktop.png'), full_page=True)
            report['checks'].append('browser_displays_safe_validation_feedback_and_skill_activation')
            page.reload()
            expect(page.get_by_role('button', name='下载 PDF', exact=True)).to_be_visible()
            page.locator('.agent-execution > summary').click()
            page.locator('.agent-step-trace').first.locator(':scope > summary').click()
            expect(page.locator('.agent-trace-entry.repair_started')).to_be_visible()
            report['checks'].append('refresh_restores_saved_harness_trace')
            for format in ['DOCX', 'PDF']:
                with page.expect_download() as download:
                    page.get_by_role('button', name='下载 ' + format, exact=True).click()
                payload = Path(download.value.path()).read_bytes()
                if format == 'DOCX':
                    text = '\n'.join(paragraph.text for paragraph in Document(io.BytesIO(payload)).paragraphs)
                else:
                    text = '\n'.join(part.extract_text() for part in PdfReader(io.BytesIO(payload)).pages)
                assert detail['title'] in text and '当前进展' in text
            report['checks'].append('authenticated_docx_pdf_exports_have_valid_text')
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(ARTIFACTS / 'agent-harness-trace-mobile.png'), full_page=True)
            assert not errors, errors
            report.update(result='passed', page_errors=errors)
            report['checks'].append('mobile_trace_and_no_javascript_errors')
        finally:
            if report['result'] != 'passed':
                page.screenshot(path=str(ARTIFACTS / 'agent-harness-browser-failure.png'), full_page=True)
            browser.close()
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    server.shutdown()
    (ARTIFACTS / 'agent-harness-browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
