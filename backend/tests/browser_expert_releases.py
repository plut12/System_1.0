"""经真实浏览器核对首页专家草稿、版本绑定和首次提交恢复。"""
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser_first_chat_permission import enable_full
from tests.browser_project_workspaces import isolated_http, workbench, workspace
from tests.test_chat_runs import configured
from tests.test_expert_releases import new_agent, ok, preview

pytestmark = pytest.mark.current_experts


@pytest.mark.parametrize('touch', [False, True], ids=['mouse-and-keyboard', 'touch'])
def test_catalog_quick_summon(environment, isolated_http, workbench, touch):
    page, _ = workbench
    admin = environment.client('one_admin')
    for key, name, description, tags in [
        ('hover-reviewer', '论文审稿专家', '检查论文的研究问题、方法与论证。', ['论文审稿', '证据核查']),
        ('hover-writer', '论文写作专家', '协助规划论文结构并完善段落表达。', ['论文结构', '学术写作']),
        ('hover-materials', '资料整理专家', '整理多份文件并提炼关键信息。', ['文件整理', '要点提炼']),
    ]:
        agent = new_agent(admin, key=key, name=name, description=description, tags=tags)
        path, body = preview(admin, agent)
        ok(admin.post(path, json=body), 201)
    if touch:
        context = page.context.browser.new_context(
            viewport={'width': 375, 'height': 812}, has_touch=True,
            reduced_motion='reduce', storage_state=page.context.storage_state())
        page = context.new_page()
    page.goto(isolated_http + '/agents')
    posts = []
    page.on('request', lambda req: posts.append(req.url) if req.method == 'POST'
            and req.url.endswith(('/api/v1/conversations', '/task-runs', '/prepare')) else None)

    details = page.get_by_role('button', name='查看论文审稿专家', exact=True)
    card = details.locator('..')
    summon = card.get_by_role('button', name='召唤论文审稿专家', exact=True)
    other_details = page.get_by_role('button', name='查看论文写作专家', exact=True)
    other = other_details.locator('..').get_by_role('button', name='召唤论文写作专家', exact=True)
    dialog = page.get_by_role('dialog', name='论文审稿专家', exact=True)
    footer = details.get_by_text('发布 v1', exact=True)
    expect(card.locator('.catalog-add-button')).to_have_count(0)
    expect(details).to_be_visible()
    assert details.bounding_box() == card.bounding_box()
    if touch:
        assert page.evaluate('matchMedia("(pointer: coarse)").matches')
        expect(summon).to_have_css('opacity', '1')
        expect(other).to_have_css('opacity', '1')
        footer.tap()
        expect(dialog).to_be_visible()
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        summon.tap()
    else:
        expect(summon).to_have_css('opacity', '0')
        expect(summon).to_have_css('pointer-events', 'none')
        box = card.bounding_box()
        base_background = details.evaluate('(card) => getComputedStyle(card).backgroundColor')
        heading = details.locator('.catalog-expert-heading')
        card.hover()
        expect(summon).to_have_css('opacity', '1')
        expect(other).to_have_css('opacity', '0')
        expect(details).not_to_have_css('background-color', base_background)
        expect(heading).to_have_css('background-color', 'rgba(0, 0, 0, 0)')
        assert card.bounding_box() == box
        screenshot_dir = os.getenv('CATALOG_SUMMON_SCREENSHOTS')
        if screenshot_dir:
            page.screenshot(path=str(Path(screenshot_dir) / 'expert-catalog-full-card.png'))
        other_details.hover()
        expect(summon).to_have_css('opacity', '0')
        expect(other).to_have_css('opacity', '1')
        page.get_by_role('tab', name='Agent', exact=True).hover()
        expect(other).to_have_css('opacity', '0')

        details.focus()
        page.keyboard.press('Tab')
        expect(summon).to_be_focused()
        expect(summon).to_have_css('opacity', '1')
        page.keyboard.press('Shift+Tab')
        expect(details).to_be_focused()
        page.keyboard.press('Enter')
        expect(dialog).to_be_visible()
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        expect(page).to_have_url(isolated_http + '/agents')

        footer.hover()
        page.mouse.down()
        expect(heading).to_have_css('background-color', 'rgba(0, 0, 0, 0)')
        expect(details).not_to_have_css('background-color', base_background)
        page.mouse.up()
        expect(dialog).to_be_visible()
        dialog.get_by_role('button', name='收藏', exact=True).click()
        expect(dialog.get_by_role('button', name='已收藏', exact=True)).to_have_attribute('aria-pressed', 'true')
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        page.locator('.capability-header-actions').get_by_role('button', name=re.compile(r'^我的专家')).click()
        expect(details.get_by_text('已收藏', exact=True)).to_be_visible()
        expect(other_details).to_have_count(0)
        footer.click()
        dialog.get_by_role('button', name='已收藏', exact=True).click()
        expect(dialog.get_by_role('button', name='收藏', exact=True)).to_have_attribute('aria-pressed', 'false')
        page.keyboard.press('Escape')
        expect(page.get_by_text('打开专家详情即可收藏常用专家。', exact=True)).to_be_visible()
        page.locator('.catalog-view-tabs').get_by_role('button', name='专家', exact=True).click()
        page.get_by_role('tab', name='Agent', exact=True).click()
        card.hover()
        summon.click()

    expect(dialog).to_be_hidden()
    expect(page).to_have_url(isolated_http + '/')
    expect(page.get_by_role('group', name='当前专家', exact=True)).to_contain_text('论文审稿专家')
    assert not posts
    if touch:
        context.close()


@pytest.mark.parametrize('with_conversation', [False, True], ids=['homepage', 'empty-conversation'])
def test_switch_question_and_expert_in_place(environment, owner_engine, isolated_http, workbench, with_conversation):
    page, member = workbench
    admin, _, model, source = configured(environment, 'api')
    example = '按审稿要求检查论文结构和证据'
    reviewer = new_agent(admin, name='论文审稿专家', tags=['论文审稿', '毕业论文'], examples=[example])
    path, body = preview(admin, reviewer)
    release = ok(admin.post(path, json=body), 201)
    writer = new_agent(admin, key='scene-writer', name='论文写作专家', tags=['选题开题', '论文结构'])
    path, body = preview(admin, writer)
    ok(admin.post(path, json=body), 201)
    space_id = workspace(member, '论文资料')
    source_url = isolated_http + ('/chat/' + source if with_conversation else '/')
    if with_conversation:
        enable_full(owner_engine, environment)
        ok(member.patch('/api/v1/conversations/' + source + '/permission-mode', json={
            'permission_mode': 'full_access', 'expected_permission_revision': 0, 'acknowledged': True}))
    page.goto(source_url)
    requests = []
    page.on('request', lambda req: requests.append(req.post_data_json) if req.method == 'POST'
            and (req.url.endswith('/api/v1/conversations') or req.url.endswith('/task-runs')) else None)
    field = page.get_by_role('textbox', name='输入内容', exact=True)
    switcher = page.get_by_role('group', name='选择任务场景', exact=True)
    ask = switcher.get_by_role('button', name='问答', exact=True)
    expert = switcher.get_by_role('button', name='专家', exact=True)
    picker = page.locator('.ws-trigger')
    picker.click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name='论文资料', exact=True).click()
    expect(picker).to_have_text('论文资料')
    if with_conversation:
        page.set_viewport_size({'width': 375, 'height': 812})
    expect(ask).to_have_attribute('aria-pressed', 'true')
    field.fill('原有的任务草稿')
    expert.click()
    expect(expert).to_have_attribute('aria-pressed', 'true')
    expect(page).to_have_url(source_url)
    select = page.get_by_role('group', name='快速选择专家', exact=True)
    expect(select.get_by_role('button', name='选择专家 论文审稿专家', exact=True)).to_be_visible()
    expect(page.get_by_role('button', name='运行专家', exact=True)).to_be_disabled()
    field.press('Enter')
    expect(field).to_have_value('原有的任务草稿')
    page.get_by_role('button', name='添加资料', exact=True).click()
    expect(page.get_by_role('menuitem', name='添加文件', exact=True)).to_be_enabled()
    page.keyboard.press('Escape')
    page.get_by_label('上传会话附件', exact=True).set_input_files(
        {'name': '论文节选.txt', 'mimeType': 'text/plain', 'buffer': b'paper excerpt'})
    pending_attachment = page.get_by_role('button', name='移除附件 论文节选.txt', exact=True)
    expect(pending_attachment).to_be_visible()
    select.get_by_role('button', name='选择专家 论文审稿专家', exact=True).click()
    badge = page.get_by_role('group', name='当前专家', exact=True)
    expect(badge).to_contain_text('论文审稿专家')
    page.get_by_role('button', name=example, exact=True).click()
    expect(field).to_have_value('原有的任务草稿')

    ask.click()
    expect(ask).to_have_attribute('aria-pressed', 'true')
    expect(badge).to_have_count(0)
    expect(page.get_by_role('region', name='为你推荐', exact=True)).to_be_visible()
    page.reload()
    expect(ask).to_have_attribute('aria-pressed', 'true')
    expert.click()
    expect(badge).to_contain_text('论文审稿专家')
    expect(pending_attachment).to_be_visible()
    expect(picker).to_have_text('论文资料')
    expect(field).to_have_value('原有的任务草稿')
    page.get_by_role('button', name='全部专家', exact=True).click()
    modal = page.get_by_role('dialog', name='选择专家', exact=True)
    modal.get_by_role('radio', name='选择专家 论文写作专家', exact=True).locator('..').click()
    modal.get_by_role('button', name='确认选择', exact=True).click()
    expect(badge).to_contain_text('论文写作专家')
    select.get_by_role('button', name='选择专家 论文审稿专家', exact=True).click()
    field.fill('')
    page.get_by_role('button', name=example, exact=True).click()
    expect(field).to_have_value(example)
    expect(page).to_have_url(source_url)
    assert not requests
    screenshot_dir = os.getenv('HOME_EXPERT_SCENE_SCREENSHOTS')
    if screenshot_dir:
        name = 'expert-scene-mobile.png' if with_conversation else 'expert-scene-desktop.png'
        page.screenshot(path=str(Path(screenshot_dir) / name))

    with page.expect_response(lambda response: response.request.method == 'POST'
                              and response.url.endswith('/task-runs')) as submitted:
        page.get_by_role('button', name='运行专家', exact=True).click()
    response = submitted.value
    assert response.status == 201, response.text()
    assert len(requests) == 2
    create, task = requests
    assert create['agent_key'] == reviewer['key']
    assert create['model_config_id'] == model['id']
    assert create['project_workspace_id'] == space_id
    assert task['expected_expert_release_id'] == release['release_id']
    assert task['content'] == example and len(task['attachment_ids']) == 1
    if with_conversation:
        assert create['permission_mode'] == 'full_access'
        assert response.json()['permission_snapshot']['mode'] == 'full_access'
        assert ok(member.get('/api/v1/conversations/' + source))['has_messages'] is False
    expect(page.locator('.agent-chat-kicker')).to_contain_text('论文审稿专家')
    expect(switcher).to_have_count(0)


def test_published_expert_launch_from_catalog_and_composer(environment, isolated_http, workbench):
    page, member = workbench
    admin, _, model, _ = configured(environment, 'api')
    agent = new_agent(admin, examples=['逐条核对资料里的技术主张'])
    path, body = preview(admin, agent)
    published = ok(admin.post(path, json=body), 201)
    writer = new_agent(admin, key='release-writer', name='文稿写作')
    writer_path, writer_body = preview(admin, writer)
    ok(admin.post(writer_path, json=writer_body), 201)
    space_id = workspace(member, '专家首轮项目')
    creates, submissions = [], []

    def intercept(route):
        if route.request.method != 'POST':
            route.continue_()
            return
        response = route.fetch()
        assert response.status == 201, response.text()
        creates.append((route.request.post_data_json, response.json()))
        if len(creates) == 1:
            route.abort('failed')
        else:
            route.fulfill(response=response)

    def submit(route):
        if route.request.method == 'POST':
            submissions.append(route.request.post_data_json)
            if len(submissions) == 1:
                route.fulfill(status=503, json={'error': {'message': '首条专家任务暂不可用'}})
                return
        route.continue_()

    page.route('**/api/v1/conversations', intercept)
    page.route(re.compile(r'/api/v1/conversations/[^/]+/task-runs$'), submit)
    page.goto(isolated_http + '/')
    textbox = page.get_by_role('textbox', name='输入内容', exact=True)
    textbox.fill('原有首页草稿')
    picker = page.locator('.ws-trigger')
    picker.click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name='专家首轮项目', exact=True).click()
    page.get_by_label('上传会话附件', exact=True).set_input_files(
        {'name': '待审材料.txt', 'mimeType': 'text/plain', 'buffer': b'review fixture'})
    pending_attachment = page.get_by_role('button', name='移除附件 待审材料.txt', exact=True)
    expect(pending_attachment).to_be_visible()
    page.goto(isolated_http + '/agents')
    page.get_by_role('button', name='查看资料审校专家', exact=True).click()
    example = page.get_by_role('button', name='逐条核对资料里的技术主张', exact=True)
    page.get_by_role('button', name='召唤专家', exact=True).click()
    expect(page).to_have_url(isolated_http + '/')
    badge = page.get_by_role('group', name='当前专家', exact=True)
    expect(badge).to_contain_text('资料审校')
    expect(textbox).to_have_value('原有首页草稿')
    expect(picker).to_have_text('专家首轮项目')
    expect(pending_attachment).to_be_visible()
    page.reload()
    expect(badge).to_contain_text('资料审校')
    badge.get_by_role('button', name='当前专家：资料审校，更换或调整').click()
    page.get_by_role('menuitem', name=re.compile('^更换专家')).click()
    expert_picker = page.get_by_role('dialog', name='选择专家', exact=True)
    expert_picker.get_by_role('radio', name='选择专家 文稿写作', exact=True).locator('..').click()
    expert_picker.get_by_role('button', name='确认选择', exact=True).click()
    expect(badge).to_contain_text('文稿写作')
    expect(page).to_have_url(isolated_http + '/')
    expect(pending_attachment).to_be_visible()
    page.get_by_role('button', name='移除当前专家', exact=True).click()
    expect(badge).to_have_count(0)
    expect(textbox).to_have_value('原有首页草稿')
    textbox.fill('')

    page.goto(isolated_http + '/agents')
    page.get_by_role('button', name='查看资料审校专家', exact=True).click()
    example.click()
    expect(page).to_have_url(isolated_http + '/')
    expect(badge).to_contain_text('资料审校')
    expect(textbox).to_have_value('逐条核对资料里的技术主张')
    assert not creates and not submissions
    run = page.get_by_role('button', name='运行专家', exact=True)
    run.click()
    expect(page.get_by_text('无法连接服务，请检查后端是否启动', exact=True)).to_be_visible(timeout=15000)
    expect(page).to_have_url(isolated_http + '/')
    expect(textbox).to_have_value('逐条核对资料里的技术主张')
    run.click()
    expect(page).to_have_url(re.compile(r'/chat/[0-9a-f-]+$'))
    assert page.url == isolated_http + '/chat/' + creates[0][1]['id']
    expect(page.locator('.agent-error')).to_contain_text('首条专家任务暂不可用')
    expect(textbox).to_have_value('逐条核对资料里的技术主张')
    expect(picker).to_have_text('专家首轮项目')
    expect(pending_attachment).to_be_visible()
    expect(page.locator('.agent-chat-kicker')).to_contain_text('v1')
    assert creates[0][0] == creates[1][0]
    assert creates[0][1]['id'] == creates[1][1]['id']
    assert creates[1][0]['model_config_id'] == model['id']
    assert creates[1][0]['project_workspace_id'] == space_id
    assert len(submissions) == 1
    page.reload()
    expect(textbox).to_have_value('逐条核对资料里的技术主张')
    expect(picker).to_have_text('专家首轮项目')
    assert len(submissions) == 1
    page.get_by_role('button', name='交给该专家分析', exact=True).click()
    expect(textbox).to_have_value('')
    assert submissions[0] == submissions[1]
    assert len(submissions[1]['attachment_ids']) == 1
    assert submissions[1]['expected_expert_release_id'] == published['release_id']
    assert ok(member.get('/api/v1/conversations/' + creates[1][1]['id']))['has_messages'] is True

    page.goto(isolated_http + '/')
    page.set_viewport_size({'width': 320, 'height': 812})
    page.get_by_role('textbox', name='输入内容', exact=True).fill('草稿由输入区交接')
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='选择专家', exact=True).click()
    page.get_by_role('button', name='浏览全部专家', exact=True).click()
    modal = page.get_by_role('dialog', name='选择专家', exact=True)
    expect(modal.get_by_role('radio', name='选择专家 资料审校', exact=True)).to_be_attached()
    modal.get_by_role('radio', name='选择专家 资料审校', exact=True).locator('..').click()
    modal.get_by_role('button', name='确认选择', exact=True).click()
    expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value('草稿由输入区交接')
    expect(page.locator('.agent-chat-kicker')).to_contain_text('v1')
    assert creates[2][1]['expert']['release_id'] == published['release_id'] == creates[1][1]['expert']['release_id']
    assert ok(member.get('/api/v1/conversations/' + creates[2][1]['id']))['has_messages'] is False


def test_empty_expert_catalog_preserves_ordinary_draft(workbench):
    page, _ = workbench
    field = page.get_by_role('textbox', name='输入内容', exact=True)
    field.fill('空专家目录下的普通草稿')
    switcher = page.get_by_role('group', name='选择任务场景', exact=True)
    switcher.get_by_role('button', name='专家', exact=True).click()
    expect(page.get_by_role('status').get_by_text('当前暂无可用专家', exact=True)).to_be_visible()
    expect(page.get_by_role('button', name='运行专家', exact=True)).to_be_disabled()
    switcher.get_by_role('button', name='问答', exact=True).click()
    expect(field).to_have_value('空专家目录下的普通草稿')
    page.get_by_role('button', name='添加资料', exact=True).click()
    page.get_by_role('menuitem', name='选择专家', exact=True).click()
    page.get_by_role('button', name='浏览全部专家', exact=True).click()
    modal = page.get_by_role('dialog', name='选择专家', exact=True)
    expect(modal.get_by_text('暂无可用专家', exact=True)).to_be_visible()
    expect(modal.get_by_role('button', name='确认选择', exact=True)).to_be_disabled()
    page.keyboard.press('Escape')
    expect(modal).to_be_hidden()
    expect(field).to_have_value('空专家目录下的普通草稿')


def test_imported_expert_display_and_native_team_on_desktop_and_mobile(environment, workbench, isolated_http):
    import os
    from pathlib import Path
    from tests.test_expert_teams import team
    from tests.test_workbuddy_packages import import_package

    page, _ = workbench
    admin, _, _, lead, _, _ = team(environment)
    root = Path(__file__).resolve().parents[2]
    for path, namespace in (
        ('artifacts/workbuddy-paper-reviewer/paper-review-1.0.0.zip', 'paper-review'),
        ('artifacts/workbuddy-integration/writing-expert-original.zip', 'thesis-writing-guide'),
    ):
        ok(import_package(admin, (root / path).read_bytes(), namespace=namespace), 201)

    page.goto(isolated_http + '/agents')
    review = page.get_by_role('button', name='查看论文审稿专家', exact=True)
    groups = page.get_by_role('group', name='专家目录分组', exact=True)
    experts = groups.get_by_role('button', name='专家', exact=True)
    teams = groups.get_by_role('button', name='专家团', exact=True)
    team_card = page.get_by_role('button', name='查看' + lead['name'], exact=True)
    expect(experts).to_have_attribute('aria-pressed', 'true')
    expect(groups.get_by_role('button', name=re.compile(r'^我的专家'))).to_have_count(0)
    expect(page.locator('.capability-header-actions').get_by_role('button', name=re.compile(r'^我的专家'))).to_be_visible()
    expect(page.get_by_role('combobox', name='专家类型', exact=True)).to_have_count(0)
    expect(page.get_by_role('combobox', name='目录排序', exact=True)).to_have_count(0)
    expect(review).to_contain_text('五维体检')
    expect(team_card).to_have_count(0)
    expect(review.locator('img')).to_have_js_property('complete', True)
    review.click()
    detail = page.get_by_role('dialog', name='论文审稿专家', exact=True)
    expect(detail.get_by_role('heading', name='论文审稿专家', exact=True)).to_have_count(1)
    expect(detail.get_by_role('button', name='召唤专家', exact=True)).to_be_visible()
    expect(detail.get_by_text('Horizon', exact=True)).to_be_visible()
    expect(detail.get_by_text('1.0.0', exact=True)).to_be_visible()
    expect(detail.get_by_text('executing', exact=True)).to_have_count(0)
    expect(detail.locator('img')).to_have_js_property('naturalWidth', 160)
    if directory := os.environ.get('EXPERT_DISPLAY_SCREENSHOTS'):
        page.screenshot(path=Path(directory) / 'expert-review-desktop.png')
    detail.get_by_role('button', name='本条请专家处理', exact=True).click()
    expect(detail.get_by_role('combobox', name='使用位置')).to_be_focused()
    page.keyboard.press('Escape')
    expect(detail).to_be_hidden()

    page.set_viewport_size({'width': 390, 'height': 760})
    page.get_by_role('button', name='查看论文写作专家', exact=True).click()
    detail = page.get_by_role('dialog', name='论文写作专家', exact=True)
    expect(detail.get_by_text('智能体造物局', exact=True)).to_be_visible()
    expect(detail.get_by_text('教育学习', exact=True)).to_be_visible()
    expect(detail.locator('img')).to_have_js_property('naturalWidth', 160)
    assert detail.evaluate('(el) => el.getBoundingClientRect().right <= innerWidth')
    assert detail.locator('.n-card-content').evaluate('(el) => el.scrollWidth <= el.clientWidth + 1')
    if directory := os.environ.get('EXPERT_DISPLAY_SCREENSHOTS'):
        page.screenshot(path=Path(directory) / 'expert-writing-mobile.png')
    page.set_viewport_size({'width': 390, 'height': 480})
    assert detail.locator('.n-card-content').evaluate('(el) => el.scrollHeight > el.clientHeight')
    page.keyboard.press('Escape')
    expect(detail).to_be_hidden()
    page.set_viewport_size({'width': 390, 'height': 760})
    search = page.get_by_role('textbox', name='搜索 Agent', exact=True)
    search.fill('论文审稿')
    expect(review).to_be_visible()
    teams.click()
    expect(teams).to_have_attribute('aria-pressed', 'true')
    expect(review).to_have_count(0)
    expect(page.get_by_role('heading', name='没有找到匹配内容')).to_be_visible()
    search.fill('')
    expect(team_card).to_be_visible()
    expect(page.get_by_role('button', name='查看论文写作专家', exact=True)).to_have_count(0)
    team_card.click()
    team_detail = page.get_by_role('dialog', name=lead['name'], exact=True)
    expect(team_detail.get_by_text('受控并行', exact=True)).to_be_visible()
    expect(team_detail.get_by_text('资料分类', exact=True)).to_be_visible()
    expect(team_detail.get_by_text('v1', exact=True)).to_be_visible()
    team_detail.get_by_role('button', name='本条请专家处理', exact=True).click()
    team_detail.get_by_role('button', name='带入草稿', exact=True).click()
    expect(page).to_have_url(isolated_http + '/')
    expect(page.locator('.turn-selection')).to_contain_text(lead['name'])


def test_admin_selects_members_and_evaluation_version_through_browser(environment, isolated_http):
    from playwright.sync_api import sync_playwright
    from tests.test_expert_teams import publish

    admin, _, _, _ = configured(environment, 'api')
    left = new_agent(admin, key='browser-source', name='浏览器资料专家')
    _, first = publish(admin, left)
    _, second = publish(admin, left)
    _, right = publish(admin, new_agent(admin, key='browser-check', name='浏览器核对专家'))
    lead = new_agent(admin, key='browser-team', name='浏览器主理人')

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 900}, reduced_motion='reduce')
        page.set_default_timeout(10000)
        page.context.add_cookies([{'name': 'hg_refresh', 'value': admin.cookies['hg_refresh'],
                                  'domain': '127.0.0.1', 'path': '/api/v1/auth'}])
        page.goto(isolated_http + '/admin/agents-skills', wait_until='domcontentloaded')
        page.get_by_role('button', name='版本 浏览器主理人', exact=True).click()
        panel = page.locator('.expert-release-dialog')
        picker = panel.locator('.n-form-item').filter(has_text='团队成员发布版本').locator('.n-base-selection')
        for opt in ('浏览器资料专家 · v1', '浏览器核对专家 · v1'):
            option = page.get_by_text(opt, exact=True).last
            if not option.is_visible():
                picker.click()
            option.click()
        panel.get_by_text('定义修订 1。发布会固定角色、关联 Skill 与工具范围。', exact=True).click()
        mode = panel.locator('.n-form-item').filter(has_text='成员执行方式').locator('.n-base-selection')
        mode.click()
        page.get_by_text('受控并行', exact=True).last.click()
        panel.get_by_role('button', name='预览变更', exact=True).click()
        panel.get_by_role('button', name='发布为默认版本', exact=True).click()
        expect(panel.get_by_role('status')).to_have_text('已发布 v1')
        releases = ok(admin.get(f'/api/v1/admin/agents/{lead["id"]}/releases'))['items']
        assert releases[0]['member_release_ids'] == [first['release_id'], right['release_id']]
        assert releases[0]['team_execution'] == 'parallel'

        with page.expect_response('**/api/v1/evaluations/options'):
            page.goto(isolated_http + '/admin/evaluations?agent=' + left['id'], wait_until='domcontentloaded')
        page.get_by_role('button', name='新建评测').click()
        picker = page.locator('.eval-modal label').filter(has_text='专家发布版本').locator('.n-base-selection')
        expect(picker).to_contain_text(f'v{second["release_no"]} · 浏览器资料专家')
        picker.click()
        page.get_by_text('v1 · 浏览器资料专家', exact=True).last.click()
        expect(picker).to_contain_text('v1 · 浏览器资料专家')
        browser.close()


def test_browser_renders_persisted_parallel_members(environment, owner_engine, isolated_http, workbench, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.modules.agents import loop_model
    from tests.test_autonomous_tasks import isolated_worker, work
    from tests.test_expert_teams import JOBS, coordinator, start, team

    page, _ = workbench
    _, member, model, lead, release, _ = team(environment)

    async def text_call(snapshot, instruction, task, context, **options):
        return {'content': task + '已核实'}

    monkeypatch.setattr(loop_model, 'text_call', text_call)
    coordinator(monkeypatch, JOBS)
    isolated_worker(monkeypatch, environment)
    run = start(member, model, lead, release)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(work, owner_engine).result(timeout=40)
    page.goto(isolated_http + '/chat/' + run['conversation_id'], wait_until='domcontentloaded')
    section = page.locator('details').filter(has=page.get_by_text('团队成员任务 · 已完成 3 / 3 项', exact=True))
    section.locator('summary').click()
    expect(section.get_by_text('资料分类 · merge', exact=True)).to_be_visible()
    expect(section).to_contain_text('依赖 classify、check')
