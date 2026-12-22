"""用户授权协议。所有临时身份在内存生成，严禁真实飞书请求。"""

import base64
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from app.integrations import feishu_auth as auth
from app.integrations import work_apps as apps
from app.integrations.work_apps import DESKTOP_CALLBACK

from tests.test_work_apps import body, fails, feishu, transport

__all__ = ['feishu', 'transport']


@pytest.fixture(autouse=True)
def no_local_apps(monkeypatch):
    monkeypatch.delenv('HAIGONG_FEISHU_MODE', raising=False)


def test_web_oauth_uses_only_approved_scopes(feishu, transport):
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    approved = ['read_document', 'read_wiki', 'send_self']
    url = apps.authorize(feishu, state, verifier, actions=approved)
    scopes = parse_qs(urlsplit(url).query)['scope'][0].split()
    assert sorted(scopes) == [
        'docx:document:readonly',
        'im:message',
        'im:message.send_as_user',
        'wiki:node:read',
    ]
    for scope in [None, apps.DOC_SCOPE]:
        transport.append(body({'code': 0, 'scope': scope}))
        with pytest.raises(apps.AdapterError, match=apps.MESSAGES['denied']):
            apps.exchange(feishu, secrets.token_urlsafe(), verifier, actions=approved)
    fails('denied', auth.scopes, ['not_declared'])
    fails('denied', auth.scopes, [])


def test_only_exact_desktop_callback(monkeypatch, feishu):
    monkeypatch.setenv('HAIGONG_FEISHU_REDIRECT_URI', DESKTOP_CALLBACK)
    monkeypatch.setenv('ENVIRONMENT', 'development')
    assert not auth.configured()
    monkeypatch.setenv('ENVIRONMENT', 'desktop')
    assert auth.configured()['auth_mode'] == 'oauth'
    for uri in (
        DESKTOP_CALLBACK.replace('18443', '8443'),
        DESKTOP_CALLBACK + '?test=1',
    ):
        monkeypatch.setenv('HAIGONG_FEISHU_REDIRECT_URI', uri)
        assert not auth.configured()
    monkeypatch.setenv('HAIGONG_FEISHU_MODE', 'personal')
    issues = []
    assert 'feishu' not in apps.services(issues=issues)
    assert any('不能混用' in text for text in issues)


def registration():
    return {
        'device_code': secrets.token_urlsafe(),
        'user_code': secrets.token_hex(5),
        'interval': 3,
    }


def identity():
    return {
        'client': secrets.token_hex(8),
        'secret': secrets.token_urlsafe(),
        'subject': secrets.token_hex(32),
    }


def test_cli_steps_pin_hosts_and_handle_slow_down(transport):
    start = registration()
    transport.append(body(start))
    challenge = auth.begin_registration()
    assert challenge['ttl'] == 600 and challenge['interval'] == 3
    assert challenge['url'].startswith('https://open.feishu.cn/page/cli?user_code=')
    actions = ['read_calendar']
    for reply in [
        body({}),
        body({'error': 'authorization_pending'}, 400),
        body({'error': 'slow_down'}, 400),
    ]:
        transport.append(reply)
        assert auth.poll(challenge, actions) is challenge
    assert challenge['interval'] == 8
    app = identity()
    user = 'ou_' + secrets.token_hex(16)
    transport.append(body({'user_info': {'open_id': user, 'tenant_brand': 'feishu'}}))
    assert auth.poll(challenge, actions) is challenge
    transport.append(body({'client_id': app['client'], 'client_secret': app['secret']}))
    transport.append(body({}, 503))
    fails('unavailable', auth.poll, challenge, actions)
    assert challenge['application']['subject'] == apps._digest(user)

    def begin(request):
        assert (
            request.headers['host'] == 'accounts.feishu.cn'
            and request.url.path == '/oauth/v1/device_authorization'
        )
        assert request.headers['authorization'].startswith('Basic ')
        assert (
            base64.b64decode(request.headers['authorization'][6:]).decode()
            == app['client'] + ':' + app['secret']
        )
        assert parse_qs(request.content.decode())['scope'] == [auth.scopes(actions)]
        return body({**registration(), 'verification_uri': auth.ACCOUNTS + auth.VERIFY})

    transport.append(begin)
    login = auth.poll(challenge, actions)
    assert login['stage'] == 'login' and login['ttl'] == 240
    assert urlsplit(login['url']).path == auth.VERIFY
    token = secrets.token_urlsafe()

    def issue(request):
        assert request.url.path == '/oauth/v3/token'
        assert parse_qs(request.content.decode())['grant_type'] == [
            'urn:ietf:params:oauth:grant-type:device_code'
        ]
        return body({'access_token': token, 'scope': auth.scopes(actions), 'expires_in': 7200})

    transport.extend([issue, body({}, 500)])
    fails('unavailable', auth.poll, login, actions)
    transport.append(body({'code': 0, 'data': {'open_id': user, 'name': '测试成员'}}))
    verified = auth.poll(login, actions)
    assert verified['subject'] == apps._digest(user) and verified['credential'] == token


@pytest.mark.parametrize(
    'fragment',
    [
        '/oauth/v1/device/verify?redirect_uri=other',
        '/oauth/v1/device/verify?user_code=wrong',
        '/oauth/v1/device/verify?flow_id=1&flow_id=2',
        '/oauth/v1/device/verify#fragment',
        '.other.example/oauth/v1/device/verify',
        '/other',
    ],
)
def test_reject_untrusted_confirmation_url(transport, fragment):
    transport.append(body({**registration(), 'verification_uri_complete': auth.ACCOUNTS + fragment}))
    fails('invalid', auth.begin_login, identity(), ['read_document'])


def test_registration_brand_identity_and_terminal_errors(transport):
    transport.append(body(registration()))
    challenge = auth.begin_registration()
    for reply, code in [
        ({'user_info': {'tenant_brand': 'lark'}}, 'denied'),
        ({'error': 'expired_token'}, 'expired'),
        ({'error': 'access_denied'}, 'denied'),
        (
            {
                'client_id': secrets.token_hex(8),
                'client_secret': secrets.token_urlsafe(),
            },
            'denied',
        ),
    ]:
        transport.append(body(reply))
        fails(code, auth.poll, challenge, ['read_document'])
    transport.extend(
        [
            body(
                {
                    'access_token': secrets.token_urlsafe(),
                    'scope': apps.DOC_SCOPE,
                    'expires_in': 100,
                }
            ),
            body({'code': 0, 'data': {'open_id': secrets.token_hex(8)}}),
        ]
    )
    login = {
        'stage': 'login',
        'device': secrets.token_urlsafe(),
        'application': identity(),
    }
    fails('denied', auth.poll, login, ['read_document'])
