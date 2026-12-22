# 从浏览器提交文稿需求，检查后台执行、进度展示以及生成文件的下载。
"""真实 API/Agent Worker/PostgreSQL/MinIO，受控 HTTP 模型，不调用用户远程模型。"""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.agents import AgentJob, AgentRun
from tests.conftest import environment
from tests.test_manuscript_agent import SAMPLE

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
report = {'mode': 'real_api_agent_worker_postgres_minio_controlled_http', 'result': 'running', 'checks': []}
requests = []
slow = False


class Provider(BaseHTTPRequestHandler):
    # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
    def log_message(self, *_):
        pass
    # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：文稿表单、阶段与文件。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        requests.append(body)
        stage = body['messages'][0]['content']
        value = {'sections': ['当前进展', '后续计划']} if '规划完整' in stage else SAMPLE if '起草完整' in stage else {'notes': ['关键数据尚需核实。'], 'document': SAMPLE}
        self.send_response(200); self.send_header('Content-Type', 'application/x-ndjson'); self.end_headers()
        time.sleep(5 if slow else .25)
        try:
            self.wfile.write((json.dumps({'message': {'content': json.dumps(value, ensure_ascii=False)}, 'done': True, 'done_reason': 'stop'}, ensure_ascii=False) + '\n').encode()); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Browser-agent-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15, headers={'Origin': 'http://127.0.0.1:15173'})


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status(); return response.json()


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 等待文稿预期完成状态或产物控件出现，不以固定等待时间猜测完成。
def complete(page):
    expect(page.get_by_role('button', name='DOCX', exact=True)).to_be_visible(timeout=30000)
    expect(page.get_by_role('button', name='PDF', exact=True)).to_be_visible()
    expect(page.locator('.agent-steps li.completed')).to_have_count(4)


try:
    env = next(fixture); account = env.accounts['one_admin']
    token = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + token['access_token']
    checked(api.post('/model-configs', json={'name': '文稿测试模型', 'model_type': 'chat', 'provider': 'ollama',
        'base_url': f'http://127.0.0.1:{server.server_port}', 'model_name': 'test-writer', 'max_tokens': 4096, 'is_default': True}))
    assert checked(api.get('/agents/manuscript/options'))['worker_online'], 'Start Agent worker before browser acceptance.'
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1500, 'height': 1000}, reduced_motion='reduce', accept_downloads=True)
        errors = []; streams = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda e: errors.append(str(e)))
        # 记录文稿事件流连接，检查订阅行为而不把连接数当成任务完成数。
        page.on('response', lambda r: streams.append(r.url) if '/agents/runs/' in r.url and '/events' in r.url else None)
        page.set_default_timeout(10000)
        # 在测试登录请求中注入本用例组织，避免落入默认工作台组织。
        def login_org(route):
            body = route.request.post_data_json; body['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', login_org)
        try:
            page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.app-shell')).to_be_visible()
            page.locator('.desktop-sidebar').get_by_role('link', name='Agent&Skill&Tool', exact=True).click()
            page.goto('http://127.0.0.1:15173/agents/manuscript')
            expect(page.get_by_role('heading', name='文稿生成', exact=True)).to_be_visible(); page.wait_for_load_state('networkidle')
            page.screenshot(path=str(artifacts / 'manuscript-empty.png'), full_page=True)
            check('agent_entry_and_real_options')
            page.get_by_role('textbox', name='文稿标题', exact=True).fill(SAMPLE['title'])
            page.get_by_role('textbox', name='写作要求', exact=True).fill('总结当前平台建设进展，列出后续计划，不编造数据。')
            page.locator('.agent-reference summary').click()
            page.get_by_role('textbox', name='参考材料', exact=True).fill('已完成基础平台建设，关键数据尚需核实。')
            page.get_by_role('button', name='开始生成', exact=True).click()
            complete(page)
            assert len(requests) == 3 and streams
            assert '已完成基础平台建设' in requests[0]['messages'][1]['content']
            expect(page.locator('.agent-paper')).to_contain_text('当前进展')
            check('three_model_stages_real_worker_sse_and_preview')
            page.screenshot(path=str(artifacts / 'manuscript-completed.png'), full_page=True)
            for fmt in ('DOCX', 'PDF'):
                with page.expect_download() as result:
                    page.get_by_role('button', name=fmt, exact=True).click()
                result.value.save_as(str(artifacts / ('manuscript-browser.' + fmt.lower())))
            assert (artifacts / 'manuscript-browser.docx').read_bytes().startswith(b'PK')
            assert (artifacts / 'manuscript-browser.pdf').read_bytes().startswith(b'%PDF-')
            check('authenticated_docx_and_pdf_download')
            original = page.url
            page.reload(); page.wait_for_load_state('networkidle'); complete(page)
            expect(page.get_by_role('textbox', name='文稿标题', exact=True)).to_have_value(SAMPLE['title'])
            check('refresh_restores_run_brief_checkpoints_and_files')
            slow = True
            page.get_by_role('button', name='新建文稿', exact=True).click()
            page.get_by_role('textbox', name='文稿标题', exact=True).fill('停止与继续示例')
            page.get_by_role('textbox', name='写作要求', exact=True).fill('整理阶段进展与后续安排。')
            count = len(requests)
            page.get_by_role('button', name='开始生成', exact=True).click()
            expect(page.get_by_role('button', name='停止任务', exact=True)).to_be_visible()
            for _ in range(80):
                if len(requests) > count: break
                page.wait_for_timeout(100)
            page.get_by_role('button', name='停止任务', exact=True).click()
            expect(page.get_by_role('button', name='重试未完成步骤', exact=True)).to_be_visible(timeout=10000)
            slow = False
            page.get_by_role('button', name='重试未完成步骤', exact=True).click()
            complete(page)
            check('explicit_cancel_and_checkpoint_retry')
            slow = True
            page.get_by_role('button', name='新建文稿', exact=True).click()
            page.get_by_role('textbox', name='文稿标题', exact=True).fill('后台持续生成示例')
            page.get_by_role('textbox', name='写作要求', exact=True).fill('整理基础平台建设进展。')
            count = len(requests); page.get_by_role('button', name='开始生成', exact=True).click()
            expect(page.get_by_role('button', name='停止任务', exact=True)).to_be_visible()
            background_url = page.url
            for _ in range(80):
                if len(requests) > count: break
                page.wait_for_timeout(100)
            page.locator('.desktop-sidebar').get_by_role('link', name='文件空间', exact=True).click()
            slow = False
            page.goto(background_url); complete(page)
            check('navigation_disconnect_does_not_cancel_background_run')
            page.set_viewport_size({'width': 390, 'height': 844})
            page.get_by_role('button', name='文稿与进度', exact=True).click()
            expect(page.get_by_role('button', name='PDF', exact=True)).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifacts / 'manuscript-mobile-result.png'), full_page=True)
            page.get_by_role('button', name='写作要求', exact=True).click()
            expect(page.get_by_role('textbox', name='文稿标题', exact=True)).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifacts / 'manuscript-mobile-form.png'), full_page=True)
            check('mobile_form_progress_and_download_layout')
            assert not errors, errors
            check('no_javascript_errors')
            report.update(result='passed', page_errors=errors)
        except Exception:
            page.screenshot(path=str(artifacts / 'manuscript-browser-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
except Exception:
    report['result'] = 'failed'; raise
finally:
    if 'env' in globals():
        with Session(engine) as db, db.begin():
            for row in db.scalars(select(AgentRun).where(AgentRun.org_id.in_(env.org_ids), AgentRun.status.in_(['queued', 'running']))):
                row.cancel_requested = True
        for _ in range(80):
            with Session(engine) as db:
                job = db.scalar(select(AgentJob.id).where(AgentJob.org_id.in_(env.org_ids), AgentJob.status.in_(['queued', 'running'])).limit(1))
            if not job: break
            time.sleep(.2)
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose(); server.shutdown(); server.server_close()
    (artifacts / 'manuscript-browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
