"""真实 API / PostgreSQL 的 SSE 浏览器验收；上游使用受控本地 HTTP 服务。"""
import json
from collections import Counter
from datetime import UTC, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import sleep
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.entities import Conversation, Message
from app.services.chat_modes import POLICIES
from tests.conftest import environment

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
artifacts.mkdir(exist_ok=True)
report = {'mode': 'real_api_postgres_controlled_http_provider', 'result': 'running', 'checks': []}
requests, counts, disconnected = [], Counter(), Event()
answer = '你好！我是项目助手。\n\n## 项目说明\n\n- 支持多轮问答\n- 回答会自动保存\n\n```python\nprint("hello")\n```\n\n<script>window.__chatXss = 1</script>\n\n[危险链接](javascript:alert(1))\n\n![图片](https://tracking.example.test/pixel.png)'


first_visible = Event()
test_secret = 'sk-streaming-browser-' + 'private' * 80


class Provider(BaseHTTPRequestHandler):
    # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
    def log_message(self, *args):
        pass

    # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：普通问答流、停止与恢复。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        requests.append(body)
        question = body['messages'][-1]['content'].removesuffix(POLICIES['ask']['answer_suffix'])
        counts[question] += 1
        api_mode = self.path.endswith('/chat/completions')
        if api_mode:
            assert self.headers.get('Authorization') == 'Bearer ' + test_secret
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream' if api_mode else 'application/x-ndjson')
        self.end_headers()
        # 把受控增量编码并立即冲刷到测试连接，保证场景覆盖真实流分片。
        def send(text='', done=False):
            value = {'choices': [{'delta': {'content': text}, 'finish_reason': 'stop' if done else None}]} if api_mode else {
                'message': {'content': text}, 'done': done, 'done_reason': 'stop',
                **({'total_duration': 1500000000, 'load_duration': 10000000, 'prompt_eval_duration': 90000000, 'eval_duration': 1200000000} if done else {})}
            frame = ('data: ' if api_mode else '') + json.dumps(value, ensure_ascii=False) + ('\n\n' if api_mode else '\n')
            self.wfile.write(frame.encode())
            self.wfile.flush()
            if done and api_mode:
                self.wfile.write(b'data: [DONE]\n\n')
                self.wfile.flush()
        try:
            if ('停止' in question or '离开' in question) and counts[question] == 1:
                send('这是一段已经收到的部分回答。')
                for _ in range(60 if '离开' in question else 120):
                    sleep(.1)
                    send('继续生成的内容。')
            elif '失败' in question and counts[question] == 1:
                send('中断前已经生成的正文。')
                return
            else:
                send('你好！')
                if question in ('先记住项目代号海工甲', 'API 模式问答'):
                    # 浏览器必须先渲染第一小段文本，
                    # 再允许模型服务发送剩余正文或结束帧。
                    if not first_visible.wait(10):
                        return
                else:
                    sleep(.7)
                for part in [answer[3:45], answer[45:100], answer[100:]]:
                    send(part)
                    sleep(.15)
            send(done=True)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            disconnected.set()


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True, connect_args={'connect_timeout': 5})
password = 'Stream-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15,
    headers={'Origin': 'http://127.0.0.1:15173'})


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status()
    return response.json()


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 使用实际输入框和提交按钮触发问答，后续检查 SSE 与持久终态。
def submit(page, text):
    page.get_by_role('textbox', name='输入内容', exact=True).fill(text)
    page.get_by_role('button', name='发送消息', exact=True).click()


# 等待生成按钮及流状态进入终态后再继续交互，避免下一步与旧请求竞争。
def finished(page):
    expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0, timeout=15000)
    page.wait_for_load_state('networkidle')


try:
    env = next(fixture)
    account, member = env.accounts['one_admin'], env.accounts['one_member']
    credentials = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + credentials['access_token']
    base = f'http://127.0.0.1:{server.server_port}'
    for name, provider, default in [('本地 Qwen', 'ollama', True), ('API 助手', 'api', False)]:
        checked(api.post('/model-configs', json={'name': name, 'provider': provider, 'model_name': 'test-chat',
            'model_type': 'chat', 'base_url': base + ('/v1' if provider == 'api' else ''), 'is_default': default, 'max_tokens': 2048,
            **({'api_key': test_secret} if provider == 'api' else {})}))
    today = datetime.now(timezone(timedelta(hours=8))).replace(hour=0, minute=15, second=0, microsecond=0)
    with Session(engine) as db, db.begin():
        for title, days in [('上海今日记录', 0), ('昨日项目记录', 1), ('三天前记录', 3), ('两周前记录', 12), ('较早记录', 45)]:
            conversation = Conversation(org_id=member.org_id, owner_id=member.member_id, title=title,
                updated_at=(today - timedelta(days=days)).astimezone(UTC))
            db.add(conversation)
            db.flush()
            # 历史只展示含真实用户输入的会话，空草稿不再计入列表。
            db.add(Message(org_id=member.org_id, conversation_id=conversation.id, role='user', content='历史记录'))
    member_auth = checked(api.post('/auth/login', json={'username': member.username, 'password': password, 'org_slug': member.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + member_auth['access_token']
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        context.grant_permissions(['clipboard-read', 'clipboard-write'], origin='http://127.0.0.1:15173')
        page = context.new_page()
        page_errors, unexpected_requests = [], []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: page_errors.append(str(error)))
        # 捕获意外的追踪域名请求，验证渲染模型 Markdown 时不会加载不可信远程资源。
        page.on('request', lambda req: unexpected_requests.append(req.url) if 'tracking.example.test' in req.url else None)
        # 在测试登录请求中注入本用例组织，避免落入默认工作台组织。
        def login_org(route):
            body = route.request.post_data_json
            body['org_slug'] = member.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', login_org)
        try:
            page.goto('http://127.0.0.1:15173')
            page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(member.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.desktop-sidebar')).to_be_visible(timeout=20000)
            page.wait_for_load_state('networkidle')
            sidebar = page.locator('.desktop-sidebar')
            tasks = sidebar.get_by_role('region', name='任务', exact=True)
            for index, title in enumerate(['上海今日记录', '昨日项目记录', '三天前记录', '两周前记录', '较早记录']):
                expect(tasks.get_by_role('link').nth(index)).to_contain_text(title)
            expect(tasks.locator('time').first).to_have_attribute('datetime', __import__('re').compile(r'\d{4}-\d{2}-\d{2}'))
            check('standalone_tasks_in_recent_order_and_visible_update_time')
            submit(page, '先记住项目代号海工甲')
            expect(page.locator('.assistant-markdown').last).to_contain_text('你好', timeout=15000)
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_be_visible()
            expect(page.locator('.streaming-indicator')).to_be_visible()
            expect(page.locator('.assistant-markdown').last).not_to_contain_text('项目说明')
            page.screenshot(path=str(artifacts / 'chat-streaming.png'), full_page=True)
            first_visible.set()
            check('real_sse_incremental_reply_before_completion')
            finished(page)
            expect(page.locator('.streaming-indicator')).to_have_count(0)
            current = page.url.rsplit('/', 1)[1]
            expect(page.locator('.assistant-markdown h2')).to_have_text('项目说明')
            expect(page.locator('.assistant-markdown pre code')).to_contain_text('print')
            assert not page.evaluate('window.__chatXss') and not unexpected_requests
            assert page.locator('.assistant-markdown script, .assistant-markdown img, .assistant-markdown a[href^="javascript:"]').count() == 0
            check('safe_markdown_and_no_automatic_remote_images')
            expect(page.locator('.answer-metrics')).to_contain_text('模型生成')
            page.locator('.execution-toggle').click()
            expect(page.locator('.execution-steps')).to_contain_text('首段输出')
            page.screenshot(path=str(artifacts / 'chat-completed.png'), full_page=True)
            check('real_timing_and_processing_status')
            page.get_by_role('button', name='复制', exact=True).click()
            assert '项目说明' in page.evaluate('navigator.clipboard.readText()')
            page.get_by_role('button', name='导出', exact=True).click()
            with page.expect_download() as download:
                page.get_by_role('button', name='下载 Markdown', exact=True).click()
            assert '项目说明' in Path(download.value.path()).read_text(encoding='utf-8')
            check('copy_and_markdown_export')
            submit(page, '上一轮项目代号是什么')
            finished(page)
            assert [item for item in requests[-1]['messages'] if item['role'] != 'system'][0]['content'] == '先记住项目代号海工甲'
            assert any(item['role'] == 'assistant' for item in requests[-1]['messages'][:-1])
            check('multi_turn_context_in_actual_provider_request')
            page.reload()
            page.wait_for_load_state('networkidle')
            expect(page.locator('.assistant-message')).to_have_count(2)
            check('answers_restored_after_reload')
            page.locator('.composer-model-select').click()
            page.locator('.n-base-select-option').filter(has_text='API 助手').click()
            page.wait_for_load_state('networkidle')
            first_visible.clear()
            submit(page, 'API 模式问答')
            expect(page.locator('.assistant-markdown').last).to_have_text('你好！', timeout=15000)
            expect(page.locator('.streaming-indicator')).to_be_visible()
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_be_visible()
            first_visible.set()
            check('api_short_first_delta_with_long_secret_before_provider_completion')
            finished(page)
            expect(page.locator('.assistant-message').last.locator('.answer-metrics')).not_to_contain_text('模型生成')
            check('api_sse_and_no_fabricated_generation_timing')
            submit(page, '失败测试')
            finished(page)
            expect(page.locator('.assistant-message').last.locator('.answer-error')).to_be_visible()
            expect(page.locator('.assistant-message').last).to_contain_text('中断前已经生成的正文')
            check('truncated_stream_failed_with_partial_saved')
            before = checked(api.get(f'/conversations/{current}/messages'))['items']
            page.get_by_role('button', name='重新生成', exact=True).click()
            finished(page)
            after = checked(api.get(f'/conversations/{current}/messages'))['items']
            assert len([row for row in after if row['role'] == 'user']) == len([row for row in before if row['role'] == 'user'])
            assert after[-1]['status'] == 'complete'
            assert not any(row['content'] == '中断前已经生成的正文。' for row in requests[-1]['messages'])
            check('regenerate_reuses_question_and_excludes_failed_answer')
            disconnected.clear()
            submit(page, '停止测试')
            expect(page.locator('.assistant-message').last).to_contain_text('部分回答')
            page.get_by_role('button', name='停止生成', exact=True).click()
            finished(page)
            expect(page.locator('.assistant-message').last.locator('.answer-stopped')).to_contain_text('已停止')
            assert disconnected.wait(3)
            row = checked(api.get(f'/conversations/{current}/messages'))['items'][-1]
            assert row['status'] == 'cancelled' and '部分回答' in row['content']
            check('stop_closes_upstream_and_persists_partial')
            page.get_by_role('button', name='重新生成', exact=True).click()
            finished(page)
            check('new_generation_after_stop')
            disconnected.clear()
            submit(page, '离开页面测试')
            expect(page.locator('.assistant-message').last).to_contain_text('部分回答')
            page.get_by_role('button', name='新建会话', exact=False).click()
            expect(page.locator('.conversation-empty')).to_be_visible()
            assert not disconnected.wait(.4)
            expect(page.locator('.assistant-message')).to_have_count(0)
            row = checked(api.get(f'/conversations/{current}/messages'))['items'][-1]
            assert row['status'] == 'streaming'
            submit(page, '新会话隔离测试')
            finished(page)
            expect(page.locator('.assistant-message')).to_have_count(1)
            expect(page.locator('.assistant-message')).not_to_contain_text('继续生成的内容')
            check('navigation_keeps_background_run_and_allows_another_conversation')
            page.goto(f'http://127.0.0.1:15173/chat/{current}')
            page.wait_for_load_state('networkidle')
            expect(page.locator('.assistant-message').last).to_contain_text('继续生成的内容')
            page.reload()
            page.wait_for_load_state('networkidle')
            finished(page)
            row = checked(api.get(f'/conversations/{current}/messages'))['items'][-1]
            assert row['status'] == 'complete' and row['content'].count('继续生成的内容') == 60
            assert counts['离开页面测试'] == 1
            check('return_and_reload_restore_checkpoints_then_completion_without_duplicate_generation')
            disconnected.clear()
            submit(page, '停止刷新测试')
            expect(page.locator('.assistant-message').last).to_contain_text('部分回答')
            page.reload()
            page.wait_for_load_state('networkidle')
            expect(page.locator('.assistant-message').last).to_contain_text('部分回答')
            page.get_by_role('button', name='停止生成', exact=True).click()
            finished(page)
            expect(page.locator('.assistant-message').last.locator('.answer-stopped')).to_be_visible()
            assert disconnected.wait(3)
            check('explicit_stop_after_reload_cancels_background_run')
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            expect(page.locator('.conversation-composer')).to_be_in_viewport()
            page.screenshot(path=str(artifacts / 'chat-mobile.png'), full_page=True)
            page.get_by_role('button', name='打开导航', exact=True).click()
            expect(page.locator('.n-drawer .dated-history-item time').first).to_be_visible()
            page.screenshot(path=str(artifacts / 'chat-mobile-history.png'), full_page=True)
            page.keyboard.press('Escape')
            check('mobile_reply_composer_and_dated_history')
            assert not page_errors, page_errors
            check('no_javascript_page_errors')
            report['result'] = 'passed'
        except Exception:
            page.screenshot(path=str(artifacts / 'chat-browser-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
except Exception:
    report['result'] = 'failed'
    raise
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    server.shutdown()
    server.server_close()
    (artifacts / 'chat-streaming-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
