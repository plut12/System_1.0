"""真实白色输入区 → 增强接口 → 受控模型，隔离账号且不调用付费模型。"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from app.integrations.cache import cache
from tests.conftest import environment

expect.set_options(timeout=15000)
artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'prompt-enhancement'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'checks': [], 'mode': 'real_api_db_sse_controlled_provider'}
calls, gates, mode = [], [], 'success'
polished = '请调研当前 RAG 领域的发展现状，梳理主要技术路线、代表性进展和现有挑战，以结构清晰的报告呈现。'


class Provider(BaseHTTPRequestHandler):
    # 本地模型服务的请求证据由 calls 保存，关闭默认访问输出。
    def log_message(self, *_):
        pass

    # 按场景返回真实 SSE，门控等待用于验证取消与过期响应保护。
    def do_POST(self):
        current = mode
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        calls.append(body)
        if current == 'error':
            self.send_response(503); self.end_headers(); return
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
        try:
            frame = {'choices': [{'delta': {'content': polished[:10]}}]}
            self.wfile.write(('data: ' + json.dumps(frame) + '\n\n').encode()); self.wfile.flush()
            if current == 'slow':
                gate = Event(); gates.append(gate); gate.wait(15)
            frame = {'choices': [{'delta': {'content': polished[10:]}, 'finish_reason': 'stop'}]}
            self.wfile.write(('data: ' + json.dumps(frame) + '\n\ndata: [DONE]\n\n').encode()); self.wfile.flush()
        except (BrokenPipeError, ConnectionError):
            pass


# 要求真实 HTTP 成功，避免通过忽略错误来制造验收通过。
def checked(response):
    response.raise_for_status()
    return response.json()


# 仅在相关断言已完成后登记验收项。
def check(name):
    report['checks'].append(name)


# 等待本场景成员的增强租约消失，保证取消后可立即发起下一次请求。
def released(account):
    key = f'hg:v1:prompt-enhance:{account.org_id}:{account.member_id}'
    deadline = monotonic() + 5
    while cache.exists(key) and monotonic() < deadline:
        sleep(.03)
    assert not cache.exists(key), '取消后增强租约未及时释放'


# 等待模型服务实际进入门控状态，避免在请求尚未送达时误判取消已清理。
def started(page, count):
    deadline = monotonic() + 10
    while len(gates) < count and monotonic() < deadline:
        page.wait_for_timeout(30)
    assert len(gates) >= count, '增强请求未到达受控模型'


# 检查添加、增强、模型和提交控件在实际视口中的位置，不要求固定换行数。
def geometry(page, width):
    selectors = ['.composer-tools', '.composer-enhance', '.composer-model-select', '.composer-submit']
    boxes = [page.locator(selector).bounding_box() for selector in selectors]
    for box in boxes:
        assert box and box['x'] >= 0 and box['x'] + box['width'] <= width + 1, boxes
    enhance, model, submit = boxes[1:]
    assert enhance['x'] + enhance['width'] <= model['x'] + 1
    assert model['x'] + model['width'] <= submit['x'] + 1
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Prompt-enhance-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', timeout=15, trust_env=False,
    headers={'Origin': 'http://127.0.0.1:15173'})
try:
    env = next(fixture)
    admin, member = env.accounts['one_admin'], env.accounts['one_member']
    # 使用本用例隔离账号切换认证，不读取工作台中其他人的凭据。
    def login(account):
        token = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
        api.headers['Authorization'] = 'Bearer ' + token['access_token']
    login(admin)
    model = checked(api.post('/model-configs', json={'name': '提示词增强测试模型', 'model_type': 'chat', 'provider': 'api',
        'base_url': f'http://127.0.0.1:{server.server_port}/v1', 'model_name': 'prompt-editor', 'max_tokens': 2048, 'is_default': True}))
    login(member)
    agent_conv = checked(api.post('/conversations', json={'title': '增强测试专家会话', 'agent_key': 'manuscript'}))
    ordinary_conv = checked(api.post('/conversations', json={'title': '增强测试问答会话'}))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        # 复用真实 API 登录获得的隔离成员 Cookie，随后由浏览器真实刷新和读取权限。
        # 不拦截或伪造登录响应，避免组织注入的请求重写影响本功能的验收。
        context.add_cookies([{'name': cookie.name, 'value': cookie.value, 'domain': '127.0.0.1',
                             'path': cookie.path, 'httpOnly': True, 'secure': cookie.secure, 'sameSite': 'Lax'}
                            for cookie in api.cookies.jar])
        page = context.new_page()
        page.set_default_timeout(12000)
        errors, requests = [], []
        network = []
        # 只保存接口路径和状态用于失败定位，不记录认证头、令牌或响应正文。
        page.on('response', lambda response: network.append({'path': response.url.split('/api/v1/')[-1], 'status': response.status})
                if '/api/v1/' in response.url else None)
        # 收集 JavaScript 异常作为失败证据，不能只验证按钮外观。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 记录增强请求的实际参数，用于核对模式及专家输入长度。
        page.on('request', lambda request: requests.append(request.post_data_json)
                if request.url.endswith('/conversations/enhance-prompt') else None)
        try:
            page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
            expect(page.locator('.chat-composer')).to_be_visible()
            text = page.get_by_role('textbox', name='输入内容', exact=True)
            enhancer = page.get_by_role('button', name='增强提示词', exact=True)
            expect(enhancer).to_be_disabled()
            original = '  请帮我调研当前 RAG 领域发展现状\n保留技术术语。  '
            text.fill(original); expect(enhancer).to_be_enabled()
            enhancer.hover(); expect(page.get_by_role('tooltip')).to_contain_text('增强提示词')
            assert page.locator('.chat-composer').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgb(255, 255, 255)'
            geometry(page, 1440)
            page.screenshot(path=str(artifacts / 'before.png'), full_page=True)
            enhancer.click(); expect(text).to_have_value(polished)
            expect(page.get_by_role('button', name='恢复原文', exact=True)).to_be_enabled()
            assert calls[-1]['model'] == 'prompt-editor'
            assert json.loads(calls[-1]['messages'][-1]['content'])['draft'] == original
            assert len(calls[-1]['messages']) == 2
            assert checked(api.get('/conversations'))['total'] == 0
            assert checked(api.get(f"/conversations/{ordinary_conv['id']}/messages"))['total'] == 0
            page.get_by_role('button', name='恢复原文', exact=True).hover()
            expect(page.get_by_role('tooltip')).to_contain_text('恢复原文')
            page.screenshot(path=str(artifacts / 'enhanced.png'), full_page=True)
            count = len(calls)
            page.get_by_role('button', name='恢复原文', exact=True).click(); expect(text).to_have_value(original)
            assert len(calls) == count
            check('white_button_left_of_model_rewrites_without_sending_and_exact_restore_without_call')

            enhancer.click(); expect(text).to_have_value(polished)
            text.fill(polished + '\n再补充对比表。')
            page.get_by_role('button', name='恢复原文', exact=True).click(); expect(text).to_have_value(original)
            check('manual_edit_after_enhancement_still_restores_original')

            mode = 'slow'; waiting = len(gates) + 1; enhancer.click(); started(page, waiting)
            expect(page.get_by_role('button', name='取消增强', exact=True)).to_be_visible()
            expect(page.get_by_role('button', name='发送消息', exact=True)).to_be_disabled()
            expect(text).to_have_value(original)
            text.press('Enter'); expect(text).to_have_value(original)
            assert checked(api.get('/conversations'))['total'] == 0
            page.get_by_role('button', name='取消增强', exact=True).click()
            expect(enhancer).to_be_enabled(); released(member)
            for gate in gates: gate.set()
            expect(text).to_have_value(original)
            check('pending_does_not_replace_or_submit_and_explicit_cancel_releases_upstream')

            waiting = len(gates) + 1; enhancer.click(); started(page, waiting)
            expect(page.get_by_role('button', name='取消增强', exact=True)).to_be_visible()
            text.fill('我继续输入的新草稿')
            expect(enhancer).to_be_enabled(); released(member)
            for gate in gates: gate.set()
            expect(text).to_have_value('我继续输入的新草稿')
            check('editing_pending_draft_cancels_and_discards_late_result')

            mode = 'error'; enhancer.click()
            expect(page.locator('.n-message')).to_contain_text('HTTP 503')
            expect(text).to_have_value('我继续输入的新草稿'); expect(enhancer).to_be_enabled()
            mode = 'success'; enhancer.click(); expect(text).to_have_value(polished)
            check('upstream_failure_preserves_draft_and_retry_succeeds')

            page.goto(f"http://127.0.0.1:15173/chat/{ordinary_conv['id']}"); page.wait_for_load_state('networkidle')
            expect(enhancer).to_be_disabled(); text.fill('规划一项工作')
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='选择模式', exact=True).hover()
            page.get_by_role('button', name='规划 Plan', exact=True).click()
            expect(page.locator('.composer-mode-context')).to_contain_text('规划')
            enhancer.focus(); page.keyboard.press('Enter'); expect(text).to_have_value(polished)
            assert requests[-1]['chat_mode'] == 'plan'
            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844}); geometry(page, width)
                page.screenshot(path=str(artifacts / f'plan-{width}.png'), full_page=True)
            check('plan_mode_keyboard_action_and_mobile_320_390_controls_fit')

            page.set_viewport_size({'width': 1440, 'height': 960})
            page.get_by_role('button', name='恢复原文', exact=True).click()
            mode = 'slow'; waiting = len(gates) + 1; enhancer.click(); started(page, waiting)
            expect(page.get_by_role('button', name='取消增强', exact=True)).to_be_visible()
            page.locator('.desktop-sidebar').get_by_role('link', name='文件空间', exact=True).click()
            released(member)
            for gate in gates: gate.set()
            page.goto(f"http://127.0.0.1:15173/chat/{agent_conv['id']}"); page.wait_for_load_state('networkidle')
            expect(page.locator('.agent-chat')).to_be_visible()
            expect(enhancer).to_be_disabled()
            mode = 'success'; text.fill('起草一份阶段汇报'); enhancer.click(); expect(text).to_have_value(polished)
            assert requests[-1]['max_length'] == 6000
            page.get_by_role('button', name='恢复原文', exact=True).click()
            expect(text).to_have_value('起草一份阶段汇报')
            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844}); geometry(page, width)
                page.screenshot(path=str(artifacts / f'agent-{width}.png'), full_page=True)
            check('leaving_cancels_old_request_and_shared_agent_composer_enhances_restores_with_mobile_fit')

            page.set_viewport_size({'width': 1440, 'height': 960})
            page.goto(f"http://127.0.0.1:15173/chat/{ordinary_conv['id']}"); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='选择模式', exact=True).hover()
            page.get_by_role('button', name='仅问答 Ask', exact=True).click()
            text.fill('解释项目验收'); enhancer.click(); expect(text).to_have_value(polished)
            page.get_by_role('button', name='发送消息', exact=True).click()
            expect(page.locator('.assistant-markdown')).to_contain_text(polished, timeout=15000)
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0, timeout=15000)
            expect(text).to_have_value(''); expect(enhancer).to_be_disabled()
            rows = checked(api.get(f"/conversations/{ordinary_conv['id']}/messages"))['items']
            assert rows[0]['content'] == polished and rows[1]['status'] == 'complete'
            check('sending_enhanced_draft_uses_normal_chat_flow_and_clears_restore_backup')

            no_model = checked(api.post('/conversations', json={'title': '无模型增强测试', 'model_config_id': None}))
            checked(api.post(f"/conversations/{no_model['id']}/messages", json={'content': '无模型切换备忘'}))
            page.reload(); page.wait_for_load_state('networkidle')
            mode = 'slow'; text.fill('正在增强时切换会话')
            waiting = len(gates) + 1; enhancer.click(); started(page, waiting)
            page.locator('.desktop-sidebar').get_by_role('link', name='无模型增强测试', exact=True).click()
            page.wait_for_url(f"http://127.0.0.1:15173/chat/{no_model['id']}")
            released(member)
            for gate in gates: gate.set()
            expect(text).to_have_value('')
            text.fill('未选择模型的草稿'); expect(enhancer).to_be_disabled()
            expect(page.get_by_role('button', name='恢复原文', exact=True)).to_have_count(0)
            check('client_route_scope_switch_discards_old_result_and_no_model_disables_enhancement')
            assert not errors, errors
            check('no_javascript_errors')
            report['result'] = 'passed'
        except Exception:
            report['result'] = 'failed'
            report['network'] = network
            page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
            raise
        finally:
            for gate in gates: gate.set()
            browser.close()
finally:
    api.close()
    for gate in gates: gate.set()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose(); server.shutdown(); server.server_close()
    (artifacts / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
