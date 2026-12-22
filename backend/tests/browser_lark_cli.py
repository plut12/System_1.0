"""Chromium + real backend, worker and official offline CLI. No live account or model."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from playwright.sync_api import expect

from app.integrations import lark_runtime
from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_autonomous_tasks import (
    PLAN,
    get,
    isolated_worker,
    reply,
    respond,
    setup,
    work,
)
from tests.test_chat_runs import mocked
from tests.test_integration_api import configure
from tests.test_lark_combined import SEND_AS_USER, combined_fakes, staged_login
from tests.test_lark_tasks import cli, connect

__all__ = ['cli', 'isolated_http', 'workbench']
_REAL_RUN = lark_runtime.run
_REAL_AVAILABLE = lark_runtime.available


def rotate_in_model_library(browser, admin, model, origin):
    """在隔离管理员窗口走显式核准路径，使用随机测试输入。"""
    page = browser.new_page(viewport={'width': 1440, 'height': 950}, reduced_motion='reduce')
    page.context.route('**/*', lambda route: route.continue_()
                       if urlsplit(route.request.url).netloc == urlsplit(origin).netloc else route.abort())
    page.context.add_cookies([{'name': 'hg_refresh', 'value': admin.cookies['hg_refresh'],
                               'domain': '127.0.0.1', 'path': '/api/v1/auth'}])
    try:
        page.goto(origin + '/models')
        page.get_by_role('article', name=model['name'], exact=True).get_by_role('button', name='编辑').click()
        editor = page.locator('.model-editor-modal')
        choice = editor.get_by_role('checkbox', name='同时重新核准飞书使用此模型，保留现有连接')
        expect(choice).to_have_count(0)
        editor.get_by_label('API Key', exact=True).fill(secrets.token_urlsafe())
        expect(choice).not_to_be_checked()
        choice.click()
        expect(choice).to_be_checked()
        name = editor.get_by_role('textbox', name='模型名称', exact=True)
        name.fill('another-model')
        expect(choice).to_have_count(0)
        name.fill(model['model_name'])
        expect(choice).not_to_be_checked()
        choice.click()
        with page.expect_response(lambda r: r.request.method == 'PATCH' and r.url.endswith(model['id'])) as res:
            editor.get_by_role('button', name='保存', exact=True).click()
        assert res.value.status == 200
        expect(editor).to_have_count(0)
    finally:
        page.close()


@pytest.mark.parametrize('entry,recover', [('lark-openapi-explorer', False), ('lark-shared', False), ('lark-shared', True)])
def test_offline_schema_browser(
    environment, owner_engine, monkeypatch, workbench, isolated_http, tmp_path, cli, entry, recover
):
    assert _REAL_AVAILABLE(), '请先安装已锁定版本的官方 CLI'
    profile, _, _ = cli
    monkeypatch.setenv('HAIGONG_LARK_HOME', str(tmp_path))
    directory = tmp_path / profile
    directory.mkdir(mode=0o700)
    (directory / '.haigong').touch()
    (directory / 'config').mkdir()
    (directory / 'work').mkdir(mode=0o500)
    verified = []
    phases = []

    def actual_schema(credential, args, *, write=False):
        phases.append('schema')
        assert args == ['schema', 'calendar.events.get'] and credential == profile and not write
        result = _REAL_RUN(credential, args, write=False)
        assert result['name'] == 'calendar events get'
        assert 'event_id' in result['inputSchema']['properties']['params']['required']
        verified.append(True)
        return result

    monkeypatch.setattr(lark_runtime, 'run', actual_schema)
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', model_ids=[model['id']])
    connect(member, rev)
    page, _ = workbench
    page.context.route(
        '**/*',
        lambda route: (
            route.continue_()
            if urlsplit(route.request.url).netloc == urlsplit(isolated_http).netloc
            else route.abort()
        ),
    )

    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    page.goto(isolated_http + '/agents?tab=tools')
    button('查看飞书详情').click()
    button('官方技能 · 28').click()
    expect(page.locator('.feishu-skills .results button')).to_have_count(28)
    page.emulate_media(color_scheme='dark')
    artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'feishu-connector'
    artifacts.mkdir(exist_ok=True, parents=True)
    prompt = '查询获取单个日程的官方参数，不读取日程内容'
    if entry == 'lark-shared':
        page.locator('.feishu-dialog').get_by_role('button', name='去试试', exact=True).click()
        expect(button('移除飞书连接器')).to_be_visible()
        expect(page.locator('.sources')).to_have_count(0)
        draft = page.get_by_role('textbox', name='输入内容', exact=True)
        expect(draft).not_to_have_value('')
        draft.fill(prompt)
        page.reload()
        expect(draft).to_have_value(prompt)
        expect(button('移除飞书连接器')).to_be_visible()
    else:
        page.screenshot(path=artifacts / 'cli-integrated.png', animations='disabled')
        button('选择开放接口查询').click()
        request = page.get_by_label('飞书任务要求')
        request.fill(prompt)
        if button('切换到规划模式').is_visible():
            button('切换到规划模式').click()
        button('预览飞书技能').click()
        button('用于本次任务').click()
    with page.expect_response(
        lambda res: res.url.endswith('/task-runs') and res.request.method == 'POST'
    ) as call:
        button('规划并执行').click()
    assert call.value.status == 201
    ident = call.value.json()['id']
    isolated_worker(monkeypatch, environment)
    if recover:
        mocked(monkeypatch, lambda request: httpx.Response(401))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(work, owner_engine).result(65)
        failed = get(member, ident)
        assert failed['last_error_code'] == 'MODEL_AUTH_FAILED' and not verified
        expect(button('换模型重新起草')).to_be_visible(timeout=12000)
        url = page.url
        button('换模型重新起草').click()
        expect(draft).to_have_value(prompt)
        expect(page.locator('.chat-composer')).to_contain_text('选择模型')
        # 只有管理员明确认可同一模型的密钥变更才保留本次连接。
        rotate_in_model_library(page.context.browser, admin, model, isolated_http)
        original = get(member, ident)
        assert not original['can_retry'] and original['feishu_redraft']['model_changed']
        page.goto(url)
        expect(button('用新配置重新起草')).to_be_visible()
        expect(button('从检查点重试')).to_have_count(0)
        expect(page.locator('.task-failure')).to_contain_text('旧模型配置未通过认证')
        expect(page.locator('.task-failure')).to_contain_text('尚未执行飞书操作')
        page.locator('.task-failure').screenshot(path=artifacts / 'cli-model-recovery.png', animations='disabled')
        button('用新配置重新起草').click()
        expect(draft).to_have_value(prompt)
        expect(button('移除飞书连接器')).to_be_visible()
        page.reload()
        expect(draft).to_have_value(prompt)
        expect(button('规划并执行')).to_be_enabled()
        assert not verified
        with page.expect_response(
            lambda res: res.url.endswith('/task-runs') and res.request.method == 'POST'
        ) as retry:
            button('规划并执行').click()
        assert retry.value.status == 201
        ident = retry.value.json()['id']
        assert ident != original['id'] and get(member, original['id'])['status'] == 'failed'

    def decide(request):
        data = json.loads(request.content)
        context = json.loads(data['messages'][1]['content'])
        phases.append('review' if '独立交付检查员' in data['messages'][0]['content'] else 'planning')
        assert context['request']['connector']['skill'] == entry
        if '独立交付检查员' in data['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if not context['tasks']:
            return reply({'action': 'plan', 'summary': '查询参数', 'tasks': PLAN})
        if not verified:
            return reply(
                {
                    'action': 'tool',
                    'name': 'lark_cli',
                    'summary': '查询官方接口结构',
                    'arguments': {'argv': ['schema', 'calendar.events.get']},
                }
            )
        if context['tasks'][0]['status'] != 'completed':
            assert 'calendar_id' in str(context['observations'])
            return reply(
                {
                    'action': 'update_tasks',
                    'summary': '完成',
                    'tasks': [{**context['tasks'][0], 'status': 'completed'}],
                }
            )
        return reply(
            {
                'action': 'reflect',
                'summary': '核对字段',
                'arguments': {'candidate': '必填参数为 calendar_id 和 event_id。'},
            }
        )

    mocked(monkeypatch, decide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(work, owner_engine).result(65)
        run = get(member, ident)
        if run['status'] == 'waiting_plan':
            respond(member, run, 'approve')
            pool.submit(work, owner_engine).result(65)
    result = get(member, ident)
    assert (result['status'], result['last_error_code']) == ('completed', None), (
        phases,
        verified,
        result.get('last_error_details'),
        [(a['name'], a['status']) for a in result['actions']],
    )
    assert verified == [True]


@pytest.mark.parametrize('partial', [True, False])
def test_search_then_confirm_message(environment, owner_engine, monkeypatch, workbench, isolated_http, cli, partial):
    """走真实浏览器审批界面。检索使用内存响应，飞书使用记录调用的假 CLI。"""
    admin, member, model, _ = setup(environment)
    rev = configure(admin, 'feishu', approved_actions=['lark-shared', 'lark-contact', 'lark-im'],
                    model_ids=[model['id']])
    if partial:
        cli[1]['granted_scopes'].remove(SEND_AS_USER)
    connect(member, rev)
    page, _ = workbench
    page.context.route('**/*', lambda route: route.continue_()
                       if urlsplit(route.request.url).netloc == urlsplit(isolated_http).netloc else route.abort())
    isolated_worker(monkeypatch, environment)
    _, identity, calls = cli
    queries = combined_fakes(monkeypatch, identity)
    artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'feishu-connector'
    artifacts.mkdir(exist_ok=True, parents=True)
    message = '本周 AI 研究动态\n[示例论文](https://example.test/recent)'

    def decide(request):
        data = json.loads(request.content)
        ctx = json.loads(data['messages'][1]['content'])
        if '独立交付检查员' in data['messages'][0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        if not ctx['tasks']:
            return reply({'action': 'plan', 'summary': '检索一周研究动态，整理后发送给本人', 'tasks': PLAN})
        if not queries:
            return reply({'action': 'tool', 'name': 'web_search', 'summary': '查找最近一周的 AI 论文',
                          'arguments': {'query': 'artificial intelligence', 'source': 'crossref'}})
        if not calls:
            return reply({'action': 'tool', 'name': 'lark_cli', 'summary': '发送本周 AI 研究摘要给本人',
                          'arguments': {'argv': ['im', '+messages-send', '--user-id', 'me', '--markdown', message]}})
        if ctx['tasks'][0]['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '完成',
                          'tasks': [{**PLAN[0], 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '核对回执', 'arguments': {'candidate': '已收到消息回执。'}})

    mocked(monkeypatch, decide)
    page.goto(isolated_http + '/agents?tab=tools')
    page.get_by_role('button', name='查看飞书详情', exact=True).click()
    if partial:
        expect(page.locator('.feishu-dialog').get_by_role('button', name='补充发送权限')).to_be_visible()
    page.locator('.feishu-dialog').get_by_role('button', name='去试试', exact=True).click()
    page.get_by_role('textbox', name='输入内容', exact=True).fill('帮我整理下最新一周AI资讯，通过飞书消息发送给我自己')
    with page.expect_response(lambda r: r.url.endswith('/task-runs') and r.request.method == 'POST') as call:
        page.get_by_role('button', name='规划并执行', exact=True).click()
    assert call.value.status == 201
    ident = call.value.json()['id']

    def step():
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(work, owner_engine).result(65)
        return get(member, ident)

    def confirm(button):
        with page.expect_response(lambda r: r.url.endswith(f'/{ident}/respond')) as approval:
            button.click()
        assert approval.value.status == 200
        return step()

    state = step()
    if state['status'] == 'waiting_plan':
        state = confirm(page.get_by_role('button', name='确认计划并执行', exact=True))
    assert state['status'] == 'waiting_tool' and not calls and not queries
    search = page.get_by_role('group', name='飞书任务公开检索确认')
    expect(search).to_contain_text('artificial intelligence', timeout=18000)
    expect(search).to_contain_text('北京时间')
    expect(search.get_by_role('button', name='本任务允许此工具')).to_have_count(0)
    search.screenshot(path=artifacts / 'public-search-review.png', animations='disabled')
    state = confirm(search.get_by_role('button', name='仅允许这次'))
    assert state['status'] == 'waiting_tool' and not calls and queries == ['api.crossref.org']
    page.reload()
    send = page.get_by_role('group', name='飞书操作确认')
    expect(send).to_contain_text('当前账号本人（演示成员）', timeout=18000)
    expect(send.locator('.feishu-body')).to_have_text(message)
    expect(send).to_contain_text('lark-im')
    if partial:
        cleaned = staged_login(monkeypatch, cli)
        expect(send).to_contain_text(SEND_AS_USER)
        expect(send.get_by_role('button', name='仅允许这次')).to_have_count(0)
        send.screenshot(path=artifacts / 'send-scope-needed.png', animations='disabled')
        send.get_by_role('button', name='补充发送权限').click()
        dialog = page.locator('.auth-info')
        expect(dialog).to_contain_text(SEND_AS_USER)
        expect(dialog).not_to_contain_text('--recommend')
        proceed = dialog.get_by_role('button', name='前往飞书授权')
        expect(proceed).to_be_disabled()
        dialog.get_by_role('checkbox').check()
        dialog.screenshot(path=artifacts / 'send-scope-consent.png', animations='disabled')
        proceed.click()
        expect(send.get_by_role('button', name='仅允许这次')).to_be_visible(timeout=14000)
        assert cleaned == ['old'] and not calls
        page.reload()
        expect(send.locator('.feishu-body')).to_have_text(message)
        assert get(member, ident)['status'] == 'waiting_tool' and queries == ['api.crossref.org']
    send.screenshot(path=artifacts / 'self-message-review.png', animations='disabled')
    assert not calls
    assert confirm(send.get_by_role('button', name='仅允许这次'))['status'] == 'completed'
    assert len(calls) == 1 and calls[0][1] is True and calls[0][0][3] == 'ou_test'
