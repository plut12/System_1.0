"""只在隔离测试组织运行。以生产构建验证内置来源、团队发布与成员草稿。"""
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from app.core.config import get_settings
from tests.browser_catalog_layout_publish import site
from tests.browser_research_experts import capture, sign_in


TEAMS = ('立项与开题论证团', '实施与中期检查团', '结题与验收团')
INITIATION_MEMBERS = ('科研选题与需求分析专家', '文献调研与综述撰写专家', '项目申报书撰写专家',
                      '任务书撰写专家', '开题报告撰写专家', '证据审校与一致性检查专家')


def button(page, name):
    return page.get_by_role('button', name=name, exact=True)


def review_and_publish(editor):
    preview = editor.get_by_role('region', name='目录预览', exact=True)
    source = preview.get_by_label('专家包来源', exact=True)
    scope = editor.get_by_role('region', name='发布范围', exact=True)
    posts = []

    def record(request):
        path = urlsplit(request.url).path
        if request.method == 'POST' and path.endswith('/publish'):
            posts.append(path)

    editor.on('request', record)
    button(editor, '目录同步').click()
    expect(source).to_have_value('folder')
    expect(preview).to_have_attribute('aria-busy', 'false')
    expect(preview.locator('article')).to_have_count(0)
    expect(button(editor, '核对发布范围')).to_be_disabled()
    for value, label in [('folder', '组织目录'), ('research', '科研项目'), ('special', '专题资料研究'), ('teams', '科研协作')]:
        expect(source.locator(f'option[value="{value}"]')).to_have_text(label)

    def select(group, count):
        with editor.expect_response(f'**/admin/expert-bundles/{group}/preview') as result:
            source.select_option(group)
        assert result.value.status == 200
        plan = result.value.json()
        assert len(plan['items']) == count and all(item['action'] == 'create' for item in plan['items'])
        expect(preview).to_have_attribute('aria-busy', 'false')
        expect(preview.locator('article')).to_have_count(count)
        for item in plan['items']:
            expect(preview.get_by_role('article', name=item['name'], exact=True)).to_contain_text(item['key'])
        return plan

    select('core', 5)
    expect(preview).to_contain_text('原 ID')
    expect(preview).to_contain_text('project-evidence-audit')
    expect(preview).to_contain_text('files:write')
    capture(preview, 'bundled-core-preview')
    select('research', 7)
    expect(preview).to_contain_text('科研选题与需求分析专家')
    select('special', 4)
    expect(preview).not_to_contain_text('project-topic')
    expect(preview).to_contain_text('history-editions')
    button(editor, '核对发布范围').click()
    expect(scope.get_by_role('listitem')).to_have_count(4)
    expect(scope).to_contain_text('research-equipment')
    button(editor, '返回预览').click()
    expect(preview).to_have_attribute('aria-busy', 'false')
    with editor.expect_response('**/admin/catalog-folders/preview') as folder:
        source.select_option('folder')
    assert folder.value.status == 200 and folder.value.json()['items'] == []
    expect(preview.locator('article')).to_have_count(0)
    expect(button(editor, '核对发布范围')).to_be_disabled()
    plan = select('teams', 3)
    assert {item['name'] for item in plan['items']} == set(TEAMS)
    expect(preview).not_to_contain_text('history-editions')
    button(editor, '核对发布范围').click()
    expect(scope.get_by_role('listitem')).to_have_count(3)
    for name in TEAMS:
        expect(scope).to_contain_text(name)
    expect(scope).not_to_contain_text('research-equipment')
    expect(scope).to_contain_text(plan['digest'])
    assert not posts
    capture(scope, 'bundled-team-review')
    with editor.expect_response('**/admin/expert-bundles/teams/publish') as result:
        button(editor, '确认发布 3 项').click()
    assert result.value.request.post_data_json == {'expected_digest': plan['digest']}
    assert result.value.status == 200 and result.value.json()['published'] == 3
    expect(scope).to_be_hidden()
    assert posts == ['/api/v1/admin/expert-bundles/teams/publish']


@pytest.mark.current_experts
def test_bundled_team_publication_and_draft(environment, password, site, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), 'catalog_folders_root', str(tmp_path))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            editor = sign_in(browser, environment, password, site, 'one_admin', '/admin/agents-skills')
            review_and_publish(editor)
            member = sign_in(browser, environment, password, site, 'one_member', '/agents')
            member.wait_for_load_state('networkidle')
            # 只发布团队，成员副本和另外两组单专家不应成为独立入口。
            for name in (*TEAMS, *INITIATION_MEMBERS, '历史文本与版本校勘专家'):
                expect(button(member, '查看' + name)).to_have_count(0)
            groups = member.get_by_role('group', name='专家目录分组')
            button(groups, '专家团').click()
            for name in TEAMS:
                expect(button(member, '查看' + name)).to_be_visible()
            button(member, '查看' + TEAMS[0]).click()
            detail = member.get_by_role('dialog', name=TEAMS[0], exact=True)
            expect(detail).to_contain_text('受控并行')
            expect(detail.get_by_text('团队负责人', exact=True)).to_be_visible()
            expect(detail.get_by_text('立项与开题负责人', exact=True)).to_be_visible()
            expect(detail).to_contain_text('团队成员')
            for name in INITIATION_MEMBERS:
                expect(detail.get_by_text(name, exact=True)).to_be_visible()
            detail.get_by_text('按材料填写任务', exact=True).click()
            detail.get_by_label('任务文种', exact=True).select_option('批复后开题联审')
            detail.get_by_label('项目名称', exact=True).fill('旧刊题录校订')
            detail.get_by_label('材料来源与版本', exact=True).fill('虚构批复 V2 第三条')
            prompt = detail.get_by_label('对话草稿', exact=True).input_value()
            assert all(text in prompt for text in ('批复后开题联审', '旧刊题录校订', '虚构批复 V2 第三条'))
            capture(detail.locator('.task-guide'), 'bundled-team-form')
            submissions = []
            member.on('request', lambda req: submissions.append(urlsplit(req.url).path) if req.method == 'POST'
                      and urlsplit(req.url).path.endswith(('/conversations', '/task-runs', '/messages')) else None)
            button(detail, '带入对话草稿').click()
            expect(member.locator('#chat-input')).to_have_value(prompt)
            expect(member.get_by_role('group', name='当前专家', exact=True)).to_contain_text(TEAMS[0])
            member.wait_for_load_state('networkidle')
            assert not submissions

            other = sign_in(browser, environment, password, site, 'two_member', '/agents')
            other.wait_for_load_state('networkidle')
            button(other.get_by_role('group', name='专家目录分组'), '专家团').click()
            for name in TEAMS:
                expect(button(other, '查看' + name)).to_have_count(0)
        finally:
            browser.close()
