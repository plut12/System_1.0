"""真实海工 API、审批和数据库验证。所有飞书传输在进程内替代。"""

import json
import secrets
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from app.api import integrations
from app.integrations import feishu_auth as auth
from app.integrations import work_apps as apps
from app.models.entities import AuditLog
from app.models.integrations import IntegrationAccount, IntegrationOperation
from app.services.integration_access import now, unseal
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.test_autonomous_tasks import setup
from tests.test_integration_api import BASE, configure, lookup, reply


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv('HAIGONG_FEISHU_MODE', 'personal')
    for suffix in ('CLIENT_ID', 'CLIENT_SECRET', 'REDIRECT_URI'):
        monkeypatch.delenv('HAIGONG_FEISHU_' + suffix, raising=False)
    queue = []

    def request(url, **args):
        assert queue, '不应请求上游服务'
        path, result = queue.pop(0)
        assert url == path
        return (result(args) if callable(result) else result), None

    monkeypatch.setattr(apps, '_request', request)
    yield queue
    assert not queue, '未完成计划内的请求'


def advance(member, operation):
    return member.post(f'{BASE}/operations/{operation}/feishu')


def test_personal_flow_reconnect_and_disconnect(environment, owner_engine, provider, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    other = environment.client('one_member')
    clock = now()
    monkeypatch.setattr(integrations, 'now', lambda: clock)
    actions = ['read_document', 'read_calendar']
    rev = configure(admin, 'feishu', approved_actions=actions)
    params = {'revision': rev, 'personal_app': True}
    endpoint = BASE + '/feishu/connect'
    assert lookup(member, 'feishu')['auth_mode'] == 'personal'
    assert 'action_scopes' not in lookup(member, 'feishu')
    scopes = lookup(admin, 'feishu', True)['action_scopes']
    assert set(scopes['send_self']) == {'im:message', 'im:message.send_as_user'}
    template = next(t for t in member.get(BASE + '/catalog').json()['templates'] if t['id'] == 'feishu')
    assert [e['action'] for e in template['examples']] == [
        'read_calendar',
        'read_document',
    ]
    assert member.post(endpoint, json={'revision': rev}).status_code == 422
    device, application, token, login_device = [secrets.token_urlsafe(32) for _ in range(4)]
    user = 'ou_' + secrets.token_hex(16)
    client = secrets.token_hex(12)
    register = {'device_code': device, 'user_code': secrets.token_hex(6), 'interval': 3}
    provider.append((auth.REGISTER, register))
    start = member.post(endpoint, json=params)
    assert start.status_code == 200 and 'no-store' in start.headers['cache-control']
    ident = start.json()['operation_id']
    assert start.json()['stage'] == 'register'
    assert advance(other, ident).status_code == 404
    assert advance(admin, ident).status_code == 404
    assert advance(member, ident).json()['stage'] == 'register'  # 过早轮询不访问服务方。
    clock += timedelta(seconds=4)
    provider.append((auth.REGISTER, {'error': 'slow_down'}))
    assert advance(member, ident).json()['interval'] == 8
    clock += timedelta(seconds=9)
    provider.append(
        (
            auth.REGISTER,
            {
                'client_secret': application,
                'client_id': client,
                'user_info': {'open_id': user, 'tenant_brand': 'feishu'},
            },
        )
    )

    def login(args):
        assert set(args['body']['scope'].split()) == set(auth.scopes(actions).split())
        code = secrets.token_hex(6)
        return {
            'device_code': login_device,
            'interval': 3,
            'user_code': code,
            'verification_uri_complete': auth.ACCOUNTS + auth.VERIFY + '?user_code=' + code,
        }

    def finish():
        provider.extend(
            [
                (
                    auth.TOKEN,
                    {
                        'access_token': token,
                        'scope': auth.scopes(actions),
                        'expires_in': 7200,
                    },
                ),
                (
                    apps.FEISHU + '/authen/v1/user_info',
                    {'code': 0, 'data': {'name': '验收成员', 'open_id': user}},
                ),
            ]
        )

    provider.append((auth.DEVICE, login))
    second = advance(member, ident)
    assert second.json()['stage'] == 'login' and lookup(member, 'feishu')['connection'] is None
    finish()
    clock += timedelta(seconds=4)
    result = advance(member, ident)
    assert result.json()['status'] == 'done' and advance(member, ident).json()['status'] == 'done'
    bound = lookup(member, 'feishu')
    assert bound['connection']['status'] == 'connected'
    with Session(owner_engine) as db:
        op = db.get(IntegrationOperation, UUID(ident))
        assert op.ciphertext is None
        account = db.scalar(select(IntegrationAccount).where(IntegrationAccount.owner_id == op.owner_id))
        assert unseal(account)['feishu_app']['secret'] == application
        audit = list(db.scalars(select(AuditLog.details).where(AuditLog.org_id == op.org_id)))
        exposed = str(
            [
                start.json(),
                second.json(),
                result.json(),
                bound,
                audit,
                account.ciphertext,
            ]
        )
        assert not any(value in exposed for value in (application, device, login_device, client, token, user))
    # Reuse only the same member's encrypted app. Cancelling must not replace the old binding.
    provider.append((auth.DEVICE, login))
    retry = member.post(endpoint, json=params).json()
    assert retry['stage'] == 'login'
    retry_id = retry['operation_id']
    assert member.post(f'{BASE}/operations/{retry_id}/cancel').json()['status'] == 'cancelled'
    assert advance(member, retry_id).json()['status'] == 'cancelled'
    assert lookup(member, 'feishu')['connection'] == bound['connection']
    provider.append((auth.DEVICE, login))
    refresh = member.post(endpoint, json=params).json()['operation_id']
    finish()
    clock += timedelta(seconds=4)
    assert advance(member, refresh).json()['status'] == 'done'
    current = lookup(member, 'feishu')['connection']['id']
    assert current != bound['connection']['id']
    assert member.post(BASE + '/feishu/disconnect', json={'connection_id': current}).status_code == 200
    assert lookup(member, 'feishu')['connection'] is None
    with Session(owner_engine) as db:
        assert (
            db.scalar(
                select(IntegrationAccount).where(IntegrationAccount.binding == UUID(current))
            ).ciphertext
            is None
        )


def test_device_flow_policy_change_and_denial(environment, owner_engine, provider, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    clock = now()
    monkeypatch.setattr(integrations, 'now', lambda: clock)

    def start():
        rev = configure(admin, 'feishu', approved_actions=['read_tasks'])
        provider.append(
            (
                auth.REGISTER,
                {
                    'device_code': secrets.token_urlsafe(),
                    'user_code': secrets.token_hex(6),
                },
            )
        )
        return member.post(BASE + '/feishu/connect', json={'revision': rev, 'personal_app': True}).json()[
            'operation_id'
        ]

    ident = start()
    clock += timedelta(seconds=6)
    provider.append((auth.REGISTER, {'error': 'access_denied'}))
    denied = advance(member, ident).json()
    assert denied['status'] == 'expired' and denied['reason'] == 'denied'
    with Session(owner_engine) as db:
        assert db.get(IntegrationOperation, UUID(ident)).ciphertext is None
    previous, current = start(), start()
    assert advance(member, previous).json()['status'] == 'expired'
    configure(admin, 'feishu', approved_actions=['send_self'])
    assert advance(member, current).status_code == 409
    assert lookup(member, 'feishu')['connection'] is None


def test_web_flow_read_and_confirm_writes(environment, owner_engine, provider, monkeypatch):
    monkeypatch.setenv('HAIGONG_FEISHU_MODE', 'oauth')
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_ID', secrets.token_hex(10))
    monkeypatch.setenv('HAIGONG_FEISHU_CLIENT_SECRET', secrets.token_urlsafe())
    monkeypatch.setenv('HAIGONG_FEISHU_REDIRECT_URI', 'https://app.example.org/integrations/callback')
    admin, member, model, conv = setup(environment)
    actions = ['read_calendar', 'send_self', 'append_record']
    rev = configure(admin, 'feishu', approved_actions=actions, model_ids=[model['id']])
    start = member.post(BASE + '/feishu/connect', json={'revision': rev}).json()
    query = parse_qs(urlsplit(start['url']).query)
    assert query['scope'] == [auth.scopes(actions)]
    user = 'ou_' + secrets.token_hex(16)
    profile = (
        apps.FEISHU + '/authen/v1/user_info',
        {'code': 0, 'data': {'open_id': user}},
    )
    provider.extend(
        [
            (
                apps.FEISHU + '/authen/v2/oauth/token',
                {
                    'access_token': secrets.token_urlsafe(),
                    'expires_in': 7200,
                    'scope': query['scope'][0],
                },
            ),
            profile,
        ]
    )
    callback = member.post(
        BASE + '/callback',
        json={'code': secrets.token_urlsafe(), 'state': query['state'][0]},
    )
    assert callback.json()['operation_id'] == start['operation_id']
    binding = {'connection_id': lookup(member, 'feishu')['connection']['id']}
    assert (
        member.post(
            BASE + '/feishu/read',
            json={**binding, 'action': 'read_tasks', 'resource': 'mine'},
        ).status_code
        == 403
    )
    calendar = apps.FEISHU + '/calendar/v4/calendars/'
    # One preview and a fresh comparison at task submission.
    provider.extend(
        [
            (
                calendar + 'primary',
                {
                    'code': 0,
                    'data': {'calendars': [{'calendar': {'calendar_id': 'primary'}}]},
                },
            ),
            (
                calendar + 'primary/events/instance_view',
                {'code': 0, 'data': {'items': []}},
            ),
        ]
        * 2
    )
    source = member.post(
        BASE + '/feishu/read',
        json={**binding, 'action': 'read_calendar', 'resource': '2026-12-14'},
    )
    assert '没有日程' in source.json()['text']
    task = member.post(
        f'/api/v1/conversations/{conv}/task-runs',
        json={
            'content': '核对当天日程',
            'client_request_id': str(uuid4()),
            'integration_source_id': source.json()['id'],
        },
    )
    assert task.status_code == 201
    message = reply(member, environment.accounts['one_member'], owner_engine)
    preview = BASE + '/feishu/preview'
    base = 'https://tenant.feishu.cn/base/abcdefgh?table=tblOne&view=vewTwo'
    for action, target, content in [
        ('send_self', 'self', '仅发给本人'),
        ('append_record', base, '{"结论":"已核对"}'),
    ]:
        payload = {
            **binding,
            'action': action,
            'target': target,
            'content': content,
            'message_id': message,
            'client_request_id': str(uuid4()),
        }
        invalid = member.post(preview, json={**payload, 'target': 'another'})
        assert invalid.status_code == 422
        row = member.post(preview, json=payload).json()
        assert row['target'] == target and row['content'] == content
        assert row['connection_id'] == binding['connection_id']
        confirm = BASE + '/operations/' + row['id'] + '/confirm'
        assert member.post(confirm, json={'digest': '0' * 64}).status_code == 409

        def write(args, action=action, row=row, content=content):
            if action == 'send_self':
                sent = args['body']
                assert sent['uuid'] == row['id'] and sent['receive_id'] == user
                assert json.loads(sent['content'])['text'] == content
                return {'code': 0, 'data': {'message_id': 'om_confirmed'}}
            assert args['params']['client_token'] == row['id'] and args['body']['fields'] == json.loads(
                content
            )
            return {'code': 0, 'data': {'record': {'record_id': 'recConfirmed'}}}

        if action == 'send_self':
            provider.extend([profile, (apps.FEISHU + '/im/v1/messages', write)])
        else:
            provider.append((apps.FEISHU + '/bitable/v1/apps/abcdefgh/tables/tblOne/records', write))
        for _ in range(2):
            assert member.post(confirm, json={'digest': row['digest']}).json()['status'] == 'done'
    # A same-name account with a different provider identifier cannot receive this draft.
    stale = member.post(
        preview,
        json={
            **binding,
            'action': 'send_self',
            'target': 'self',
            'content': '另一条待确认消息',
            'message_id': message,
            'client_request_id': str(uuid4()),
        },
    ).json()
    provider.append(
        (
            apps.FEISHU + '/authen/v1/user_info',
            {
                'code': 0,
                'data': {'open_id': 'ou_' + secrets.token_hex(16)},
            },
        )
    )
    blocked = member.post(BASE + '/operations/' + stale['id'] + '/confirm', json={'digest': stale['digest']})
    assert blocked.json()['status'] == 'blocked'
    assert lookup(member, 'feishu')['connection']['status'] == 'expired'
    assert member.post(BASE + '/feishu/disconnect', json=binding).status_code == 200
    assert member.get(BASE + '/sources/' + source.json()['id']).status_code == 403
