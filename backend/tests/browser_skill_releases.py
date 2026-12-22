"""Chromium acceptance for publication and version-bound first-message recovery."""
import io
import re
import zipfile

import pytest
from playwright.sync_api import expect

from tests.browser_project_workspaces import isolated_http, workbench, workspace
from tests.test_chat_runs import ask, configured, events
from tests.test_chat_skills import provider
from tests.test_definition_catalog import definitions, patch
from tests.test_expert_releases import ok
from tests.test_skill_releases import publish


@pytest.mark.parametrize('width', [1440, 320])
def test_skill_card_has_independent_detail_and_add_actions(isolated_http, workbench, width):
    page, _ = workbench
    page.set_viewport_size({'width': width, 'height': 900})
    page.goto(isolated_http + '/agents?tab=skills', wait_until='domcontentloaded')
    card = page.get_by_role('button', name='查看文稿提纲规划技能', exact=True)
    expect(card).to_be_visible()
    tile = page.locator('article.capability-skills').filter(has=card)
    add = tile.get_by_role('button', name='添加 文稿提纲规划', exact=True)
    expect(add).to_be_visible()
    expect(tile.get_by_role('button')).to_have_count(2)
    expect(card).to_have_attribute('aria-haspopup', 'dialog')

    card.hover()
    expect(card.locator('.catalog-detail-heading')).to_have_css('background-color', 'rgba(0, 0, 0, 0)')
    expect(tile).to_have_css('background-color', 'rgba(0, 0, 0, 0)')
    assert page.locator('.capability-grid').filter(has=card).evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')

    card.locator('.catalog-card-footer').click()
    dialog = page.get_by_role('dialog', name='文稿提纲规划', exact=True)
    expect(dialog).to_be_visible()
    dialog.get_by_role('button', name='添加到个人列表', exact=True).click()
    expect(dialog.get_by_role('button', name='从个人列表移除', exact=True)).to_be_visible()
    page.keyboard.press('Escape')
    expect(dialog).to_have_count(0)
    expect(card.get_by_text('已添加', exact=True)).to_be_visible()

    card.click(position={'x': 8, 'y': 8})
    expect(dialog).to_be_visible()
    page.keyboard.press('Escape')
    card.focus()
    card.press('Space')
    expect(dialog.get_by_role('button', name='在对话中使用', exact=True)).to_be_visible()
    dialog.get_by_role('button', name='从个人列表移除', exact=True).click()
    expect(dialog.get_by_role('button', name='添加到个人列表', exact=True)).to_be_visible()
    page.keyboard.press('Escape')
    add.click()
    expect(card.get_by_text('已添加', exact=True)).to_be_visible()
    expect(dialog).to_have_count(0)


def test_skill_detail_opens_example_as_a_version_bound_draft(environment, isolated_http, workbench, monkeypatch, tmp_path):
    page, member = workbench
    admin, _, _, chat_id = configured(environment, 'api')
    calls = []
    provider(monkeypatch, calls, 'api')
    assert events(ask(member, chat_id, '请简述巡检目标。'))[-1]['type'] == 'completed'
    label = '设备报告提纲'
    example = '为海工设备巡检报告拟定章节提纲，列出各节所需的证据。'
    private_instruction = '组织内部规程标记'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('SKILL.md', f'''---
name: equipment-outline
display_name_zh: {label}
version: "1.4.0"
description_zh: 整理巡检目标、设备状态和现场记录，规划报告章节。
examples_zh:
  - {example}
  - 按巡检记录梳理设备状态和异常现象，为每类问题安排核对顺序。
  - 为计划维护编制报告提纲，说明检查周期、责任人、需要补充的证据及验收依据。
---
{private_instruction}
''')
    package = '/api/v1/admin/capability-packages'
    files = {'file': ('outline.zip', buffer.getvalue(), 'application/zip')}
    preview = ok(admin.post(package + '/preview', files=files))
    imported = ok(admin.post(package, files=files, data={
        'expected_sha256': preview['package']['sha256'], 'skill_draft': 'true',
    }), 201)
    skill_id = imported['skills'][0]['id']
    release = publish(admin, ok(admin.get(f'/api/v1/admin/skills/{skill_id}')))
    page.goto(isolated_http + '/agents?tab=skills', wait_until='domcontentloaded')
    page.get_by_role('button', name=f'查看{label}技能', exact=True).click()
    dialog = page.get_by_role('dialog', name=label, exact=True)
    expect(dialog.get_by_role('heading', name=label, exact=True)).to_have_count(1)
    expect(dialog.get_by_role('button', name='在对话中使用', exact=True)).to_be_enabled()
    expect(dialog.get_by_text('发布 v1', exact=True)).to_be_visible()
    expect(dialog.get_by_text('导入实现包', exact=True)).to_be_visible()
    expect(dialog.get_by_text('源包 1.4.0', exact=True)).to_be_visible()
    expect(dialog.get_by_text(private_instruction)).to_have_count(0)
    button = dialog.get_by_role('button', name=example, exact=True)
    expect(button).to_be_visible()
    page.screenshot(path=tmp_path / 'skill-detail-desktop.png')

    page.set_viewport_size({'width': 320, 'height': 450})
    close = dialog.get_by_role('button', name='关闭技能详情', exact=True)
    expect(close).to_be_in_viewport()
    body = dialog.locator('.skill-detail-body')
    assert body.evaluate('(el) => el.scrollWidth <= el.clientWidth && el.scrollHeight > el.clientHeight')
    page.screenshot(path=tmp_path / 'skill-detail-narrow.png')
    dialog.get_by_role('combobox', name='使用位置').select_option(chat_id)
    button.click()
    expect(page).to_have_url(isolated_http + '/chat/' + chat_id)
    textbox = page.get_by_role('textbox', name='输入内容', exact=True)
    expect(textbox).to_have_value(example)
    saved_choice = page.evaluate('''() => Object.keys(sessionStorage)
        .filter(key => key.startsWith('haigong:conversation-draft:v1:'))
        .map(key => JSON.parse(sessionStorage.getItem(key)))
        .find(row => row.capability)?.capability.selection''')
    assert saved_choice['release_id'] == release['id']
    assert len(calls) == 1
    assert len(ok(member.get(f'/api/v1/conversations/{chat_id}/messages'))['items']) == 2


@pytest.mark.parametrize('reopen', [False, True], ids=['reload', 'sidebar-reopen'])
def test_outline_release_and_first_message_recovery(environment, isolated_http, workbench, monkeypatch, reopen):
    page, member = workbench
    admin, _, _, _ = configured(environment, 'api')
    skill = next(item for item in definitions(admin, 'skills') if item['key'] == 'manuscript-plan')
    label = skill['name']
    admin_context = page.context.browser.new_context(viewport={'width': 1280, 'height': 900})
    admin_context.add_cookies([{'name': 'hg_refresh', 'value': admin.cookies['hg_refresh'],
        'domain': '127.0.0.1', 'path': '/api/v1/auth'}])
    manage = admin_context.new_page()
    manage.set_default_timeout(12000)
    admin_url = isolated_http + '/admin/agents-skills?tab=skills'

    def publish_in_browser(number):
        manage.goto(admin_url, wait_until='domcontentloaded')
        manage.get_by_role('button', name=f'版本 {label}', exact=True).click()
        manage.get_by_role('button', name='预览发布', exact=True).click()
        expect(manage.get_by_text('查看待发布规程')).to_be_visible()
        manage.get_by_role('button', name='确认发布', exact=True).click()
        expect(manage.get_by_text(f'发布 v{number}', exact=True)).to_be_visible()
        return next(item for item in admin.get(f'/api/v1/admin/skills/{skill["id"]}/releases').json()['items']
                    if item['no'] == number)

    first = publish_in_browser(1)
    space_name = '提纲验收空间'
    space_id = workspace(member, space_name)
    calls = []
    provider(monkeypatch, calls, 'api')
    page.goto(isolated_http + '/?mode=ask', wait_until='domcontentloaded')
    picker = page.locator('.ws-trigger')
    picker.click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=space_name, exact=True).click()
    textbox = page.get_by_role('textbox', name='输入内容', exact=True)
    textbox.press('/')
    page.get_by_role('option', name=f'{label} 发布 v1', exact=True).click()
    settings = page.get_by_role('button', name=f'技能设置 {label}', exact=True)
    settings.click()
    page.get_by_role('button', name='设为会话默认', exact=True).click()
    expect(settings).to_have_attribute('title', re.compile(r'发布 v1 · 会话默认'))
    prompt = '为海工结构状态监测规划一份技术报告提纲'
    textbox.fill(prompt)
    submissions = []
    runs = re.compile(r'/api/v1/conversations/[^/]+/runs$')

    def reject_first(route):
        if route.request.method == 'POST':
            submissions.append(route.request.post_data_json)
            if len(submissions) == 1:
                route.fulfill(status=503, json={'error': {'message': '模拟首条消息提交失败'}})
                return
        route.continue_()

    page.route(runs, reject_first)
    button = page.get_by_role('button', name='运行技能', exact=True)
    button.click()
    expect(page.get_by_text('模拟首条消息提交失败', exact=True)).to_be_visible()
    chat_url = page.url
    api = '/api/v1/conversations/' + chat_url.rsplit('/', 1)[1]
    bound = member.get(api).json()
    assert bound['skill_release_id'] == first['id'] and bound['project_workspace_id'] == space_id
    assert not bound['has_messages'] and not calls

    patch(admin, 'skills', skill, instructions=skill['instructions'] + '\n\n浏览器第二版标记。')
    second = publish_in_browser(2)
    if reopen:
        page.get_by_role('link', name='工作台', exact=True).click()
        expect(page).to_have_url(isolated_http + '/')
        page.reload()
        page.get_by_role('region', name='未发送草稿').get_by_role('link', name=prompt, exact=True).click()
    else:
        page.reload()
    expect(page).to_have_url(chat_url)
    if reopen:
        page.set_viewport_size({'width': 320, 'height': 760})
    expect(textbox).to_have_value(prompt)
    expect(picker).to_have_text(space_name)
    settings.click()
    panel = page.get_by_role('dialog', name=f'{label}设置', exact=True)
    expect(panel).to_contain_text('发布 v1')
    expect(panel).to_contain_text('会话默认')
    page.keyboard.press('Escape')
    button.click()
    expect(page.get_by_text('这是按技能完成的结果。', exact=True)).to_be_visible()
    expect(textbox).to_have_value('')
    expect(picker).to_have_count(0)
    assert len(submissions) == 2 and submissions[0] == submissions[1]
    assert submissions[1]['skill_release_id'] == first['id']
    assert '浏览器第二版标记' not in calls[-1]['messages'][0]['content']
    expect(page.locator('.answer-skill')).to_contain_text('发布 v1')

    manage.get_by_role('button', name='激活发布 v1', exact=True).click()
    expect(manage.get_by_text('已启用发布 v1', exact=True)).to_be_visible()
    assert member.get(f'/api/v1/skills/{skill["id"]}').json()['release_id'] == first['id']
    manage.get_by_role('button', name='撤回发布 v2', exact=True).click()
    manage.get_by_role('textbox', name='撤回原因', exact=True).fill('浏览器退役验收')
    manage.get_by_role('button', name='确认撤回', exact=True).click()
    expect(manage.get_by_text('已撤回发布 v2', exact=True)).to_be_visible()
    releases = admin.get(f'/api/v1/admin/skills/{skill["id"]}/releases').json()
    assert any(item['id'] == second['id'] and item['revoked_at'] for item in releases['items'])
    admin_context.close()
