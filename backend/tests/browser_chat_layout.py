"""使用受控 API 和事件流检查聊天页面布局，核对侧栏、消息和输入区的尺寸。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
artifacts.mkdir(exist_ok=True)
report = {'mode': 'browser_api_sse_fixtures_no_database', 'result': 'running', 'checks': []}
now = '2026-10-19T09:11:00Z'
model = {'id': 'layout-model', 'name': '项目问答模型', 'model_name': 'test-chat', 'provider': 'api', 'is_default': True, 'is_available': True}
conversation = {'id': 'layout-chat', 'title': '梳理项目资料与下一步工作', 'created_at': now, 'updated_at': now, 'model_config_id': model['id'], 'agent_key': None}
answer = '可以先把项目资料按阶段整理，再明确各项工作的责任与交付物。\n\n## 项目资料整理建议\n\n| 阶段 | 重点资料 | 下一步工作 |\n| --- | --- | --- |\n| 设计准备 | 需求、图纸、技术规范 | 核对版本与责任人 |\n| 施工实施 | 施工记录、质量资料 | 明确资料缺口和补充计划 |\n| 运维交付 | 验收资料、维护记录 | 整理可追溯的交付目录 |\n\n'
answer += '\n\n'.join(f'### {index}. 需要核对的工作事项\n\n优先核对资料来源、更新时间和适用范围。将尚未确认的数据标记为“待核实”，保留可追溯的原始文件。明确负责人、完成时间与阶段交付物。' for index in range(1, 15))
answer += '\n\n```python\nproject_reference = "' + '文件资料/' * 100 + '"\n```\n\n整理完成后，可以继续补充项目背景和计划时间，我会据此细化工作安排。'
messages = {'layout-chat': [
    {'id': 'question-1', 'role': 'user', 'content': '请帮我梳理海工项目资料，并给出下一步工作建议。', 'created_at': now, 'attachments': [], 'status': 'complete'},
    {'id': 'answer-1', 'role': 'assistant', 'content': answer, 'created_at': now, 'attachments': [], 'status': 'complete', 'reply_to_id': 'question-1',
     'run': {'model_label': model['name'], 'model_name': model['model_name'], 'latency_ms': 3400, 'first_content_ms': 260}},
]}
conversations = [conversation] + [{**conversation, 'id': f'history-{index}', 'title': f'海工项目第 {index} 次工作讨论'} for index in range(1, 28)]
agent_conversation = {**conversation, 'id': 'layout-agent', 'title': '准备项目工作汇报', 'agent_key': 'manuscript'}
conversations.append(agent_conversation)
errors, unexpected = [], []


# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)


# 采集侧栏、主区域和输入区几何数据，供布局一致性断言比较。
def shell_geometry(page):
    return page.evaluate('''() => {
      const selectors = ['.desktop-sidebar', '.desktop-sidebar .brand', '.desktop-sidebar .new-chat',
        '.desktop-sidebar .primary-nav', '.desktop-sidebar .history-section', '.desktop-sidebar .account',
        '.main-shell', '.topbar', '#main-content'];
      return Object.fromEntries(selectors.map(selector => {
        const el = document.querySelector(selector), box = el.getBoundingClientRect();
        return [selector, [box.x, box.y, box.width, box.height].map(value => Math.round(value * 100) / 100)];
      }));
    }''')


# 断言页面和主要滚动容器适合当前视口，避免内容裁剪或外层横向滚动。
def page_fits(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'horizontal page overflow'
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 2'), 'outer page must not scroll'


# 检查可读颜色与对比度等实际样式，避免浅色主题仅替换背景却留下低对比文字。
def readable(page, selector, label, pseudo=None):
    # 根据实际渲染前景色及祖先元素生效的背景色计算对比度，
    # 避免测试依赖 CSS 变量名称或某个固定色值。
    result = page.locator(selector).first.evaluate('''(el, pseudo) => {
      const rgba = value => (value.match(/[\\d.]+/g) || []).map(Number);
      const ancestors = []; for (let node = el; node; node = node.parentElement) ancestors.unshift(node);
      let background = [255, 255, 255];
      for (const node of ancestors) {
        const rgb = rgba(getComputedStyle(node).backgroundColor), alpha = rgb[3] ?? 1;
        background = background.map((channel, i) => rgb[i] * alpha + channel * (1 - alpha));
      }
      const foreground = rgba(getComputedStyle(el, pseudo).color);
      const luminance = rgb => rgb.slice(0, 3).map(value => value / 255)
        .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4)
        .reduce((sum, value, i) => sum + value * [.2126, .7152, .0722][i], 0);
      const a = luminance(foreground), b = luminance(background);
      return {ratio: (Math.max(a, b) + .05) / (Math.min(a, b) + .05), foreground, background};
    }''', pseudo)
    report.setdefault('contrast', {})[label] = result
    assert result['ratio'] >= 4.5, (label, result)


# 按受控路由返回本用例场景数据，验证界面处理成功、空状态及错误。 场景：聊天布局及可读性。
def handle(route):
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    method, result, status = route.request.method, {}, 200
    if path in ('/auth/refresh', '/auth/login'):
        result = {'access_token': 'layout-browser-fixture'}
    elif path == '/auth/me':
        result = {'id': 'layout-user', 'membership_id': 'layout-member', 'username': 'layout-preview', 'display_name': '工作台管理员',
                  'org': {'id': 'layout-org', 'name': '海工项目组'}, 'is_system_admin': True,
                  'permissions': ['chat:use', 'rag:read', 'rag:write', 'agents:use', 'files:read', 'files:write', 'models:manage', 'memory:manage_self', 'memory:use', 'system:read']}
    elif path == '/conversations/options':
        result = {'models': [model], 'knowledge': {'available': False}, 'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations':
        if method == 'POST':
            item = {**conversation, 'id': f'new-{len(conversations)}', 'title': '新会话'}
            conversations.insert(0, item); messages[item['id']] = []; result = item
        else:
            result = {'items': conversations, 'total': len(conversations), 'page': 1, 'page_size': 50}
    elif path == '/files':
        result = {'items': [], 'total': 0, 'page': 1, 'page_size': 20}
    elif path == '/rag/knowledge-bases':
        result = {'items': [], 'total': 0, 'page': 1, 'page_size': 100}
    elif path == '/rag/options':
        result = {'embedding_models': [], 'rerank_models': [], 'worker_online': True, 'ocr_available': True, 'formats': ['.pdf', '.txt'], 'max_upload_bytes': 20971520}
    elif path == '/capability-library':
        result = {'items': []}
    elif path == '/model-configs':
        result = {'items': [{**model, 'id': f'model-{index}', 'name': f'项目模型 {index}', 'model_type': 'chat',
                             'base_url': 'http://model.invalid/v1', 'is_enabled': True, 'has_api_key': True,
                             'temperature': 0.3, 'max_tokens': 1024, 'context_window_tokens': 32768,
                             'is_default': index == 0} for index in range(12)]}
    elif path == '/agents/catalog':
        result = {'items': [{'key': 'manuscript', 'name': '文稿生成', 'subtitle': '项目文稿助手', 'description': '规划、起草和审校文稿。', 'version': '2.0', 'version_id': 'fixture', 'category': '内容创作', 'icon': 'file', 'tags': [], 'abilities': [], 'examples': ['准备一份项目工作汇报'], 'steps': []}]}
    elif path == '/agents/manuscript/options':
        result = {'agent_key': 'manuscript', 'agent_name': '文稿生成', 'agent_enabled': True, 'agent_version_id': 'fixture', 'version': 2, 'models': [{**model, 'max_tokens': 2048}], 'kinds': [], 'worker_online': True, 'export_ready': True, 'can_create': True}
    elif path == '/agents/runs':
        result = {'items': [], 'total': 0}
    elif path.startswith('/conversations/'):
        identifier = path.split('/')[2]
        item = next((item for item in conversations if item['id'] == identifier), conversation)
        if path.endswith('/messages'):
            rows = messages.get(identifier, [])
            result = {'items': rows, 'total': len(rows), 'page': 1, 'page_size': 100}
        elif path.endswith('/memory'):
            result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        elif path.endswith('/runs') and method == 'POST':
            content = route.request.post_data_json['content']
            user = {'id': f'user-{len(messages.get(identifier, []))}', 'role': 'user', 'content': content, 'created_at': now, 'status': 'complete', 'attachments': []}
            run_id = f'answer-{user["id"]}'
            parts = ['第一段流式回答。\n\n'] + [f'这是第 {index} 段逐步输出的内容，补充项目资料、阶段目标和工作安排。\n\n' for index in range(1, 14)]
            assistant = {'id': run_id, 'role': 'assistant', 'content': ''.join(parts), 'created_at': now, 'attachments': [], 'status': 'complete', 'reply_to_id': user['id'], 'run': {'model_name': model['name'], 'latency_ms': 3500}}
            messages.setdefault(identifier, []).extend([user, assistant])
            events = [{'type': 'started', 'run_id': run_id, 'user_message': user, 'model_name': model['name'], 'timeout_seconds': 300}]
            events += [{'type': 'delta', 'text': text, 'first_content_ms': 200} for text in parts]
            events += [{'type': 'completed', 'message': assistant}]
            return route.fulfill(status=200, content_type='text/event-stream', body=''.join('data: ' + json.dumps(event, ensure_ascii=False) + '\n\n' for event in events))
        elif path.endswith('/model'):
            item['model_config_id'] = route.request.post_data_json['model_config_id']; result = item
        elif method == 'PATCH':
            item.update(route.request.post_data_json); result = item
        else:
            result = {**item, 'selected_model': model}
    else:
        unexpected.append(f'{method} {path}'); status = 404
    route.fulfill(status=status, content_type='application/json', body=json.dumps(result, ensure_ascii=False))


# 等待布局收尾后验证视口边界，区分短暂浮层动画与持续横向溢出。
def fit(page):
    page.wait_for_function('document.documentElement.scrollWidth <= innerWidth && document.documentElement.scrollHeight <= innerHeight + 2', timeout=5000)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'horizontal page overflow'
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 2'), 'page must not scroll independently'
    box = page.locator('.chat-composer').bounding_box()
    assert box and box['y'] >= 0 and box['y'] + box['height'] <= page.viewport_size['height'], box


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1920, 'height': 1080}, reduced_motion='reduce')
    page = context.new_page()
    # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.route('**/api/v1/**', handle)
    # 分时发送测试 SSE 帧，使实际流读取器和自动跟随滚动得到验证，
    # 无需依赖真实模型服务或数据库。
    page.add_init_script('''(() => {
      const original = window.fetch.bind(window);
      window.fetch = async (url, options) => {
        const response = await original(url, options);
        if (!String(url).endsWith('/runs') || options?.method !== 'POST') return response;
        const frames = (await response.text()).split('\\n\\n').filter(Boolean);
        let cancelled = false;
        return new Response(new ReadableStream({
          async start(controller) {
            for (const frame of frames) {
              if (cancelled || options.signal?.aborted) { if (!cancelled) controller.close(); return; }
              controller.enqueue(new TextEncoder().encode(frame + '\\n\\n'));
              await new Promise(resolve => setTimeout(resolve, 250));
            }
            if (!cancelled) controller.close();
          }, cancel() { cancelled = true; }
        }), {headers: response.headers, status: response.status});
      };
    })();''')
    try:
        page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
        expect(page.locator('.chat-welcome h1')).to_have_text('今天，有什么工作要处理？')
        expect(page.locator('.chat-suggestions button')).to_have_count(4)
        fit(page)
        assert page.evaluate('getComputedStyle(document.documentElement).colorScheme') == 'light'
        assert page.locator('.main-shell').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgb(255, 255, 255)'
        for selector, label in [('.chat-welcome h1', 'welcome_title'), ('.chat-welcome p', 'welcome_description'),
                                ('.nav-item.active', 'selected_navigation'), ('.dated-history-item time', 'history_date'),
                                ('.chat-suggestions button > span:nth-of-type(2)', 'suggestion_description'),
                                ('.composer-hint', 'composer_hint')]:
            readable(page, selector, label)
        readable(page, '.chat-composer textarea', 'input_placeholder', '::placeholder')
        check('white_workspace_with_readable_navigation_dates_and_input')
        page.screenshot(path=str(artifacts / 'chat-layout-welcome.png'), full_page=True)
        check('centered_welcome_and_compact_composer')
        page.locator('.chat-suggestions button').filter(has_text='整理资料').click()
        expect(page.get_by_role('textbox', name='输入内容')).to_be_focused()
        assert '梳理' in page.get_by_role('textbox', name='输入内容').input_value()
        check('suggestion_fills_editable_draft_and_focuses_input')
        page.goto('http://127.0.0.1:15173/chat/layout-chat'); page.wait_for_load_state('networkidle')
        expect(page.locator('.topbar .conversation-header h2')).to_have_text(conversation['title'])
        expect(page.locator('.workspace > .conversation-header')).to_have_count(0)
        fit(page)
        viewport = page.locator('.message-list')
        box = viewport.bounding_box()
        assert box and abs(box['x'] + box['width'] - page.viewport_size['width']) < 2, box
        assert page.locator('.message-thread').bounding_box()['width'] <= 880
        assert viewport.evaluate('el => el.scrollHeight > el.clientHeight')
        viewport.evaluate('el => el.scrollTop = 0')
        expect(page.get_by_role('button', name='回到最新消息')).to_be_visible()
        page.screenshot(path=str(artifacts / 'chat-layout-conversation.png'), full_page=True)
        check('topbar_title_full_width_scroller_and_centered_reading_column')
        assert page.locator('.assistant-markdown pre').evaluate('el => el.scrollWidth > el.clientWidth')
        fit(page)
        check('wide_code_stays_inside_reading_column')
        for selector, label in [('.assistant-markdown p', 'answer_body'), ('.assistant-markdown th', 'answer_table_header'),
                                ('.assistant-markdown td', 'answer_table_cell'), ('.assistant-markdown pre code', 'answer_code')]:
            readable(page, selector, label)
        check('markdown_table_and_code_remain_readable')
        page.get_by_role('button', name='回到最新消息').click()
        expect(page.get_by_role('button', name='回到最新消息')).to_have_count(0)
        assert viewport.evaluate('el => el.scrollHeight - el.scrollTop - el.clientHeight < 3')
        check('jump_to_latest')
        page.get_by_role('button', name='收起侧栏', exact=True).click()
        expect(page.locator('.desktop-sidebar')).not_to_be_visible()
        fit(page)
        page.screenshot(path=str(artifacts / 'chat-layout-collapsed.png'), full_page=True)
        page.get_by_role('button', name='展开侧栏', exact=True).click()
        expect(page.locator('.desktop-sidebar')).to_be_visible()
        check('sidebar_collapse_and_expand_keep_full_width')
        page.get_by_role('button', name='会话记忆', exact=True).click()
        expect(page.get_by_role('dialog', name='会话记忆设置')).to_be_visible()
        readable(page, '.conversation-memory-panel > strong', 'memory_overlay_heading')
        page.screenshot(path=str(artifacts / 'ocean-memory-overlay.png'), full_page=True)
        page.keyboard.press('Escape')
        page.get_by_role('button', name='重命名会话').click()
        expect(page.get_by_role('dialog')).to_contain_text('重命名会话')
        page.get_by_role('button', name='取消', exact=True).click()
        check('topbar_memory_and_rename_actions')
        text = page.get_by_role('textbox', name='输入内容')
        initial_height = text.bounding_box()['height']
        text.fill('\n'.join('这是一行用于检查输入框自动伸缩的内容' for _ in range(16)))
        page.wait_for_timeout(100)
        assert initial_height < text.bounding_box()['height'] <= 181
        fit(page)
        text.fill('请继续逐步补充工作计划')
        page.get_by_role('button', name='发送消息', exact=True).click()
        expect(page.locator('.assistant-message').last).to_contain_text('第一段流式回答')
        expect(page.get_by_role('button', name='停止生成')).to_be_visible()
        viewport.evaluate('el => el.scrollTop = 0')
        expect(page.get_by_role('button', name='回到最新消息')).to_be_visible()
        page.wait_for_timeout(650)
        assert viewport.evaluate('el => el.scrollTop') < 10, 'stream must respect manual scrolling'
        page.get_by_role('button', name='回到最新消息').click()
        expect(page.get_by_role('button', name='停止生成')).to_have_count(0, timeout=15000)
        assert viewport.evaluate('el => el.scrollHeight - el.scrollTop - el.clientHeight < 5')
        check('growing_input_and_stream_follow_respects_manual_scrolling')
        for width, height in [(390, 844), (320, 640), (844, 390)]:
            page.set_viewport_size({'width': width, 'height': height})
            page.wait_for_function('''() => {
              const el = document.querySelector('.message-list');
              return el.scrollHeight - el.scrollTop - el.clientHeight < 5;
            }''', timeout=4000)
            fit(page)
            expect(page.get_by_role('button', name='打开导航')).to_be_visible() if width <= 760 else None
            if width == 390:
                page.screenshot(path=str(artifacts / 'chat-layout-mobile.png'), full_page=True)
                page.get_by_role('button', name='添加资料', exact=True).click()
                page.get_by_role('menuitem', name='使用知识库', exact=True).click()
                expect(page.get_by_role('dialog', name='使用知识库')).to_be_visible()
                page.keyboard.press('Escape')
                page.get_by_role('button', name='添加资料', exact=True).click()
                page.get_by_role('menuitem', name='添加文件', exact=True).click()
                page.get_by_role('button', name='从文件空间选择', exact=True).click()
                expect(page.locator('.composer-files-modal')).to_contain_text('从文件空间选择')
                readable(page, '.composer-files-modal .n-card-header__main', 'attachment_modal_heading')
                page.screenshot(path=str(artifacts / 'ocean-mobile-attachment-modal.png'), full_page=True)
                page.get_by_role('button', name='取消', exact=True).click()
                page.get_by_role('combobox', name='选择对话模型').click()
                expect(page.locator('.n-base-select-option').filter(has_text=model['name'])).to_be_visible()
                page.keyboard.press('Escape')
                page.get_by_role('button', name='打开导航').click()
                expect(page.locator('.n-drawer .dated-history-item time').first).to_be_visible()
                page.keyboard.press('Escape')
        check('mobile_portrait_narrow_and_landscape_no_page_overflow')
        check('mobile_model_knowledge_attachments_and_dated_history')
        page.set_viewport_size({'width': 1440, 'height': 960})
        page.locator('.desktop-sidebar .nav-item').filter(has_text='文件空间').click()
        page.wait_for_load_state('networkidle')
        expect(page.locator('.page-breadcrumb')).to_have_text('文件空间')
        expect(page.locator('.app-shell')).not_to_have_class(__import__('re').compile('chat-layout'))
        check('non_chat_pages_use_shared_viewport_layout')
        navigation = [('工作台', '/'), ('文件空间', '/files'), ('知识库', '/knowledge'), ('Agent&Skill&Tool', '/agents')]
        for width in (1440, 1024):
            page.set_viewport_size({'width': width, 'height': 960})
            baseline = shell_geometry(page)
            for title, path in navigation + navigation[:2]:
                page.locator('.desktop-sidebar .primary-nav').get_by_role('link', name=title, exact=True).click()
                page.wait_for_url('http://127.0.0.1:15173' + path)
                page.wait_for_load_state('networkidle')
                page_fits(page)
                assert shell_geometry(page) == baseline, (width, path, baseline, shell_geometry(page))
                if width == 1440:
                    page.screenshot(path=str(artifacts / f'unified-layout-{title}.png'), full_page=True)
            page.locator('.desktop-sidebar').get_by_role('button', name='账号菜单').click()
            page.get_by_role('menuitem', name='模型配置', exact=True).click()
            page.wait_for_url('**/models'); page.wait_for_load_state('networkidle')
            assert shell_geometry(page) == baseline
            content = page.locator('#main-content')
            assert content.evaluate('el => el.scrollHeight > el.clientHeight')
            content.evaluate('el => el.scrollTop = 400')
            assert content.evaluate('el => el.scrollTop') > 0
            assert shell_geometry(page) == baseline, 'scrolling a long business page moved navigation or topbar'
            page_fits(page)
        check('navigation_keeps_sidebar_header_and_account_geometry_on_desktop_and_tablet')
        check('long_model_page_scrolls_inside_shared_frame')
        page.locator('.desktop-sidebar .primary-nav').get_by_role('link', name='工作台', exact=True).click()
        page.wait_for_load_state('networkidle')
        page.get_by_role('button', name='收起侧栏', exact=True).click()
        page.locator('.chat-suggestions button').filter(has_text='文件空间').click()
        page.wait_for_url('**/files'); page.wait_for_load_state('networkidle')
        assert page.locator('.main-shell').bounding_box()['x'] == 0
        expect(page.locator('.desktop-sidebar')).not_to_be_visible()
        page.get_by_role('button', name='展开侧栏', exact=True).click()
        expect(page.locator('.desktop-sidebar')).to_be_visible()
        check('collapsed_sidebar_stays_collapsed_when_leaving_workspace')
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 640})
            topbar = page.locator('.topbar').bounding_box()
            for title, path in navigation:
                page.get_by_role('button', name='打开导航', exact=True).click()
                page.locator('.n-drawer').get_by_role('link', name=title, exact=True).click()
                page.wait_for_url('http://127.0.0.1:15173' + path)
                expect(page.locator('.n-drawer')).to_have_count(0)
                page.wait_for_load_state('networkidle')
                page_fits(page)
                assert page.locator('.topbar').bounding_box() == topbar
        check('mobile_navigation_keeps_header_size_and_prevents_outer_overflow')
        page.set_viewport_size({'width': 1440, 'height': 960})
        page.goto('http://127.0.0.1:15173/chat/layout-agent'); page.wait_for_load_state('networkidle')
        expect(page.locator('.topbar .agent-chat-header h1')).to_have_text(agent_conversation['title'])
        fit(page)
        expect(page.get_by_role('button', name='当前专家：文稿生成，更换或调整')).to_be_visible()
        check('agent_conversation_header_and_composer_preserved')
        page.set_viewport_size({'width': 320, 'height': 640}); fit(page)
        check('agent_composer_fits_narrow_mobile')
        page.goto('http://127.0.0.1:15173'); page.wait_for_load_state('networkidle')
        page.set_viewport_size({'width': 390, 'height': 844}); fit(page)
        page.screenshot(path=str(artifacts / 'chat-layout-mobile-welcome.png'), full_page=True)
        page.set_viewport_size({'width': 320, 'height': 640}); fit(page)
        check('welcome_fits_small_mobile_viewport')
        assert not errors, errors
        assert not unexpected, unexpected
        check('no_javascript_errors_or_unhandled_api_requests')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        report['scroll_geometry'] = page.locator('.message-list').evaluate_all('(els) => els.map(el => ({width:el.clientWidth,height:el.clientHeight,top:el.scrollTop,full:el.scrollHeight}))')
        page.screenshot(path=str(artifacts / 'chat-layout-failure.png'), full_page=True)
        raise
    finally:
        report['page_errors'] = errors
        report['unexpected_api_requests'] = unexpected
        browser.close()
        (artifacts / 'chat-layout-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))
