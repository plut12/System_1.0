"""Simulated CLI JSONL/terminal streams. No login or external calls."""

import json
import threading
from unittest.mock import Mock

import pytest

from app.integrations import lark_login as login
from app.integrations import lark_runtime as rt
from app.integrations import work_apps as apps

PROFILE = 'lark_' + 'a' * 32
PREVIOUS = 'lark_' + 'b' * 32
REGISTER = 'https://open.feishu.cn/page/cli?user_code=fixture'
VERIFY = 'https://accounts.feishu.cn/oauth/v1/device/verify?flow_id=unit&user_code=fixture'
ACTIONS = ['read_calendar', 'lark-calendar']


@pytest.mark.parametrize('target,exc', [
    ('app.integrations.lark_catalog.skills', ValueError()),
    ('app.integrations.lark_tools.commands', OSError()),
    ('app.integrations.lark_tools.commands', apps.AdapterError('unavailable')),
])
def test_invalid_cli_package_only_disables_feishu(monkeypatch, target, exc):
    monkeypatch.setenv('HAIGONG_FEISHU_MODE', 'cli')
    for suffix in ('CLIENT_ID', 'CLIENT_SECRET', 'REDIRECT_URI'):
        monkeypatch.delenv('HAIGONG_FEISHU_' + suffix, raising=False)
    monkeypatch.setenv('HAIGONG_WORK_APPS', '[]')
    monkeypatch.setattr('app.integrations.github.configured', lambda: {'id': 'github'})
    monkeypatch.setattr(target, Mock(side_effect=exc))
    issues = []
    assert apps.services(issues=issues) == {'github': {'id': 'github'}}
    assert len(issues) == 1 and '技能包' in issues[0]


def _event(name, **fields):
    return json.dumps({'event': name, **fields}).encode() + b'\n'


class SimulatedCLI:
    def __init__(self):
        self.commands = []
        self.registered = threading.Event()
        self.approved = threading.Event()
        self.cancelled = threading.Event()
        self.login_exit = 0
        self.final = _event('authorization_complete', user_open_id='ou_test')
        self.status = {
            'subject': apps._digest('ou_test'),
            'account_label': '测试',
            'granted_scopes': ['calendar:read'],
        }
        self.show = {'brand': 'feishu', 'appId': 'example'}

    def execute(self, profile, args, *, on_start=None, on_line=None, **kwargs):
        assert profile == PROFILE
        self.commands.append(args)
        if args == ['config', 'remove']:
            return 0, b''
        if args == ['config', 'show']:
            return 0, json.dumps(self.show).encode()
        if args == ['auth', 'scopes', '--json']:
            return 3, b''  # optional permission may be unavailable
        if args == ['auth', 'status', '--json']:
            raise AssertionError('status is mocked separately')

        def stop():
            self.cancelled.set()
            self.registered.set()
            self.approved.set()

        on_start(stop)
        if args[:2] == ['config', 'init']:
            on_line(b'Waiting for user\n')
            on_line(('  ' + REGISTER + '&lpv=1.0.100&ocv=1.0.100&from=cli\n').encode())
            assert self.registered.wait(3)
            return 0, b''
        assert args[:4] == ['auth', 'login', '--recommend', '--json'] or args[:3] == ['auth', 'login', '--scope']
        on_line(
            _event(
                'device_authorization',
                verification_uri_complete=VERIFY,
                user_code='fixture',
                expires_in=200,
                ignored='not for the browser',
            )
        )
        assert self.approved.wait(3)
        if self.final:
            on_line(self.final)
        return self.login_exit, b''


@pytest.fixture
def cli(monkeypatch):
    fake = SimulatedCLI()
    monkeypatch.setattr(rt, '_exists', Mock(return_value=True))
    monkeypatch.setattr(rt, '_create', Mock(return_value=PROFILE))
    monkeypatch.setattr(rt, '_discard', Mock())
    monkeypatch.setattr(rt, '_execute', fake.execute)
    monkeypatch.setattr(rt, 'status', Mock(return_value=fake.status))
    monkeypatch.setattr(login, '_START_TIMEOUT', 1)
    yield fake
    login._shutdown()
    assert not login._JOBS


def _finish(challenge, approval):
    job = login._find(challenge)
    approval.set()
    assert job.done.wait(2)


def test_send_supplement_uses_same_application_and_exact_grants(cli):
    current = {'credential': PREVIOUS, 'granted_scopes': ['im:message', 'calendar:read']}
    with pytest.raises(apps.AdapterError):
        login.begin_send(['lark-calendar'], current)
    rt._exists.return_value = False
    with pytest.raises(apps.AdapterError):
        login.begin_send(['lark-im'], current)
    rt._exists.return_value = True
    challenge = login.begin_send(['lark-im'], current)
    rt._create.assert_called_once_with(PREVIOUS)
    assert challenge['stage'] == 'login'
    assert cli.commands == [['auth', 'login', '--scope', 'calendar:read im:message im:message.send_as_user', '--json']]
    _finish(challenge, cli.approved)
    login.cancel(challenge)


@pytest.mark.parametrize('exit_code', [0, 3])
def test_two_approvals_and_verified_identity(cli, exit_code):
    cli.login_exit = exit_code
    first = login.begin(ACTIONS)
    assert first['stage'] == 'register' and first['url'] == REGISTER
    assert set(first) == {'job', 'profile', 'stage', 'url', 'ttl', 'interval'}
    first.pop('ttl')
    first['next_poll'] = 1
    assert login.poll(first, ACTIONS) == first
    _finish(first, cli.registered)
    second = login.poll(first, ACTIONS)
    assert second['stage'] == 'login' and second['url'] == VERIFY and second['ttl'] == 200
    assert second['profile'] == first['profile'] and second['job'] != first['job']
    login.cancel(first)
    assert not cli.cancelled.is_set()
    with pytest.raises(apps.AdapterError):
        login.poll(first, ACTIONS)
    assert login.poll(second, ACTIONS) == second
    _finish(second, cli.approved)
    assert login.poll(second, ACTIONS) == {**cli.status, 'credential': PROFILE}
    assert cli.commands == [
        ['config', 'init', '--new', '--lang', 'en'],
        ['config', 'show'],
        ['auth', 'scopes', '--json'],
        ['auth', 'login', '--recommend', '--json'],
    ]
    rt.status.assert_called_once_with(PROFILE)
    login.cancel(second)
    rt._discard.assert_not_called()
    with pytest.raises(apps.AdapterError):
        login.poll(second, ACTIONS)


@pytest.mark.parametrize('action', ['send_self', 'lark-im'])
def test_reconnect_skips_registration_and_requests_send_only_if_approved(cli, action):
    approval = login.begin([action], PREVIOUS)
    assert approval['stage'] == 'login'
    rt._create.assert_called_once_with(PREVIOUS)
    assert cli.commands == [
        ['config', 'show'],
        ['auth', 'scopes', '--json'],
        ['auth', 'login', '--recommend', '--json', '--scope', 'im:message.send_as_user'],
    ]
    with pytest.raises(apps.AdapterError):
        login.poll(approval, ACTIONS)
    login.cancel({**approval, 'profile': PREVIOUS})
    assert not cli.cancelled.is_set()
    login.cancel(approval)
    login.cancel(approval)
    assert cli.cancelled.is_set()
    rt._discard.assert_called_once_with(PROFILE)


def test_wrong_brand_never_starts_user_login(cli):
    cli.show['brand'] = 'lark'
    with pytest.raises(apps.AdapterError):
        login.begin(ACTIONS, PREVIOUS)
    assert cli.commands == [['config', 'show']]
    rt._discard.assert_called_once_with(PROFILE)


@pytest.mark.parametrize(
    'code,final',
    [
        (0, None),
        (3, None),
        (1, _event('authorization_complete', user_open_id='ou_test')),
        (3, _event('authorization_failed')),
        (0, _event('authorization_complete', user_open_id='ou_different')),
    ],
)
def test_partial_exit_alone_or_stale_status_cannot_authorize(cli, code, final):
    cli.final = final
    cli.login_exit = code
    challenge = login.begin(ACTIONS, PREVIOUS)
    _finish(challenge, cli.approved)
    with pytest.raises(apps.AdapterError):
        login.poll(challenge, ACTIONS)
    rt._discard.assert_called_once_with(PROFILE)


def test_retry_temporary_status_failure_without_reauthorizing(cli):
    challenge = login.begin(ACTIONS, PREVIOUS)
    _finish(challenge, cli.approved)
    rt.status.side_effect = [apps.AdapterError('unavailable'), cli.status]
    with pytest.raises(apps.AdapterError):
        login.poll(challenge, ACTIONS)
    rt._discard.assert_not_called()
    assert login.poll(challenge, ACTIONS)['credential'] == PROFILE
    assert sum(command[:2] == ['auth', 'login'] for command in cli.commands) == 1


def test_timeout_invalidates_challenge_and_stops_process(cli):
    challenge = login.begin(ACTIONS)
    job = login._find(challenge)
    job.timer.function(*job.timer.args)
    assert cli.cancelled.is_set()
    with pytest.raises(apps.AdapterError) as e:
        login.poll(challenge, ACTIONS)
    assert e.value.code == 'expired'
    rt._discard.assert_called_once_with(PROFILE)


def test_only_disconnect_clears_a_bound_profile(cli):
    login.disconnect(PROFILE)
    assert cli.commands == [['config', 'remove']]
    rt._discard.assert_called_once_with(PROFILE)


def test_missing_volume_does_not_block_disconnect_or_new_registration(cli):
    rt._exists.return_value = False
    login.disconnect(PREVIOUS)
    assert not cli.commands
    rt._discard.assert_not_called()
    challenge = login.begin(ACTIONS, PREVIOUS)
    rt._create.assert_called_once_with(None)
    assert challenge['stage'] == 'register'
    login.cancel(challenge)
    rt._discard.assert_called_once_with(PROFILE)


@pytest.mark.parametrize(
    'url',
    [
        'https://wrong.example/oauth/v1/device/verify?user_code=fixture',
        VERIFY.replace('accounts.feishu.cn', 'accounts.feishu.cn.example.org'),
        VERIFY + '&device_code=no',
        VERIFY + '&user_code=duplicate',
        VERIFY + '#fragment',
        VERIFY.replace('fixture', 'different'),
        VERIFY.replace('unit', 'https%3A%2F%2Fexample.org'),
        VERIFY.replace('https://', 'http://'),
        VERIFY + '\n',
        None,
    ],
)
def test_rejects_untrusted_verification_urls(url):
    with pytest.raises(apps.AdapterError):
        login._verification(login._LOGIN, url, 'fixture')


def test_only_expected_registration_path_and_public_fields():
    assert login._verification(login._REGISTER, REGISTER + '&lpv=1.0.100') == REGISTER
    for url in (
        REGISTER + '&device_code=no',
        REGISTER.replace('/page/', '/other/'),
        REGISTER + '&user_code=x',
    ):
        with pytest.raises(apps.AdapterError):
            login._verification(login._REGISTER, url)
