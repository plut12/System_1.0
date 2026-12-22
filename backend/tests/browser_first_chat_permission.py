"""首页首次发送时延迟权限响应，验证 Ask 和 Plan 各只提交一次真实请求。"""
import asyncio
import re
from threading import Event
from uuid import UUID

import httpx
import pytest
from playwright.sync_api import Route, expect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Message
from tests.browser_project_workspaces import isolated_http, workbench, workspace
from tests.test_chat_runs import configured, mocked
from tests.test_execution_permissions import enable_full


@pytest.mark.parametrize(('mode', 'allow_read'), [('ask', True), ('plan', True), ('ask', False)])
def test_first_send_waits_for_permission(environment, isolated_http, workbench, monkeypatch, mode, allow_read):
    page, _ = workbench
    _, member, _, _ = configured(environment, 'api')
    release_answer = Event()

    async def answer(_):
        assert await asyncio.to_thread(release_answer.wait, 15)
        return httpx.Response(200, content=(
            'data: {"choices":[{"delta":{"content":"已收到"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n').encode())

    mocked(monkeypatch, answer)
    page.goto(isolated_http + '/?mode=' + mode)
    workspace_button = page.locator('.ws-trigger')
    expect(workspace_button).to_be_visible()
    prompt = '首次从首页提交'
    submit = page.get_by_role('button', name='发送消息' if mode == 'ask' else '规划并执行', exact=True)
    page.get_by_role('textbox', name='输入内容', exact=True).fill(prompt)
    expect(submit).to_be_enabled()

    permission_url = re.compile(r'/conversations/[^/]+/permission-mode$')
    run_url = re.compile(r'/conversations/[^/]+/' + ('runs' if mode == 'ask' else 'task-runs') + '$')
    held, submissions = [], []
    released = False
    def hold_permission(route):
        if not released:
            held.append(route)
        elif allow_read:
            route.continue_()
        else:
            route.fulfill(status=503, json={'detail': '暂时无法读取权限'})
    page.route(permission_url, hold_permission)
    page.on('request', lambda request: submissions.append(request.post_data_json)
            if request.method == 'POST' and run_url.search(request.url) else None)
    with page.expect_request(permission_url):
        submit.click()
    expect(page.locator('.permission-mode')).to_contain_text('读取权限')
    assert len(held) == 1 and not submissions
    released = True
    if not allow_read:
        hold_permission(held[0])
        expect(page.locator('.permission-mode')).to_contain_text('权限需刷新')
        page.wait_for_load_state('networkidle')
        assert not submissions
        expect(page.get_by_role('textbox', name='输入内容', exact=True)).to_have_value(prompt)
        expect(workspace_button).to_be_visible()
        return

    try:
        with page.expect_response(lambda response: response.request.method == 'POST' and run_url.search(response.url)):
            held[0].continue_()
        expect(page.locator('.chat-composer textarea')).to_have_value('')
        expect(workspace_button).to_have_count(0)
        if mode == 'ask':
            expect(page.get_by_role('button', name='停止生成', exact=True)).to_be_visible()
    finally:
        release_answer.set()
    if mode == 'ask':
        expect(page.get_by_text('已收到', exact=True)).to_be_visible()
    assert len(submissions) == 1
    assert submissions[0]['expected_permission_revision'] == 0 and submissions[0]['content'] == prompt
    conversation_id = page.url.rsplit('/', 1)[1]
    rows = member.get(f'/api/v1/conversations/{conversation_id}/messages').json()['items']
    assert [row['content'] for row in rows if row['role'] == 'user'] == [prompt]


def test_new_conversation_hides_workspace_after_first_save_with_stale_history(workbench):
    page, member = workbench
    page.locator('#desktop-navigation').get_by_role('button', name='新建会话').click()
    page.wait_for_url('**/chat/*')
    picker = page.locator('.ws-trigger')
    expect(picker).to_be_enabled()
    textbox = page.get_by_role('textbox', name='输入内容', exact=True)
    textbox.fill('保存第一条记录')
    expect(picker).to_be_visible()

    # 模拟回执已到达，但紧接着刷新的消息清单仍返回空页。
    messages = re.compile(r'/conversations/[^/]+/messages(?:\?.*)?$')

    def stale_history(route):
        if route.request.method == 'GET':
            route.fulfill(json={'items': [], 'total': 0, 'page': 1, 'page_size': 20})
        else:
            route.continue_()

    page.route(messages, stale_history)
    with page.expect_response(lambda response: response.request.method == 'POST' and messages.search(response.url)):
        page.get_by_role('button', name='保存想法', exact=True).click()
    expect(textbox).to_have_value('')
    page.wait_for_load_state('networkidle')
    expect(picker).to_have_count(0)
    conversation_id = page.url.rsplit('/', 1)[1]
    rows = member.get(f'/api/v1/conversations/{conversation_id}/messages').json()['items']
    assert [row['content'] for row in rows] == ['保存第一条记录']
    page.reload()
    expect(page.get_by_role('button', name='执行权限：默认权限', exact=True)).to_be_enabled()
    expect(picker).to_have_count(0)


@pytest.mark.parametrize(('mode', 'endpoint', 'button', 'initial_history_available', 'from_sidebar', 'restore'), [
    ('ask', 'runs', '发送消息', True, False, None),
    ('plan', 'task-runs', '规划并执行', True, False, 'reload'),
    ('ask', 'messages', '保存想法', True, False, 'reopen'),
    ('ask', 'runs', '发送消息', False, False, 'reload'),
    ('ask', 'runs', '发送消息', True, True, 'reopen'),
], ids=['ask', 'plan-reload', 'save-reopen', 'ask-no-history-reload', 'ask-sidebar-reopen'])
def test_first_submission_rejection_preserves_draft_workspace_and_retry(
        environment, isolated_http, workbench, monkeypatch, mode, endpoint, button,
        initial_history_available, from_sidebar, restore):
    page, member = workbench
    if endpoint != 'messages':
        configured(environment, 'api')
    space_name = '失败重试沿用空间'
    space_id = workspace(member, space_name)
    mocked(monkeypatch, lambda _: httpx.Response(200, content=(
        'data: {"choices":[{"delta":{"content":"已收到"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n').encode()))
    page.goto(isolated_http + '/?mode=' + mode)
    if from_sidebar:
        page.locator('#desktop-navigation').get_by_role('button', name='新建会话', exact=True).click()
        page.wait_for_url('**/chat/*')
    picker = page.locator('.ws-trigger')
    picker.click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=space_name, exact=True).click()
    expect(picker).to_have_text(space_name)
    prompt = '提交失败后保留这段输入'
    textbox = page.get_by_role('textbox', name='输入内容', exact=True)
    textbox.fill(prompt)
    submit = page.get_by_role('button', name=button, exact=True)
    submit_url = re.compile(rf'/api/v1/conversations/[^/]+/{endpoint}$')
    history_url = re.compile(r'/api/v1/conversations/[^/]+/messages(?:\?.*)?$')
    submissions = []

    def reject_first(route: Route) -> None:
        if route.request.method == 'POST':
            submissions.append((route.request.url, route.request.post_data_json))
            if len(submissions) == 1:
                route.fulfill(status=503, json={'error': {'message': '首条消息提交暂不可用'}})
                return
        route.fallback()

    def fail_history_after_rejection(route: Route) -> None:
        unavailable = len(submissions) == 1 or (not submissions and not initial_history_available)
        if route.request.method == 'GET' and unavailable:
            route.fulfill(status=503, json={'error': {'message': '消息历史暂不可用'}})
        else:
            route.continue_()

    page.route(history_url, fail_history_after_rejection)
    page.route(submit_url, reject_first)
    submit.click()
    expect(page.get_by_text('首条消息提交暂不可用', exact=True)).to_be_visible()
    if endpoint != 'messages':
        expect(page.locator('.message-thread .inline-error')).to_contain_text('消息历史暂不可用')
    expect(submit).to_be_enabled()
    expect(textbox).to_have_value(prompt)
    expect(picker).to_be_enabled()
    expect(picker).to_have_text(space_name)
    chat_url = page.url
    chat_api = '/api/v1/conversations/' + chat_url.rsplit('/', 1)[1]
    binding = member.get(chat_api).json()
    assert binding['project_workspace_id'] == space_id and binding['has_messages'] is False
    assert member.get(chat_api + '/messages').json()['total'] == 0

    draft_list = page.get_by_role('region', name='未发送草稿', exact=True)
    if restore == 'reload':
        page.reload()
    elif restore == 'reopen':
        page.get_by_role('link', name='工作台', exact=True).click()
        expect(page).to_have_url(isolated_http + '/')
        page.reload()
        expect(textbox).to_have_value('')
        draft_list.get_by_role('link', name=prompt, exact=True).click()
    if restore:
        expect(page).to_have_url(chat_url)
        expect(page.locator('.message-thread .inline-error')).to_contain_text('消息历史暂不可用')
        expect(textbox).to_have_value(prompt)
        expect(picker).to_be_enabled()
        expect(picker).to_have_text(space_name)
        expect(submit).to_be_enabled()

    submit.click()
    expect(textbox).to_have_value('')
    expect(picker).to_have_count(0)
    expect(page).to_have_url(chat_url)
    assert len(submissions) == 2 and submissions[0] == submissions[1]
    assert submissions[1][1]['expected_workspace_revision'] == binding['workspace_revision']
    saved = member.get(chat_api).json()
    assert saved['project_workspace_id'] == space_id and saved['has_messages'] is True
    assert [row['content'] for row in member.get(chat_api + '/messages').json()['items']
            if row['role'] == 'user'] == [prompt]
    if restore:
        page.get_by_role('link', name='工作台', exact=True).click()
        expect(page).to_have_url(isolated_http + '/')
        page.reload()
        expect(textbox).to_have_value('')
        expect(draft_list).to_have_count(0)


@pytest.mark.parametrize('from_sidebar', [False, True], ids=['home', 'sidebar'])
def test_first_workspace_stays_bound_for_followups_and_reopen(
        environment, owner_engine, workbench, monkeypatch, from_sidebar):
    page, member = workbench
    configured(environment, 'api')
    space_name = '首发与续发共用空间'
    space_id = workspace(member, space_name)
    mocked(monkeypatch, lambda _: httpx.Response(200, content=(
        'data: {"choices":[{"delta":{"content":"已收到"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n').encode()))
    page.reload()

    picker = page.locator('.ws-trigger')
    input_box = page.get_by_role('textbox', name='输入内容', exact=True)
    submit = page.get_by_role('button', name='发送消息', exact=True)
    if from_sidebar:
        page.locator('#desktop-navigation').get_by_role('button', name='新建会话', exact=True).click()
        page.wait_for_url('**/chat/*')
    draft_url = page.url
    input_box.fill('首条消息')
    picker.click()
    option = page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name=space_name, exact=True)
    if from_sidebar:
        binding = re.compile(r'/api/v1/conversations/[^/]+/workspace$')
        held = []
        page.route(binding, lambda route: held.append(route))
        with page.expect_request(binding) as requested:
            option.click()
        assert requested.value.method == 'PATCH'
        expect(submit).to_be_disabled()
        held[0].continue_()
        page.unroute(binding)
    else:
        option.click()
    expect(picker).to_have_text(space_name)
    expect(submit).to_be_enabled()
    submit.click()

    answer = page.get_by_text('已收到', exact=True)
    expect(answer).to_have_count(1)
    expect(picker).to_have_count(0)
    if from_sidebar:
        expect(page).to_have_url(draft_url)
    chat_url = page.url
    conversation_id = chat_url.rsplit('/', 1)[1]
    chat_api = f'/api/v1/conversations/{conversation_id}'
    assert member.get(chat_api).json()['project_workspace_id'] == space_id

    for index, prompt in enumerate(['当前页接着发送', '重新打开后发送'], start=2):
        if index == 3:
            page.get_by_role('link', name='工作台', exact=True).click()
            page.reload()
            expect(picker).to_be_visible()
            spaces = page.get_by_role('region', name='空间', exact=True)
            branch = spaces.get_by_role('region', name=space_name + '的会话', exact=True)
            branch.locator(f'a[href="/chat/{conversation_id}"]').click()
            expect(page).to_have_url(chat_url)
            expect(answer).to_have_count(2)
        expect(picker).to_have_count(0)
        expect(page.get_by_role('button', name='打开空间文件与产物', exact=True)).to_be_visible()
        input_box.fill(prompt)
        submit.click()
        expect(answer).to_have_count(index)
        expect(submit).to_be_visible()

    assert member.get(chat_api).json()['project_workspace_id'] == space_id
    with Session(owner_engine) as db:
        runs = db.scalars(select(Message).where(Message.conversation_id == UUID(conversation_id),
                                                Message.role == 'assistant')).all()
        assert len(runs) == 3
        assert all(run.run_details['_workspace_snapshot']['project_workspace_id'] == space_id for run in runs)


def test_home_permission_switch_applies_to_first_run_only_after_confirmation(
        environment, owner_engine, isolated_http, workbench):
    page, member = workbench
    configured(environment, 'api')
    space_id = workspace(member, '首轮规划资料')
    page.goto(isolated_http + '/?mode=plan')
    page.locator('.ws-trigger').click()
    page.get_by_role('dialog', name='选择工作空间').get_by_role('button', name='首轮规划资料', exact=True).click()
    trigger = page.get_by_role('button', name='执行权限：默认权限')
    toggle = page.get_by_role('switch', name='允许完全访问')
    trigger.click()
    expect(toggle).to_be_disabled()
    expect(page.get_by_text('组织未开放完全访问或当前角色未获授权')).to_be_visible()
    page.keyboard.press('Escape')
    enable_full(owner_engine, environment)
    created = []
    page.on('request', lambda req: created.append(req.post_data_json)
            if req.method == 'POST' and req.url.endswith('/api/v1/conversations') else None)
    trigger.click()
    toggle.click()
    expect(page.get_by_role('button', name='确认开启')).to_be_disabled()
    page.get_by_role('button', name='取消', exact=True).click()
    expect(trigger).to_be_focused()
    trigger.click()
    expect(toggle).not_to_be_checked()
    toggle.click()
    page.get_by_role('checkbox').check()
    page.get_by_role('button', name='确认开启').click()
    expect(page.get_by_role('button', name='执行权限：完全访问')).to_be_visible()
    assert not created
    page.get_by_role('textbox', name='输入内容').fill('验证当前权限用于首次规划')
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/task-runs')) as submitted:
        page.get_by_role('button', name='规划并执行').click()
    response = submitted.value
    assert len(created) == 1 and created[0]['permission_mode'] == 'full_access' and created[0]['acknowledged'] is True
    assert created[0]['project_workspace_id'] == space_id
    assert response.status == 201 and response.request.post_data_json['expected_permission_revision'] == 1
    assert response.json()['permission_snapshot']['mode'] == 'full_access'
    page.goto(isolated_http)
    expect(trigger).to_be_enabled()
