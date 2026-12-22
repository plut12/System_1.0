"""使用本地受控模型运行浏览器记忆验收，检查跨会话记忆与后台处理的衔接。

使用实际 API、后台进程、PostgreSQL、Redis 和 Milvus，模型 HTTP 服务由本地夹具控制。
"""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.entities import ModelConfig
from app.models.memory import MemoryJob
from app.services.personal_memory import profile_for
from tests.conftest import environment

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
artifacts.mkdir(exist_ok=True)
requests = []
report = {'mode': 'real_api_worker_postgres_redis_milvus_controlled_model_http', 'result': 'running', 'checks': []}


class Provider(BaseHTTPRequestHandler):
    # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
    def log_message(self, *_):
        pass

    # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：个人记忆管理与召回。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        requests.append(body)
        self.send_response(200)
        if self.path.endswith('/embed'):
            result = {'embeddings': [[1., 0., 0.] for _ in body['input']]}
        elif not body.get('stream'):
            system = body['messages'][0]['content']
            content = json.dumps({'memories': [{'content': '我更喜欢先给结论', 'category': 'preference'}]}, ensure_ascii=False) if system.startswith('从用户') else '海工甲设计水深120米。'
            result = {'message': {'content': content}}
        else:
            self.send_header('Content-Type', 'application/x-ndjson'); self.end_headers()
            for value in [{'message': {'content': '你好，'}, 'done': False},
                {'message': {'content': '已收到你的问题。'}, 'done': False}, {'message': {'content': ''}, 'done': True}]:
                self.wfile.write((json.dumps(value, ensure_ascii=False)+'\n').encode()); self.wfile.flush(); time.sleep(.05)
            return
        self.send_header('Content-Type', 'application/json'); self.end_headers()
        self.wfile.write(json.dumps(result, ensure_ascii=False).encode())


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Browser-memory-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=10, headers={'Origin': 'http://127.0.0.1:15173'})
profile = None


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status()
    return response.json()


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 提交带独立请求号的受控问题，默认走真实问答接口。
def ask(page, question):
    page.get_by_role('textbox', name='输入内容', exact=True).fill(question)
    page.get_by_role('button', name='发送消息', exact=True).click()
    expect(page.locator('.assistant-message').last.locator('.assistant-markdown')).to_contain_text('已收到', timeout=15000)
    expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0, timeout=15000)
    page.wait_for_load_state('networkidle')
    return next(body for body in reversed(requests) if body.get('stream'))['messages']


# 建立新的个人会话场景，供跨会话记忆召回与隔离断言使用。
def new_chat(page):
    page.locator('.desktop-sidebar .new-chat').click()
    expect(page.locator('.conversation-empty')).to_be_visible()
    page.wait_for_load_state('networkidle')


try:
    env = next(fixture)
    account = env.accounts['one_admin']
    credentials = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + credentials['access_token']
    base = f'http://127.0.0.1:{server.server_port}'
    chat = checked(api.post('/model-configs', json={'name': '记忆测试对话模型', 'model_type': 'chat', 'provider': 'ollama', 'base_url': base, 'model_name': 'test-chat', 'is_default': True}))
    embedding = checked(api.post('/model-configs', json={'name': '记忆测试嵌入模型', 'model_type': 'embedding', 'provider': 'ollama', 'base_url': base, 'model_name': 'test-embed'}))
    checked(api.patch('/memory/settings', json={'summary_model_id': chat['id'], 'embedding_model_id': embedding['id'], 'allow_shared': True}))
    with Session(engine) as db:
        profile = profile_for(db.get(ModelConfig, UUID(embedding['id'])))
    assert checked(api.get('/memory/preferences'))['worker_online'], 'Start the project memory worker before browser acceptance.'
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        page.set_default_timeout(10000)
        errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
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
            expect(page.locator('.app-shell')).to_be_visible(); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='账号菜单', exact=True).click()
            page.get_by_role('menuitem', name='记忆管理', exact=True).click()
            expect(page.get_by_role('heading', name='个人记忆', exact=True)).to_be_visible()
            expect(page.get_by_role('switch', name='使用长期记忆', exact=True)).not_to_be_checked()
            check('account_entry_and_opt_in_default')
            page.get_by_role('button', name='添加记忆', exact=True).click()
            page.get_by_role('textbox', name='记忆内容', exact=True).fill('输出时先给结论')
            page.get_by_role('combobox', name='记忆类型', exact=True).click()
            page.locator('.n-base-select-option').filter(has_text='个人偏好').click()
            page.get_by_role('button', name='确认保存', exact=True).click()
            expect(page.locator('.memory-card')).to_contain_text('输出时先给结论')
            page.get_by_role('switch', name='使用长期记忆', exact=True).click()
            expect(page.get_by_role('switch', name='使用长期记忆', exact=True)).to_be_checked()
            page.screenshot(path=str(artifacts / 'memory-management.png'))
            check('manual_confirm_and_enable')
            new_chat(page)
            messages = ask(page, '请介绍当前任务')
            assert '输出时先给结论' in json.dumps(messages, ensure_ascii=False)
            page.locator('.answer-process summary').click()
            expect(page.locator('.process-memory')).to_contain_text('个人记忆 1 条')
            page.screenshot(path=str(artifacts / 'memory-answer.png'))
            check('confirmed_memory_in_actual_sse_request_and_processing_status')
            new_chat(page)
            assert '输出时先给结论' in json.dumps(ask(page, '开始另一次工作'), ensure_ascii=False)
            check('cross_conversation_recall')
            page.get_by_role('button', name='会话记忆', exact=True).click()
            expect(page.get_by_role('switch', name='本会话使用长期记忆')).to_be_visible()
            page.get_by_role('switch', name='本会话使用长期记忆').click()
            page.keyboard.press('Escape')
            response = ask(page, '本次不要带入个人偏好')
            # 只有参考消息存有偏好，模拟助手回答不会回显该偏好。
            assert '输出时先给结论' not in json.dumps(response, ensure_ascii=False)
            check('per_conversation_memory_off')
            page.goto('http://127.0.0.1:15173/memory'); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='编辑记忆 输出时先给结论', exact=True).click()
            page.get_by_role('textbox', name='记忆内容').fill('输出时使用简明表格')
            page.get_by_role('button', name='确认保存', exact=True).click()
            expect(page.locator('.memory-card')).to_contain_text('输出时使用简明表格')
            new_chat(page)
            response = ask(page, '请继续工作')
            assert '输出时使用简明表格' in json.dumps(response, ensure_ascii=False) and '输出时先给结论' not in json.dumps(response, ensure_ascii=False)
            check('edit_replaces_old_context_version')
            page.goto('http://127.0.0.1:15173/memory'); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='忘记记忆 输出时使用简明表格', exact=True).click()
            page.get_by_role('button', name='忘记', exact=True).click()
            expect(page.locator('.memory-card')).to_have_count(0)
            new_chat(page)
            assert '输出时使用简明表格' not in json.dumps(ask(page, '删除后开启新对话'), ensure_ascii=False)
            check('forget_immediately_excludes_future_context')
            page.goto('http://127.0.0.1:15173/memory'); page.wait_for_load_state('networkidle')
            page.get_by_role('switch', name='自动提出记忆候选', exact=True).click()
            new_chat(page)
            ask(page, '请记住，我更喜欢先给结论。')
            for _ in range(30):
                if checked(api.get('/memories?status=pending'))['total']:
                    break
                time.sleep(.3)
            assert checked(api.get('/memories?status=pending'))['total'] == 1
            page.goto('http://127.0.0.1:15173/memory'); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='待确认', exact=True).click()
            expect(page.locator('.memory-card')).to_contain_text('我更喜欢先给结论')
            assert checked(api.get('/memories'))['total'] == 0
            page.screenshot(path=str(artifacts / 'memory-candidate.png'))
            page.get_by_role('button', name='确认记忆 我更喜欢先给结论', exact=True).click()
            page.get_by_role('button', name='确认保存', exact=True).click()
            page.get_by_role('button', name='已确认', exact=True).click()
            expect(page.locator('.memory-card')).to_contain_text('我更喜欢先给结论')
            expect(page.locator('.memory-sources a')).to_have_count(1)
            check('real_worker_extracts_candidate_requires_confirmation_and_source')
            page.get_by_role('button', name='处理模型', exact=True).click()
            expect(page.get_by_role('combobox', name='摘要模型')).to_be_visible()
            page.get_by_role('button', name='取消', exact=True).click()
            expect(page.locator('.n-modal-mask')).to_have_count(0)
            check('organization_model_settings_available')
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifacts / 'memory-mobile.png'), full_page=True)
            page.get_by_role('button', name='添加记忆', exact=True).click()
            expect(page.get_by_role('textbox', name='记忆内容')).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(artifacts / 'memory-mobile-editor.png'), full_page=True)
            page.get_by_role('button', name='取消', exact=True).click()
            check('mobile_management_and_editor')
            page.set_viewport_size({'width': 1440, 'height': 960})
            page.get_by_role('button', name='清空', exact=True).click()
            page.get_by_role('button', name='清空记忆', exact=True).click()
            expect(page.locator('.memory-card')).to_have_count(0)
            check('clear_all_memory')
            new_chat(page)
            ask(page, '清空上下文前的内容')
            page.get_by_role('button', name='会话记忆', exact=True).click()
            page.get_by_role('button', name='清空当前上下文', exact=True).click()
            page.get_by_role('button', name='清空上下文', exact=True).click()
            page.keyboard.press('Escape')
            response = ask(page, '清空后的问题')
            assert [item for item in response if item['role'] != 'system'] == [{'role': 'user', 'content': '清空后的问题'}]
            assert not any('清空上下文前的内容' in item['content'] for item in response)
            expect(page.locator('.user-message')).to_have_count(2)
            check('context_reset_keeps_history_but_excludes_old_prompt')
            page.get_by_role('button', name='记住这条消息', exact=True).last.click()
            expect(page.get_by_role('textbox', name='记忆内容')).to_have_value('清空后的问题')
            page.get_by_role('button', name='确认保存', exact=True).click()
            expect(page.locator('.memory-card')).to_contain_text('清空后的问题')
            check('save_own_message_as_memory')
            assert not errors, errors
            report.update(result='passed', page_errors=errors)
        except Exception:
            page.screenshot(path=str(artifacts / 'memory-browser-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
except Exception:
    report['result'] = 'failed'
    raise
finally:
    if 'env' in globals():
        # 删除夹具前让实际后台进程完成这个夹具自己的本地 HTTP 和索引任务。
        for _ in range(30):
            with Session(engine) as db:
                running = db.scalar(select(MemoryJob.id).where(MemoryJob.org_id.in_(env.org_ids), MemoryJob.status.in_(['queued', 'running'])).limit(1))
            if not running:
                break
            time.sleep(.2)
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    if profile:
        from app.integrations.memory_vectors import MemoryVectors
        store = MemoryVectors(profile, 3)
        try:
            if store.client.has_collection(store.collection):
                store.client.drop_collection(store.collection)
        finally:
            store.close()
    engine.dispose(); server.shutdown(); server.server_close()
    (artifacts / 'memory-browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
