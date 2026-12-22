"""飞书用户授权。两步个人应用流程与组织自建应用共用权限和用户身份核验。"""

import base64
import json
import os
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from app.integrations import feishu
from app.integrations import work_apps as apps
from app.integrations.work_apps import AdapterError, _check, _credential, _short

ACCOUNTS = 'https://accounts.feishu.cn'
REGISTER = ACCOUNTS + '/oauth/v1/app/registration'
DEVICE = ACCOUNTS + '/oauth/v1/device_authorization'
TOKEN = ACCOUNTS + '/oauth/v3/token'
VERIFY = '/oauth/v1/device/verify'
PERSONAL = 'personal'
CLI = 'cli'


def configured() -> dict | None:
    client, secret, redirect = (
        os.environ.get('HAIGONG_FEISHU_' + suffix, '')
        for suffix in ('CLIENT_ID', 'CLIENT_SECRET', 'REDIRECT_URI')
    )
    mode = os.environ.get('HAIGONG_FEISHU_MODE', 'oauth')
    try:
        if mode in (PERSONAL, CLI):
            # Never fall back to personal app registration on a malformed tenant configuration.
            _check(not any((client, secret, redirect)))
            description = '在飞书确认个人应用和账号后，按组织开放的范围使用。'
        else:
            _check(mode == 'oauth' and apps.IDENTIFIER.fullmatch(client))
            _credential(secret)
            apps.check_callback(redirect)
            description = '通过组织配置的飞书应用授权本人账号，按组织开放的范围使用。'
    except AdapterError:
        return None
    contract = [
        'feishu_user_v2',
        mode,
        client,
        redirect,
        [(a['key'], a['effect'], feishu.SCOPES[a['key']]) for a in feishu.ACTIONS],
    ]
    actions = [dict(a) for a in feishu.ACTIONS]
    if mode == CLI:
        from app.integrations import lark_catalog, lark_tools

        try:
            skills = lark_catalog.skills()
            lark_tools.commands()
        except (AdapterError, OSError, ValueError):
            # A missing or corrupt CLI package only disables this provider.
            return None
        description = '飞书官方 CLI 套件，提供消息、邮件、文档、表格、日程、会议等 28 个技能。按官方推荐范围授权，在管理员开放的范围内使用。'
        contract += ['lark-cli-1.0.100-v1', lark_catalog.revision(), lark_tools.revision()]
        actions.extend({
            'key': item['key'], 'name': item['title'], 'effect': 'read',
            'audience': '飞书技能 · ' + item['description'] + '实际业务命令需本人逐次确认，可能包含写操作。',
        } for item in skills)
    return {
        'id': 'feishu',
        'name': '飞书',
        'kind': 'feishu',
        'description': description,
        'auth_mode': mode,
        'actions': actions,
        '_client': client,
        '_redirect': redirect,
        'revision': apps._digest(json.dumps(contract)),
    }


def scopes(actions):
    _check(actions and all(key in feishu.SCOPES for key in actions), 'denied')
    return ' '.join(sorted({scope for key in actions for scope in feishu.SCOPES[key]}))


def user_identity(reply, actions, *, secret, expected_subject=None):
    _check(reply.get('code', 0) == 0 and not reply.get('error'), 'expired')
    _check(str(reply.get('token_type', 'Bearer')).lower() == 'bearer', 'denied')
    granted = reply.get('scope')
    _check(
        isinstance(granted, str) and set(scopes(actions).split()) <= set(granted.split()),
        'denied',
    )
    expires = reply.get('expires_in')
    _check(type(expires) is int and 0 < expires <= 31_536_000)
    credential = reply.get('access_token')
    _credential(credential)
    user = feishu._api('/authen/v1/user_info', credential)
    identity = apps._identity(user.get('open_id'), user.get('name') or '飞书用户')
    _check(expected_subject is None or identity['subject'] == expected_subject, 'denied')
    _check(all(value not in identity['account_label'] for value in (credential, secret)))
    return {**identity, 'credential': credential, 'expires_in': expires}


def _form(endpoint, fields, **options):
    reply, _ = apps._request(endpoint, form=True, body=fields, **options)
    return reply


def _challenge(stage, reply, url):
    _check(not reply.get('error') and reply.get('code', 0) == 0, 'denied')
    device = _short(reply.get('device_code'), 4096)
    _check(device not in url)
    ttl = reply.get('expire_in') or reply.get('expires_in') or (600 if stage == 'register' else 240)
    interval = reply.get('interval') or 5
    _check(type(ttl) is int and ttl > 0 and type(interval) is int and 0 < interval <= 60)
    return {
        'stage': stage,
        'device': device,
        'url': url,
        'ttl': min(600, ttl),
        'interval': max(2, interval),
    }


def begin_registration():
    reply = _form(
        REGISTER,
        {
            'action': 'begin',
            'archetype': 'PersonalAgent',
            'auth_method': 'client_secret',
            'request_user_info': 'open_id tenant_brand',
        },
    )
    _check(not reply.get('error'), 'denied')
    code = _short(reply.get('user_code'), 128)
    _check(re.fullmatch(r'[a-zA-Z0-9_-]+', code))
    return _challenge(
        'register',
        reply,
        'https://open.feishu.cn/page/cli?' + urlencode({'user_code': code}),
    )


def begin_login(application, actions):
    client, secret = application['client'], application['secret']
    basic = base64.b64encode(f'{client}:{secret}'.encode()).decode('ascii')
    reply = _form(
        DEVICE,
        {'client_id': client, 'scope': scopes(actions)},
        headers={'Authorization': 'Basic ' + basic},
    )
    _check(not reply.get('error'), 'denied')
    url = _short(reply.get('verification_uri_complete') or reply.get('verification_uri'), 2048)
    _check((url == ACCOUNTS + VERIFY or url.startswith(ACCOUNTS + VERIFY + '?')) and secret not in url)
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    values = dict(pairs)
    _check(not parts.fragment and len(pairs) == len(values) and values.keys() <= {'flow_id', 'user_code'})
    user_code = _short(reply.get('user_code'), 128)
    _check(values.setdefault('user_code', user_code) == user_code)
    _check(all(re.fullmatch(r'[a-zA-Z0-9._~-]{1,512}', v) for v in values.values()))
    target = ACCOUNTS + VERIFY + '?' + urlencode(values)
    _check(secret not in target)
    return {**_challenge('login', reply, target), 'application': application}


def _finish_login(challenge, actions):
    app = challenge['application']
    reply = challenge['issued']
    identity = user_identity(reply, actions, secret=app['secret'], expected_subject=app['subject'])
    identity['expires_in'] -= max(0, int(time.time() - challenge['issued_at']))
    _check(identity['expires_in'] > 0, 'expired')
    return {**identity, 'feishu_app': app}


def poll(challenge, actions):
    """Return the next challenge or the verified identity. Poll only one upstream step."""
    registration = challenge['stage'] == 'register'
    # A device code is single use. If the next HTTPS call fails transiently, the
    # operation stores the intermediate result encrypted, never in its public response.
    if registration and 'application' in challenge:
        return begin_login(challenge['application'], actions)
    if 'issued' in challenge:
        return _finish_login(challenge, actions)
    if registration:
        reply = _form(
            REGISTER,
            {'action': 'poll', 'device_code': challenge['device']},
            device_poll=True,
        )
        info = reply.get('user_info') or {}
        _check(
            isinstance(info, dict) and str(info.get('tenant_brand', 'feishu')).lower() == 'feishu',
            'denied',
        )
        if info.get('open_id'):
            subject = apps._digest(_short(info['open_id'], 256))
            _check(challenge.setdefault('subject', subject) == subject, 'denied')
    else:
        app = challenge['application']
        reply = _form(
            TOKEN,
            {
                'grant_type': 'urn:ietf:params:oauth:grant-type:device_code',
                'device_code': challenge['device'],
                'client_id': app['client'],
                'client_secret': app['secret'],
            },
            device_poll=True,
        )
    error = reply.get('error')
    if error in ('authorization_pending', 'slow_down'):
        if error == 'slow_down':
            challenge['interval'] = min(60, challenge['interval'] + 5)
        return challenge
    _check(error not in ('expired_token', 'invalid_grant'), 'expired')
    _check(not error and reply.get('code', 0) == 0, 'denied')
    if registration:
        # Some tenants report the user before both application fields are available.
        if not reply.get('client_id') or not reply.get('client_secret'):
            return challenge
        client = _short(reply.get('client_id'), 128)
        _check(apps.IDENTIFIER.fullmatch(client))
        secret = reply.get('client_secret')
        _credential(secret)
        _check(challenge.get('subject'), 'denied')
        challenge['application'] = {
            'client': client,
            'secret': secret,
            'subject': challenge['subject'],
        }
        return begin_login(challenge['application'], actions)
    challenge['issued_at'] = time.time()
    challenge['issued'] = {
        k: reply[k] for k in ('token_type', 'expires_in', 'scope', 'access_token') if k in reply
    }
    return _finish_login(challenge, actions)
