"""在真实 Chromium 提问框中检查键入、剪贴板、选区替换及输入法的字数边界。"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


LIMIT = 20_000
FIXTURE = Path(__file__).with_name('browser_workbuddy_integration.py')


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def check_round(browser, base_url, number, evidence):
    fixture = {'__file__': str(FIXTURE)}
    exec(FIXTURE.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], fixture)
    chat_id = f'qa08-{number}'
    fixture['CHATS'][chat_id] = {**fixture['CHATS']['plain'], 'id': chat_id, 'title': f'长提问验收 {number}'}
    fixture['MESSAGES'][chat_id] = []
    checks, posts, errors = [], [], []
    with browser.new_context(permissions=['clipboard-read', 'clipboard-write'],
                             viewport={'width': 1440, 'height': 900}, reduced_motion='reduce') as context:
        page = context.new_page()
        page.set_default_timeout(7000)

        def route_api(route):
            path = urlsplit(route.request.url).path
            if path == f'/api/v1/conversations/{chat_id}/runs' and route.request.method == 'POST':
                content = route.request.post_data_json['content']
                posts.append(content)
                question = {'id': 'user-turn', 'role': 'user', 'content': content, 'status': 'complete',
                            'attachments': [], 'created_at': fixture['NOW']}
                answer = {**question, 'id': 'answer', 'role': 'assistant', 'content': '已接收完整提问'}
                fixture['MESSAGES'][chat_id] = [question, answer]
                events = [{'type': 'started', 'run_id': 'qa-run', 'user_message': question, 'model_name': 'fixture'},
                          {'type': 'delta', 'text': answer['content']}, {'type': 'completed', 'message': answer}]
                route.fulfill(content_type='text/event-stream', body=''.join(
                    'data: ' + json.dumps(e, ensure_ascii=False) + '\n\n' for e in events))
            elif path.endswith('/permission-mode'):
                route.fulfill(json={'permission_mode': 'default', 'permission_revision': 1, 'allowed_modes': ['default']})
            else:
                fixture['handle'](route)

        context.route('**/api/v1/**', route_api)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(f'{base_url}/chat/{chat_id}', wait_until='networkidle')
        box = page.get_by_role('textbox', name='输入内容', exact=True)
        composer = page.locator('.chat-composer')
        alert = composer.locator('[role=status], [role=alert], [aria-live]').filter(has_text='超出')
        expect(box).to_be_editable()

        def check_value(expected):
            actual = box.input_value()
            assert actual == expected, (f'expected {len(expected)} code points, got {len(actual)}',
                                        digest(expected), digest(actual))

        def check_accepted(name, expected):
            check_value(expected)
            expect(alert).to_have_count(0)
            checks.append({'case': name, 'length': len(expected), 'sha256_utf8': digest(expected)})

        def check_rejected(name, previous, excess):
            message = re.compile(r'超出\s*' + re.escape(str(excess)) + r'\s*字')
            expect(alert.first).to_be_visible()
            expect(alert.first).to_contain_text(message)
            check_value(previous)
            checks.append({'case': name, 'excess': excess, 'draft_length': len(previous),
                           'preserved_sha256_utf8': digest(previous), 'notice': alert.first.inner_text()})

        def select(start, end):
            # 所测边界按 Unicode 码点计数，DOM 选区使用 UTF-16 偏移。
            box.evaluate('''(el, [start, end]) => {
                const chars = Array.from(el.value)
                el.focus()
                el.setSelectionRange(chars.slice(0, start).join('').length, chars.slice(0, end).join('').length)
            }''', [start, end])

        def paste(value):
            page.evaluate('(s) => navigator.clipboard.writeText(s)', value)
            box.press('Control+v')

        def compose(value):
            cdp = context.new_cdp_session(page)
            try:
                cdp.send('Input.imeSetComposition', {'text': value, 'selectionStart': len(value), 'selectionEnd': len(value)})
                cdp.send('Input.insertText', {'text': value})
            finally:
                cdp.detach()

        # 每轮的首尾标记不同，以逐字比对发现局部截断或上一轮状态串入。
        body = ('甲' if number == 1 else '乙') * (LIMIT - 1)
        box.focus()
        page.keyboard.insert_text(body + '边终')
        check_rejected('empty_draft_bulk_input_20001', '', 1)
        if evidence:
            composer.screenshot(path=evidence / f'qa08-empty-{number}.png')
        page.keyboard.insert_text(body)
        check_accepted('input_19999', body)
        expect(composer).to_contain_text(re.compile(r'19,?999'))
        box.press('K')
        check_accepted('keyboard_exact_limit', body + 'K')
        box.press('Z')
        check_rejected('keyboard_one_over', body + 'K', 1)
        box.fill('')
        page.keyboard.insert_text(body + '终')
        check_accepted('bulk_input_20000_han_characters', body + '终')
        box.press('Shift+Enter')
        check_rejected('line_break_one_over', body + '终', 1)

        original = ('甲贴' if number == 1 else '乙贴') + '𠮷' * (LIMIT - 4) + '\n尾'
        assert len(original) == LIMIT
        box.fill('留原稿')
        paste(original)
        check_rejected('clipboard_large_paste_with_partial_room', '留原稿', 3)
        box.fill('')
        paste(original)
        check_accepted('clipboard_20000_including_non_bmp_and_linefeed', original)
        paste('再加三')
        check_rejected('clipboard_three_over', original, 3)
        page.reload(wait_until='networkidle')
        expect(box).to_be_editable()
        check_accepted('reload_preserves_full_unicode_draft', original)

        # 只替换选区，确保用编辑后的总长度判断，而非简单相加。
        start, end = 2, 6
        select(start, end)
        paste('精简合格')
        replacement = original[:start] + '精简合格' + original[end:]
        check_accepted('clipboard_selection_exact_limit', replacement)
        select(start, end)
        paste('多出两个汉字')
        check_rejected('clipboard_selection_two_over', replacement, 2)
        if evidence:
            composer.screenshot(path=evidence / f'qa08-selection-{number}.png')
        select(start, end)
        paste('精简合格')
        check_accepted('same_text_replacement_clears_previous_warning', replacement)
        select(start, end)
        page.keyboard.insert_text('键入四字')
        replacement = original[:start] + '键入四字' + original[end:]
        check_accepted('typed_selection_exact_limit', replacement)
        select(start, end)
        page.keyboard.insert_text('键入五个字')
        check_rejected('typed_selection_one_over', replacement, 1)

        select(start, end)
        compose('输入四字')
        final_text = original[:start] + '输入四字' + original[end:]
        check_accepted('ime_selection_exact_limit', final_text)
        select(start, end)
        compose('回滚六个汉字')
        check_rejected('ime_selection_two_over', final_text, 2)
        assert not posts
        expect(page.locator('.composer-submit')).to_be_enabled()
        page.locator('.composer-submit').click()
        expect(page.get_by_text('已接收完整提问', exact=True).last).to_be_visible()
        assert posts == [final_text] and not errors, (len(posts), errors)
        checks.append({'case': 'single_send_after_ime_rejection', 'requests': len(posts), 'length': len(posts[0]),
                       'sha256_utf8': digest(posts[0])})
    return {'round': number, 'route': f'/chat/{chat_id}', 'checks': checks, 'page_errors': errors}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:15173')
    parser.add_argument('--evidence', type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        report = {'mode': 'isolated Chromium; native editing, OS clipboard via browser, CDP IME; controlled API and SSE',
                  'browser': browser.version, 'limit_unicode_code_points': LIMIT, 'rounds': [
                      check_round(browser, args.base_url.rstrip('/'), number, args.evidence) for number in (1, 2)]}
        browser.close()
    report['status'] = 'passed'
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.evidence:
        (args.evidence / 'qa08-input-regression.json').write_text(output + '\n', encoding='utf-8')
    print(output)
