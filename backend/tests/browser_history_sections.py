"""通过实际历史 API、PostgreSQL 和 Chromium 验证首页两类历史的分页与导航。"""
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from playwright.sync_api import expect
from sqlalchemy.orm import Session

from app.models.entities import Conversation, Message
from app.models.workspaces import ProjectWorkspace
from tests.browser_project_workspaces import ARTIFACTS, isolated_http, workbench, workspace


def seed_history(engine, member, *, now=None, task_prefix='独立任务'):
    now = now or datetime.now(UTC)
    with Session(engine) as db, db.begin():
        spaces = []
        for index in range(27):
            name = f'海试项目 {index+1:02}'
            space = ProjectWorkspace(org_id=member.org_id, owner_id=member.member_id,
                name=name, name_key=name, creation_name=name, client_request_id=uuid4(),
                last_used_at=now - timedelta(minutes=index))
            spaces.append(space)
        db.add_all(spaces)
        db.flush()
        for space, prefix, count in [(None, task_prefix, 52), (spaces[0], '设计复核', 27)]:
            for index in range(count):
                chat = Conversation(id=uuid4(), org_id=member.org_id, owner_id=member.member_id,
                    title=f'{prefix} {index+1:02}', project_workspace_id=space.id if space else None,
                    updated_at=now-timedelta(minutes=index))
                db.add(chat)
                db.flush()
                db.add(Message(org_id=member.org_id, conversation_id=chat.id, role='user', content='测试材料'))


def check_pages(region, rows, total, paging=None):
    controls = paging if paging is not None else region
    more = controls.get_by_role('button', name=re.compile('查看更多'))
    collapse = controls.get_by_role('button', name='收起', exact=True)
    shown = 5
    expect(rows).to_have_count(shown)
    expect(collapse).to_have_count(0)
    while shown < total:
        expect(more).to_contain_text(str(total-shown))
        more.click()
        shown = min(total, shown+20)
        expect(rows).to_have_count(shown)
        expect(collapse).to_be_visible()
    expect(more).to_have_count(0)
    collapse.click()
    expect(rows).to_have_count(5)
    expect(collapse).to_have_count(0)
    expect(more).to_contain_text(str(total-5))


def check_history_scroll(sidebar):
    viewport = sidebar.locator('.history-list')
    search = sidebar.get_by_role('button', name='搜索会话与归档', exact=True)
    tasks = sidebar.get_by_role('region', name='任务', exact=True)
    heading = tasks.get_by_role('heading')
    first_row = tasks.get_by_role('link').first
    viewport.evaluate('el => el.scrollTop = 0')
    search_top = search.bounding_box()['y']
    row_top = first_row.bounding_box()['y']
    viewport.evaluate('el => el.scrollTop = 160')
    distance = viewport.evaluate('el => el.scrollTop')
    assert distance == 160
    assert abs(search.bounding_box()['y'] - search_top) < 1
    assert abs(heading.bounding_box()['y'] - viewport.bounding_box()['y']) < 1
    assert abs(first_row.bounding_box()['y'] - row_top + distance) < 1


def test_history_hover_card_for_tasks_and_workspace_chats(workbench, environment, owner_engine):
    page, _ = workbench
    prefix = '汇总海上试验记录并核对所有测点的采集时间和异常情况'
    title = prefix + ' 01'
    seed_history(owner_engine, environment.accounts['one_member'], task_prefix=prefix,
                 now=datetime(2025, 12, 31, 16, 1, 2, tzinfo=UTC))
    page.route('**/api/v1/workspaces/local-desktop', lambda route: route.fulfill(json={'available': False}))
    cdp = page.context.new_cdp_session(page)
    cdp.send('Emulation.setTimezoneOverride', {'timezoneId': 'UTC'})
    page.reload()
    sidebar = page.locator('.desktop-sidebar')
    task = sidebar.get_by_role('link', name=title, exact=True)
    more = sidebar.get_by_role('button', name=title + ' 的更多操作', exact=True)
    chat = sidebar.get_by_role('link', name='设计复核 01', exact=True)
    card = page.locator('.history-hover-card')
    expect(chat).to_be_visible()
    details = []
    page.on('request', lambda req: details.append(req.url) if re.search(
        r'/api/v1/conversations/[0-9a-f-]{36}(?:[/?]|$)', req.url) else None)

    task.hover()
    page.wait_for_timeout(200)
    expect(card).to_be_hidden()
    expect(card).to_be_visible(timeout=2000)
    expect(card).to_have_attribute('role', 'tooltip')
    assert card.evaluate('el => !el.closest("#app")')
    for text in [title, '网页端', '日常办公', '更新于 2026/01/01 00:01:02']:
        expect(card).to_contain_text(text)
    expect(card).not_to_contain_text('所属空间')
    box, side = card.bounding_box(), sidebar.bounding_box()
    assert box and side and abs(box['width'] - 272) < 1
    assert box['x'] >= side['x'] + side['width'] - 1
    card.hover()
    page.wait_for_timeout(600)
    expect(card).to_be_visible()
    page.keyboard.press('Escape')
    expect(card).to_be_hidden()

    chat.hover()
    expect(card).to_contain_text('设计复核 01')
    expect(card).to_contain_text('所属空间')
    expect(card).to_contain_text('海试项目 01')
    page.mouse.move(800, 50)
    expect(card).to_be_hidden()
    more.press('Shift+Tab')
    expect(task).to_be_focused()
    expect(card).to_contain_text(title)
    page.keyboard.press('Tab')
    expect(more).to_be_focused()
    page.keyboard.press('Enter')
    expect(page.get_by_role('menu', name='会话操作 ' + title)).to_be_visible()
    expect(card).to_be_hidden()
    page.keyboard.press('Escape')
    assert not details

    page.set_viewport_size({'width': 375, 'height': 812})
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    page.get_by_role('button', name='打开导航').click()
    mobile = page.locator('.n-drawer').get_by_role('link', name=title, exact=True)
    mobile.scroll_into_view_if_needed()
    box = mobile.bounding_box()
    assert box
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{
        'x': box['x'] + box['width'] / 2, 'y': box['y'] + box['height'] / 2,
    }]})
    page.wait_for_timeout(650)
    expect(card).to_be_hidden()
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchCancel', 'touchPoints': []})


def test_workspace_heading_expands_every_page_and_keeps_section_toggle_separate(workbench, environment, owner_engine):
    page, _ = workbench
    seed_history(owner_engine, environment.accounts['one_member'])
    page.reload()
    sidebar = page.locator('.desktop-sidebar')
    section = sidebar.get_by_role('region', name='空间', exact=True)
    heading = section.get_by_role('button', name='空间（27）', exact=True)
    expand = section.get_by_role('button', name='展开所有工作空间')
    collapse = section.get_by_role('button', name='折叠所有工作空间')
    folders = section.locator('.ws-history-name')
    branches = section.locator('.ws-history-chats')
    expect(folders).to_have_count(5)
    expect(branches).to_have_count(1)
    expect(section.locator('.ws-heading-action').first).to_be_hidden()
    heading.hover()
    expect(expand).to_be_visible()
    expand.click()
    expect(folders).to_have_count(27)
    expect(branches).to_have_count(27)
    expect(heading).to_have_attribute('aria-expanded', 'true')
    expect(section.get_by_role('link')).to_have_count(5)
    expect(sidebar.get_by_role('region', name='任务', exact=True).get_by_role('link')).to_have_count(5)
    collapse.click()
    expect(branches).to_have_count(0)
    expect(folders).to_have_count(27)
    expect(heading).to_have_attribute('aria-expanded', 'true')
    heading.click()
    expect(folders.first).to_be_hidden()
    heading.press('Tab')
    expect(expand).to_be_focused()
    page.keyboard.press('Enter')
    expect(heading).to_have_attribute('aria-expanded', 'true')
    expect(branches).to_have_count(27)
    folders.first.click()
    expect(branches).to_have_count(26)
    heading.hover()
    expect(expand).to_be_visible()
    page.set_viewport_size({'width': 375, 'height': 812})
    page.get_by_role('button', name='打开导航').click()
    drawer = page.locator('.n-drawer')
    expect(drawer.get_by_role('button', name='新建工作空间', exact=True)).to_be_visible()
    drawer.get_by_role('button', name='展开所有工作空间').click()
    drawer.get_by_role('button', name='折叠所有工作空间').click()
    expect(drawer.locator('.ws-history-chats')).to_have_count(0)


def test_task_and_workspace_history_pagination(workbench, environment, owner_engine):
    page, _ = workbench
    seed_history(owner_engine, environment.accounts['one_member'])
    page.reload()
    sidebar = page.locator('.desktop-sidebar')
    tasks = sidebar.get_by_role('region', name='任务', exact=True)
    spaces = sidebar.get_by_role('region', name='空间', exact=True)
    project = spaces.get_by_role('region', name='海试项目 01的会话', exact=True)
    expect(tasks.get_by_role('heading')).to_contain_text('52')
    expect(spaces.get_by_role('heading').first).to_contain_text('27')
    check_pages(tasks, tasks.get_by_role('link'), 52)
    expect(tasks.get_by_role('link').first).to_contain_text('独立任务 01')
    check_pages(project, project.get_by_role('link'), 27)
    expect(project.get_by_role('link').first).to_contain_text('设计复核 01')
    folders = spaces.get_by_role('button', name=re.compile(r'^海试项目 \d+$'))
    check_pages(spaces, folders, 27, spaces.locator(':scope > div > .history-paging'))
    expect(tasks.get_by_role('link', name=re.compile('设计复核'))).to_have_count(0)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    # 让侧栏回到初始位置，截图同时显示首页底框及任务、空间两组。
    sidebar.locator('.history-list').evaluate('el => el.scrollTop = 0')
    page.screenshot(path=str(ARTIFACTS/'home-history-desktop.png'))

    tasks.get_by_role('button', name=re.compile('查看更多')).click()
    expect(tasks.get_by_role('link')).to_have_count(25)
    check_history_scroll(sidebar)
    tasks.get_by_role('button', name='收起', exact=True).evaluate(
        "button => button.scrollIntoView({block: 'center'})")
    page.screenshot(path=str(ARTIFACTS/'home-history-expanded.png'))
    page.set_viewport_size({'width': 375, 'height': 812})
    expect(page.locator('.ws-trigger')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.screenshot(path=str(ARTIFACTS/'home-history-mobile.png'))
    page.get_by_role('button', name='打开导航').click()
    drawer = page.locator('.n-drawer')
    mobile_tasks = drawer.get_by_role('region', name='任务', exact=True)
    mobile_project = drawer.get_by_role('region', name='海试项目 01的会话', exact=True)
    expect(mobile_tasks.get_by_role('link')).to_have_count(25)
    check_history_scroll(drawer)
    mobile_tasks.get_by_role('button', name='收起', exact=True).click()
    check_pages(mobile_tasks, mobile_tasks.get_by_role('link'), 52)
    expect(mobile_project.get_by_role('link')).to_have_count(5)
    link = mobile_project.get_by_role('link', name='设计复核 01', exact=True)
    target = link.get_attribute('href')
    link.click()
    page.wait_for_url('**'+target)
    expect(drawer).to_be_hidden()
    expect(page.get_by_role('button', name='打开空间文件与产物', exact=True)).to_be_visible()
    expect(page.locator('.ws-trigger')).to_have_count(0)


def test_archived_project_and_chat_remain_findable(workbench):
    page, client = workbench
    ident = workspace(client, '归属验收项目')
    space_url = '/api/v1/workspaces/' + ident
    created = client.post('/api/v1/conversations', json={'title': '海况讨论', 'project_workspace_id': ident})
    created.raise_for_status()
    chat_url = '/api/v1/conversations/' + created.json()['id']
    client.post(chat_url+'/messages', json={'content': '整理试验记录'}).raise_for_status()
    title = client.get(chat_url).json()['title']
    sidebar = page.locator('.desktop-sidebar')
    tasks = sidebar.get_by_role('region', name='任务', exact=True)
    spaces = sidebar.get_by_role('region', name='空间', exact=True)

    def set_archived(value):
        revision = client.get(space_url).json()['revision']
        client.patch(space_url, json={'expected_revision': revision, 'archived': value}).raise_for_status()
        page.reload()

    set_archived(True)
    expect(tasks.get_by_role('link', name=title, exact=True)).to_be_visible()
    expect(spaces.get_by_role('button', name='归属验收项目', exact=True)).to_have_count(0)
    set_archived(False)
    expect(spaces.get_by_role('link', name=title, exact=True)).to_be_visible()
    expect(tasks.get_by_role('link', name=title, exact=True)).to_have_count(0)
    client.delete(chat_url).raise_for_status()
    page.reload()
    expect(spaces.get_by_role('button', name='归属验收项目', exact=True)).to_be_visible()
    expect(sidebar.get_by_role('link', name=title, exact=True)).to_have_count(0)
    sidebar.get_by_role('button', name='搜索会话与归档').click()
    page.get_by_role('button', name='已归档', exact=True).click()
    page.get_by_role('textbox', name='搜索会话标题').fill(title)
    expect(page.get_by_role('button', name='恢复会话 '+title)).to_be_visible()


def test_section_toggles_and_task_row_actions(workbench, isolated_http):
    page, member = workbench
    project_id = workspace(member, '侧栏项目')
    created = member.post('/api/v1/conversations', json={'title': '侧栏任务'})
    created.raise_for_status()
    chat_id = created.json()['id']
    chat_api = f'/api/v1/conversations/{chat_id}'
    member.post(chat_api + '/messages', json={'content': '演练侧栏操作'}).raise_for_status()
    member.patch(chat_api, json={'title': '侧栏任务'}).raise_for_status()
    page.reload()

    sidebar = page.locator('#desktop-navigation')
    tasks = sidebar.get_by_role('region', name='任务', exact=True)
    spaces = sidebar.get_by_role('region', name='空间', exact=True)
    task_toggle = tasks.get_by_role('button', name=re.compile('^任务（'))
    space_toggle = spaces.get_by_role('button', name=re.compile('^空间（'))
    task = tasks.get_by_role('link', name='侧栏任务', exact=True)
    project = spaces.get_by_role('button', name='侧栏项目', exact=True)
    page.mouse.move(700, 50)
    expect(task_toggle.locator('svg')).to_have_css('opacity', '0')
    task_toggle.hover()
    expect(task_toggle.locator('svg')).to_have_css('opacity', '1')
    task_toggle.click()
    expect(task_toggle).to_have_attribute('aria-expanded', 'false')
    expect(task).to_be_hidden()
    expect(project).to_be_visible()
    task_toggle.press('Enter')
    expect(task).to_be_visible()
    space_toggle.click()
    expect(project).to_be_hidden()
    expect(task).to_be_visible()
    space_toggle.press('Space')
    expect(project).to_be_visible()

    more = tasks.get_by_role('button', name='侧栏任务 的更多操作', exact=True)
    date = task.locator('time')
    page.mouse.move(700, 50)
    expect(more).to_have_css('opacity', '0')
    expect(date).to_be_visible()
    task.hover()
    expect(more).to_have_css('opacity', '1')
    expect(date).to_be_hidden()
    more.click()
    menu = page.get_by_role('menu', name='会话操作 侧栏任务')
    expect(menu).to_be_visible()
    expect(more).to_have_attribute('aria-expanded', 'true')
    expect(date).to_be_hidden()
    assert page.url.rstrip('/') == isolated_http
    page.keyboard.press('Escape')
    expect(menu).to_be_hidden()
    more.focus()
    more.press('Enter')
    expect(menu).to_be_visible()
    page.keyboard.press('ArrowDown')
    page.keyboard.press('Enter')
    title = page.get_by_role('textbox', name='会话标题')
    expect(title).to_have_value('侧栏任务')
    title.fill('侧栏任务已重命名')
    page.get_by_role('button', name='保存', exact=True).click()
    more = tasks.get_by_role('button', name='侧栏任务已重命名 的更多操作', exact=True)
    expect(tasks.get_by_role('link', name='侧栏任务已重命名', exact=True)).to_be_visible()
    assert member.get(chat_api).json()['title'] == '侧栏任务已重命名'

    menu = page.get_by_role('menu', name='会话操作 侧栏任务已重命名')
    tasks.get_by_role('link', name='侧栏任务已重命名', exact=True).hover()
    more.click()
    with page.context.expect_page() as opened:
        menu.get_by_role('menuitem', name='在新标签页打开', exact=True).click()
    opened.value.wait_for_url('**/chat/' + chat_id)
    expect(opened.value.get_by_role('article', name='我的消息')).to_contain_text('演练侧栏操作')
    expect(opened.value.locator('.ws-trigger')).to_have_count(0)
    expect(opened.value.get_by_role('button', name='执行权限：默认权限')).to_be_visible()
    opened.value.close()
    assert page.url.rstrip('/') == isolated_http

    tasks.get_by_role('link', name='侧栏任务已重命名', exact=True).hover()
    more.click()
    menu.get_by_role('menuitem', name='移入工作空间', exact=True).click()
    page.wait_for_url('**/chat/' + chat_id)
    picker = page.get_by_role('dialog', name='选择工作空间')
    picker.get_by_role('button', name='侧栏项目', exact=True).click()
    page.get_by_role('button', name='移动当前会话', exact=True).click()
    page.get_by_role('button', name='确认移动', exact=True).click()
    expect(page.get_by_role('button', name='打开空间文件与产物', exact=True)).to_be_visible()
    expect(page.locator('.ws-trigger')).to_have_count(0)
    assert member.get(chat_api).json()['project_workspace_id'] == project_id

    expect(tasks.get_by_role('link', name='侧栏任务已重命名', exact=True)).to_have_count(0)
    project.hover()
    desktop_branch = spaces.get_by_role('region', name='侧栏项目的会话', exact=True)
    desktop_branch.get_by_role('link', name='侧栏任务已重命名', exact=True).hover()
    desktop_branch.get_by_role('button', name='侧栏任务已重命名 的更多操作', exact=True).click()
    menu.get_by_role('menuitem', name='查看空间文件与产物', exact=True).click()
    expect(page.get_by_role('button', name='空间文件', exact=True)).to_be_visible()
    page.keyboard.press('Escape')
    expect(page.get_by_role('button', name='空间文件', exact=True)).to_be_hidden()

    page.set_viewport_size({'width': 375, 'height': 812})
    touch = page.context.new_cdp_session(page)
    touch.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    page.get_by_role('button', name='打开导航').click()
    drawer = page.locator('.n-drawer')
    mobile_spaces = drawer.get_by_role('region', name='空间', exact=True)
    mobile_toggle = mobile_spaces.get_by_role('button', name=re.compile('^空间（'))
    expect(mobile_toggle.locator('svg')).to_have_css('opacity', '1')
    mobile_toggle.click()
    expect(mobile_spaces.get_by_role('button', name='侧栏项目', exact=True)).to_be_hidden()
    mobile_toggle.click()
    branch = mobile_spaces.get_by_role('region', name='侧栏项目的会话', exact=True)
    more = branch.get_by_role('button', name='侧栏任务已重命名 的更多操作', exact=True)
    expect(more).to_have_css('opacity', '1')
    more.scroll_into_view_if_needed()
    box = more.bounding_box()
    assert box
    touch.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{
        'x': box['x'] + box['width'] / 2, 'y': box['y'] + box['height'] / 2,
    }]})
    touch.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    menu.get_by_role('menuitem', name='归档', exact=True).click()
    page.get_by_role('button', name='取消', exact=True).click()
    expect(branch.get_by_role('link', name='侧栏任务已重命名', exact=True)).to_be_visible()
    more.click()
    menu.get_by_role('menuitem', name='归档', exact=True).click()
    page.get_by_role('button', name='归档', exact=True).click()
    page.wait_for_url(isolated_http + '/')
    expect(drawer).to_be_hidden()
    assert member.get(chat_api).status_code == 404
