"""在浏览器对回答提交反馈，通过真实 API 和数据库验证评价结果。"""
import json
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import hash_password
from app.models.entities import Message
from tests.conftest import environment

artifacts = Path(__file__).resolve().parents[2] / 'artifacts'
report = {'mode': 'real_api_postgres_isolated_org_no_model', 'result': 'running', 'checks': []}
engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
password = 'Feedback-' + uuid4().hex
fixture = environment.__wrapped__(engine, password, hash_password(password))
api = httpx.Client(base_url='http://127.0.0.1:18000/api/v1', trust_env=False, timeout=15,
                   headers={'Origin': 'http://127.0.0.1:15173'})
answer = '## 项目工作安排\n\n先核对资料版本，再明确任务负责人和完成时间。\n\n尚未确认的数据标记为待核实。'

# 要求 HTTP 请求成功后解析 JSON，失败时保留真实响应作为测试证据。
def checked(response):
    response.raise_for_status()
    return response.json()

# 把已通过的验收项写入报告；断言由调用位置执行，本函数不伪造通过状态。
def check(name):
    report['checks'].append(name)

try:
    env = next(fixture)
    account = env.accounts['one_member']
    token = checked(api.post('/auth/login', json={'username': account.username, 'password': password, 'org_slug': account.org_slug}))
    api.headers['Authorization'] = 'Bearer ' + token['access_token']
    conv = checked(api.post('/conversations', json={'title': '回答操作与赞踩验收'}))['id']
    question = checked(api.post(f'/conversations/{conv}/messages', json={'content': '如何安排项目工作？'}))['id']
    with Session(engine) as db, db.begin():
        row = Message(org_id=account.org_id, conversation_id=UUID(conv), role='assistant', status='complete',
                      content=answer, reply_to_id=UUID(question), run_details={'model_label': '项目模型', 'latency_ms': 2500})
        db.add(row); db.flush(); identifier = row.id
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce',
                                      permissions=['clipboard-read', 'clipboard-write'])
        page = context.new_page(); errors = []
        # 收集页面 JavaScript 异常供验收断言使用，不在事件回调中吞掉失败证据。
        page.on('pageerror', lambda error: errors.append(str(error)))
        # 在测试登录请求中注入本用例组织，避免落入默认工作台组织。
        def login_org(route):
            body = route.request.post_data_json; body['org_slug'] = account.org_slug
            route.continue_(post_data=json.dumps(body))
        page.route('**/api/v1/auth/login', login_org)
        try:
            page.goto('http://127.0.0.1:15173/login'); page.wait_for_load_state('networkidle')
            page.get_by_role('textbox', name='账号', exact=True).fill(account.username)
            page.get_by_role('textbox', name='密码', exact=True).fill(password)
            page.get_by_role('button', name='登录', exact=True).click()
            page.wait_for_url('http://127.0.0.1:15173/'); page.wait_for_load_state('networkidle')
            page.goto(f'http://127.0.0.1:15173/chat/{conv}'); page.wait_for_load_state('networkidle')
            actions = page.get_by_role('group', name='回答操作')
            expect(actions.get_by_role('button')).to_have_count(5)
            for label in ('复制', '导出', '点赞', '点踩', '分享'):
                button = actions.get_by_role('button', name=label, exact=True)
                assert not button.inner_text().strip(), 'actions must show icons, with text in tooltips'
                button.hover()
                tooltip = page.get_by_role('tooltip').filter(has_text=label)
                expect(tooltip).to_be_visible()
                assert tooltip.bounding_box()['y'] >= button.bounding_box()['y'] + button.bounding_box()['height'] - 1
            check('icon_only_actions_with_tooltips_below_each_icon')
            like, dislike = actions.get_by_role('button', name='点赞', exact=True), actions.get_by_role('button', name='点踩', exact=True)
            like.click(); expect(like).to_have_attribute('aria-pressed', 'true')
            with Session(engine) as db:
                saved = db.get(Message, identifier)
                assert saved.feedback == 'like' and saved.feedback_by_id == account.member_id and saved.feedback_updated_at
            page.reload(); page.wait_for_load_state('networkidle')
            expect(like).to_have_attribute('aria-pressed', 'true')
            check('like_is_in_database_and_survives_reload')
            dislike.click(); expect(dislike).to_have_attribute('aria-pressed', 'true'); expect(like).to_have_attribute('aria-pressed', 'false')
            assert checked(api.get(f'/conversations/{conv}/feedback-summary')) == {'likes': 0, 'dislikes': 1, 'rated_answers': 1}
            dislike.click(); expect(dislike).to_have_attribute('aria-pressed', 'false')
            assert checked(api.get(f'/conversations/{conv}/feedback-summary')) == {'likes': 0, 'dislikes': 0, 'rated_answers': 0}
            check('switch_cancel_and_database_statistics')
            # 只对一次指定请求注入可恢复失败，验证错误反馈后允许重试。
            def fail_once(route):
                route.fulfill(status=503, content_type='application/json', body=json.dumps({'error': {'message': '评价暂不可用'}}))
            path = f'**/conversations/{conv}/messages/{identifier}/feedback'
            page.route(path, fail_once)
            like.click(); expect(page.get_by_text('评价暂不可用', exact=True)).to_be_visible()
            expect(like).to_have_attribute('aria-pressed', 'false')
            page.unroute(path, fail_once)
            like.click(); expect(like).to_have_attribute('aria-pressed', 'true')
            check('failed_save_keeps_previous_state_and_can_retry')
            actions.get_by_role('button', name='复制', exact=True).click()
            expect(page.get_by_text('回答已复制', exact=True)).to_be_visible()
            copied = page.evaluate('navigator.clipboard.readText()').replace('\r\n', '\n')
            assert copied == answer, repr(copied)
            page.mouse.move(1100, 180)
            expect(page.get_by_role('tooltip').filter(has_text='复制')).to_be_hidden()
            check('pointer_click_tooltip_hides_on_leave')
            actions.get_by_role('button', name='导出', exact=True).click()
            with page.expect_download() as download:
                page.get_by_role('button', name='下载 Markdown', exact=True).click()
            assert download.value.suggested_filename.endswith('.md')
            assert Path(download.value.path()).read_text(encoding='utf-8') == answer
            check('copy_and_markdown_export_work')
            actions.get_by_role('button', name='分享', exact=True).click()
            expect(page.get_by_role('dialog')).to_contain_text('分享回答')
            expect(page.get_by_role('textbox', name='分享内容')).to_have_value(answer)
            page.get_by_role('button', name='复制分享内容', exact=True).click()
            expect(page.get_by_text('分享内容已复制', exact=True)).to_be_visible()
            assert page.evaluate('navigator.clipboard.readText()').replace('\r\n', '\n') == answer
            page.get_by_role('button', name='关闭', exact=True).click()
            expect(page.get_by_role('dialog')).to_have_count(0)
            expect(page.locator('.n-modal-mask')).to_have_count(0)
            page.mouse.move(1100, 180)
            expect(page.get_by_role('tooltip')).to_have_count(0)
            check('share_close_restores_focus_without_stuck_tooltip')
            check('share_preview_and_copy_share_content')
            actions.get_by_role('button', name='导出', exact=True).focus()
            page.keyboard.press('Tab')
            expect(like).to_be_focused()
            expect(page.get_by_role('tooltip').filter(has_text='点赞')).to_be_visible()
            page.keyboard.press('Tab')
            expect(page.get_by_role('tooltip').filter(has_text='点赞')).to_be_hidden()
            expect(page.get_by_role('tooltip').filter(has_text='点踩')).to_be_visible()
            page.keyboard.press('Shift+Tab')
            expect(like).to_be_focused()
            page.screenshot(path=str(artifacts / 'message-feedback-desktop.png'), full_page=True)
            check('keyboard_focus_also_shows_tooltip')
            for width in (390, 320):
                page.set_viewport_size({'width': width, 'height': 844})
                page.wait_for_function('document.documentElement.scrollWidth <= innerWidth')
                actions.get_by_role('button', name='分享', exact=True).click()
                expect(page.get_by_role('textbox', name='分享内容')).to_be_visible()
                # 等待弹窗入场过渡结束后再测量实际绘制的布局。
                page.wait_for_function('''() => !!document.querySelector('.n-modal') &&
                    [...document.querySelectorAll('.n-modal, .n-modal-mask')].every(el =>
                        getComputedStyle(el).opacity === '1' && el.getAnimations().length === 0)''')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(artifacts / f'message-feedback-share-{width}.png'), full_page=True)
                page.get_by_role('button', name='关闭', exact=True).click()
                expect(page.get_by_role('dialog')).to_have_count(0)
                expect(page.locator('.n-modal-mask')).to_have_count(0)
            check('narrow_mobile_action_bar_and_share_dialog')
            assert not errors, errors
            report['result'] = 'passed'
        except Exception:
            report['result'] = 'failed'
            page.screenshot(path=str(artifacts / 'message-feedback-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
finally:
    api.close()
    try:
        next(fixture)
    except StopIteration:
        pass
    engine.dispose()
    (artifacts / 'message-feedback-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
