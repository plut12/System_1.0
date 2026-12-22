"""在隔离 Chromium 中验证首条备忘的迟到成功回包与跨会话重试。"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


def check(browser, base_url, number):
    source = Path(__file__).with_name('browser_workbuddy_integration.py')
    fixture = {'__file__': str(source)}
    exec(source.read_text('utf-8').split('with sync_playwright() as playwright:')[0], fixture)
    fixture['MODELS'].clear()
    fixture['CHATS']['plain'].update(model_config_id=None, selected_model=None)
    pending, requests, saved = [], [], {}
    with browser.new_context(viewport={'width': 1440, 'height': 900}) as context:
        page = context.new_page()
        page.set_default_timeout(7000)

        def serve(route):
            req = route.request
            path = urlsplit(req.url).path
            if path.endswith('/permission-mode'):
                route.fulfill(json={'permission_mode': 'default', 'permission_revision': 1, 'allowed_modes': ['default']})
            elif path.endswith('/messages') and req.method == 'POST':
                ident = path.split('/')[-2]
                body = req.post_data_json
                key = (ident, body['client_request_id'])
                requests.append(key)
                if key not in saved:
                    saved[key] = {'id': 'note-' + str(len(saved) + 1), 'role': 'user', 'content': body['content'],
                                  'created_at': fixture['NOW'], 'attachments': [], 'status': 'complete'}
                    fixture['MESSAGES'][ident].append(saved[key])
                if len(requests) == 1:
                    pending.append(route)
                else:
                    route.fulfill(status=201, json=saved[key])
            else:
                fixture['handle'](route)

        context.route('**/api/v1/**', serve)
        page.goto(base_url + '/', wait_until='networkidle')
        box = page.locator('#chat-input')
        note = f'待回执的备忘 {number}'
        other = f'B 的独立草稿 {number}'
        box.fill(note)
        save = page.get_by_role('button', name='保存想法', exact=True)
        with page.expect_request(lambda req: req.method == 'POST' and urlsplit(req.url).path.endswith('/messages')) as sent:
            save.click()
        source_id = urlsplit(sent.value.url).path.split('/')[-2]
        page.locator('a[href="/chat/plain"]').first.click()
        expect(box).to_have_value('')
        box.fill(other)
        with page.expect_response(lambda r: r.request.method == 'POST' and urlsplit(r.url).path.endswith('/messages')):
            pending.pop().fulfill(status=201, json=saved[requests[0]])
        expect(box).to_have_value(other)
        page.locator(f'a[href="/chat/{source_id}"]').first.click()
        expect(box).to_have_value(note)
        save.click()
        expect(box).to_have_value('')
        assert len(requests) == 2 and requests[0] == requests[1]
        assert len(fixture['CREATES']) == len(fixture['MESSAGES'][source_id]) == len(saved) == 1
        page.locator('a[href="/chat/plain"]').first.click()
        expect(box).to_have_value(other)
    return {'round': number, 'source_conversation': source_id, 'other_conversation': 'plain',
            'note_request_ids': [key[1] for key in requests], 'stored_notes': len(saved), 'creates': len(fixture['CREATES']),
            'source_draft_recovered': True, 'other_draft_retained': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:15344')
    parser.add_argument('--evidence', type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        report = {'environment': 'isolated Chromium, controlled in-memory API; persisted note before releasing first response',
                  'browser': browser.version, 'rounds': [check(browser, args.base_url.rstrip('/'), n) for n in (1, 2)]}
        browser.close()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=True)
        (args.evidence / 'qa09-navigation.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', 'utf-8')
    print('QA09 late response, two navigation rounds passed')
