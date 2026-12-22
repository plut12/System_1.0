"""从技能目录进入会话，通过受控模型和真实事件流验证所选技能参与了回答。"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import sleep
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import environment

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
artifacts.mkdir(exist_ok=True)
report = {'mode': 'real_api_db_sse_controlled_provider_isolated_org', 'result': 'running', 'checks': []}
calls, release_first, disconnected = [], Event(), Event()


class Provider(BaseHTTPRequestHandler):
    # 关闭测试 HTTP 服务的默认访问输出，测试证据由显式记录与断言保留。
    def log_message(self, *_):
        pass

    # 解析本地测试请求并返回按场景控制的模型响应；不会请求真实远程模型。 场景：技能选择与上游指令。
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        calls.append(body)
        assert body['stream'] is True
        prompt = body['messages'][0]['content']
        question = body['messages'][-1]['content']
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()

        # 把受控增量编码并立即冲刷到测试连接，保证场景覆盖真实流分片。
        def send(text):
            frame = {'choices': [{'delta': {'content': text}}]}
            self.wfile.write(('data: ' + json.dumps(frame, ensure_ascii=False) + '\n\n').encode())
            self.wfile.flush()
        try:
            if '停止测试' in question:
                send('已按技能生成的部分内容。')
                for _ in range(120):
                    sleep(.1); send('继续补充工作内容。')
            else:
                if 'manuscript-plan' in prompt:
                    reply = '## 写作目标\n\n为项目阶段汇报安排结构。\n\n## 建议提纲\n\n1. 当前进展：仅采用已知事实。\n2. 后续安排：区分计划和承诺。\n\n## 待补充材料\n\n关键数据待核实。'
                elif 'manuscript-draft' in prompt:
                    reply = '## 项目阶段汇报\n\n目前已完成需求梳理，正在核对相关资料。\n\n下一阶段将明确任务与责任人，具体完成时间待核实。'
                elif 'manuscript-review' in prompt:
                    reply = '## 修订稿\n\n项目已完成需求梳理，后续任务与完成时间待核实。\n\n## 审校说明\n\n保留已有事实，删除缺少依据的进度承诺。'
                else:
                    reply = '这是普通问答，不加载额外的 Skill 指令。'
                send(reply[:15])
                if question == '规划项目汇报':
                    if not release_first.wait(15):
                        return
                else:
                    sleep(.25)
                for index in range(15, len(reply), 18):
                    send(reply[index:index + 18]); sleep(.06)
            self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            disconnected.set()


server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
Thread(target=server.serve_forever, daemon=True).start()
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Chat-skills-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', timeout=15, trust_env=False,
                   headers={'Origin': 'http://127.0.0.1:15173'})


# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status()
    return response.json()


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 等待生成按钮及流状态进入终态后再继续交互，避免下一步与旧请求竞争。
def finished(page):
    expect(page.get_by_role('button', name='停止生成', exact=True)).to_have_count(0, timeout=15000)
    page.wait_for_load_state('networkidle')


# 本脚本覆盖会话默认的跨轮恢复，须显式固定本条所选技能。
def pin_selected(page, name):
    tag = page.locator('.composer-skill-tag')
    expect(tag).to_contain_text(name)
    tag.get_by_role('button', name=f'技能设置 {name}', exact=True).click()
    page.get_by_role('button', name='设为会话默认', exact=True).click()
    expect(tag.get_by_role('button', name='取消会话默认技能')).to_be_enabled()


def select(page, name):
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='选择技能', exact=True).click()
    picker = page.get_by_role('dialog', name='选择技能', exact=True)
    expect(picker).to_be_visible()
    picker.get_by_role('textbox', name='搜索对话技能').fill(name)
    picker.get_by_role('option').filter(has_text=name).click()
    pin_selected(page, name)


try:
    env = next(fixture)
    admin, member = env.accounts['one_admin'], env.accounts['one_member']
    token = checked(api.post('/auth/login', json={'username': admin.username, 'password': password, 'org_slug': admin.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + token['access_token']
    checked(api.post('/model-configs', json={'name': '对话技能测试模型', 'model_type': 'chat', 'provider': 'api',
        'base_url': f'http://127.0.0.1:{server.server_port}/v1', 'model_name': 'skill-test', 'max_tokens': 2048, 'is_default': True}))
    token = checked(api.post('/auth/login', json={'username': member.username, 'password': password, 'org_slug': member.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + token['access_token']
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
        errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 只为当前用例补充测试组织标识，不允许影响真实组织请求。
        def org(route):
            body = route.request.post_data_json; body['org_slug'] = member.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', org)
        try:
            page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(member.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            expect(page.locator('.desktop-sidebar')).to_be_visible(timeout=30000)
            page.goto('http://127.0.0.1:15173/agents?tab=skills'); page.wait_for_load_state('networkidle')
            page.get_by_role('button', name='查看文稿提纲规划技能', exact=True).click()
            page.get_by_role('button', name='在对话中使用', exact=True).click()
            pin_selected(page, '文稿提纲规划')
            expect(page.locator('.agent-chat')).to_have_count(0)
            assert not calls, 'selecting a skill must not start inference'
            check('catalog_use_and_pin_stages_default_without_auto_execution')

            page.get_by_role('textbox', name='输入内容').fill('规划项目汇报')
            page.get_by_role('button', name='运行技能', exact=True).click()
            expect(page.locator('.assistant-markdown').last).to_contain_text('写作目标', timeout=15000)
            expect(page.locator('.streaming-indicator')).to_be_visible()
            expect(page.locator('.answer-skill')).to_contain_text('文稿提纲规划')
            expect(page.get_by_role('button', name='取消会话默认技能', exact=True)).to_be_disabled()
            assert '只规划提纲' in calls[-1]['messages'][0]['content']
            page.screenshot(path=str(artifacts / 'skill-chat-streaming.png'), full_page=True)
            release_first.set()
            finished(page)
            check('real_sse_partial_skill_result_and_actual_provider_instructions')
            conversation = page.url.rsplit('/', 1)[1]
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.composer-skill-tag')).to_contain_text('文稿提纲规划')
            expect(page.locator('.answer-skill')).to_contain_text('v1')
            expect(page.locator('.assistant-markdown')).to_contain_text('建议提纲')
            check('selected_skill_version_and_answer_restore_after_refresh')

            select(page, '文稿正文起草')
            page.get_by_role('textbox', name='输入内容').fill('按照上一轮提纲起草汇报')
            page.get_by_role('button', name='运行技能', exact=True).click()
            finished(page)
            assert '不只给写作建议' in calls[-1]['messages'][0]['content']
            assert any('建议提纲' in item['content'] for item in calls[-1]['messages'][1:-1])
            expect(page.locator('.assistant-markdown').last).to_contain_text('项目阶段汇报')
            check('switch_to_drafting_with_previous_plan_context')

            select(page, '文稿审校修订')
            page.get_by_role('textbox', name='输入内容').fill('审校上一轮草稿')
            page.get_by_role('button', name='运行技能', exact=True).click()
            finished(page)
            assert '完整修订稿' in calls[-1]['messages'][0]['content']
            expect(page.locator('.assistant-markdown').last).to_contain_text('审校说明')
            page.screenshot(path=str(artifacts / 'skill-chat-completed.png'), full_page=True)
            check('switch_to_reviewing_and_preserve_each_run_skill')

            page.get_by_role('button', name='取消会话默认技能', exact=True).click()
            expect(page.locator('.composer-skill-tag')).to_have_count(0)
            page.reload(); page.wait_for_load_state('networkidle')
            expect(page.locator('.composer-skill-tag')).to_have_count(0)
            page.get_by_role('textbox', name='输入内容').fill('普通问题')
            page.get_by_role('button', name='发送消息', exact=True).click()
            finished(page)
            assert not any('用户已明确选择以下 Skill' in item['content'] for item in calls[-1]['messages'])
            expect(page.locator('.assistant-message').last.locator('.answer-skill')).to_have_count(0)
            check('removal_persists_and_normal_chat_has_no_skill_system_prompt')

            select(page, '文稿提纲规划')
            disconnected.clear()
            page.get_by_role('textbox', name='输入内容').fill('停止测试')
            page.get_by_role('button', name='运行技能', exact=True).click()
            expect(page.locator('.assistant-markdown').last).to_contain_text('部分内容')
            page.get_by_role('button', name='停止生成', exact=True).click()
            finished(page)
            assert disconnected.wait(3)
            row = checked(api.get(f'/conversations/{conversation}/messages'))['items'][-1]
            assert row['status'] == 'cancelled' and '部分内容' in row['content'] and row['run']['skill']['key'] == 'manuscript-plan'
            assert '_skill_snapshot' not in json.dumps(row)
            check('stop_closes_upstream_and_preserves_skill_and_partial_output')

            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844})
                expect(page.locator('.composer-skill-tag')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.get_by_role('button', name='添加资料', exact=True).click()
                page.get_by_role('menuitem', name='选择技能', exact=True).click()
                expect(page.get_by_role('dialog', name='选择技能', exact=True)).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.keyboard.press('Escape')
                expect(page.get_by_role('dialog', name='选择技能', exact=True)).to_have_count(0)
            page.screenshot(path=str(artifacts / 'skill-chat-mobile.png'), full_page=True)
            check('mobile_skill_chip_selector_and_toolbar_fit_320px')
            assert not errors, errors
            check('no_javascript_errors')
            report['result'] = 'passed'
        except Exception:
            report['result'] = 'failed'
            page.screenshot(path=str(artifacts / 'skill-chat-failure.png'), full_page=True)
            raise
        finally:
            release_first.set()
            browser.close()
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    server.shutdown(); server.server_close()
    (artifacts / 'skill-chat-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
