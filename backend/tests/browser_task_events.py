"""规划事件展示验收：真实 Vue、受控 API，无数据库和外部模型调用。"""
import copy
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

expect.set_options(timeout=15000)
OUTPUT = Path(__file__).resolve().parents[2] / 'artifacts' / 'task-event-display'
OUTPUT.mkdir(parents=True, exist_ok=True)
BASE = os.environ.get('TASK_EVENTS_WEB_URL', 'http://127.0.0.1:15174')
NOW = '2026-10-27T03:00:00Z'
model = {'id': 'event-model', 'name': '验收模型', 'model_name': 'controlled', 'provider': 'api', 'is_available': True, 'is_default': True}
chat = {'id': 'event-chat', 'title': '规划状态事件验收', 'chat_mode': 'plan', 'agent_key': None,
        'model_config_id': model['id'], 'selected_model': model, 'knowledge_base_ids': [], 'created_at': NOW, 'updated_at': NOW}
file = {'id': 'event-file', 'name': 'RAG调研规划-修订稿.md', 'status': 'ready', 'size_bytes': 1024}
summary = '根据检索资料起草规划，并保存为可追溯的 Markdown 文档。'
prompt = '正在根据目标、计划和已执行结果选择下一步'
task = {'id': 'event-run', 'conversation_id': chat['id'], 'status': 'completed', 'stage': 'completed',
        'revision': 4, 'rounds': 7, 'round_limit': 32, 'event_sequence': 15, 'model_name': model['name'],
        'can_retry': False, 'retry_mode': None, 'last_error_code': None, 'last_error_message': None,
        'state': {'tasks': [{'id': 't1', 'title': '形成并核对规划文档', 'acceptance': '有实际文件且通过检查', 'status': 'completed'}],
                  'plan_version': 1, 'approved_version': 1, 'reviewed': True, 'artifacts': [file], 'final': '已形成规划文件。'},
        'actions': [
            {'id': 'save', 'position': 2, 'kind': 'tool', 'name': 'save_markdown', 'summary': summary, 'status': 'completed', 'arguments': {}, 'result': {'file': file}},
            {'id': 'review', 'position': 4, 'kind': 'delegate', 'name': 'reviewer', 'summary': '委派独立审阅规划', 'status': 'completed', 'arguments': {}, 'result': {'content': '已核对规划。'}},
            {'id': 'check', 'position': 7, 'kind': 'reflect', 'name': 'reflect', 'summary': '最终检查', 'status': 'completed', 'arguments': {}, 'result': {'passed': True}},
        ],
        'events': [
            {'sequence': 1, 'type': 'status', 'message': '已接收任务，准备规划'},
            {'sequence': 2, 'type': 'status', 'message': prompt},
            {'sequence': 3, 'type': 'tool', 'stage': 'permission', 'message': summary},
            {'sequence': 4, 'type': 'user_response', 'decision': 'allow_run', 'message': '已收到补充或确认，继续任务'},
            {'sequence': 5, 'type': 'action_started', 'action_id': 'save', 'name': 'save_markdown', 'message': summary},
            {'sequence': 6, 'type': 'action_finished', 'action_id': 'save', 'name': 'save_markdown', 'status': 'completed'},
            {'sequence': 7, 'type': 'status', 'stage': 'deciding', 'message': prompt},
            {'sequence': 8, 'type': 'delegate', 'message': '委派独立审阅规划'},
            {'sequence': 9, 'type': 'action_started', 'action_id': 'review', 'name': 'reviewer', 'message': '委派独立审阅规划'},
            {'sequence': 10, 'type': 'action_finished', 'action_id': 'review', 'name': 'reviewer', 'status': 'completed'},
            {'sequence': 11, 'type': 'status', 'message': prompt},
            {'sequence': 12, 'type': 'reflect', 'message': '最终检查'},
            {'sequence': 13, 'type': 'action_started', 'action_id': 'check', 'name': 'reflect', 'message': '最终检查'},
            {'sequence': 14, 'type': 'action_finished', 'action_id': 'check', 'name': 'reflect', 'status': 'completed'},
            {'sequence': 15, 'type': 'completed', 'message': '已交付检查过的正文'},
        ]}
original = copy.deepcopy(task)
errors, unexpected, mutations, external, checks = [], [], [], [], []
polls = 0


# 按轮询进度返回任务事件，模拟时间线逐步更新。
def handle(route):
    global polls
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    method = route.request.method
    if method != 'GET' and path != '/auth/refresh':
        mutations.append(f'{method} {path}')
        return route.fulfill(status=405, json={})
    if path == '/auth/refresh':
        result = {'access_token': 'event-fixture-token'}
    elif path == '/auth/me':
        result = {'id': 'event-user', 'membership_id': 'event-member', 'username': 'fixture', 'display_name': '验收用户',
                  'authz_version': 1, 'org': {'id': 'event-org', 'name': '验收项目'}, 'is_system_admin': False,
                  'permissions': ['chat:use', 'agents:use', 'files:read', 'files:write']}
    elif path == '/conversations/options':
        result = {'models': [model], 'skills': [], 'knowledge': {'available': False, 'items': []}, 'max_attachments': 10,
                  'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations':
        result = {'items': [chat], 'total': 1, 'page': 1, 'page_size': 50}
    elif path == '/capability-library':
        result = {'items': []}
    elif path == f'/conversations/{chat["id"]}':
        result = chat
    elif path == f'/conversations/{chat["id"]}/messages':
        status = {'completed': 'complete', 'failed': 'failed', 'cancelled': 'cancelled'}.get(task['status'], 'streaming')
        result = {'items': [
            {'id': 'event-question', 'role': 'user', 'status': 'complete', 'content': '请制定调研规划', 'attachments': [], 'created_at': NOW},
            {'id': task['id'], 'role': 'assistant', 'status': status, 'content': task['state']['final'], 'attachments': [],
             'reply_to_id': 'event-question', 'created_at': NOW, 'run': {'task_run_id': task['id']}}], 'total': 2, 'page': 1, 'page_size': 100}
    elif path == f'/task-runs/{task["id"]}':
        polls += 1
        result = task
    elif path == f'/files/{file["id"]}/preview':
        result = {'id': file['id'], 'content': '# RAG 调研规划\n\n这是受控文件预览。'}
    else:
        unexpected.append(f'{method} {path}')
        return route.fulfill(status=404, json={})
    route.fulfill(status=200, json=result)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page.on('pageerror', lambda error: errors.append(str(error)))

    # 记录访问测试站点以外的请求，以便检查页面的资源访问范围。
    def local_only(route):
        if urlsplit(route.request.url).netloc != urlsplit(BASE).netloc:
            external.append(route.request.url)
            route.abort()
        else:
            route.continue_()

    page.route('**/*', local_only)
    page.route('**/api/v1/**', handle)

    # 定位任务运行时间线，并在折叠时将其展开。
    def open_trace():
        timeline = page.locator('.task-run .execution-timeline')
        if timeline.locator('.execution-toggle').get_attribute('aria-expanded') == 'false':
            timeline.locator('.execution-toggle').click()
        trace = page.locator('.task-trace')
        trace.locator(':scope > summary').click()
        return trace

    try:
        page.goto(BASE + '/chat/' + chat['id'])
        page.wait_for_load_state('networkidle')
        trace = open_trace()
        main = trace.get_by_role('list', name='任务状态事件', exact=True)
        expect(main.locator(':scope > li')).to_have_count(12)
        expect(main.locator('[data-sequence="3"]')).to_contain_text('已选择')
        expect(main.locator('[data-sequence="3"]')).to_contain_text('等待许可')
        expect(main.locator('[data-sequence="4"]')).to_contain_text('本任务允许使用保存 Markdown')
        expect(main.locator('[data-sequence="5"]')).to_contain_text('开始执行')
        expect(main.locator('[data-sequence="5"]')).not_to_contain_text(summary)
        expect(main.locator('[data-sequence="6"]')).to_contain_text('执行完成')
        expect(main.locator('[data-sequence="6"]')).to_contain_text(file['name'])
        expect(main.locator('[data-sequence="14"]')).to_contain_text('检查通过')
        assert prompt not in main.inner_text()
        decisions = trace.locator('.task-decision-trace')
        expect(decisions).not_to_have_attribute('open', '')
        decisions.locator('summary').click()
        expect(decisions.get_by_role('list').locator(':scope > li')).to_have_count(3)
        checks.append('历史重复摘要区分阶段、无正文完成事件恢复、决策提示默认折叠且可展开')
        decisions.locator('summary').click()
        main.locator('[data-sequence="3"]').scroll_into_view_if_needed()
        page.screenshot(path=str(OUTPUT / 'desktop.png'), full_page=True)

        page.reload()
        page.wait_for_load_state('networkidle')
        trace = open_trace()
        expect(trace.locator('.task-decision-trace')).not_to_have_attribute('open', '')
        checks.append('刷新后仍从原事件恢复并默认折叠决策明细')

        page.get_by_role('button', name='关闭文档预览', exact=True).click()
        for width, height in [(390, 844), (320, 740)]:
            page.set_viewport_size({'width': width, 'height': height})
            page.locator('.task-trace [data-sequence="6"]').scroll_into_view_if_needed()
            expect(trace.locator('[data-sequence="6"]')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert trace.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
        page.screenshot(path=str(OUTPUT / 'mobile.png'), full_page=True)
        checks.append('390px与320px事件标签、长文件名和明细均无横向溢出')

        page.set_viewport_size({'width': 1440, 'height': 1000})
        task['status'] = 'running'
        task['event_sequence'] += 1
        page.reload()
        page.wait_for_load_state('networkidle')
        trace = open_trace()
        trace.locator('.task-decision-trace > summary').click()
        before = polls
        page.wait_for_timeout(1800)
        assert polls > before
        expect(trace).to_have_attribute('open', '')
        expect(trace.locator('.task-decision-trace')).to_have_attribute('open', '')
        checks.append('状态轮询保留用户展开事件和决策明细的选择')

        task.update(status='failed', last_error_message='受控失败', event_sequence=19)
        task['events'] += [
            {'sequence': 16, 'type': 'user_response', 'decision': 'deny', 'message': '已收到补充或确认，继续任务'},
            {'sequence': 17, 'type': 'action_finished', 'action_id': 'save', 'name': 'save_markdown', 'status': 'failed'},
            {'sequence': 18, 'type': 'future_event', 'message': '<img src=x onerror="window.eventXss=true">'},
            {'sequence': 19, 'type': 'failed', 'message': '受控失败'},
        ]
        page.reload()
        page.wait_for_load_state('networkidle')
        trace = open_trace()
        expect(trace.locator('[data-sequence="16"]')).to_contain_text('已拒绝')
        expect(trace.locator('[data-sequence="17"]')).to_contain_text('执行失败')
        expect(trace.locator('[data-sequence="17"]')).not_to_contain_text(file['name'])
        expect(trace.locator('[data-sequence="19"]')).to_contain_text('任务失败')
        expect(trace.locator('[data-sequence="18"] img')).to_have_count(0)
        assert page.evaluate('window.eventXss !== true')
        checks.append('拒绝、失败及重试后的历史状态不会被误标成功，事件正文按纯文本安全渲染')
        assert not errors and not unexpected and not mutations and not external
        report = {'result': 'passed', 'mode': 'real_vue_controlled_api_no_database_or_models', 'checks': checks,
                  'browser_errors': errors, 'unexpected_requests': unexpected, 'mutation_requests': mutations, 'external_requests': external}
    except Exception as error:
        report = {'result': 'failed', 'error': str(error), 'checks': checks, 'browser_errors': errors, 'unexpected_requests': unexpected}
        page.screenshot(path=str(OUTPUT / 'failure.png'), full_page=True)
        raise
    finally:
        (OUTPUT / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
