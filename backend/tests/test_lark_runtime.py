"""Offline only. The real CLI, Docker daemon and personal profile are never invoked."""

import io
import json
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.integrations import lark_runtime as rt
from app.integrations import work_apps as apps

PROFILE = 'lark_' + 'a' * 32


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv('HAIGONG_LARK_HOME', str(tmp_path / 'isolated'))
    monkeypatch.setenv('HAIGONG_LARK_CLI', str(tmp_path / 'lark-cli'))
    monkeypatch.setattr(subprocess, 'Popen', Mock(side_effect=AssertionError('unexpected process')))


@pytest.fixture
def profile(monkeypatch, tmp_path):
    monkeypatch.setattr(rt, '_binary', lambda: tmp_path / 'lark-cli')
    monkeypatch.setattr(rt.shutil, 'which', lambda name: 'docker.exe')
    monkeypatch.setattr(rt, '_docker_ready', lambda *args: True)
    monkeypatch.setattr(rt.shutil, 'rmtree', Mock())
    return rt._create()


@pytest.mark.parametrize(
    'bad',
    [
        None,
        1,
        '',
        PROFILE + '\n',
        PROFILE + '/..',
        'lark_' + 'A' * 32,
        PROFILE[:-1],
        PROFILE + 'a',
        'lark_../',
    ],
)
def test_rejects_non_profile_and_traversal(bad):
    assert not rt.is_profile(bad)
    with pytest.raises(apps.AdapterError):
        rt.run(bad, ['event', 'list', '--json'])
    with pytest.raises(apps.AdapterError):
        rt._discard(bad)


def test_unverified_binary_cannot_run(tmp_path, monkeypatch):
    assert not rt.available()
    binary = tmp_path / 'lark-cli'
    binary.write_bytes(b'unverified fixture')
    binary.chmod(0o700)
    assert not rt.available()
    monkeypatch.setenv('HAIGONG_LARK_CLI', 'lark-cli')
    assert not rt.available()


def test_windows_default_home_remains_stable_after_creation(tmp_path, monkeypatch):
    monkeypatch.delenv('HAIGONG_LARK_HOME')
    monkeypatch.setattr(rt, '_WINDOWS', True)
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'virtualized'))
    expected = tmp_path / '.haigong' / 'lark'
    assert rt._home() == expected
    expected.mkdir(parents=True)
    assert rt._home() == expected
    monkeypatch.setenv('HAIGONG_LARK_HOME', str(tmp_path / 'override'))
    assert rt._home() == tmp_path / 'override'


def test_windows_ready_checks_local_engine_and_architecture_with_short_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, '_binary', lambda: tmp_path / 'lark-cli')
    monkeypatch.setattr(rt, '_WINDOWS', True)
    monkeypatch.setenv('SystemRoot', 'Windows')
    monkeypatch.setattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000, raising=False)
    monkeypatch.setattr(rt.shutil, 'which', lambda name: 'docker.exe')
    clock = Mock()
    clock.monotonic.side_effect = [1, 5, 10, 20, 30]
    monkeypatch.setattr(rt, 'time', clock)
    probe = Mock(
        side_effect=[
            subprocess.TimeoutExpired(['docker.exe'], 3),
            Mock(returncode=1, stdout=b''),
            Mock(returncode=0, stdout=b'linux/arm64'),
            Mock(returncode=0, stdout=b'linux/amd64\n'),
        ]
    )
    monkeypatch.setattr(subprocess, 'run', probe)
    assert not rt.available() and not rt.available()
    assert probe.call_count == 1
    assert not rt.available() and not rt.available() and rt.available()
    assert probe.call_count == 4
    assert probe.call_args.args[0][-5:] == [
        'image',
        'inspect',
        '--format',
        '{{.Os}}/{{.Architecture}}',
        rt._IMAGE,
    ]
    assert probe.call_args.kwargs['timeout'] == 3


def test_clone_registration_only_without_user_or_cache(profile):
    home = rt._profile(profile)
    config = home / 'config/config.json'
    config.write_text(
        json.dumps(
            {
                'apps': [
                    {
                        'brand': 'feishu',
                        'appId': 'fixture',
                        'appSecret': {'source': 'keychain', 'id': 'appsecret:fixture'},
                        'users': [{'userOpenId': 'previous'}],
                    }
                ]
            }
        )
    )
    key_dir = home / 'data/lark-cli'
    key_dir.mkdir(parents=True)
    for name in ('master.key', 'appsecret_fixture.enc', 'unused.enc'):
        (key_dir / name).write_bytes(b'unit-test-data')
    copied = rt._profile(rt._create(profile))
    assert copied != home and rt.is_profile(copied.name)
    assert json.loads((copied / 'config/config.json').read_text())['apps'][0]['users'] == []
    assert json.loads(config.read_text())['apps'][0]['users']
    assert {p.name for p in (copied / 'data/lark-cli').iterdir()} == {'master.key', 'appsecret_fixture.enc'}
    assert not (copied / 'data/lark-cli/master.key').samefile(key_dir / 'master.key')
    assert (copied / 'config/logs').is_file()
    rt.shutil.rmtree.assert_not_called()


def test_clone_rejects_file_reference(profile):
    (rt._profile(profile) / 'config/config.json').write_text(
        json.dumps(
            {
                'apps': [
                    {
                        'brand': 'feishu',
                        'appId': 'fixture',
                        'appSecret': {'source': 'file', 'id': 'ignore'},
                    }
                ]
            }
        )
    )
    with pytest.raises(apps.AdapterError):
        rt._create(profile)
    assert rt.shutil.rmtree.call_args.args[0] != rt._profile(profile)


def test_discard_requires_owned_directory(profile):
    assert rt._exists(profile) and not rt._exists(PROFILE)
    unknown = rt._home() / PROFILE
    unknown.mkdir(mode=0o700)
    with pytest.raises(apps.AdapterError):
        rt._discard(PROFILE)
    rt.shutil.rmtree.assert_not_called()
    rt._discard(profile)
    rt.shutil.rmtree.assert_called_once_with(rt._profile(profile))


def test_windows_uses_only_personal_mount_and_binary(profile, monkeypatch):
    monkeypatch.setattr(rt, '_WINDOWS', True)
    monkeypatch.setenv('SystemRoot', 'Windows')
    monkeypatch.setattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000, raising=False)
    monkeypatch.setenv('LARKSUITE_CLI_PROFILE', 'ignored')
    args = ['im', '+messages-search', '--query', '用户输入', '--as', 'user']
    argv, options, stdin, stop = rt._invocation(profile, args, b'unit-test-data')
    assert argv[0] == 'docker.exe' and argv.count('--mount') == 2
    assert '用户输入' not in str(argv) and json.loads(stdin.split(b'\n')[0]) == args
    assert stdin.endswith(b'\nunit-test-data') and 'ignored' not in str(options)
    assert '--pull=never' in argv and '--read-only' in argv and '--rm' in argv
    assert argv[argv.index('--user') + 1] == '10001:10001'
    assert argv[argv.index('--cap-drop') + 1] == 'ALL' and 'no-new-privileges' in argv
    assert argv[argv.index('--name') + 1] == stop[-1] and 'stop' in stop
    assert argv[argv.index('--log-driver') + 1] == 'none'
    assert f'type=bind,source={rt._profile(profile)},target=/profile' in argv
    assert 'LARKSUITE_CLI_CONFIG_DIR=/profile/config' in argv
    assert 'LARKSUITE_CLI_DATA_DIR=/profile/data' in argv
    assert 'LARKSUITE_CLI_LOG_DIR=/dev/null' in argv
    assert '--network' not in argv
    for args in (
        ['event', 'list', '--json'],
        ['event', 'schema', 'key', '--json'],
        ['schema', 'calendar.calendars.list'],
        ['auth', 'status', '--json'],
        ['config', 'remove'],
    ):
        command, _, _, _ = rt._invocation(profile, args, None)
        assert command[command.index('--network') + 1] == 'none'


def test_linux_env_and_native_command(profile, monkeypatch):
    monkeypatch.setenv('LARKSUITE_CLI_PROFILE', 'ignored')
    monkeypatch.setenv('HTTP_PROXY', 'ignored')
    monkeypatch.setattr(rt, '_WINDOWS', False)
    home = rt._home() / profile
    monkeypatch.setattr(rt, '_profile', lambda _: home)
    argv, options, stdin, stop = rt._invocation(profile, ['auth', 'status', '--json'], None)
    assert Path(argv[0]).is_absolute() and argv[1:] == ['auth', 'status', '--json']
    assert options['cwd'] == home / 'work' and options['env']['HOME'] == str(home)
    assert options['env']['LARKSUITE_CLI_DATA_DIR'] == str(home) + '/data'
    assert options['env']['LARKSUITE_CLI_CONFIG_DIR'] == str(home) + '/config'
    assert 'ignored' not in str(options) and stdin is None and stop is None


@pytest.mark.parametrize(
    'args',
    [
        ['config', 'remove', '--as', 'user'],
        ['auth', 'status', '--as', 'user'],
        ['event', 'consume', '--as', 'user'],
        ['event', 'list', '--json', '--file'],
        ['event', 'schema', '../x', '--json'],
        ['schema', 'x', '--profile', 'y'],
        ['calendar', '+agenda'],
        ['im', '+messages-send', '--as', 'bot'],
        ['im', '+messages-send', '--as', 'user', '--as=bot'],
        ['im', '+messages-send', '--as', 'user', '--as', 'bot'],
        ['im', '+messages-send', '--as', 'user', '--profile', 'y'],
        ['im', '+messages-send', '--as', 'user', '--file', 'x'],
        ['im', '+messages-send', '--as', 'user', '--text', '@filename'],
        ['api', 'POST', '/open-apis/auth/v3/tenant_access_token/internal', '--as', 'user'],
        ['api', 'GET', '/open-apis/authen/v1/access_token', '--as', 'user'],
        ['api', 'GET', '/open-apis/contact/../auth', '--as', 'user'],
        ['api', 'GET', 'https://example.org/', '--as', 'user'],
    ],
)
def test_block_admin_or_alternate_identity(args):
    with pytest.raises(apps.AdapterError):
        rt.run(PROFILE, args)


@pytest.mark.parametrize(
    ('args', 'output', 'result'),
    [
        (['schema', 'calendar.calendars.list'], b'{"x":1}', {'x': 1}),
        (['event', 'list', '--json'], b'[{"key":"abc"}]', {'items': [{'key': 'abc'}]}),
        (['event', 'schema', 'im.message.receive_v1', '--json'], b'{"x":2}', {'x': 2}),
        (['calendar', '+agenda', '--as', 'user'], b'{"ok":true}', {'ok': True}),
    ],
)
def test_schema_event_or_user_result_preserved(monkeypatch, args, output, result):
    execute = Mock(return_value=(0, output))
    monkeypatch.setattr(rt, '_execute', execute)
    assert rt.run(PROFILE, args) == result
    assert execute.call_args.args == (PROFILE, args)
    assert execute.call_args.kwargs['body'] is None


@pytest.mark.parametrize(
    ('head', 'field', 'value'),
    [
        (['api', 'POST', '/open-apis/im/v1/messages'], '--data', '{"key":"消息"}'),
        (['api', 'GET', '/open-apis/contact/v3/users/search'], '--params', '{"q":"姓名"}'),
        (['calendar', 'freebusys', 'list'], '--data', '{"items":[]}'),
        (['calendar', 'calendars', 'list'], '--params', '{"page_size":10}'),
        (['im', '+messages-send'], '--text', '仅演示文本'),
        (['docs', '+create'], '--content', '<p>示例</p>'),
    ],
)
def test_supported_fields_use_stdin_without_mutating_user_approval(monkeypatch, head, field, value):
    execute = Mock(return_value=(0, b'{"ok":true}'))
    monkeypatch.setattr(rt, '_execute', execute)
    args = [*head, field, value, '--as', 'user']
    rt.run(PROFILE, args)
    assert execute.call_args.args[1] == [*head, field, '-', '--as', 'user']
    assert execute.call_args.kwargs['body'] == value.encode()
    assert value in args


def test_stdin_used_only_once_and_unsupported_shortcuts_unmodified():
    argv, body = rt._business_args(
        ['api', 'POST', '/open-apis/im/v1/messages', '--params', '{}', '--data', '{"k":1}', '--as', 'user']
    )
    assert argv.count('-') == 1 and argv[argv.index('--params') + 1] == '{}' and body == b'{"k":1}'
    args = ['im', '+messages-search', '--query', '调研', '--as', 'user']
    assert rt._business_args(args) == (args, None)


@pytest.mark.parametrize(
    'path',
    [
        '/docx/v1/documents/docTest001/raw_content',
        '/calendar/v4/calendars/test@group.calendar.feishu.cn/events/instance_view',
        '/sheets/v2/spreadsheets/sheetToken01/values/abc!A1:T100',
        '/mail/v1/user_mailboxes/me/messages/id+01=',
        '/wiki/v2/spaces/get_node',
        '/contact/v3/users/search',
        '/drive/v1/files',
        '/vc/v1/meetings/123',
        '/task/v2/tasks',
        '/authen/v1/user_info',
        '/im/v1/messages',
        '/bitable/v1/apps/tokenTest01/tables/tblA/records',
    ],
)
def test_api_envelope_projects_only_business_payload(monkeypatch, path):
    from app.integrations import feishu

    execute = Mock(return_value=(0, b'{"ok":true,"identity":"user","data":{"example":1},"_notice":{}}'))
    monkeypatch.setattr(rt, '_execute', execute)
    monkeypatch.setattr(apps, '_request', Mock(side_effect=AssertionError('unexpected HTTP')))
    post = path.endswith(('/im/v1/messages', '/records', '/users/search'))
    result = feishu._api(path, PROFILE, body={'query': 'demo'} if post else None)
    assert result == {'example': 1}
    args = execute.call_args.args[1]
    assert args[:5] == ['api', 'POST' if post else 'GET', '/open-apis' + path, '--as', 'user']
    if post:
        assert args[5:] == ['--data', '-']


def test_subsequent_cli_calls_share_deadline(monkeypatch):
    execute = Mock(return_value=(0, b'{"ok":true}'))
    monkeypatch.setattr(rt, '_execute', execute)
    clock = Mock()
    clock.monotonic.side_effect = [1, 18, 21]
    monkeypatch.setattr(rt, 'time', clock)
    args = ['api', 'GET', '/open-apis/mail/v1/user_mailboxes/me/messages', '--as', 'user']
    rt.run(PROFILE, args, deadline=20)
    rt.run(PROFILE, args, deadline=20)
    with pytest.raises(apps.AdapterError) as e:
        rt.run(PROFILE, args, deadline=20)
    assert e.value.code == 'unavailable'
    assert [call.kwargs['timeout'] for call in execute.call_args_list] == [19, 2]


def test_code_size_and_identity_errors_never_echo_output(monkeypatch):
    for code, body, write, expected in [
        (4, b'private', True, 'unknown'),
        (10, b'private', True, 'denied'),
        (0, b'private', False, 'invalid'),
        (0, b'{"identity":"bot"}', False, 'denied'),
    ]:
        monkeypatch.setattr(rt, '_execute', Mock(return_value=(code, body)))
        with pytest.raises(apps.AdapterError) as e:
            rt.run(PROFILE, ['calendar', '+agenda', '--as', 'user'], write=write)
        assert e.value.code == expected and 'private' not in str(e.value)


def test_output_limit_reaps_process(monkeypatch):
    proc = Mock(stdout=io.BytesIO(b'oversized'))
    proc.poll.return_value = None
    monkeypatch.setattr(apps, 'MAX_BYTES', 4)
    monkeypatch.setattr(rt, '_invocation', lambda *_: (['fixture'], {}, None, None))
    monkeypatch.setattr(subprocess, 'Popen', Mock(return_value=proc))
    with pytest.raises(apps.AdapterError):
        rt._execute(PROFILE, ['auth', 'status'])
    proc.kill.assert_called_once()
    assert subprocess.Popen.call_args.kwargs['shell'] is False


def test_watchdog_stops_only_owned_container(monkeypatch):
    stopped = threading.Event()
    proc = Mock(stdout=io.BytesIO())
    proc.wait.side_effect = lambda **_: stopped.wait(1)
    proc.poll.return_value = None
    proc.kill.side_effect = stopped.set
    monkeypatch.setattr(rt, '_invocation', lambda *_: (['fixture'], {}, None, ['fixture', 'stop', 'owned']))
    monkeypatch.setattr(subprocess, 'Popen', Mock(return_value=proc))
    monkeypatch.setattr(subprocess, 'run', Mock())
    with pytest.raises(apps.AdapterError) as e:
        rt._execute(PROFILE, ['auth', 'status'], timeout=0.01)
    assert e.value.code == 'unavailable'
    assert subprocess.run.call_args.args[0] == ['fixture', 'stop', 'owned']
    proc.kill.assert_called_once()


def test_status_allows_refresh_without_exposing_metadata(monkeypatch):
    user = {
        'openId': 'ou_fixture',
        'userName': '测试',
        'available': True,
        'status': 'needs_refresh',
        'scope': 'c:a a:b c:a',
    }
    result = {'brand': 'feishu', 'identity': 'user', 'identities': {'user': user}, 'appId': 'omitted'}
    command = Mock(return_value=result)
    monkeypatch.setattr(rt, '_json_command', command)
    assert rt.status(PROFILE) == {
        'subject': apps._digest('ou_fixture'),
        'account_label': '测试',
        'granted_scopes': ['a:b', 'c:a'],
    }
    assert command.call_args.args[1] == ['auth', 'status', '--json']
    for key, value in [('available', False), ('status', 'missing'), ('verified', False)]:
        result['identities']['user'] = {**user, key: value}
        with pytest.raises(apps.AdapterError):
            rt.status(PROFILE)
    result['identities']['user'] = user
    result['identity'] = 'bot'
    with pytest.raises(apps.AdapterError):
        rt.status(PROFILE)
