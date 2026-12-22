# 用受控事件流和任务响应验证工作台如何展示正在执行的步骤，以及等待用户确认时的状态。
"""真实 Vue + 可控 SSE/任务边界验收；不访问业务数据、外部模型或 WorkBuddy 用户记录。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

expect.set_options(timeout=15000)
ROOT = Path(__file__).resolve().parents[2] / 'artifacts' / 'workbuddy-interaction'
ROOT.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'mode': 'real_vue_controlled_api_sse_no_database', 'checks': []}
now = '2026-10-23T04:00:00Z'
model = {'id': 'execution-model', 'name': '项目问答模型', 'model_name': 'controlled', 'provider': 'api', 'is_default': True, 'is_available': True}
chats = [{'id': key, 'title': title, 'model_config_id': model['id'], 'selected_model': model, 'chat_mode': mode,
          'agent_key': agent, 'created_at': now, 'updated_at': now} for key, title, mode, agent in [
              ('execution-ask', '项目问答交互', 'ask', None), ('execution-fail', '失败恢复', 'ask', None),
              ('execution-task', '项目资料调研', 'plan', None), ('execution-agent', '项目汇报文稿', 'ask', 'manuscript')]]
file = {'id': 'execution-file', 'name': '海工项目调研.md', 'size_bytes': 2408, 'status': 'ready'}
user = {'id': 'task-user', 'role': 'user', 'content': '整理项目资料并生成报告', 'status': 'complete', 'attachments': [], 'created_at': now}
messages = {chat['id']: [] for chat in chats}
messages['execution-task'] = [user, {'id': 'task-1', 'role': 'assistant', 'content': '', 'status': 'streaming',
    'reply_to_id': user['id'], 'created_at': now, 'attachments': [], 'run': {'task_run_id': 'task-1', 'model_name': model['name']}}]
task = {'id': 'task-1', 'conversation_id': 'execution-task', 'status': 'running', 'stage': 'executing', 'revision': 1,
        'event_sequence': 3, 'rounds': 3, 'round_limit': 32, 'model_name': model['name'], 'can_retry': False, 'retry_mode': None,
        'last_error_code': None, 'last_error_message': None,
        'state': {'tasks': [{'id': 'collect', 'title': '核对资料与形成交付', 'acceptance': '保留实际证据与可读取文件', 'status': 'running'}],
                  'plan_version': 1, 'approved_version': 1, 'reviewed': False, 'artifacts': [file]},
        'actions': [
            {'id': 'read-stable', 'position': 1, 'kind': 'tool', 'name': 'read_file', 'status': 'completed', 'summary': '核对项目原始资料',
             'arguments': {'file_id': 'project-reference'}, 'result': {'content': '已核对资料。<script>window.executionXss=true</script> ![外部图](https://execution.invalid/probe)'}},
            {'id': 'save-stable', 'position': 2, 'kind': 'tool', 'name': 'save_markdown', 'status': 'completed', 'summary': '保存可追溯的调研结果',
             'arguments': {'title': '海工项目调研'}, 'result': {'file': file}},
            {'id': 'review-stable', 'position': 3, 'kind': 'tool', 'name': 'reflect', 'status': 'running', 'summary': '正在检查交付内容',
             'arguments': {'candidate': '报告正文'}, 'result': {}}],
        'events': [{'sequence': 1, 'type': 'status', 'message': '计划已确认，开始执行'}]}
agent = {'run_id': 'manuscript-1', 'conversation_id': 'execution-agent', 'agent_key': 'manuscript', 'agent_name': '文稿生成',
         'title': '海工项目汇报', 'model_name': model['name'], 'model_config_id': model['id'], 'status': 'completed',
         'stage': 'completed', 'stage_label': '已完成', 'created_at': now, 'started_at': now, 'finished_at': now,
         'event_sequence': 10, 'error_message': None, 'error_code': None,
         'document_markdown': '# 海工项目汇报\n\n已形成可交付文稿。', 'review': [],
         'steps': [{'name': key, 'label': label, 'status': 'completed', 'details': {'message': label + '完成'}} for key, label in
                   [('outline', '规划提纲'), ('draft', '起草文稿'), ('review', '审校文稿'), ('export', '导出文稿')]],
         'artifacts': [{'file_id': 'docx-file', 'format': 'docx', 'name': '海工项目汇报.docx', 'size_bytes': 3456, 'sha256': '', 'available': True}]}
calls, errors, unexpected, external = [], [], [], []
hold_cancel = False
held_cancel = []
first_text = '第一段回答已到达。\n\n'
second_text = '## 下一步安排\n\n| 阶段 | 工作 |\n|---|---|\n| 资料核对 | 确认来源 |\n'
memory = {'summary_version': None, 'summary_status': 'ready', 'memory_ids': [], 'history_truncated': False,
          'degradation': None, 'input_estimate': 250, 'input_budget': 10000, 'estimation_method': 'utf8'}


# 把交互执行场景中通过的检查项记入报告。
def check(name):
    report['checks'].append(name)


# 更新模拟回答的正文、终态与运行指标，使轮询能观察到完成结果。
def terminal_answer(row, status='complete'):
    row.update(status=status, content=first_text + second_text)
    row['run'].update(latency_ms=1200, first_content_ms=120, memory=memory)
    if status == 'failed':
        row['run']['error_message'] = '受控模型暂时不可用，已保留部分回答。'
    return row


# 为流式回答、执行状态及会话读取提供场景对应的响应。
def handle(route):
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    method = route.request.method
    if path == '/auth/refresh': result = {'access_token': 'execution-fixture'}
    elif path == '/auth/me':
        result = {'id': 'execution-user', 'membership_id': 'execution-member', 'username': 'fixture', 'display_name': '项目成员',
                  'org': {'id': 'execution-org', 'name': '海工项目组'}, 'is_system_admin': False,
                  'permissions': ['chat:use', 'agents:use', 'files:read', 'files:write', 'memory:use', 'memory:manage_self']}
    elif path == '/conversations/options':
        result = {'models': [model], 'skills': [], 'knowledge': {'available': False}, 'max_attachments': 10,
                  'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations': result = {'items': chats, 'total': len(chats), 'page': 1, 'page_size': 50}
    elif path == '/capability-library': result = {'items': []}
    elif path.startswith('/task-runs/'):
        calls.append({'path': path, 'method': method})
        if path.endswith('/cancel'):
            task.update(status='cancelled', event_sequence=task['event_sequence'] + 1)
        elif path.endswith('/retry'):
            task.update(status='running', event_sequence=task['event_sequence'] + 1, revision=task['revision'] + 1, can_retry=False)
            task['actions'][-1]['status'] = 'running'
        elif path.endswith('/respond'):
            assert route.request.post_data_json['revision'] == task['revision']
            task.update(status='running', event_sequence=task['event_sequence'] + 1, revision=task['revision'] + 1)
        result = task
    elif path.startswith('/files/'):
        if path.endswith('/download'):
            calls.append({'path': path, 'method': method})
            return route.fulfill(status=200, content_type='application/octet-stream', body=b'controlled-file')
        result = {'id': path.split('/')[2], 'content': '# 海工项目调研\n\n这是实际文件预览内容。\n\n来源与数据范围已明确。'}
    elif path == '/agents/catalog': result = {'items': [{'key': 'manuscript', 'name': '文稿生成', 'subtitle': '', 'description': '', 'version': '2', 'version_id': 'v', 'category': '', 'icon': 'file', 'tags': [], 'abilities': [], 'examples': [], 'steps': []}]}
    elif path == '/agents/manuscript/options':
        result = {'agent_key': 'manuscript', 'agent_name': '文稿生成', 'agent_enabled': True, 'agent_version_id': 'v',
                  'version': 2, 'models': [model], 'kinds': [], 'worker_online': True, 'export_ready': True, 'can_create': True}
    elif path == '/agents/runs': result = {'items': [agent], 'total': 1}
    elif path.startswith('/conversations/'):
        identifier = path.split('/')[2]
        chat = next(item for item in chats if item['id'] == identifier)
        if path.endswith('/messages'): result = {'items': messages[identifier], 'total': len(messages[identifier]), 'page': 1, 'page_size': 100}
        elif path.endswith('/memory'): result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        elif path.endswith('/cancel'):
            calls.append({'path': path, 'method': method})
            row = next(item for item in messages[identifier] if item['id'] == path.split('/')[-2])
            row.update(status='cancelled', content=first_text)
            result = {'status': 'cancelled'}
            if hold_cancel:
                held_cancel.append(route)
                return
        elif path.endswith('/runs') and method == 'POST':
            body = route.request.post_data_json
            calls.append({'path': path, 'method': method, 'body': body})
            question = next((item for item in messages[identifier] if item['id'] == body.get('user_message_id')), None)
            if question is None:
                question = {**user, 'id': f'user-{identifier}-{len(messages[identifier])}', 'content': body['content']}
                messages[identifier].append(question)
            row = {'id': f'answer-{identifier}-{len(messages[identifier])}', 'role': 'assistant', 'reply_to_id': question['id'],
                   'status': 'streaming', 'content': '', 'attachments': [], 'created_at': now, 'run': {'model_name': model['name']}}
            messages[identifier].append(row)
            final = terminal_answer(json.loads(json.dumps(row)), 'failed' if identifier == 'execution-fail' else 'complete')
            events = [
                {'type': 'started', 'run_id': row['id'], 'user_message': question, 'model_name': model['name'], 'timeout_seconds': 300},
                {'type': 'status', 'phase': 'retrieval', 'message': '正在检索所选知识库'},
                {'type': 'status', 'phase': 'retrieval', 'message': '知识库检索已完成', 'rag': {'evidence_count': 0, 'state': 'empty', 'retrieval_id': 'r', 'knowledge_base_ids': [], 'candidates': [], 'citations': []}},
                {'type': 'status', 'phase': 'memory', 'message': '上下文已准备', 'memory': memory},
                {'type': 'delta', 'text': first_text, 'first_content_ms': 120},
                {'type': 'delta', 'text': second_text, 'first_content_ms': 120},
                {'type': 'failed' if identifier == 'execution-fail' else 'completed', 'message': final}]
            return route.fulfill(status=200, content_type='text/event-stream', body=''.join('data: ' + json.dumps(event, ensure_ascii=False) + '\n\n' for event in events))
        else: result = chat
    else:
        unexpected.append(f'{method} {path}')
        return route.fulfill(status=404, json={})
    route.fulfill(status=200, json=result)


# 断言页面内容宽度不超过视口，检查窄屏布局是否溢出。
def fits(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'horizontal overflow'
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 2'), 'outer page overflow'


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.route('**/api/v1/**', handle)
    page.route('https://execution.invalid/**', lambda route: (external.append(route.request.url), route.abort()))
    # 首段和终态受测试门闩控制，确保观察到真实读取器的中间状态。
    page.add_init_script('''(() => {
      const original = fetch.bind(window);
      window.fetch = async (url, options) => {
        const response = await original(url, options);
        if (!String(url).endsWith('/runs') || options?.method !== 'POST') return response;
        const frames = (await response.text()).split('\\n\\n').filter(Boolean);
        let closed = false;
        return new Response(new ReadableStream({
          start(controller) {
            const push = index => { if (!closed) controller.enqueue(new TextEncoder().encode(frames[index] + '\\n\\n')); };
            window.__executionPush = index => { push(index); if (index === 6 && !closed) { closed = true; controller.close(); } };
            options.signal.addEventListener('abort', () => { if (!closed) { closed = true; controller.error(new DOMException('Stopped', 'AbortError')); } });
            push(0); push(1);
          }, cancel() { closed = true; }
        }), {headers: {'Content-Type': 'text/event-stream'}});
      };
    })();''')
    try:
        page.goto('http://127.0.0.1:15173/chat/execution-ask')
        page.wait_for_load_state('networkidle')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('请整理项目资料')
        page.locator('.composer-submit').click()
        trace = page.locator('.execution-timeline').last
        expect(trace.locator('.execution-current')).to_have_text('正在检索所选知识库')
        expect(trace.locator('.execution-toggle')).to_have_attribute('aria-expanded', 'true')
        check('server_retrieval_state_visible_before_any_answer')
        trace.locator('.execution-toggle').click()
        page.evaluate('[2,3,4].forEach(i => window.__executionPush(i))')
        expect(page.locator('.assistant-markdown')).to_contain_text(first_text.strip())
        expect(page.locator('.answer-waiting')).to_have_count(0)
        expect(trace.locator('.execution-current')).to_have_text('正在输出回答')
        expect(trace.locator('.execution-toggle')).to_have_attribute('aria-expanded', 'false')
        check('first_delta_visible_immediately_waiting_removed_manual_collapse_survives_updates')
        trace.locator('.execution-toggle').focus(); page.keyboard.press('Enter')
        expect(trace.locator('.execution-toggle')).to_have_attribute('aria-expanded', 'true')
        expect(trace.locator('.step-completed')).to_have_count(3)
        assert trace.locator('.execution-spin').first.evaluate('el => getComputedStyle(el).animationName') == 'none'
        check('keyboard_expansion_real_context_steps_and_reduced_motion')
        hold_cancel = True
        trace.locator('.execution-stop').click()
        expect(trace.locator('.execution-stop')).to_be_disabled()
        expect(page.locator('.composer-stop')).to_be_disabled()
        assert len(held_cancel) == 1
        held_cancel.pop().fulfill(status=200, json={'status': 'cancelled'}); hold_cancel = False
        expect(page.locator('.answer-stopped')).to_contain_text('已保留部分回答')
        expect(trace.locator('.execution-spin')).to_have_count(0)
        expect(page.locator('.assistant-markdown')).to_contain_text(first_text.strip())
        check('stop_is_acknowledged_once_keeps_partial_answer_and_removes_running_indicators')
        page.get_by_role('button', name='重新生成', exact=True).click()
        expect(page.locator('.user-message')).to_have_count(1)
        expect(page.locator('.execution-timeline')).to_have_count(2)
        last_request = next(call for call in reversed(calls) if call['path'].endswith('/runs'))
        assert last_request['body'].get('user_message_id') == messages['execution-ask'][0]['id']
        page.evaluate('[2,3,4,5].forEach(i => window.__executionPush(i))')
        terminal_answer(messages['execution-ask'][-1]); page.evaluate('window.__executionPush(6)')
        expect(page.locator('.execution-timeline').last.locator('.execution-current')).to_have_text('回答已完成')
        expect(page.locator('.execution-timeline').last.locator('.execution-toggle')).to_have_attribute('aria-expanded', 'false')
        check('regeneration_reuses_question_and_untouched_completed_process_auto_collapses')

        page.goto('http://127.0.0.1:15173/chat/execution-fail'); page.wait_for_load_state('networkidle')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('失败测试'); page.locator('.composer-submit').click()
        expect(page.locator('.execution-current')).to_have_text('正在检索所选知识库')
        page.evaluate('[2,3,4,5].forEach(i => window.__executionPush(i))')
        terminal_answer(messages['execution-fail'][-1], 'failed'); page.evaluate('window.__executionPush(6)')
        expect(page.locator('.answer-error')).to_contain_text('已保留部分回答')
        expect(page.get_by_role('button', name='重新生成', exact=True)).to_be_enabled()
        expect(page.locator('.execution-timeline .execution-spin')).to_have_count(0)
        check('failed_stream_preserves_partial_body_and_exposes_retry')

        page.goto('http://127.0.0.1:15173/chat/execution-task'); page.wait_for_load_state('networkidle')
        trace = page.locator('.task-run .execution-timeline')
        expect(trace.locator('.execution-step')).to_have_count(3)
        expect(trace.locator('.execution-current')).to_have_text('独立反思检查')
        trace.locator('.execution-detail').first.locator('summary').click()
        expect(trace.locator('pre').first).to_contain_text('project-reference')
        assert page.evaluate('window.executionXss !== true'); assert not external
        check('real_tool_inputs_results_and_stable_action_cards_render_safely')
        trace.locator('.execution-detail').first.locator('summary').click()
        trace.locator('.artifact-card-open').click()
        expect(page.locator('.document-preview')).to_contain_text('这是实际文件预览内容')
        page.locator('.task-artifacts .artifact-card-open').click()
        expect(page.get_by_role('tab')).to_have_count(1)
        expect(page.locator('.artifact-card.is-active')).to_have_count(2)
        page.locator('.message-list').evaluate('el => { el.scrollTop = 0 }')
        page.screenshot(path=str(ROOT / 'desktop-execution.png'), full_page=True)
        check('step_and_delivery_artifacts_share_one_preview_tab_and_selected_state')
        page.get_by_role('button', name='关闭文档预览', exact=True).click()
        trace.locator('.execution-toggle').click()
        task['event_sequence'] += 1
        page.wait_for_timeout(1700)
        expect(trace.locator('.execution-toggle')).to_have_attribute('aria-expanded', 'false')
        check('task_poll_preserves_manual_collapse')
        page.get_by_role('button', name='停止任务', exact=True).click()
        expect(page.locator('.task-status')).to_have_text('已停止')
        expect(trace.locator('.execution-spin')).to_have_count(0)
        task.update(status='failed', can_retry=True, retry_mode='retry', revision=2, event_sequence=5, last_error_message='受控失败')
        task['actions'][-1]['status'] = 'failed'
        page.reload(); page.wait_for_load_state('networkidle')
        page.get_by_role('button', name='从检查点重试', exact=True).click()
        expect(page.locator('.task-status')).to_have_text('正在执行')
        expect(trace.locator('.step-completed')).to_have_count(2)
        expect(trace.locator('.step-running')).to_have_count(1)
        check('task_stop_and_checkpoint_retry_keep_completed_actions')

        task.update(status='waiting_tool', revision=3, event_sequence=6)
        task['state']['pending'] = {'name': 'web_search', 'summary': '需要检索公开资料', 'arguments': {'query': '项目资料'}}
        task['actions'][-1]['status'] = 'pending'
        page.reload(); page.wait_for_load_state('networkidle')
        expect(page.get_by_role('group', name='工具调用许可')).to_be_visible()
        page.get_by_role('button', name='拒绝', exact=True).click()
        expect(page.locator('.task-status')).to_have_text('正在执行')
        assert any(call['path'].endswith('/respond') for call in calls)
        check('tool_permission_form_uses_existing_revision_checked_endpoint')

        task.update(status='waiting_input', revision=5, event_sequence=8)
        task['state']['pending'] = {'summary': '请确认调研范围', 'questions': [{'id': 'scope', 'text': '选择调研范围', 'options': ['仅本项目', '包含公开资料'], 'multiple': False}]}
        page.reload(); page.wait_for_load_state('networkidle')
        page.get_by_label('仅本项目', exact=True).check()
        page.locator('.task-note textarea').fill('保留这条补充说明')
        task['event_sequence'] += 1; page.wait_for_timeout(1700)
        expect(page.locator('.task-note textarea')).to_have_value('保留这条补充说明')
        for width, height in [(390, 844), (320, 740)]:
            page.set_viewport_size({'width': width, 'height': height}); fits(page)
            expect(page.get_by_role('button', name='提交补充并继续', exact=True)).to_be_enabled()
        page.screenshot(path=str(ROOT / 'mobile-execution.png'), full_page=True)
        page.get_by_role('button', name='提交补充并继续', exact=True).click()
        expect(page.locator('.task-status')).to_have_text('正在执行')
        check('waiting_input_retains_form_across_polls_and_fits_390_and_320_pixels')
        page.set_viewport_size({'width': 1440, 'height': 1000})

        page.goto('http://127.0.0.1:15173/chat/execution-agent'); page.wait_for_load_state('networkidle')
        trace = page.locator('.agent-chat-turn .execution-timeline')
        expect(trace.locator('.execution-toggle')).to_have_attribute('aria-expanded', 'false')
        trace.locator('.execution-toggle').click()
        expect(trace.locator('.step-completed')).to_have_count(4)
        with page.expect_download():
            page.get_by_role('button', name='下载文件 海工项目汇报.docx', exact=True).click()
        check('manuscript_agent_shares_execution_cards_and_authenticated_artifact_download')
        assert not errors, errors
        assert not unexpected, unexpected
        assert not external, external
        report.update(result='passed', browser_errors=errors, unexpected_requests=unexpected, external_requests=external)
    except Exception as error:
        report.update(result='failed', error=str(error), browser_errors=errors, unexpected_requests=unexpected)
        page.screenshot(path=str(ROOT / 'failure.png'), full_page=True)
        raise
    finally:
        (ROOT / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
print(json.dumps(report, ensure_ascii=False, indent=2))
