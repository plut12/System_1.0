"""用受控运行快照切换会话状态，检查侧栏活动图标及已读状态的更新。"""
import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

out = Path(__file__).resolve().parents[2] / 'artifacts/conversation-activity'
out.mkdir(parents=True, exist_ok=True)
report = {'result': 'running', 'mode': 'real_vue_controlled_api', 'checks': []}
timestamp = datetime.now(UTC).isoformat()
model = {'id': 'fixture-model', 'name': '测试模型', 'model_name': 'never-called', 'provider': 'api', 'is_default': True, 'is_available': True}
chats = {key: {'id': key, 'title': title, 'created_at': timestamp, 'updated_at': timestamp, 'agent_key': None,
              'model_config_id': model['id'], 'selected_model': model, 'chat_mode': 'ask', 'knowledge_base_ids': []}
         for key, title in [('view', '正在查看的会话'), ('ask', '普通问答后台任务'), ('skill', 'Skill后台任务'),
                            ('plan', '规划任务等待确认'), ('agent', '文稿专家后台任务'), ('paper', '学术专家后台任务'),
                            ('old', '首次启用前已完成的历史任务'), ('long', '这是一条很长很长的会话标题，用于确认状态符号不会被标题遮挡')]}


# 构造带会话、运行、状态和修订号的活动摘要。
def activity(key, kind, status='running', run=None, revision=1, finished=None):
    return {'conversation_id': key, 'run_id': run or key + '-run', 'kind': kind, 'status': status, 'revision': revision,
            'started_at': timestamp, 'finished_at': finished, 'updated_at': finished or timestamp}


rows = {key: activity(key, kind, status) for key, kind, status in [
    ('ask', 'ask', 'running'), ('skill', 'skill', 'queued'), ('plan', 'plan', 'waiting_plan'),
    ('agent', 'agent', 'running'), ('paper', 'agent', 'running'), ('long', 'ask', 'running')]}
rows['old'] = activity('old', 'ask', 'completed', finished=(datetime.now(UTC) - timedelta(days=1)).isoformat())
state = {'offline': False, 'hold': False, 'message_error': False, 'member': 'member-one', 'permission': True}
calls, errors, unexpected, model_calls, held = [], [], [], [], []


# 按接口路径提供活动摘要与会话数据，支持在测试过程中推进运行状态。
def handle(route):
    parts = urlsplit(route.request.url)
    path = parts.path.removeprefix('/api/v1')
    query = parse_qs(parts.query)
    if path == '/auth/refresh':
        result = {'access_token': 'activity-fixture'}
    elif path == '/auth/me':
        result = {'id': 'user', 'membership_id': state['member'], 'username': 'fixture', 'display_name': '项目成员',
                  'org': {'id': 'org', 'name': '海工项目组'}, 'is_system_admin': False,
                  'permissions': ['chat:use', 'files:read'] if state['permission'] else ['files:read']}
    elif path == '/conversations/activity':
        calls.append(query.get('ids', []))
        result = {'items': [copy.deepcopy(rows[key]) for key in query.get('ids', []) if key in rows]}
        if state['hold']:
            state['hold'] = False
            held.append((route, result))
            return
        if state['offline']:
            route.fulfill(status=503, json={'error': {'code': 'TEMPORARY', 'message': '状态服务暂不可用'}})
            return
    elif path == '/conversations/options':
        result = {'models': [model], 'skills': [], 'knowledge': {'available': False, 'items': []}, 'max_attachments': 10,
                  'generation_available': True, 'chat_timeout_seconds': 300}
    elif path == '/conversations':
        result = {'items': list(chats.values()), 'total': len(chats), 'page': 1, 'page_size': 30}
    elif path == '/files':
        result = {'items': [], 'total': 0, 'page': 1, 'page_size': 30}
    elif path.startswith('/conversations/'):
        key = path.split('/')[2]
        if route.request.method == 'POST' and path.endswith('/runs'):
            model_calls.append(path)
            return route.fulfill(status=500, json={})
        if path.endswith('/messages'):
            if state['message_error'] and key == 'ask':
                return route.fulfill(status=503, json={'error': {'code': 'HISTORY_FAILED', 'message': '会话内容尚未加载'}})
            result = {'items': [], 'total': 0, 'page': 1, 'page_size': 30}
        elif path.endswith('/memory'):
            result = {'status': 'ready', 'version': 1, 'summary_text': '', 'long_term_enabled': False, 'reset_at': None}
        else:
            result = chats[key]
    else:
        unexpected.append((route.request.method, path))
        return route.fulfill(status=500, json={})
    route.fulfill(json=result)


# 记录已通过的活动状态检查。
def check(name):
    report['checks'].append(name)


# 根据当前视口从移动导航或桌面侧栏定位指定会话。
def link(page, key, mobile=False):
    return page.locator(('.mobile-navigation' if mobile else '.desktop-sidebar') + f' a[href="/chat/{key}"]')


# 触发活动状态刷新并等待对应接口响应，避免读取旧状态。
def refresh(page):
    with page.expect_response(lambda response: '/conversations/activity?' in response.url):
        page.evaluate('window.dispatchEvent(new Event("focus"))')


# 更新模拟活动的终态、修订号与完成时间。
def finish(key, status='completed', revision=9):
    rows[key].update(status=status, revision=revision, finished_at=datetime.now(UTC).isoformat())


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, reduced_motion='reduce')
    context.route('**/api/v1/**', handle)
    context.on('page', lambda tab: tab.on('pageerror', lambda error: errors.append(str(error))))
    page = context.new_page()
    try:
        page.goto('http://127.0.0.1:15173/chat/view')
        expect(link(page, 'ask').get_by_role('img', name='正在执行', exact=True)).to_be_visible()
        expect(link(page, 'skill').get_by_role('img', name='排队中', exact=True)).to_be_visible()
        expect(link(page, 'plan').get_by_role('img', name='等待确认计划', exact=True)).to_be_visible()
        expect(link(page, 'old').locator('.conversation-activity-icon')).to_have_count(0)
        assert calls and all(set(ids) == set(chats) for ids in calls)
        check('one_batch_shows_ask_skill_plan_agent_academic_and_old_history_baseline')

        finish('ask')
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible(timeout=7000)
        page.screenshot(path=str(out / 'desktop-background-completed.png'), full_page=True)
        check('natural_polling_survives_other_conversation_and_marks_completion_unread')

        page.reload()
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        expect(link(page, 'agent').get_by_role('img', name='正在执行', exact=True)).to_be_visible()
        check('refresh_restores_unread_completion_and_server_running_state')

        state['message_error'] = True
        link(page, 'ask').click()
        expect(page.get_by_text('会话内容尚未加载', exact=False).first).to_be_visible()
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        state['message_error'] = False
        page.reload()
        expect(link(page, 'ask').locator('.conversation-activity-icon')).to_have_count(0)
        page.goto('http://127.0.0.1:15173/chat/view')
        expect(link(page, 'ask').locator('.conversation-activity-icon')).to_have_count(0)
        check('failed_conversation_load_keeps_unread_and_successful_visible_read_clears_only_that_run')

        rows['ask'] = activity('ask', 'ask', run='next-ask')
        refresh(page)
        expect(link(page, 'ask').get_by_role('img', name='正在执行', exact=True)).to_be_visible()
        finish('ask')
        refresh(page)
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        check('a_new_run_after_read_produces_a_new_completion_notice')

        finish('skill', 'failed')
        finish('agent', 'cancelled')
        finish('paper')
        refresh(page)
        expect(link(page, 'skill').get_by_role('img', name='执行失败，未查看', exact=True)).to_be_visible()
        expect(link(page, 'agent').get_by_role('img', name='已停止，未查看', exact=True)).to_be_visible()
        expect(link(page, 'paper').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        check('failed_cancelled_and_academic_completed_are_distinct_not_false_success')

        finish('plan')
        refresh(page)
        link(page, 'plan').click()
        expect(link(page, 'plan').locator('.conversation-activity-icon')).to_have_count(0)
        page.goto('http://127.0.0.1:15173/chat/view')
        rows['plan'].update(status='running', revision=10, finished_at=None)
        refresh(page)
        finish('plan', revision=20)
        refresh(page)
        expect(link(page, 'plan').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        check('same_run_retry_is_unread_again_at_new_terminal_revision')

        state['offline'] = True
        refresh(page)
        expect(page.get_by_text('任务状态暂未同步', exact=False).first).to_be_visible()
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        state['offline'] = False
        page.get_by_role('button', name='重试', exact=True).click()
        expect(page.get_by_text('任务状态暂未同步', exact=False)).to_have_count(0)
        check('temporary_network_failure_preserves_real_snapshot_and_explicit_retry_recovers')

        page.get_by_role('button', name='收起侧栏', exact=True).click()
        expect(page.get_by_role('button', name='展开侧栏', exact=True).locator('.activity-navigation-dot')).to_be_visible()
        page.get_by_role('button', name='展开侧栏', exact=True).click()
        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            expect(page.get_by_role('button', name='打开导航', exact=True).locator('.activity-navigation-dot')).to_be_visible()
            page.get_by_role('button', name='打开导航', exact=True).click()
            expect(link(page, 'ask', mobile=True).get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
            fits = link(page, 'long', mobile=True).locator('.history-title-line').evaluate('''title => {
                const symbol = title.querySelector('.conversation-activity-icon')
                if (!symbol) return false
                // Measure in the same frame; drawer entrance animation moves both elements together.
                return symbol.getBoundingClientRect().right <= title.getBoundingClientRect().right + 1
            }''')
            assert fits
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(out / f'mobile-activity-{width}.png'), full_page=True)
            page.keyboard.press('Escape')
        check('collapsed_sidebar_and_mobile_390_320_keep_status_visible_without_title_overflow')

        page.set_viewport_size({'width': 1440, 'height': 1000})
        second = context.new_page()
        second.goto('http://127.0.0.1:15173/chat/ask')
        expect(link(second, 'ask').locator('.conversation-activity-icon')).to_have_count(0)
        expect(link(page, 'ask').locator('.conversation-activity-icon')).to_have_count(0)
        second.close()
        page.bring_to_front()
        check('viewing_result_in_another_tab_synchronizes_read_receipt')

        page.goto('http://127.0.0.1:15173/chat/ask')
        page.wait_for_load_state('networkidle')
        page.evaluate('window.dispatchEvent(new Event("blur"))')
        finish('ask', revision=21)
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible(timeout=15000)
        refresh(page)
        expect(link(page, 'ask').locator('.conversation-activity-icon')).to_have_count(0)
        check('blurred_current_conversation_is_not_read_until_window_focus_returns')

        page.goto('http://127.0.0.1:15173/files')
        page.wait_for_load_state('networkidle')
        rows['ask'] = activity('ask', 'ask', run='while-on-files')
        refresh(page)
        expect(link(page, 'ask').get_by_role('img', name='正在执行', exact=True)).to_be_visible()
        finish('ask')
        refresh(page)
        expect(link(page, 'ask').get_by_role('img', name='已完成，未查看', exact=True)).to_be_visible()
        check('management_navigation_keeps_global_running_and_completion_monitoring')

        page.goto('http://127.0.0.1:15173/chat/view')
        page.wait_for_load_state('networkidle')
        state['hold'] = True
        with page.expect_request(lambda request: '/conversations/activity?' in request.url):
            page.evaluate('window.dispatchEvent(new Event("focus"))')
        with page.expect_response(lambda response: response.url.endswith('/auth/me')):
            state['member'] = 'member-two'
            page.evaluate('window.dispatchEvent(new Event("focus"))')
        with page.expect_response(lambda response: '/conversations/activity?' in response.url):
            page.reload()
        expect(link(page, 'paper')).to_be_visible()
        for route, result in held:
            try:
                route.fulfill(json=result)
            except PlaywrightError as error:
                report.setdefault('cancelled_old_responses', []).append(error.message.splitlines()[0])
        expect(link(page, 'paper').locator('.conversation-activity-icon')).to_have_count(0)
        keys = page.evaluate('Object.keys(localStorage).filter(key => key.startsWith("haigong:conversation-activity:"))')
        assert any('member-one' in key for key in keys) and any('member-two' in key for key in keys)
        check('account_scope_separates_receipts_and_old_page_responses_do_not_restore_previous_badges')
        before_revoke = len(calls)
        with page.expect_response(lambda response: response.url.endswith('/auth/me')):
            state['permission'] = False
            page.evaluate('window.dispatchEvent(new Event("focus"))')
        expect(page.locator('.desktop-sidebar .conversation-history')).to_have_count(0)
        assert len(calls) <= before_revoke + 1
        check('revoked_chat_permission_clears_history_and_stops_activity_requests')
        assert not errors and not unexpected and not model_calls, (errors, unexpected, model_calls)
        check('no_model_calls_unexpected_requests_or_javascript_errors')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(out / 'failure.png'), full_page=True)
        raise
    finally:
        report.update(errors=errors, unexpected=unexpected, activity_requests=len(calls), maximum_batch=max(map(len, calls), default=0))
        (out / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        context.close()
        browser.close()
        print(json.dumps(report, ensure_ascii=True))
