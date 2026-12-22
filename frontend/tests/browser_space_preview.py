"""在生产构建页面上用模拟接口验证空间专家、对话记录和普通任务的文档分栏。"""
from argparse import ArgumentParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


def verify(base, screenshots):
    fixture = Path(__file__).with_name('browser_workbuddy_integration.py')
    ns = {'__file__': str(fixture)}
    exec(fixture.read_text(encoding='utf-8').split('with sync_playwright() as playwright:')[0], ns)
    chats, agent = ns['CHATS'], ns['AGENT']
    space = dict(id='project', name='海上风电示范项目', conversation_count=1, revision=1,
                 archived_at=None, last_used_at=ns['NOW'])
    agent['name'] = '进度跟踪与中期报告专家'
    chats['expert'].update(project_workspace_id=space['id'], project_workspace_name=space['name'],
                           title='海上风电示范项目 · 里程碑核对')
    chats['plain'].update(chat_mode='plan', title='整理本月进度计划')
    ns['MODELS'][0].update(name='项目文档分析模型（长上下文）')
    files = [dict(id=key, name=name, size_bytes=1120, status='ready')
             for key, name in [('draft', '进度初稿.md'), ('final', '里程碑核对表.md')]]
    tasks = [('整理项目计划与验收记录', '按批次核对计划交付日、实际签收日和原始记录，保留跨月签收信息。'),
             ('核对本期新增量', '剔除重复回执，区分上期累计、本期新增和期后进展。'),
             ('生成里程碑核对表', '列出差异及尚待补充的签收材料，形成可下载的文档。')]
    for key, chat in chats.items():
        run_id = 'run-' + key
        answer = '本期新增 1 批，累计完成 2 批。11 月签收的材料已单独列为期后进展。'
        ns['MESSAGES'][key] = [
            dict(id='request', role='user', status='complete', attachments=[], created_at=ns['NOW'],
                 content='请根据本月进度记录，核对截至 10 月底的里程碑完成情况。'),
            dict(id=run_id, role='assistant', status='complete', attachments=[], created_at=ns['NOW'],
                 content=answer, run=dict(task_run_id=run_id, agent_key=chat['agent_key']))]
        ns['RUNS'][run_id] = dict(
            id=run_id, conversation_id=key, status='completed', stage='execute', revision=1, rounds=1,
            event_sequence=1, actions=[], events=[], model_name='项目文档分析模型',
            state=dict(final=answer, artifacts=files, plan_version=1, approved_version=1, reviewed=True,
                       tasks=[dict(id=str(i), title=t, acceptance=a, status='completed')
                              for i, (t, a) in enumerate(tasks)]))

    def route_request(route):
        req = route.request
        if not req.url.startswith(base + '/'):
            return route.abort()
        url = urlsplit(req.url)
        if not url.path.startswith('/api/') and req.method == 'GET':
            return route.continue_()
        path = url.path.removeprefix('/api/v1')
        if path == '/workspaces/local-desktop':
            return route.fulfill(json=dict(available=False))
        if path == '/workspaces':
            return route.fulfill(json=dict(items=[space], total=1))
        if path == '/conversations':
            query = parse_qs(url.query)
            rows = [chats['expert']] if 'project_workspace_id' in query else [chats['plain']]
            return route.fulfill(json=dict(items=rows, total=len(rows)))
        if path == '/files/draft/preview':
            return route.fulfill(json=dict(id='draft', content='# 进度初稿'))
        if path == '/files/final/preview':
            content = ('# 项目里程碑核对表\n\n**统计截止日**　10 月 31 日\n\n'
                       '## 核对结果\n\n| 阶段 | 批次 | 签收日 | 归属 |\n|---|---|---|---|\n'
                       '| 上期累计 | C81 | 9 月 22 日 | 上期 |\n| 本期新增 | C82 | 10 月 20 日 | 本期 |\n'
                       '| 重复回执 | C81 补发 | 10 月 8 日 | 不增量 |\n| 期后进展 | C83 | 11 月 2 日 | 期后 |\n\n'
                       '## 进度说明\n\n' + answer + '\n\n## 材料索引\n\n' +
                       ''.join(f'- 批次 C{i} 项目记录\n' for i in range(81, 108)))
            return route.fulfill(json=dict(id='final', content=content))
        return ns['handle'](route)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(reduced_motion='reduce', service_workers='block',
                                viewport=dict(width=1865, height=949))
        page.route('**/*', route_request)
        page.on('pageerror', lambda error: ns['ERRORS'].append(str(error)))
        page.set_default_timeout(8000)
        panel = page.locator('.document-preview')
        editor = page.locator('.chat-composer textarea')
        workspace = page.locator('.qa-workspace')

        def button(name):
            return page.get_by_role('button', name=name, exact=True)

        def check_split(label, width):
            page.set_viewport_size(dict(width=width, height=949 if width == 1865 else 800))
            expect(panel).to_have_attribute('role', 'complementary')
            expect(editor).to_be_visible()
            if label == 'expert':
                expect(page.locator('.is-active.artifact-card')).to_be_in_viewport(ratio=.99)
                toolbar = page.locator('.chat-composer-toolbar').bounding_box()
                assert toolbar['height'] < (50 if width == 1865 else 95), toolbar
                permission = page.locator('.permission-mode').bounding_box()
                badge = page.locator('.composer-agent-context').bounding_box()
                assert permission['x'] + permission['width'] <= badge['x']
            area, right = workspace.bounding_box(), panel.bounding_box()
            if screenshots:
                screenshots.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=screenshots / f'{label}-{width}.png')
            print(label, width, 'workspace', area, 'preview', right)
            assert abs(right['width'] - max(360, area['width'] * .49)) < 1
            assert abs(right['y'] - area['y']) < 1 and abs(right['height'] - area['height']) < 1
            for selector in ['.task-run', '.conversation-composer', '.composer-submit', '.artifact-card']:
                box = page.locator(selector).last.bounding_box()
                assert box['x'] >= area['x'] and box['x'] + box['width'] <= right['x'], (selector, box)
            assert workspace.evaluate('el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight')

        page.goto(base + '/chat/expert')
        page.wait_for_load_state('networkidle')
        expect(panel.locator('table')).to_be_visible()
        for width in (1865, 1366, 1101):
            check_split('expert', width)
        messages = page.locator('.imported-expert-messages')
        body = panel.locator('.document-preview-body')
        messages.evaluate('el => el.scrollTop = 0')
        body.evaluate('el => el.scrollTop = 200')
        page.set_viewport_size(dict(width=1150, height=800))
        expect(body).to_have_js_property('scrollTop', 200)
        expect(messages).to_have_js_property('scrollTop', 0)
        editor.fill('请补充下一阶段的计划。')
        button('预览文档 进度初稿.md').click()
        expect(panel.locator('h1')).to_have_text('进度初稿')
        panel.get_by_role('tab', name='里程碑核对表.md').click()
        expect(panel.locator('table')).to_be_visible()
        button('展开阅读').click()
        expect(editor).to_be_hidden()
        assert panel.bounding_box() == workspace.bounding_box()
        button('退出展开阅读').click()
        check_split('restored', 1865)
        button('关闭文档预览').click()
        expect(panel).to_have_count(0)
        expect(editor).to_have_value('请补充下一阶段的计划。')
        assert editor.bounding_box()['width'] > 850
        if screenshots:
            page.screenshot(path=screenshots / 'closed.png')
        button('打开文档预览').click()
        expect(panel.locator('table')).to_be_visible()
        page.set_viewport_size(dict(width=390, height=844))
        expect(panel).to_have_attribute('aria-modal', 'true')
        expect(page.locator('.imported-expert-chat')).to_have_attribute('inert', '')
        assert panel.bounding_box() == workspace.bounding_box()
        if screenshots:
            page.screenshot(path=screenshots / 'mobile.png')
        page.keyboard.press('Escape')
        expect(panel).to_have_count(0)
        expect(editor).to_be_editable()
        page.set_viewport_size(dict(width=1865, height=949))
        button('查看对话记录').click()
        page.locator('.conversation-main .artifact-card-open').last.click()
        expect(panel.locator('table')).to_be_visible()
        check_split('history', 1865)
        page.locator('.desktop-sidebar a[href="/chat/plain"]').click()
        expect(page.locator('.turn-expert-actions')).to_have_count(0)
        expect(panel.locator('table')).to_be_visible()
        check_split('plain', 1865)
        assert not ns['ERRORS'] and not ns['UNEXPECTED'], (ns['ERRORS'], ns['UNEXPECTED'])
        browser.close()


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    verify(args.base_url.rstrip('/'), args.screenshots)
    print('PASS space preview split, tabs, expand, restore, mobile, history and plain chat')
