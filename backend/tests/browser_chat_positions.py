"""输入区居中/停靠与能力标签位置验收；真实 Vue 页面，受控 API/SSE。"""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

expect.set_options(timeout=20000)
artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'chat-positions'
artifacts.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'checks': [], 'mode': 'real_vue_controlled_api_sse'}
now = '2026-10-21T06:00:00Z'
model = {'id': 'position-model', 'name': '项目问答模型', 'model_name': 'fixture-chat', 'provider': 'api', 'is_default': True, 'is_available': True}
agent = {'id': 'position-expert', 'key': 'manuscript', 'name': '文稿生成', 'subtitle': '项目文稿助手', 'description': '规划、起草和审校项目文稿。', 'category': '内容创作', 'icon': 'file', 'version': '1', 'version_id': 'fixture', 'tags': [], 'abilities': [], 'steps': [], 'examples': ['整理项目工作总结', '起草项目实施方案', '准备项目汇报发言稿']}
conversations = [{ 'id': key, 'title': title, 'agent_key': 'manuscript' if 'agent' in key else None,
                   'model_config_id': model['id'], 'selected_model': model, 'chat_mode': 'ask', 'created_at': now, 'updated_at': now }
                 for key, title in [('position-empty', '新会话'), ('position-agent', '新专家会话'), ('position-agent-history', '已有文稿记录')]]
messages = {item['id']: [] for item in conversations}
errors, unexpected = [], []


# 接口只返回本次验收数据；模拟完成事件仍经过生产 SSE 消费与消息状态转换。
def handle(route):
    parts = urlsplit(route.request.url); path = parts.path.removeprefix('/api/v1'); method = route.request.method
    if path == '/auth/refresh': result = {'access_token': 'positions-fixture'}
    elif path == '/auth/me': result = {'id': 'position-user', 'membership_id': 'position-member', 'username': 'position-tester', 'display_name': '工作台管理员', 'org': {'id': 'position-org', 'name': '海工项目组'}, 'is_system_admin': True, 'permissions': ['chat:use', 'agents:use', 'files:read', 'files:write']}
    elif path == '/conversations/options': result = {'models': [model], 'skills': [], 'knowledge': {'available': False}, 'max_attachments': 10, 'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations': result = {'items': conversations, 'total': len(conversations), 'page': 1, 'page_size': 50}
    elif path == '/agents/catalog': result = {'items': [agent]}
    elif path == '/capability-library': result = {'items': []}
    elif path == '/agents/manuscript/options': result = {'agent_key': 'manuscript', 'agent_name': '文稿生成', 'agent_enabled': True, 'agent_version_id': 'fixture', 'version': 1, 'models': [{**model, 'max_tokens': 2048}], 'kinds': [], 'worker_online': True, 'export_ready': True, 'can_create': True}
    elif path == '/agents/runs':
        key = parse_qs(parts.query).get('conversation_id', [''])[0]
        rows = [{'run_id': 'position-run', 'message_id': 'agent-answer', 'agent_name': '文稿生成', 'title': '已有项目文稿', 'status': 'completed', 'stage': 'completed', 'stage_label': '已完成', 'model_name': model['name'], 'model_config_id': model['id'], 'created_at': now, 'event_sequence': 9, 'document_markdown': '## 已有文稿\n\n项目需求已核对。', 'steps': [], 'artifacts': [], 'review': [], 'brief': {'requirements': '准备项目总结', 'kind': 'report', 'audience': '项目组', 'tone': 'formal', 'target_length': 1000, 'reference_text': '', 'title': '已有项目文稿'}}] if key == 'position-agent-history' else []
        result = {'items': rows, 'total': len(rows)}
    elif path.startswith('/conversations/'):
        key = path.split('/')[2]; item = next(item for item in conversations if item['id'] == key)
        if path.endswith('/messages'): result = {'items': messages[key], 'total': len(messages[key]), 'page': 1, 'page_size': 30}
        elif path.endswith('/mode'): item.update(route.request.post_data_json); result = item
        elif path.endswith('/memory'): result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        elif path.endswith('/runs') and method == 'POST':
            question = {'id': 'position-question', 'role': 'user', 'content': route.request.post_data_json['content'], 'created_at': now, 'status': 'complete', 'attachments': []}
            answer = {**question, 'id': 'position-answer', 'role': 'assistant', 'reply_to_id': question['id'], 'content': '## 工作建议\n\n先核对项目资料，再安排后续工作。', 'run': {'model_name': model['name']}}
            messages[key] = [question, answer]
            frames = [{'type': 'started', 'run_id': answer['id'], 'user_message': question, 'model_name': model['name'], 'timeout_seconds': 300}, {'type': 'delta', 'text': answer['content'], 'first_content_ms': 20}, {'type': 'completed', 'message': answer}]
            return route.fulfill(status=200, content_type='text/event-stream', body=''.join('data: ' + json.dumps(frame, ensure_ascii=False) + '\n\n' for frame in frames))
        else: result = item
    else: unexpected.append((method, path)); return route.fulfill(status=500, json={})
    route.fulfill(status=200, json=result)


# 能力按钮必须在加号之后且同行，不能再位于 textarea 上方。
def adjacent(page, selector):
    plus = page.get_by_role('button', name='添加资料', exact=True).bounding_box()
    capability = page.locator(selector).bounding_box()
    assert capability['x'] >= plus['x'] + plus['width'] - 1
    assert abs(capability['y'] + capability['height'] / 2 - plus['y'] - plus['height'] / 2) <= 3


# 短视口允许起始页内部滚动，外壳和历史页不出现整体滚动或裁切。
def fits(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight + 2')
    page.locator('.chat-composer').scroll_into_view_if_needed()
    composer = page.locator('.chat-composer').bounding_box()
    assert composer['x'] >= 0 and composer['x'] + composer['width'] <= page.viewport_size['width'] + 1
    assert composer['y'] >= 0 and composer['y'] + composer['height'] <= page.viewport_size['height'] + 1


# 把视口尺寸加入断言，避免仅通过某个固定像素位置验证“居中”。
def centered(page):
    main = page.locator('#main-content').bounding_box(); box = page.locator('.chat-composer').bounding_box()
    ratio = (box['y'] + box['height'] / 2 - main['y']) / main['height']
    assert .36 <= ratio <= .68, {'ratio': ratio, 'composer': box, 'main': main}


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1600, 'height': 1000}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle); page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto('http://127.0.0.1:15173/', timeout=60000); page.wait_for_load_state('networkidle', timeout=60000)
        expect(page.locator('.conversation-main.chat-start')).to_be_visible(); centered(page); adjacent(page, '.composer-mode-context'); fits(page)
        page.screenshot(path=str(artifacts / 'new-home.png'), full_page=True)
        page.goto('http://127.0.0.1:15173/chat/position-empty', timeout=60000)
        expect(page.locator('.conversation-main.chat-start')).to_be_visible(); centered(page)
        page.get_by_role('button', name='切换对话模式，当前仅问答', exact=True).click()
        expect(page.get_by_role('group', name='对话模式')).to_be_visible()
        expect(page.get_by_role('menu', name='添加内容')).to_be_hidden()
        page.get_by_role('button', name='规划 Plan', exact=True).click()
        expect(page.locator('.composer-mode-context')).to_contain_text('规划'); adjacent(page, '.composer-mode-context')
        page.screenshot(path=str(artifacts / 'new-plan.png'), full_page=True)
        page.get_by_role('button', name='切换对话模式，当前规划', exact=True).click()
        page.get_by_role('button', name='仅问答 Ask', exact=True).click()
        page.get_by_role('textbox', name='输入内容', exact=True).fill('安排下一步工作')
        page.get_by_role('button', name='发送消息', exact=True).click()
        expect(page.locator('.assistant-message')).to_contain_text('先核对项目资料')
        expect(page.locator('.conversation-main.chat-start')).to_have_count(0)
        expect(page.locator('.document-preview')).to_have_count(0)
        box = page.locator('.chat-composer').bounding_box()
        assert box['y'] + box['height'] >= page.viewport_size['height'] - 85
        page.screenshot(path=str(artifacts / 'qa-history-bottom.png'), full_page=True)
        report['checks'].append('home_and_empty_conversation_centered_mode_next_to_plus_live_first_answer_switches_to_bottom')

        page.goto('http://127.0.0.1:15173/chat/position-agent', timeout=60000)
        expect(page.locator('.agent-chat.chat-start')).to_be_visible(); centered(page); adjacent(page, '.composer-agent-badge')
        page.locator('.agent-chat-example').first.click()
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(agent['examples'][0])
        page.screenshot(path=str(artifacts / 'new-expert.png'), full_page=True)
        page.locator('.composer-agent-label').click()
        page.get_by_role('menuitem', name='写作设置', exact=False).click()
        expect(page.get_by_role('dialog').get_by_role('heading', name='文稿写作设置', exact=True)).to_be_visible()
        page.get_by_role('button', name='完成', exact=True).click()
        for width, height in [(390, 844), (320, 640), (844, 390)]:
            page.set_viewport_size({'width': width, 'height': height}); fits(page); adjacent(page, '.composer-agent-badge')
            page.screenshot(path=str(artifacts / f'new-expert-{width}.png'), full_page=True)
        page.set_viewport_size({'width': 1600, 'height': 1000})
        page.goto('http://127.0.0.1:15173/chat/position-agent-history', timeout=60000)
        expect(page.locator('.agent-chat-turn')).to_be_visible(); expect(page.locator('.agent-chat.chat-start')).to_have_count(0)
        box = page.locator('.chat-composer').bounding_box()
        assert box['y'] + box['height'] >= page.viewport_size['height'] - 85
        adjacent(page, '.composer-agent-badge'); fits(page)
        page.screenshot(path=str(artifacts / 'expert-history-bottom.png'), full_page=True)
        report['checks'].append('empty_expert_centered_examples_below_composer_badge_settings_and_history_bottom')
        assert not errors, errors
        assert not unexpected, unexpected
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'; page.screenshot(path=str(artifacts / 'failure.png'), full_page=True); raise
    finally:
        report['page_errors'] = errors; report['unexpected_requests'] = unexpected
        (artifacts / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        browser.close(); print(json.dumps(report, ensure_ascii=True))
