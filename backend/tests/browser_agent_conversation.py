"""从专家目录发起多轮会话，验证浏览器能重放执行进度并下载生成的文稿。"""
import json
import re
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

root = Path(__file__).resolve().parents[2]
artifacts = root / 'artifacts'
report = {'mode': 'real_api_worker_postgres_minio_chunked_model', 'result': 'running', 'checks': []}
bodies = []; slow = False


class Provider(BaseHTTPRequestHandler):
    # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
    def log_message(self, *_): pass
    # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：持久专家会话。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length']))); bodies.append(body)
        instruction = body['messages'][0]['content']
        value = {'sections': ['当前进展', '后续计划']} if '规划完整' in instruction else SAMPLE if '起草完整' in instruction else {'notes': ['关键数据尚需核实。'], 'document': SAMPLE}
        output = json.dumps(value, ensure_ascii=False)
        self.send_response(200); self.send_header('Content-Type', 'application/x-ndjson'); self.end_headers()
        try:
            for index in range(0, len(output), 32):
                time.sleep(5 if slow else .12)
                line = {'message': {'content': output[index:index+32]}, 'done': False}
                self.wfile.write((json.dumps(line, ensure_ascii=False)+'\n').encode()); self.wfile.flush()
            self.wfile.write(b'{"message":{"content":""},"done":true,"done_reason":"stop"}\n'); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError): pass


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Agent-chat-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15, headers={'Origin':'http://127.0.0.1:15173'})


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response): response.raise_for_status(); return response.json()
# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name): report['checks'].append(name)


try:
    env = next(fixture); account = env.accounts['one_admin']
    token = checked(api.post('/auth/login', json={'username':account.username,'password':password,'org_slug':account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + token['access_token']
    checked(api.post('/model-configs', json={'name':'文稿测试模型','model_type':'chat','provider':'ollama','base_url':f'http://127.0.0.1:{server.server_port}', 'model_name':'test-writer','max_tokens':4096,'is_default':True}))
    assert checked(api.get('/agents/manuscript/options'))['worker_online']
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width':1500,'height':1000}, reduced_motion='reduce', accept_downloads=True)
        errors=[]; streams=[]
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror',lambda e:errors.append(str(e)))
        # 记录 Agent SSE 请求，供断言确认事件订阅和恢复没有重复创建运行。
        page.on('response',lambda r:streams.append(r.url) if '/agents/runs/' in r.url and '/events' in r.url else None)
        page.set_default_timeout(12000)
        # 只为当前用例补充测试组织标识，不允许影响真实组织请求。
        def org(route):
            data=route.request.post_data_json;data['org_slug']=account.org_slug;route.continue_(post_data=json.dumps(data))
        page.route('**/api/v1/auth/login',org)
        # 等待文稿预期完成状态或产物控件出现，不以固定等待时间猜测完成。
        def complete(count):
            expect(page.get_by_role('button',name=re.compile(r'下载文件 .*\.docx$', re.I))).to_have_count(count,timeout=35000)
            expect(page.get_by_role('button',name=re.compile(r'下载文件 .*\.pdf$', re.I))).to_have_count(count)
            expect(page.locator('.agent-chat-turn .execution-timeline .step-completed')).to_have_count(count*4)
            expect(page.get_by_role('textbox',name='输入内容',exact=True)).to_be_enabled()
        try:
            page.goto('http://127.0.0.1:15173');page.wait_for_load_state('networkidle')
            page.get_by_role('textbox',name='账号',exact=True).fill(account.username)
            page.get_by_role('textbox',name='密码',exact=True).fill(password)
            page.get_by_role('button',name='登录',exact=True).click()
            page.locator('.desktop-sidebar').get_by_role('link',name='Agent&Skill&Tool',exact=True).click()
            expect(page.get_by_role('button',name='查看文稿生成智能体',exact=True)).to_be_visible()
            page.wait_for_load_state('networkidle');page.screenshot(path=str(artifacts/'agent-catalog.png'),full_page=True)
            page.get_by_role('textbox',name='搜索 Agent').fill('不存在的助手')
            expect(page.get_by_role('heading',name='没有找到匹配内容')).to_be_visible()
            page.get_by_role('textbox',name='搜索 Agent').fill('')
            page.get_by_role('button',name='查看文稿生成智能体',exact=True).focus();page.keyboard.press('Enter')
            expect(page.get_by_role('button',name='召唤',exact=True)).to_be_visible()
            page.screenshot(path=str(artifacts/'agent-detail.png'),full_page=True)
            check('catalog_search_keyboard_detail_modal')
            page.get_by_role('button',name='召唤',exact=True).click()
            expect(page.locator('.agent-chat')).to_be_visible();expect(page.locator('.composer-agent-badge')).to_contain_text('文稿生成')
            assert not bodies
            conversation_url=page.url
            page.locator('.composer-agent-label').click()
            page.get_by_role('menuitem', name='写作设置', exact=False).click()
            page.get_by_role('textbox',name='文稿标题',exact=True).fill(SAMPLE['title'])
            page.get_by_role('textbox',name='参考材料',exact=True).fill('已完成基础平台建设。')
            page.get_by_role('button',name='完成',exact=True).click()
            page.get_by_role('textbox',name='输入内容',exact=True).fill('请根据参考材料总结当前进展，并列出下一步安排。')
            page.get_by_role('button',name='运行智能体',exact=True).click()
            expect(page.locator('.agent-live-note')).to_contain_text('已接收',timeout=15000)
            page.screenshot(path=str(artifacts/'agent-chat-running.png'),full_page=True)
            complete(1)
            assert len(bodies)==3 and streams
            expect(page.locator('.agent-chat-document')).to_contain_text('当前进展')
            check('summon_selected_agent_actual_incremental_sse_workflow')
            page.screenshot(path=str(artifacts/'agent-chat-completed.png'),full_page=True)
            for fmt in ['DOCX','PDF']:
                with page.expect_download() as event:page.get_by_role('button',name=f'下载 {fmt}',exact=True).click()
                download=event.value;download.save_as(str(artifacts/f'agent-chat-export.{fmt.lower()}'))
                data=(artifacts/f'agent-chat-export.{fmt.lower()}').read_bytes();assert data.startswith(b'PK' if fmt=='DOCX' else b'%PDF')
            check('authenticated_docx_pdf_downloads')
            page.reload();expect(page.locator('.agent-chat')).to_be_visible();complete(1)
            page.get_by_role('textbox',name='输入内容',exact=True).fill('请进一步压缩文字，保留后续计划。')
            page.get_by_role('button',name='运行智能体',exact=True).click();complete(2)
            assert len(bodies)==6 and '上一轮终稿' in bodies[3]['messages'][1]['content']
            check('refresh_restore_and_second_turn_revision_context')
            slow=True
            page.get_by_role('textbox',name='输入内容',exact=True).fill('继续补充待核实事项。')
            page.get_by_role('button',name='运行智能体',exact=True).click()
            expect(page.get_by_role('button',name='停止生成',exact=True)).to_be_visible()
            page.get_by_role('button',name='停止生成',exact=True).click()
            expect(page.get_by_role('button',name='重试未完成步骤',exact=True)).to_be_visible(timeout=15000)
            slow=False
            page.get_by_role('button',name='重试未完成步骤',exact=True).click()
            page.locator('.desktop-sidebar').get_by_role('link',name='文件空间',exact=True).click()
            page.goto(conversation_url);expect(page.locator('.agent-chat')).to_be_visible();complete(3)
            check('explicit_stop_checkpoint_retry_and_leave_continues')
            for width in (390, 320):
                page.set_viewport_size({'width':width,'height':844})
                expect(page.locator('.composer-agent-badge')).to_be_visible()
                expect(page.locator('.agent-chat .composer-model-select')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                badge=page.locator('.composer-agent-badge').bounding_box()
                model=page.locator('.agent-chat .composer-model-select').bounding_box()
                # 响应式工具在宽度足够时可以同行排列。检查实际尺寸与可用性，
                # 避免将行数写死在测试里。
                assert (model['y'] >= badge['y'] + badge['height'] - 1 or
                        model['x'] >= badge['x'] + badge['width'] - 1), 'Agent and model controls overlap.'
                assert model['x'] >= 0 and model['x'] + model['width'] <= width
            page.screenshot(path=str(artifacts/'agent-chat-mobile.png'),full_page=True)
            page.get_by_role('button',name='收起侧栏',exact=True).count()  # 桌面端的折叠行为在下方单独检查。
            page.set_viewport_size({'width':1500,'height':1000})
            page.get_by_role('button',name='收起侧栏',exact=True).click()
            assert page.locator('.agent-chat').bounding_box()['width']>800
            page.get_by_role('button',name='展开侧栏',exact=True).click()
            check('mobile_layout_and_collapsed_sidebar')
            page.goto('http://127.0.0.1:15173/agents');page.set_viewport_size({'width':390,'height':844})
            page.get_by_role('button',name='查看文稿生成智能体',exact=True).click()
            page.screenshot(path=str(artifacts/'agent-detail-mobile.png'),full_page=True)
            example=checked(api.get('/agents/catalog'))['items'][0]['examples'][0]
            count=len(bodies)
            page.get_by_role('button',name=example,exact=True).click()
            expect(page.get_by_role('textbox',name='输入内容',exact=True)).to_have_value(example)
            assert len(bodies)==count and page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            check('example_summons_with_draft_without_auto_run')
            assert not errors,errors
            report.update(result='passed',page_errors=errors)
        except Exception:
            report['result']='failed'
            page.screenshot(path=str(artifacts/'agent-chat-browser-failure.png'),full_page=True)
            (artifacts/'agent-chat-browser-failure.html').write_text(page.content(),encoding='utf-8')
            raise
        finally:browser.close()
finally:
    if 'env' in globals():
        with Session(engine) as db,db.begin():
            for run in db.scalars(select(AgentRun).where(AgentRun.org_id.in_(env.org_ids),AgentRun.status.in_(['queued','running']))):run.cancel_requested=True
        for _ in range(100):
            with Session(engine) as db:
                pending=db.scalar(select(AgentJob.id).where(AgentJob.org_id.in_(env.org_ids),AgentJob.status.in_(['queued','running'])).limit(1))
            if not pending:break
            time.sleep(.2)
    api.close()
    try:next(fixture)
    except StopIteration:pass
    engine.dispose();server.shutdown();server.server_close()
    (artifacts/'agent-chat-browser-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=True))
