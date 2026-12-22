"""仅供隔离数据库使用。以实际生产构建核对专家、技能与目录的确认边界。"""
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from tests.browser_catalog_layout_publish import site


def capture(locator, name):
    output = os.getenv('HAIGONG_TEST_SCREENSHOTS')
    if output:
        locator.screenshot(path=Path(output) / (name + '.png'), animations='disabled')


def sign_in(browser, environment, password, site, actor, route):
    account = environment.accounts[actor]
    context = browser.new_context(base_url=site, viewport={'width': 1440, 'height': 1280})
    result = context.request.post('/api/v1/auth/login', headers={'Origin': site}, data={
        'username': account.username, 'org_slug': account.org_slug, 'password': password})
    assert result.status == 200
    page = context.new_page()
    page.set_default_timeout(9000)
    page.goto(route)
    return page


def test_browser_research_install_and_scenes(environment, password, site):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            editor = sign_in(browser, environment, password, site, 'one_admin', '/admin/agents-skills')
            def click(text):
                editor.get_by_role('button', name=text, exact=True).first.click()

            def change(label, url):
                with editor.expect_response('**/admin/' + url) as result:
                    click(label)
                assert result.value.status == 200, result.value.status

            click('科研专家')
            panel = editor.locator('.research-panel')
            expect(panel.locator('article')).to_have_count(2)
            capture(editor.locator('.n-card').filter(has=panel).last, 'pilot-preview')
            change('创建隐藏草稿', 'research-experts/drafts')
            click('核对发布范围')
            click('返回预览')
            member = sign_in(browser, environment, password, site, 'one_member', '/agents')
            member.wait_for_load_state('networkidle')
            expect(member.get_by_text('任务书撰写专家', exact=True)).to_have_count(0)
            click('核对发布范围')
            change('确认发布 8 项', 'research-experts/publish')
            click('全部五位')
            expect(panel.locator('article')).to_have_count(5)
            change('创建隐藏草稿', 'research-experts/drafts')
            click('核对发布范围')
            expect(panel).to_contain_text('专家 · 3 位')
            change('确认发布 10 项', 'research-experts/publish')
            editor.get_by_role('link', name='前往分类与板块，加入科研场景').click()
            editor.get_by_label('目录模式').select_option('custom')
            click('加入科研场景')
            editor.get_by_text('已加入 4 个板块，请核对后保存草稿', exact=True).first.wait_for()
            member.reload()
            member.get_by_text('任务书撰写专家', exact=True).first.wait_for()
            expect(member.get_by_role('button', name='科研写作与审校', exact=True)).to_have_count(0)
            change('保存草稿', 'catalog-layouts/agents/draft')
            click('检查变更')
            editor.locator('textarea[placeholder*="本次调整"]').fill('科研专家隔离测试')
            change('确认发布', 'catalog-layouts/agents/publish')
            member.reload()
            member.get_by_role('button', name='科研写作与审校', exact=True).click()
            for title in panel_titles():
                member.get_by_text(title, exact=True).first.wait_for()
            capture(member.locator('main').last, 'research-catalog')
            member.get_by_role('button', name='查看证据审校与一致性检查专家', exact=True).click()
            member.get_by_text('按材料填写任务', exact=True).click()
            expect(member.get_by_label('交付方式', exact=True).locator('option')).to_have_count(2)
            member.get_by_label('项目名称', exact=True).fill('审校临时输入')
            member.keyboard.press('Escape')
            member.get_by_role('button', name='查看项目文档撰写专家', exact=True).click()
            member.get_by_text('按材料填写任务', exact=True).click()
            expect(member.get_by_label('项目名称', exact=True)).to_have_value('')
            member.get_by_label('任务文种', exact=True).select_option('会议纪要')
            member.get_by_label('交付方式', exact=True).select_option('word')
            member.get_by_label('项目名称', exact=True).fill('馆藏目录整理')
            member.get_by_label('日期或范围', exact=True).fill('2027 年 6 月')
            member.get_by_label('材料来源与版本', exact=True).fill('M01 会议原始记录 V1')
            prompt = member.get_by_label('对话草稿', exact=True).input_value()
            assert '未批准的变更' in prompt and 'Word' in prompt
            capture(member.locator('.task-guide'), 'meeting-form')
            submissions = []
            member.on('request', lambda req: submissions.append(req.method) if req.method == 'POST'
                      and req.url.endswith(('/conversations', '/task-runs')) else None)
            member.get_by_role('button', name='带入对话草稿', exact=True).click()
            expect(member.locator('#chat-input')).to_have_value(prompt)
            assert not submissions
            other = sign_in(browser, environment, password, site, 'two_member', '/agents')
            other.wait_for_load_state('networkidle')
            expect(other.get_by_role('button', name='科研写作与审校', exact=True)).to_have_count(0)
            expect(other.get_by_text('任务书撰写专家', exact=True)).to_have_count(0)
        finally:
            browser.close()


def panel_titles():
    return ['任务书撰写专家', '开题报告撰写专家', '项目文档撰写专家', '总结报告撰写专家', '证据审校与一致性检查专家']


def test_research_coverage_in_reopened_conversation(environment, owner_engine, monkeypatch, password, site):
    from tests.test_research_material_coverage import partial_delivery

    _, run = partial_delivery(environment, owner_engine, monkeypatch)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = sign_in(browser, environment, password, site, 'one_member', '/chat/' + run['conversation_id'])
            progress = page.get_by_label('科研附件读取情况', exact=True)
            expect(progress).to_contain_text('仅读取部分')
            progress.locator('summary').click()
            expect(progress).to_contain_text('已读第 1–10000 个字符')
            expect(progress).to_contain_text('未读第 10001–16007 个字符')
            expect(progress).to_contain_text('人工复核')
            capture(progress, 'attachment-coverage')
            page.set_viewport_size({'width': 375, 'height': 840})
            assert progress.evaluate('(e) => e.scrollWidth <= e.clientWidth + 1')
        finally:
            browser.close()
