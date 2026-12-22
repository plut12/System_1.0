"""本地 Chromium → Vue 构建 → FastAPI → 隔离数据库，只有飞书端由夹具替代。"""

import secrets
from pathlib import Path
from urllib.parse import urlsplit

from app.integrations import feishu_auth as auth
from app.integrations import work_apps as apps
from playwright.sync_api import expect

from tests.browser_project_workspaces import isolated_http, workbench
from tests.test_autonomous_tasks import setup
from tests.test_feishu_api import provider
from tests.test_integration_api import configure, lookup

__all__ = ['isolated_http', 'provider', 'workbench']


def test_personal_authorization_and_calendar(environment, provider, workbench, isolated_http):
    admin, member, model, _ = setup(environment)
    page, _ = workbench
    actions = ['read_calendar', 'read_document', 'send_self', 'append_record']
    configure(admin, 'feishu', approved_actions=actions, model_ids=[model['id']])
    user = 'ou_' + secrets.token_hex(16)
    code = secrets.token_hex(6)
    provider.extend(
        [
            (
                auth.REGISTER,
                {'device_code': secrets.token_urlsafe(), 'user_code': secrets.token_hex(6), 'interval': 2},
            ),
            (
                auth.REGISTER,
                {
                    'client_id': secrets.token_hex(10),
                    'client_secret': secrets.token_urlsafe(),
                    'user_info': {'open_id': user, 'tenant_brand': 'feishu'},
                },
            ),
            (
                auth.DEVICE,
                {
                    'device_code': secrets.token_urlsafe(),
                    'user_code': code,
                    'interval': 2,
                    'verification_uri_complete': auth.ACCOUNTS + auth.VERIFY + '?user_code=' + code,
                },
            ),
            (
                auth.TOKEN,
                {'access_token': secrets.token_urlsafe(), 'scope': auth.scopes(actions), 'expires_in': 7200},
            ),
            (
                apps.FEISHU + '/authen/v1/user_info',
                {'code': 0, 'data': {'name': '演示账号', 'open_id': user}},
            ),
        ]
    )
    visited = []

    def route_request(route):
        url = urlsplit(route.request.url)
        if url.netloc == urlsplit(isolated_http).netloc:
            route.continue_()
        elif (url.netloc, url.path) in [('open.feishu.cn', '/page/cli'), ('accounts.feishu.cn', auth.VERIFY)]:
            visited.append(url.path)
            route.fulfill(content_type='text/html', body='<p>Local verification fixture</p>')
        else:
            route.abort()

    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    page.context.route('**/*', route_request)
    page.goto(isolated_http + '/agents?tab=tools')
    button('查看飞书详情').click()
    detail = page.locator('.feishu-dialog')
    detail.get_by_role('button', name='连接', exact=True).click()
    button('前往飞书确认个人应用').click()
    expect(detail).to_contain_text('演示账号', timeout=20_000)
    assert visited == ['/page/cli', auth.VERIFY] and not provider
    assert lookup(member, 'feishu')['connection']['status'] == 'connected'
    expect(detail.locator('.examples button')).to_have_count(4)
    expect(page.locator('.n-message').first).to_be_hidden()
    page.emulate_media(color_scheme='dark')
    artifacts = Path(__file__).resolve().parents[2] / 'artifacts' / 'feishu-connector'
    artifacts.mkdir(exist_ok=True, parents=True)
    page.screenshot(path=artifacts / 'integrated.png', animations='disabled')
    detail.get_by_text('查看我今天的飞书日历安排').click()
    button('切换到规划模式').click()
    page.locator('.sources input[type=date]').fill('2026-12-14')
    calendar = apps.FEISHU + '/calendar/v4/calendars/'
    provider.extend(
        [
            (
                calendar + 'primary',
                {'code': 0, 'data': {'calendars': [{'calendar': {'calendar_id': 'primary'}}]}},
            ),
            (
                calendar + 'primary/events/instance_view',
                {
                    'code': 0,
                    'data': {
                        'items': [
                            {
                                'summary': '模拟组会',
                                'start_time': {'date': '2026-12-14'},
                                'end_time': {'date': '2026-12-15'},
                            },
                        ]
                    },
                },
            ),
        ]
        * 2
    )
    button('仅读取此资料').click()
    expect(page.locator('.excerpt')).to_contain_text('模拟组会')
    button('用于本次任务').click()
    with page.expect_response(
        lambda resp: resp.url.endswith('/task-runs') and resp.request.method == 'POST'
    ) as result:
        button('规划并执行').click()
    assert result.value.status == 201 and not provider
    button('查看本次使用的资料').click()
    expect(page.locator('.source-review')).to_contain_text('模拟组会')
    page.goto(isolated_http + '/agents?tab=tools')
    button('查看飞书详情').click()
    button('解绑').click()
    button('确认解绑').click()
    expect(button('连接')).to_be_visible()
    assert lookup(member, 'feishu')['connection'] is None
