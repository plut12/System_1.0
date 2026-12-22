"""在浏览器中提交受控事件流，检查回答完成后页脚的字符数和用量显示。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
fixture = ROOT / 'frontend/tests/browser_workbuddy_integration.py'
ns = {'__file__': str(fixture)}
exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
OUT = ROOT / 'artifacts/answer-statistics'
OUT.mkdir(parents=True, exist_ok=True)
report = {'mode': 'real_vue_controlled_http_and_sse', 'checks': []}
errors = []


# 构造指定正文和状态的助手消息，用于界面渲染。
def answer(identifier, content, *, status='complete', diagnostics=None, **run):
    return {'id': identifier, 'role': 'assistant', 'content': content, 'status': status,
            'created_at': ns['NOW'], 'attachments': [],
            'run': {'model_name': 'qwen3.8:27b_Q4', 'latency_ms': 31100,
                    'diagnostics': diagnostics or {}, **run}}


TEXT = '# 当前回答\n\nRAG将检索与生成结合，帮助模型根据资料回答。😀\n\n- 检索相关内容\n- 生成有依据的回答'
ns['MESSAGES']['plain'] = [
    {'id': 'user', 'role': 'user', 'content': '请解释RAG。', 'status': 'complete',
     'created_at': ns['NOW'], 'attachments': []},
    answer('measured', TEXT, diagnostics={'output_tokens': 2048, 'input_tokens': 9999, 'generation_ms': 27700}),
    answer('legacy', '旧回答，没有保存模型用量。'),
    answer('zero', '零Token也有明确记录。', diagnostics={'output_tokens': 0}),
    answer('partial', '已停止，保留的部分回答。', status='cancelled'),
]
ns['MESSAGES']['expert'] = [answer('expert-answer', '专家最终交付的正文。😀',
                                          diagnostics={'output_tokens': 98765}, agent_run_id='multi-step-run')]
ns['CHATS']['live'] = {**ns['CHATS']['plain'], 'id': 'live', 'title': '统计流式验收'}
ns['MESSAGES']['live'] = [answer('pending', '正在输出的内容', status='streaming')]
stream_calls = []


# 拦截权限模式等接口，为回答界面提供可重复的会话状态。
def handle(route):
    path = urlsplit(route.request.url).path.removeprefix('/api/v1')
    if path.endswith('/permission-mode'):
        route.fulfill(json={'permission_mode': 'default', 'permission_revision': 1,
                            'allowed_modes': ['default', 'full_access']})
    elif path == '/conversations/plain/runs' and route.request.method == 'POST':
        stream_calls.append(route.request.post_data_json)
        user = {'id': 'new-user', 'role': 'user', 'content': stream_calls[-1]['content'],
                'status': 'complete', 'created_at': ns['NOW'], 'attachments': []}
        result = answer('new-answer', '本次新回答：你好，海工项目！😀', diagnostics={'output_tokens': 37, 'input_tokens': 900})
        ns['MESSAGES']['plain'].extend([user, result])
        events = [
            {'type': 'started', 'run_id': result['id'], 'user_message': user, 'model_name': 'qwen3.8:27b_Q4'},
            {'type': 'delta', 'text': result['content'], 'first_content_ms': 25},
            {'type': 'completed', 'message': result},
        ]
        route.fulfill(content_type='text/event-stream', body=''.join(
            'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n' for event in events))
    else:
        ns['handle'](route)


# 将回答界面已通过的检查加入验收报告。
def check(name):
    report['checks'].append(name)


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={'width': 1440, 'height': 960}, reduced_motion='reduce')
    page.route('**/api/v1/**', handle)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        page.goto(ns['BASE'] + '/chat/plain')
        page.wait_for_load_state('networkidle')
        rows = page.locator('.assistant-message')
        expect(rows).to_have_count(4)
        expect(rows.nth(0).locator('.answer-character-count')).to_have_text(f'{len(TEXT)} 字符')
        expect(rows.nth(0).locator('.answer-token-count')).to_have_text('2,048 Token')
        expect(rows.nth(0).locator('.answer-metrics')).to_contain_text('模型生成 27.7 秒')
        expect(page.locator('.user-message .answer-statistics')).to_have_count(0)
        check('per_answer_unicode_character_count_and_measured_output_tokens')
        expect(rows.nth(1).locator('.answer-token-count')).to_have_text('Token 未提供')
        expect(rows.nth(2).locator('.answer-token-count')).to_have_text('0 Token')
        expect(rows.nth(3).locator('.answer-character-count')).to_have_text(f'{len(ns["MESSAGES"]["plain"][4]["content"])} 字符')
        expect(rows.nth(3).locator('.answer-token-count')).to_have_text('Token 未提供')
        check('legacy_missing_zero_and_cancelled_outputs_are_honest')
        rows.nth(0).scroll_into_view_if_needed()
        rows.nth(0).locator('.answer-footer').screenshot(path=str(OUT / 'footer-desktop.png'))
        page.reload()
        expect(page.locator('.answer-token-count').first).to_have_text('2,048 Token')
        expect(page.locator('.answer-character-count').first).to_have_text(f'{len(TEXT)} 字符')
        check('refresh_restores_the_same_statistics')

        for width in (390, 320):
            page.set_viewport_size({'width': width, 'height': 844})
            first = page.locator('.assistant-message').first
            first.locator('.answer-statistics').scroll_into_view_if_needed()
            expect(first.locator('.answer-statistics')).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            for selector in ('.answer-character-count', '.answer-token-count'):
                bounds = first.locator(selector).bounding_box()
                assert bounds['x'] >= 0 and bounds['x'] + bounds['width'] <= width
            page.screenshot(path=str(OUT / f'footer-mobile-{width}.png'), full_page=True)
        check('statistics_wrap_with_actions_and_timing_on_390_and_320px')

        page.set_viewport_size({'width': 1440, 'height': 960})
        page.locator('.desktop-sidebar a[href="/chat/expert"]').click()
        expect(page.locator('.answer-character-count')).to_have_text(f'{len(ns["MESSAGES"]["expert"][0]["content"])} 字符')
        expect(page.locator('.answer-token-count')).to_have_text('Token 未提供')
        check('expert_final_text_count_excludes_multistep_task_token_usage')

        page.goto(ns['BASE'] + '/chat/live')
        page.wait_for_load_state('networkidle')
        expect(page.locator('.assistant-message .assistant-markdown')).to_contain_text('正在输出')
        expect(page.locator('.answer-statistics')).to_have_count(0)
        check('streaming_answer_does_not_show_final_statistics')

        page.goto(ns['BASE'] + '/chat/plain')
        page.wait_for_load_state('networkidle')
        field = page.get_by_role('textbox', name='输入内容', exact=True)
        field.fill('新的问题')
        page.get_by_role('button', name='发送消息', exact=True).click()
        final = page.locator('.assistant-message').filter(has_text='本次新回答')
        expect(final.locator('.answer-token-count')).to_have_text('37 Token')
        expect(final.locator('.answer-character-count')).to_have_text(f'{len(ns["MESSAGES"]["plain"][-1]["content"])} 字符')
        expect(page.locator('.assistant-message').filter(has_text='当前回答').locator('.answer-token-count')).to_have_text('2,048 Token')
        assert len(stream_calls) == 1
        check('sse_completed_response_displays_its_own_stats_without_changing_prior_answers')
        page.reload()
        expect(final.locator('.answer-token-count')).to_have_text('37 Token')
        expect(final.locator('.answer-character-count')).to_have_text(f'{len(ns["MESSAGES"]["plain"][-1]["content"])} 字符')
        check('new_answer_stats_survive_history_reload')
        assert not errors, errors
        check('no_javascript_errors')
        report['result'] = 'passed'
    except Exception:
        report['result'] = 'failed'
        page.screenshot(path=str(OUT / 'failure.png'), full_page=True)
        raise
    finally:
        browser.close()
        (OUT / 'browser-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=True))
