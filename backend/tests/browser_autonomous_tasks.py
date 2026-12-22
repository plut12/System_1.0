# 用受控模型驱动规划任务，在浏览器中验收计划确认、工具执行及最终交付。
"""真实网页、API、Worker、PostgreSQL/MinIO 与受控 HTTP 模型的完整验收。"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.modules.agents.loop_model import POLICY
from app.models.tasks import TaskRun, TaskJob
from tests.conftest import environment

expect.set_options(timeout=20000)
artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'autonomous-planning'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'checks': [], 'mode': 'real_api_worker_postgres_minio_controlled_model'}
parents, children, reviews = [], [], []
recoveries = []
closures = []
slow_started, release = Event(), Event()
tasks = [{'id': 'evidence', 'title': '读取项目证据', 'acceptance': '仅采用现有项目事实', 'status': 'pending'},
         {'id': 'analysis', 'title': '分析与交叉审阅', 'acceptance': '明确技术比较和证据缺口', 'status': 'pending'},
         {'id': 'delivery', 'title': '形成可下载交付物', 'acceptance': '文件可下载且通过独立检查', 'status': 'pending'}]
final = '## 项目技术比较与下一步\n\n根据项目原始材料，已完成需求梳理，接口验收待核实。建议先核对接口清单，再开展技术比较和阶段评审。\n\n已提供 Markdown 文件；公开联网检索被用户拒绝，因此本结论不声称覆盖最新公开研究。'
recovery_plan = [{'id': 'check', 'title': '核对真实文件空间', 'acceptance': '实际列出当前文件，并说明核对结果', 'status': 'pending'}]
recovery_final = '已从检查点恢复执行，并实际列出本人文件空间，文件核对已完成。'


class Provider(BaseHTTPRequestHandler):
    # 默认访问输出不包含测试证据，显式记录的调用用于断言。
    def log_message(self, *_):
        pass

    # 返回按真实运行观察选择的受控动作；不会调用外部付费模型或伪造业务接口。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        instruction = body['messages'][0]['content']
        raw_context = body['messages'][1]['content']
        ordinary = not raw_context.lstrip().startswith('{')
        context = {} if ordinary else json.loads(raw_context)
        if '收尾验证' in context.get('request', {}).get('content', ''):
            if POLICY in instruction:
                closures.append(context); step = len(closures)
                if step == 1:
                    self.send_response(503); self.end_headers(); return
                assert context['closing'] and not context['available_agents']
                value = {
                    2: {'action': 'tool', 'summary': '基于现有文件收尾', 'name': 'list_files', 'arguments': {}},
                    3: {'action': 'update_tasks', 'summary': '完成已确认文件核对', 'tasks': [{**recovery_plan[0], 'status': 'completed'}]},
                    4: {'action': 'reflect', 'summary': '核对收尾结果', 'arguments': {'candidate': recovery_final}},
                }[step]
            else:
                value = {'passed': True, 'findings': [], 'next_action': '无需额外审阅，交付'}
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            self.wfile.write(('data: ' + json.dumps({'choices': [{'delta': {'content': json.dumps(value, ensure_ascii=False)}, 'finish_reason': 'stop'}]}) + '\n\ndata: [DONE]\n\n').encode()); self.wfile.flush()
            return
        if '恢复验证' in context.get('request', {}).get('content', ''):
            if POLICY in instruction:
                recoveries.append(context); step = len(recoveries)
                if step == 1:
                    self.send_response(503); self.send_header('Content-Type', 'application/json'); self.end_headers()
                    self.wfile.write(b'{"error":{"message":"controlled temporary failure"}}'); return
                value = {
                    2: {'action': 'plan', 'summary': '恢复后核对文件', 'tasks': recovery_plan},
                    3: {'action': 'tool', 'summary': '列出真实文件空间', 'name': 'list_files', 'arguments': {}},
                    4: {'action': 'update_tasks', 'summary': '已核对文件空间', 'tasks': [{**recovery_plan[0], 'status': 'completed'}]},
                    5: {'action': 'reflect', 'summary': '检查恢复后的结果', 'arguments': {'candidate': recovery_final}},
                    6: {'action': 'final', 'summary': '交付恢复结果', 'content': recovery_final},
                }[step]
            else:
                assert '独立交付检查员' in instruction
                assert any('files' in item.get('result', '') for item in context['observations'])
                value = {'passed': True, 'findings': [], 'next_action': '交付'}
            content = json.dumps(value, ensure_ascii=False)
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            self.wfile.write(('data: ' + json.dumps({'choices': [{'delta': {'content': content}, 'finish_reason': 'stop'}]}) + '\n\ndata: [DONE]\n\n').encode()); self.wfile.flush()
            return
        if POLICY in instruction and '停止验证' in context['request']['content']:
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            try:
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"{"}}]}\n\n'); self.wfile.flush()
                slow_started.set(); release.wait(20)
                self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
            except (BrokenPipeError, ConnectionError):
                pass
            return
        if POLICY in instruction:
            parents.append(context); step = len(parents)
            file_id = None
            for item in context['observations']:
                if item.get('name') == 'list_files':
                    file_id = json.loads(item['result'])['files'][0]['id']
            value = {
                1: {'action': 'ask', 'summary': '开始前确认用途与交付范围', 'questions': [
                    {'id': 'purpose', 'text': '报告的主要用途是什么？', 'options': ['技术综述', '落地方案'], 'multiple': False},
                    {'id': 'scope', 'text': '重点关注哪些内容？', 'options': ['架构', '评估'], 'multiple': True},
                    {'id': 'format', 'text': '希望以什么形式交付？', 'options': ['Markdown', 'Word'], 'multiple': False}]},
                2: {'action': 'plan', 'summary': '根据回答形成初步任务清单', 'tasks': tasks},
                3: {'action': 'plan', 'summary': '已按调整意见把技术比较作为重点', 'tasks': tasks},
                4: {'action': 'tool', 'summary': '拟检索公开论文补充依据', 'name': 'web_search', 'arguments': {'query': 'retrieval augmented generation', 'source': 'arxiv'}},
                5: {'action': 'tool', 'summary': '遵守拒绝联网决定，改用本人项目资料', 'name': 'list_files', 'task_id': 'evidence', 'arguments': {}},
                6: {'action': 'tool', 'summary': '读取项目原始证据', 'name': 'read_file', 'task_id': 'evidence', 'arguments': {'file_id': file_id}},
                7: {'action': 'tool', 'summary': '按文稿审校 Skill 核对材料', 'name': 'execute_skill', 'task_id': 'analysis', 'arguments': {'skill_key': 'manuscript-review', 'task': '检查材料中的事实和缺口', 'context': '已完成需求梳理，接口验收待核实。'}},
                8: {'action': 'delegate', 'summary': '委派资料分析子代理比较下一步工作', 'name': 'research', 'task_id': 'analysis', 'arguments': {'task': '比较优先事项', 'context': '已完成需求梳理，接口验收待核实。'}},
                9: {'action': 'tool', 'summary': '创建 Markdown 交付物', 'name': 'save_markdown', 'task_id': 'delivery', 'arguments': {'name': '项目技术比较.md', 'content': final}},
                10: {'action': 'update_tasks', 'summary': '资料分析与文件保存均已完成', 'tasks': [{**item, 'status': 'completed'} for item in tasks]},
                11: {'action': 'reflect', 'summary': '启动独立反思检查', 'arguments': {'candidate': final}},
                12: {'action': 'delegate', 'summary': '根据反思缺口委派再次审阅', 'name': 'reviewer', 'arguments': {'task': '检查是否明确联网限制', 'context': final}},
                13: {'action': 'reflect', 'summary': '重新检查交付条件', 'arguments': {'candidate': final}},
                14: {'action': 'final', 'summary': '完成最终交付', 'content': final},
            }[step]
        elif '独立交付检查员' in instruction:
            reviews.append(context)
            value = {'passed': len(reviews) > 1, 'findings': ['请再次核对联网限制'] if len(reviews) == 1 else [], 'next_action': '再次审阅' if len(reviews) == 1 else '交付'}
        elif ordinary:
            value = '项目验收是依据约定标准检查交付成果的过程。'
        else:
            children.append(body)
            value = '已检查提供材料，需求梳理已完成，接口验收待核实；应明确公开检索未执行。'
        content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
        try:
            for index in range(0, len(content), 50):
                packet = {'choices': [{'delta': {'content': content[index:index + 50]}}]}
                self.wfile.write(('data: ' + json.dumps(packet) + '\n\n').encode()); self.wfile.flush()
            self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
        except (BrokenPipeError, ConnectionError):
            pass


# 只在真实 HTTP 成功后解析 JSON。
def checked(response):
    response.raise_for_status(); return response.json()


# 本项断言通过后才写入报告，不能把预期结果当作完成证据。
def check(name):
    report['checks'].append(name)


# 验证实际页面白底且可在窄屏阅读与操作。
def mobile(page, name):
    for width in (390, 320):
        page.set_viewport_size({'width': width, 'height': 844})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        card = page.locator('.task-interrupt')
        expect(card).to_be_visible()
        box = card.bounding_box(); assert box['x'] >= 0 and box['x'] + box['width'] <= width
        page.screenshot(path=str(artifacts / f'{name}-{width}.png'), full_page=True)
    page.set_viewport_size({'width': 1440, 'height': 1000})


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Autonomous-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', timeout=20, trust_env=False,
    headers={'Origin': 'http://127.0.0.1:15173'})
try:
    env = next(fixture); admin, member = env.accounts['one_admin'], env.accounts['one_member']
    # 使用隔离账号登录，测试结束由夹具定向清理。
    def login(account):
        result = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
        api.headers['Authorization'] = 'Bearer ' + result['access_token']
    login(admin)
    checked(api.post('/model-configs', json={'name': '自规划验收模型', 'provider': 'api', 'model_type': 'chat', 'model_name': 'task-test',
        'base_url': f'http://127.0.0.1:{server.server_port}/v1', 'max_tokens': 4096, 'is_default': True}))
    login(member)
    checked(api.post('/files', files={'file': ('项目原始证据.txt', '已完成需求梳理，接口验收待核实。'.encode(), 'text/plain')}))
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce', accept_downloads=True)
        context.add_cookies([{'name': cookie.name, 'value': cookie.value, 'domain': '127.0.0.1', 'path': cookie.path,
            'httpOnly': True, 'secure': cookie.secure, 'sameSite': 'Lax'} for cookie in api.cookies.jar])
        page = context.new_page(); page.set_default_timeout(20000)
        errors, ordinary_posts, network = [], [], []
        # 失败时记录路径及状态，不记录 Cookie、认证头或响应正文。
        page.on('response', lambda response: network.append({'path': response.url.split('127.0.0.1:15173')[-1], 'status': response.status}) if len(network) < 250 else None)
        # 捕获 JavaScript 异常与旧问答调用，验证新规划没有偷走旧单次问答流。
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: ordinary_posts.append(request.url)
                if request.method == 'POST' and request.url.endswith('/runs') else None)
        try:
            page.goto('http://127.0.0.1:15173/', timeout=60000); page.wait_for_load_state('networkidle', timeout=60000)
            expect(page.locator('.composer-mode-context')).to_contain_text('仅问答')
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='选择模式', exact=True).hover()
            page.get_by_role('button', name='规划 Plan', exact=True).click()
            page.get_by_role('textbox', name='输入内容', exact=True).fill('分析项目现状并制作技术比较报告')
            page.get_by_role('button', name='规划并执行', exact=True).click()
            form = page.get_by_role('form', name='补充任务信息', exact=True)
            expect(form).to_be_visible(timeout=45000)
            assert page.locator('.task-run').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgb(255, 255, 255)'
            page.screenshot(path=str(artifacts / 'questions.png'), full_page=True)
            mobile(page, 'questions')
            page.get_by_role('radio', name='技术综述', exact=True).check()
            page.get_by_role('checkbox', name='架构', exact=True).check(); page.get_by_role('checkbox', name='评估', exact=True).check()
            page.get_by_role('radio', name='Markdown', exact=True).check()
            page.get_by_role('button', name='提交补充并继续', exact=True).click()
            expect(page.get_by_role('button', name='确认计划并执行', exact=True)).to_be_visible()
            assert len(parents) == 2 and not children
            assert parents[-1]['observations'][-1]['user_response']['answers']['scope'] == ['架构', '评估']
            check('real_background_loop_structured_single_multi_answers_white_mobile_forms')

            page.get_by_role('textbox', name='调整意见', exact=True).fill('把技术比较作为重点，保留事实和证据缺口')
            page.get_by_role('button', name='调整计划', exact=True).click()
            expect(page.locator('.task-plan-title')).to_contain_text('版本 2')
            expect(page.get_by_role('button', name='确认计划并执行', exact=True)).to_be_enabled()
            url = page.url; page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.task-plan-title')).to_contain_text('版本 2')
            assert len(parents) == 3
            page.screenshot(path=str(artifacts / 'plan-confirm.png'), full_page=True)
            mobile(page, 'plan-confirm')
            page.get_by_role('button', name='确认计划并执行', exact=True).click()
            expect(page.get_by_role('group', name='工具调用许可', exact=True)).to_be_visible()
            expect(page.locator('.task-interrupt')).to_contain_text('公开资料检索')
            page.get_by_role('button', name='拒绝', exact=True).click()
            expect(page.locator('.task-interrupt')).to_contain_text('保存 Markdown', timeout=45000)
            assert len(children) == 2
            assert any('manuscript-review' in item['messages'][0]['content'] or '审校' in item['messages'][0]['content'] for item in children)
            page.screenshot(path=str(artifacts / 'file-permission.png'), full_page=True)
            check('plan_revise_refresh_confirmation_and_tool_denial_routes_to_real_file_skill_subagent')

            page.locator('.desktop-sidebar').get_by_role('link', name='文件空间', exact=True).click()
            assert checked(api.get('/files'))['total'] == 1
            page.goto(url); page.wait_for_load_state('networkidle')
            expect(page.get_by_role('button', name='仅允许这次', exact=True)).to_be_visible()
            mobile(page, 'permission')
            page.get_by_role('button', name='仅允许这次', exact=True).click()
            expect(page.locator('.task-status')).to_have_text('已完成', timeout=60000)
            expect(page.locator('.document-preview-body')).to_contain_text('接口验收待核实')
            expect(page.locator('.document-preview-file')).to_contain_text('项目技术比较.md')
            expect(page.locator('.assistant-message .assistant-markdown').last).to_contain_text('公开联网检索被用户拒绝')
            assert len(parents) == 13 and len(reviews) == 2 and len(children) == 3
            assert page.locator('.task-plan li.completed').count() == 3
            assert checked(api.get('/files'))['total'] == 2
            page.locator('.task-trace>summary').click()
            expect(page.locator('.task-trace')).to_contain_text('根据反思缺口委派再次审阅')
            page.screenshot(path=str(artifacts / 'completed-trace.png'), full_page=True)
            with page.expect_download() as event:
                page.locator('.task-artifacts').get_by_role('button', name='下载文件 项目技术比较.md', exact=True).click()
            download = event.value; download.save_as(str(artifacts / '项目技术比较.md'))
            assert '接口验收待核实' in (artifacts / '项目技术比较.md').read_text(encoding='utf-8')
            assert not ordinary_posts
            check('leave_resume_actual_artifact_download_failed_reflection_rework_and_final_delivery')

            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.task-status')).to_have_text('已完成')
            expect(page.locator('.document-preview-body')).to_contain_text('接口验收待核实')
            assert len(parents) == 13
            page.goto('http://127.0.0.1:15173/agents?tab=tools'); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='查看公开资料检索工具', exact=True).click()
            page.get_by_role('button', name='开始规划任务', exact=True).click()
            expect(page.locator('.composer-mode-context')).to_contain_text('规划')
            assert len(parents) == 13
            check('registered_tool_directory_opens_planning_without_auto_execution')
            page.get_by_role('textbox', name='输入内容', exact=True).fill('恢复验证：模型暂时失败后继续核对文件')
            page.get_by_role('button', name='规划并执行', exact=True).click()
            expect(page.locator('.task-status').last).to_have_text('执行未完成', timeout=30000)
            expect(page.locator('.task-error').last).to_contain_text('模型服务暂时不可用')
            assert page.locator('.answer-error').count() == 0
            page.screenshot(path=str(artifacts / 'recovery-failed.png'), full_page=True)
            page.locator('.task-footer').last.get_by_role('button', name='从检查点重试', exact=True).click()
            expect(page.get_by_role('button', name='确认计划并执行', exact=True)).to_be_visible(timeout=30000)
            expect(page.locator('.task-status').last).to_have_text('计划待确认')
            expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_be_disabled()
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_be_visible()
            assert page.locator('.answer-error').count() == 0 and page.locator('.task-error').count() == 0
            page.screenshot(path=str(artifacts / 'recovery-resumed.png'), full_page=True)
            page.get_by_role('button', name='确认计划并执行', exact=True).click()
            expect(page.locator('.task-status').last).to_have_text('已完成', timeout=45000)
            expect(page.locator('.assistant-message .assistant-markdown').last).to_contain_text(recovery_final)
            expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_be_enabled()
            assert len(recoveries) == 5 and not ordinary_posts
            check('real_model_failure_checkpoint_retry_restores_outer_message_composer_and_delivers')
            page.goto('http://127.0.0.1:15173/?mode=plan'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='输入内容', exact=True).fill('收尾验证：已有文件但预算耗尽的任务')
            page.get_by_role('button', name='规划并执行', exact=True).click()
            expect(page.locator('.task-status').last).to_have_text('执行未完成', timeout=30000)
            closure_url = page.url
            conv_id = closure_url.rsplit('/', 1)[-1]
            # 仅在当前测试组织复现61/61历史状态；文件仍是夹具实际上传并可鉴权下载的文件。
            with Session(engine) as db, db.begin():
                from uuid import UUID
                item = db.scalar(select(TaskRun).where(TaskRun.conversation_id == UUID(conv_id), TaskRun.org_id == member.org_id))
                job = db.scalar(select(TaskJob).where(TaskJob.run_id == item.id))
                files = checked(api.get('/files'))['items']
                item.rounds, item.last_error_code, job.status = 61, 'TASK_STEP_LIMIT', 'failed'
                item.state = {**item.state, 'round_limit': 61, 'plan_version': 2, 'approved_version': 2,
                    'tasks': [{**recovery_plan[0], 'status': 'running'}], 'artifacts': [files[0]]}
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.get_by_role('button', name='基于现有资料继续收尾', exact=True)).to_be_visible()
            assert page.locator('.task-spinner').count() == 0
            assert page.get_by_role('button', name='从检查点重试', exact=True).count() == 0
            page.screenshot(path=str(artifacts / 'exhausted-closure.png'), full_page=True)
            page.get_by_role('button', name='基于现有资料继续收尾', exact=True).click()
            expect(page.locator('.task-status').last).to_have_text('已完成', timeout=45000)
            expect(page.locator('.assistant-message .assistant-markdown').last).to_contain_text(recovery_final)
            assert len(closures) == 4
            with Session(engine) as db, db.begin():
                item = db.scalar(select(TaskRun).where(TaskRun.conversation_id == UUID(conv_id), TaskRun.org_id == member.org_id))
                item.status, item.rounds, item.last_error_code = 'failed', 96, 'TASK_STEP_LIMIT'
                item.state = {**item.state, 'round_limit': 96}
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.task-status').last).to_have_text('执行未完成')
            assert page.get_by_role('button', name='基于现有资料继续收尾', exact=True).count() == 0
            assert page.get_by_role('button', name='从检查点重试', exact=True).count() == 0
            assert page.locator('.task-spinner').count() == 0
            check('exhausted_task_bounded_closure_auto_delivery_and_hard_limit_has_no_false_retry_or_spinner')
            page.goto('http://127.0.0.1:15173/?mode=plan'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='输入内容', exact=True).fill('停止验证：启动一个等待模型的任务')
            page.get_by_role('button', name='规划并执行', exact=True).click()
            expect(page.locator('.task-status').last).to_have_text('正在执行', timeout=30000)
            assert slow_started.wait(10), '模型连接未建立'
            page.locator('.task-footer').last.get_by_role('button', name='停止任务', exact=True).click()
            expect(page.locator('.task-status').last).to_have_text('已停止')
            release.set()
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.task-status').last).to_have_text('已停止')
            assert not errors, errors
            check('completed_reload_no_duplicate_calls_inflight_cancel_and_terminal_restore_no_js_errors')
            expect(page.get_by_role('button', name='添加资料', exact=True)).to_be_enabled()
            page.get_by_role('button', name='添加资料', exact=True).click()
            page.get_by_role('menuitem', name='选择模式', exact=True).hover()
            page.get_by_role('button', name='仅问答 Ask', exact=True).click()
            page.get_by_role('textbox', name='输入内容', exact=True).fill('解释项目验收')
            page.get_by_role('button', name='发送消息', exact=True).click()
            expect(page.locator('.assistant-message .assistant-markdown').last).to_contain_text('依据约定标准', timeout=30000)
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0)
            page.get_by_role('button', name='重新生成', exact=True).last.click()
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0, timeout=30000)
            assert len(ordinary_posts) == 2 and len(parents) == 13
            assert not errors, errors
            check('ask_default_switch_back_normal_stream_and_regenerate_remain_independent')
            report['result'] = 'passed'
        except Exception as failure:
            report['result'] = 'failed'; report['error'] = str(failure); report['network'] = network; report['page_errors'] = errors
            try:
                page.screenshot(path=str(artifacts / 'failure.png'), full_page=True, timeout=10000)
            except Exception:
                pass  # 截图失败不覆盖真正的页面或接口错误。
            raise
        finally:
            release.set(); browser.close()
finally:
    api.close(); release.set()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose(); server.shutdown(); server.server_close()
    (artifacts / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items() if key != 'network'}, ensure_ascii=True))
