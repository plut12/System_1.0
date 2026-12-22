"""真实 Vue 页面预览验收；API/SSE 受控夹具，不访问用户数据或付费模型。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright, Error as PlaywrightError

expect.set_options(timeout=20000)
artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'document-preview'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'checks': [], 'mode': 'real_vue_controlled_api_sse'}
now = '2026-10-21T03:00:00Z'
model = {'id': 'preview-model', 'name': '项目问答模型', 'model_name': 'fixture-model', 'provider': 'api', 'is_default': True, 'is_available': True}
conversations = [{ 'id': key, 'title': title, 'agent_key': None, 'model_config_id': model['id'],
                   'selected_model': model, 'chat_mode': mode, 'created_at': now, 'updated_at': now }
                 for key, title, mode in [('preview-plan', 'RAG 发展现状调研', 'plan'), ('preview-ask', '项目问答', 'ask'),
                                          ('preview-running', '后台规划任务', 'plan'), ('preview-text-plan', '只有文本的规划交付', 'plan'),
                                          ('preview-attachments', '回答附带实际文档', 'ask'), ('preview-userfiles', '用户上传资料', 'ask'),
                                          ('preview-mixed', '报告之后继续问答', 'ask')]]
files = [{'id': key, 'name': name, 'status': 'ready', 'size_bytes': 6532} for key, name in
         [('version-1', 'RAG调研报告.md'), ('version-9', 'RAG调研报告_v9.md'), ('version-10', 'RAG调研报告_v10.md'), ('export-pdf', 'RAG调研报告.pdf')]]
content = '# RAG 发展现状调研报告\n\n> 数据来源和证据范围需核验。\n\n## 摘要\n\n这里是最终文件的真实正文，不是消息中的文件名。\n\n| 技术路线 | 核心能力 |\n|---|---|\n| Agentic RAG | 动态检索与证据核对 |\n\n'
content += '\n\n'.join(f'## {index}. 技术分析\n\n这是报告的详细分析，保留来源链接和待验证的信息。' for index in range(1, 25))
content += '\n\n<script>window.previewXss = true</script>\n<img src="https://preview-probe.invalid/a" onerror="window.previewXss=true">\n![远程图片](https://preview-probe.invalid/b)\n[危险链接](javascript:alert(1))\n[正常来源](https://example.com/source)'
question = {'id': 'question', 'role': 'user', 'content': '帮我调研 RAG 发展现状', 'created_at': now, 'attachments': [], 'status': 'complete'}
messages = {item['id']: [] for item in conversations}
messages['preview-plan'] = [question, {'id': 'task-final', 'role': 'assistant', 'content': files[2]['name'], 'created_at': now, 'attachments': [], 'status': 'complete', 'run': {'task_run_id': 'task-final'}}]
messages['preview-running'] = [question, {'id': 'task-running', 'role': 'assistant', 'content': '', 'created_at': now, 'attachments': [], 'status': 'streaming', 'run': {'task_run_id': 'task-running'}}]
plain_answer = {'id': 'plain-answer', 'role': 'assistant', 'content': '# 项目问答结果\n\n先核对图纸，再整理项目资料。', 'created_at': now, 'attachments': [], 'status': 'complete'}
messages['preview-text-plan'] = [question, {**plain_answer, 'id': 'task-text', 'run': {'task_run_id': 'task-text'}}]
messages['preview-userfiles'] = [{**question, 'attachments': [files[2]]}, plain_answer]
messages['preview-mixed'] = [question, {**messages['preview-plan'][1], 'id': 'task-mixed', 'run': {'task_run_id': 'task-mixed'}},
                             {**question, 'id': 'followup'}, {**plain_answer, 'id': 'plain-followup'}]
running_status = 'running'
preview_error = False
hold_version = False
held = []
errors, unexpected, external = [], [], []


# 真实任务卡轮询的响应，未完成任务的草稿不能自动展示为最终交付。
def task(identifier):
    status = running_status if identifier == 'task-running' else 'completed'
    return {'id': identifier, 'conversation_id': {'task-running': 'preview-running', 'task-text': 'preview-text-plan', 'task-mixed': 'preview-mixed'}.get(identifier, 'preview-plan'),
            'status': status, 'stage': 'completed' if status == 'completed' else 'executing', 'revision': 3,
            'rounds': 8, 'round_limit': 32, 'event_sequence': 10 if status == 'completed' else 8,
            'last_error_code': None, 'last_error_message': None, 'model_name': model['model_name'], 'can_retry': False, 'retry_mode': None,
            'state': {'artifacts': [] if identifier == 'task-text' else files, 'tasks': [{'id': 'delivery', 'title': '形成最终调研报告', 'acceptance': '真实文件可读取', 'status': 'completed' if status == 'completed' else 'running'}],
                      'plan_version': 1, 'approved_version': 1, 'reviewed': status == 'completed', 'final': plain_answer['content'] if identifier == 'task-text' else files[2]['name']}, 'events': [], 'actions': []}


# 仅模拟本验收的 API；未知请求直接记录，防止漏测被默认成功掩盖。
def handle(route):
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    method = route.request.method
    if path == '/auth/refresh': result = {'access_token': 'preview-fixture'}
    elif path == '/auth/me':
        result = {'id': 'preview-user', 'membership_id': 'preview-member', 'username': 'preview-tester', 'display_name': '工作台管理员',
                  'org': {'id': 'preview-org', 'name': '海工项目组'}, 'is_system_admin': True,
                  'permissions': ['chat:use', 'agents:use', 'files:read', 'files:write', 'memory:manage_self', 'memory:use']}
    elif path == '/conversations/options': result = {'models': [model], 'skills': [], 'knowledge': {'available': False}, 'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations': result = {'items': conversations, 'total': len(conversations), 'page': 1, 'page_size': 50}
    elif path == '/capability-library': result = {'items': []}
    elif path.startswith('/task-runs/'): result = task(path.split('/')[2])
    elif path.startswith('/files/'):
        identifier = path.split('/')[2]
        if path.endswith('/download'):
            return route.fulfill(status=200, content_type='application/octet-stream', body=(content if identifier == 'version-10' else '# 旧版本正文').encode())
        if path.endswith('/preview'):
            if identifier == 'version-9' and hold_version:
                held.append(route); return
            if identifier == 'version-9' and preview_error:
                return route.fulfill(status=503, json={'error': {'code': 'STORAGE_UNAVAILABLE', 'message': '报告内容暂时无法读取，请稍后重试'}})
            result = {'id': identifier, 'content': content if identifier == 'version-10' else '# 旧版本正文\n\n这是原始版本。'}
        else:
            unexpected.append(path); return route.fulfill(status=500, json={})
    elif path.startswith('/conversations/'):
        identifier = path.split('/')[2]
        conversation = next(item for item in conversations if item['id'] == identifier)
        if path.endswith('/messages'): result = {'items': messages[identifier], 'total': len(messages[identifier]), 'page': 1, 'page_size': 30}
        elif path.endswith('/memory'): result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        elif path.endswith('/runs') and method == 'POST':
            user = {**question, 'id': f'ask-user-{len(messages[identifier])}', 'content': route.request.post_data_json['content']}
            answer = {**plain_answer, 'id': f'ask-answer-{len(messages[identifier])}', 'reply_to_id': user['id'], 'run': {'model_name': model['model_name']}}
            if identifier == 'preview-attachments': answer['attachments'] = [files[2]]
            elif user['content'] == '只提到文件名': answer['content'] = '项目报告.md\n\n[下载报告](项目报告.md)'
            else: answer['content'] += '\n\n| 阶段 | 安排 |\n|---|---|\n| 资料整理 | 本周 |\n\n```python\nprint("report.md")\n```'
            messages[identifier].extend([user, answer])
            events = [{'type': 'started', 'run_id': answer['id'], 'user_message': user, 'model_name': model['model_name'], 'timeout_seconds': 300},
                      {'type': 'delta', 'text': answer['content'], 'first_content_ms': 50}, {'type': 'completed', 'message': answer}]
            return route.fulfill(status=200, content_type='text/event-stream', body=''.join('data: ' + json.dumps(item, ensure_ascii=False) + '\n\n' for item in events))
        else: result = conversation
    else:
        unexpected.append(path); return route.fulfill(status=500, json={})
    route.fulfill(status=200, json=result)


# 页面和预览均不允许把长表格、代码或文件名撑出外层视口。
def fits(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 2')


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1600, 'height': 1000}, accept_downloads=True)
    context.route('**/api/v1/**', handle)
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('request', lambda request: external.append(request.url) if 'preview-probe.invalid' in request.url else None)
    try:
        page.goto('http://127.0.0.1:15173/', timeout=60000)
        page.wait_for_load_state('networkidle', timeout=60000)
        page.goto('http://127.0.0.1:15173/chat/preview-plan', timeout=60000)
        preview = page.get_by_role('complementary', name='文档预览', exact=True)
        expect(preview.get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_be_visible()
        expect(preview.get_by_role('tab', name='RAG调研报告_v10.md 最终', exact=True)).to_have_attribute('aria-selected', 'true')
        expect(preview.locator('.document-preview-body')).to_contain_text('真实正文')
        assert preview.evaluate('el => getComputedStyle(el).backgroundColor') == 'rgb(255, 255, 255)'
        assert preview.bounding_box()['x'] > page.locator('.conversation-main').bounding_box()['x']
        assert not page.evaluate('window.previewXss') and not external
        assert preview.locator('script, img, a[href^="javascript:"]').count() == 0
        expect(preview.get_by_role('link', name='正常来源')).to_have_attribute('rel', 'noopener noreferrer')
        fits(page); page.screenshot(path=str(artifacts / 'desktop-final-report.png'), full_page=True)
        for width in (1440, 1280, 1101):
            page.set_viewport_size({'width': width, 'height': 1000}); fits(page)
            main = page.locator('.conversation-main').bounding_box()
            composer = page.locator('.chat-composer').bounding_box()
            assert composer['x'] >= main['x'] and composer['x'] + composer['width'] <= main['x'] + main['width'] + 1
        page.set_viewport_size({'width': 1600, 'height': 1000})
        report['checks'].append('historical_completion_opens_latest_actual_markdown_white_split_safe_renderer')

        left_top = page.locator('.message-list').evaluate('el => el.scrollTop')
        preview.locator('.document-preview-body').evaluate('el => el.scrollTop = 600')
        assert page.locator('.message-list').evaluate('el => el.scrollTop') == left_top
        with page.expect_download() as event:
            preview.get_by_role('button', name='下载当前文档', exact=True).click()
        event.value.save_as(str(artifacts / 'downloaded-final.md'))
        assert (artifacts / 'downloaded-final.md').read_text(encoding='utf-8') == content
        preview.get_by_role('button', name='原文', exact=True).click()
        expect(preview.locator('pre.document-preview-source')).to_contain_text('| 技术路线 |')
        preview.get_by_role('button', name='预览', exact=True).click()
        context.grant_permissions(['clipboard-read', 'clipboard-write'])
        preview.get_by_role('button', name='复制 Markdown 原文', exact=True).click()
        expect(page.get_by_text('已复制 Markdown 原文', exact=True)).to_be_visible()
        assert page.evaluate('navigator.clipboard.readText()').replace('\r\n', '\n') == content
        report['checks'].append('independent_scroll_original_markdown_copy_and_exact_file_download')

        # 只自动打开最终文件；其他版本通过新的“＋”产物选择器添加。
        assert preview.get_by_role('tab').count() == 1
        for name in ['RAG调研报告.md', 'RAG调研报告_v9.md']:
            preview.get_by_role('button', name='添加产物', exact=True).click()
            picker = page.get_by_role('dialog', name='添加产物', exact=True)
            picker.get_by_role('textbox', name='搜索产物').fill(name)
            picker.get_by_role('button', name=f'添加产物 {name}', exact=True).click()
            expect(picker).to_have_count(0)
        preview.get_by_role('tab', name='RAG调研报告_v10.md 最终', exact=True).click()
        expect(preview.get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_be_visible()

        preview.get_by_role('tab', name='RAG调研报告.md', exact=True).click()
        expect(preview.get_by_role('heading', name='旧版本正文')).to_be_visible()
        page.wait_for_timeout(1700)
        expect(preview.get_by_role('heading', name='旧版本正文')).to_be_visible()
        hold_version = True
        preview.get_by_role('tab', name='RAG调研报告_v9.md', exact=True).click()
        expect(preview.get_by_role('status')).to_contain_text('正在读取报告')
        preview.get_by_role('tab', name='RAG调研报告_v10.md 最终', exact=True).click()
        expect(preview.get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_be_visible()
        for route in held:
            try: route.fulfill(status=200, json={'id': 'version-9', 'content': '# 不应覆盖的过期响应'})
            except PlaywrightError: pass
        hold_version = False
        expect(preview.get_by_role('heading', name='不应覆盖的过期响应')).to_have_count(0)
        preview.get_by_role('button', name='关闭文档预览', exact=True).click()
        page.wait_for_timeout(1700); expect(page.locator('.document-preview')).to_have_count(0)
        page.get_by_role('button', name='打开文档预览', exact=True).click()
        report['checks'].append('version_switch_does_not_snap_back_close_respected_stale_request_cancelled_reopen')

        preview.get_by_role('button', name='关闭产物 RAG调研报告.md', exact=True).click()
        expect(preview.get_by_role('tab', name='RAG调研报告.md', exact=True)).to_have_count(0)
        expect(preview.get_by_role('tab', name='RAG调研报告_v10.md 最终', exact=True)).to_have_attribute('aria-selected', 'true')
        preview.get_by_role('button', name='添加产物', exact=True).click()
        picker = page.get_by_role('dialog', name='添加产物', exact=True)
        picker.get_by_role('button', name='添加产物 RAG调研报告.md', exact=True).click()
        expect(preview.get_by_role('tab')).to_have_count(3)
        # 重新选取已打开的标签不创建副本。
        preview.get_by_role('button', name='添加产物', exact=True).click()
        picker.get_by_role('button', name='切换到 RAG调研报告.md', exact=True).click()
        expect(picker).to_have_count(0)
        expect(preview.get_by_role('tab')).to_have_count(3)
        # 方向键切换后 Delete 关闭活动标签，焦点交给右侧相邻标签。
        preview.get_by_role('tab', name='RAG调研报告.md', exact=True).focus()
        page.keyboard.press('Home')
        expect(preview.get_by_role('tab', name='RAG调研报告_v10.md 最终', exact=True)).to_be_focused()
        page.keyboard.press('Delete')
        expect(preview.get_by_role('tab', name='RAG调研报告_v9.md', exact=True)).to_be_focused()
        expect(preview.get_by_role('tab', name='RAG调研报告_v9.md', exact=True)).to_have_attribute('aria-selected', 'true')
        preview.get_by_role('button', name='添加产物', exact=True).click()
        picker.get_by_role('button', name='添加产物 RAG调研报告_v10.md', exact=True).click()
        expect(picker).to_have_count(0)
        page.screenshot(path=str(artifacts / 'desktop-artifact-tabs.png'), full_page=True)
        for name in ['RAG调研报告_v10.md', 'RAG调研报告.md', 'RAG调研报告_v9.md']:
            preview.get_by_role('button', name=f'关闭产物 {name}', exact=True).click()
        expect(preview.get_by_text('暂无打开的产物', exact=True)).to_be_visible()
        page.wait_for_timeout(1700)
        expect(preview.get_by_role('tab')).to_have_count(0)
        preview.get_by_role('button', name='添加产物', exact=True).click()
        picker.get_by_role('button', name='添加产物 RAG调研报告_v10.md', exact=True).click()
        preview.get_by_role('button', name='添加产物', exact=True).click()
        picker.get_by_role('button', name='添加产物 RAG调研报告_v9.md', exact=True).click()
        report['checks'].append('close_tabs_keep_assets_add_reopen_deduplicate_last_tab_empty_does_not_auto_reopen')

        preview_error = True
        preview.get_by_role('tab', name='RAG调研报告_v10.md 最终', exact=True).click()
        preview.get_by_role('tab', name='RAG调研报告_v9.md', exact=True).click()
        expect(preview.get_by_role('alert')).to_contain_text('暂时无法读取')
        expect(preview.get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_have_count(0)
        expect(preview.get_by_role('button', name='下载当前文档')).to_be_enabled()
        preview_error = False; preview.get_by_role('button', name='重新加载').click()
        expect(preview.get_by_role('heading', name='旧版本正文')).to_be_visible()
        preview.get_by_role('button', name='展开阅读', exact=True).click()
        expect(page.get_by_role('dialog', name='文档预览')).to_be_visible()
        expect(page.locator('.conversation-main')).to_be_hidden()
        page.get_by_role('button', name='退出展开阅读', exact=True).click()
        report['checks'].append('unavailable_file_clears_old_body_retry_download_and_expand_reading')

        for width, height in [(390, 844), (320, 640)]:
            page.set_viewport_size({'width': width, 'height': height})
            mobile = page.get_by_role('dialog', name='文档预览')
            expect(mobile).to_be_visible(); fits(page)
            page.wait_for_function('''() => {
                const tab = document.querySelector('.document-preview-tab.selected')?.getBoundingClientRect();
                const nav = document.querySelector('.document-preview-tabs')?.getBoundingClientRect();
                return tab && nav && tab.left >= nav.left - 1 && tab.right <= nav.right + 1;
            }''')
            assert page.locator('.conversation-main').get_attribute('inert') is not None
            mobile.get_by_role('button', name='关闭文档预览').focus()
            page.keyboard.press('Tab')
            assert page.locator('.document-preview').evaluate('el => el.contains(document.activeElement)')
            page.screenshot(path=str(artifacts / f'mobile-{width}.png'), full_page=True)
            # 嵌套添加弹窗的 Escape 只关闭弹窗，原预览及选择保持不变。
            mobile.get_by_role('button', name='添加产物', exact=True).click()
            picker = page.get_by_role('dialog', name='添加产物', exact=True)
            expect(picker.get_by_role('textbox', name='搜索产物')).to_be_focused()
            picker.get_by_role('textbox', name='搜索产物').fill('不存在的报告')
            expect(picker.get_by_text('没有找到匹配的产物。', exact=True)).to_be_visible()
            fits(page)
            # 截图等待 Naive UI 入场动画完成，避免记录透明或缩放中的模态框。
            page.wait_for_timeout(350)
            page.screenshot(path=str(artifacts / f'mobile-add-{width}.png'), full_page=True)
            page.keyboard.press('Escape')
            expect(picker).to_have_count(0)
            expect(mobile).to_be_visible()
            expect(mobile.get_by_role('button', name='添加产物', exact=True)).to_be_focused()
        page.keyboard.press('Escape'); expect(page.locator('.document-preview')).to_have_count(0)
        assert page.locator('.conversation-main').get_attribute('inert') is None
        report['checks'].append('390_and_320_mobile_reading_no_overflow_focus_contained_escape_closes')

        page.set_viewport_size({'width': 1600, 'height': 1000})
        page.goto('http://127.0.0.1:15173/chat/preview-running', timeout=60000)
        expect(page.locator('.task-status')).to_have_text('正在执行')
        expect(page.locator('.document-preview')).to_have_count(0)
        running_status = 'completed'; messages['preview-running'][1]['status'] = 'complete'
        expect(page.locator('.document-preview-body').get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_be_visible()
        page.screenshot(path=str(artifacts / 'live-completion.png'), full_page=True)
        report['checks'].append('live_poll_completion_opens_final_report_drafts_do_not_auto_open')

        page.goto('http://127.0.0.1:15173/chat/preview-ask', timeout=60000)
        expect(page.locator('.document-preview')).to_have_count(0)
        page.get_by_role('textbox', name='输入内容', exact=True).fill('项目资料如何整理？')
        page.get_by_role('button', name='发送消息', exact=True).click()
        expect(page.locator('.assistant-message').get_by_role('heading', name='项目问答结果')).to_be_visible()
        expect(page.locator('.assistant-message table')).to_be_visible()
        expect(page.locator('.document-preview')).to_have_count(0)
        expect(page.get_by_role('button', name='侧栏查看', exact=True)).to_have_count(0)
        expect(page.get_by_role('button', name='打开文档预览', exact=True)).to_have_count(0)
        assert abs(page.locator('.conversation-main').bounding_box()['width'] - page.locator('#main-content').bounding_box()['width']) <= 1
        page.get_by_role('textbox', name='输入内容', exact=True).fill('只提到文件名')
        page.get_by_role('button', name='发送消息', exact=True).click()
        expect(page.locator('.assistant-message').last).to_contain_text('项目报告.md')
        expect(page.locator('.document-preview')).to_have_count(0)
        page.reload(); page.wait_for_load_state('networkidle')
        expect(page.locator('.assistant-message')).to_have_count(2)
        expect(page.locator('.document-preview')).to_have_count(0)
        page.screenshot(path=str(artifacts / 'ordinary-answer.png'), full_page=True)
        for width, height in [(390, 844), (320, 640)]:
            page.set_viewport_size({'width': width, 'height': height}); fits(page)
            expect(page.locator('.document-preview')).to_have_count(0)
            assert page.locator('.conversation-main').get_attribute('inert') is None
        report['checks'].append('ordinary_qa_inline_only_sse_history_refresh_tables_code_filename_links_and_mobile')

        page.set_viewport_size({'width': 1600, 'height': 1000})
        for identifier in ['preview-text-plan', 'preview-userfiles']:
            page.goto(f'http://127.0.0.1:15173/chat/{identifier}', timeout=60000)
            expect(page.locator('.assistant-message').get_by_role('heading', name='项目问答结果')).to_be_visible()
            page.wait_for_load_state('networkidle')
            expect(page.locator('.document-preview')).to_have_count(0)
            expect(page.get_by_role('button', name='打开文档预览', exact=True)).to_have_count(0)
        report['checks'].append('text_only_plan_and_user_uploaded_markdown_do_not_create_preview')

        page.goto('http://127.0.0.1:15173/chat/preview-attachments', timeout=60000)
        page.get_by_role('textbox', name='输入内容', exact=True).fill('请生成报告')
        page.get_by_role('button', name='发送消息', exact=True).click()
        expect(page.locator('.document-preview-body').get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_be_visible()
        expect(page.locator('.assistant-message').get_by_role('heading', name='项目问答结果')).to_be_visible()
        expect(page.get_by_role('button', name='预览文档 RAG调研报告_v10.md', exact=True)).to_be_visible()
        page.get_by_role('button', name='关闭文档预览', exact=True).click()
        page.get_by_role('button', name='预览文档 RAG调研报告_v10.md', exact=True).click()
        expect(page.locator('.document-preview-body')).to_contain_text('真实正文')
        page.screenshot(path=str(artifacts / 'answer-with-document.png'), full_page=True)
        page.reload(); page.wait_for_load_state('networkidle')
        expect(page.locator('.document-preview-body').get_by_role('heading', name='RAG 发展现状调研报告', exact=True)).to_be_visible()
        report['checks'].append('actual_assistant_attachment_opens_file_preview_with_inline_answer_manual_reopen_and_restore')

        page.goto('http://127.0.0.1:15173/chat/preview-mixed', timeout=60000)
        expect(page.locator('.assistant-message').get_by_role('heading', name='项目问答结果')).to_be_visible()
        expect(page.get_by_role('button', name='打开文档预览', exact=True)).to_be_visible()
        expect(page.locator('.document-preview')).to_have_count(0)
        page.get_by_role('button', name='打开文档预览', exact=True).click()
        page.get_by_role('button', name='添加产物', exact=True).click()
        picker = page.get_by_role('dialog', name='添加产物', exact=True)
        expect(picker.locator('.artifact-picker-list>button')).to_have_count(3)
        picker.get_by_role('button', name='添加产物 RAG调研报告_v10.md', exact=True).click()
        expect(picker).to_have_count(0)
        expect(page.locator('.document-preview-body')).to_contain_text('真实正文')
        page.get_by_role('textbox', name='输入内容', exact=True).fill('继续说明后续安排')
        page.get_by_role('button', name='发送消息', exact=True).click()
        expect(page.locator('.assistant-message')).to_have_count(3)
        expect(page.locator('.document-preview-body')).to_contain_text('真实正文')
        expect(page.locator('.document-preview [role="tab"]')).to_have_count(1)
        report['checks'].append('older_reports_available_but_plain_followup_does_not_auto_open_or_replace_reading_document')
        assert not errors, errors
        assert not unexpected, unexpected
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(artifacts / 'failure.png'), full_page=True)
        raise
    finally:
        report['page_errors'] = errors; report['unexpected_requests'] = unexpected
        (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
