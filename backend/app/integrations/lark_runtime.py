"""Isolated Linux lark-cli runner. Only opaque profile handles cross the adapter boundary."""

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

from app.integrations import work_apps as apps
from app.integrations.work_apps import AdapterError, _check

_WINDOWS = sys.platform == 'win32'
_BINARY = Path(__file__).resolve().parents[2] / '.lark-cli' / 'bin' / 'lark-cli'
_SHA256 = 'd9ac68ef91f81548e37481b42d9703376a7f0c89a50f00ef45f2d4307637db49'
_IMAGE = 'python:3.11.11-slim'
_DOCKER_HOST = 'npipe:////./pipe/dockerDesktopLinuxEngine'
# Keep business arguments out of the Windows process list and Docker container metadata.
# The trusted bootstrap reads one JSON line, leaving the remainder for lark-cli's stdin.
_BOOTSTRAP = """import os, json
argv = json.loads(os.fdopen(0, 'rb', buffering=0, closefd=False).readline(262145))
os.execv('/usr/local/bin/lark-cli', ['lark-cli', *argv])
"""


def is_profile(credential: str) -> bool:
    return isinstance(credential, str) and bool(re.fullmatch(r'lark_[0-9a-f]{32}', credential))


@lru_cache(maxsize=4)
def _verified(binary, size, mtime, ctime):
    with binary.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == _SHA256


def _binary():
    path = Path(os.environ.get('HAIGONG_LARK_CLI', _BINARY))
    _check(sys.platform.startswith('linux') or _WINDOWS, 'unavailable')
    _check(path.is_absolute() and path.is_file() and not path.is_symlink(), 'unavailable')
    _check(_WINDOWS or os.access(path, os.X_OK), 'unavailable')
    stat = path.stat()
    _check(_verified(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns), 'unavailable')
    return path


def _docker(root):
    exe = shutil.which('docker.exe')
    _check(exe and os.environ.get('SystemRoot'), 'unavailable')
    command = [exe, '-H', _DOCKER_HOST, '--config', str(root / '.docker')]
    options = {
        'env': {'SystemRoot': os.environ['SystemRoot'], 'USERPROFILE': str(root)},
        'creationflags': subprocess.CREATE_NO_WINDOW,
    }
    return command, options


@lru_cache(maxsize=4)
def _docker_ready(root, time_bucket):
    # image inspect is local-only and also fails when Docker Desktop is stopped.
    command, options = _docker(root)
    try:
        probe = subprocess.run(
            [*command, 'image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', _IMAGE],
            **options,
            check=False,
            timeout=3,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return probe.returncode == 0 and probe.stdout.strip() == b'linux/amd64'
    except (OSError, subprocess.SubprocessError):
        return False


def available() -> bool:
    try:
        binary, root = _binary(), _home()
        return not _WINDOWS or (
            ',' not in str(binary) + str(root) and _docker_ready(root, int(time.monotonic() // 10))
        )
    except (AdapterError, OSError, ValueError, RuntimeError):
        return False


def _home():
    # Packaged Windows launchers can redirect LOCALAPPDATA only once a path
    # exists. Docker Desktop must see the same physical directory as the API.
    default = (
        Path(os.environ.get('USERPROFILE', '')) / '.haigong' / 'lark' if _WINDOWS else '/var/lib/haigong-lark'
    )
    root = Path(os.environ.get('HAIGONG_LARK_HOME', default))
    _check(root.is_absolute() and root.parent != root and root.resolve() == root, 'unavailable')
    return root


def _exists(credential):
    _check(is_profile(credential), 'expired')
    try:
        (_home() / credential).stat(follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except (OSError, RuntimeError):
        raise AdapterError('unavailable') from None


def _profile(credential):
    _check(is_profile(credential), 'expired')
    path = _home() / credential
    _check(path.is_dir() and path.resolve() == path and (path / '.haigong').is_file(), 'expired')
    for child in ('config', 'config/config.json', 'data', 'data/lark-cli', '.haigong', 'work'):
        _check((path / child).resolve() == path / child, 'denied')
    if not _WINDOWS:
        stat = path.stat()
        _check(stat.st_uid == os.getuid() and not stat.st_mode & 0o077, 'denied')
    return path


def _clone_application(previous, target):
    """Copy only the keychain-backed app registration, never user tokens, links, logs or plugins."""
    src = _profile(previous)
    config = src / 'config/config.json'
    _check(config.resolve() == config and config.is_file() and config.stat().st_size <= 65536, 'denied')
    data = apps._json(config.read_bytes())
    _check(isinstance(data, dict) and isinstance(data.get('apps'), list) and len(data['apps']) == 1)
    app = data['apps'][0]
    _check(isinstance(app, dict) and app.get('brand') == 'feishu', 'denied')
    app_id = apps._short(app.get('appId'), 128)
    _check(apps.IDENTIFIER.fullmatch(app_id))
    _check(app.get('appSecret') == {'source': 'keychain', 'id': 'appsecret:' + app_id}, 'denied')
    app['users'] = []
    keys = Path('data/lark-cli')
    (target / keys).mkdir(parents=True, mode=0o700)
    for name in ('master.key', 'appsecret_' + app_id + '.enc'):
        source = src / keys / name
        _check(
            source.is_file() and source.resolve() == source and 0 < source.stat().st_size <= 65536, 'denied'
        )
        dest = target / keys / name
        dest.touch(mode=0o600, exist_ok=False)
        shutil.copyfile(source, dest)
    copy = target / 'config/config.json'
    copy.touch(mode=0o600, exist_ok=False)
    copy.write_text(json.dumps(data), encoding='utf-8')


def _discard(credential):
    """Only for this runner's temporary login or an explicitly disconnected profile."""
    _check(is_profile(credential), 'denied')
    root = _home()
    if not _exists(credential):
        return
    path = _profile(credential)
    _check(path.parent == root, 'denied')
    shutil.rmtree(path)


def _create(previous=None):
    _check(available(), 'unavailable')
    credential = 'lark_' + secrets.token_hex(16)
    try:
        root = _home()
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        _check(root.resolve(strict=True) == root, 'unavailable')
        target = root / credential
        target.mkdir(mode=0o700)
        (target / '.haigong').touch(mode=0o600, exist_ok=False)
        try:
            (target / 'config').mkdir(mode=0o700)
            # The CLI may auto-save a binary HTTP response in cwd even without
            # --output. Keep cwd separate from configuration and the keychain.
            (target / 'work').mkdir(mode=0o500)
            # If the CLI ignores the log override, its fallback MkdirAll must also fail.
            (target / 'config/logs').touch(mode=0o600)
            if previous is not None:
                _clone_application(previous, target)
        except (AdapterError, OSError, ValueError):
            _discard(credential)
            raise
        return credential
    except (OSError, ValueError):
        raise AdapterError('unavailable') from None


def _env(home):
    # No inherited Lark, proxy, credential provider, discovery or application secrets.
    return {
        'LANG': 'C.UTF-8',
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'HOME': home,
        'TMPDIR': home,
        'XDG_CONFIG_HOME': home + '/config',
        'XDG_DATA_HOME': home + '/data',
        'XDG_CACHE_HOME': home + '/cache',
        'LARKSUITE_CLI_CONFIG_DIR': home + '/config',
        'LARKSUITE_CLI_DATA_DIR': home + '/data',
        'LARKSUITE_CLI_LOG_DIR': '/dev/null',
    }


def _invocation(credential, args, body):
    binary, home = _binary(), _profile(credential)
    if not _WINDOWS:
        return [str(binary), *args], {'cwd': home / 'work', 'env': _env(str(home))}, body, None

    # Native Windows CLI uses a shared HKCU/DPAPI keychain independent of HOME.
    # Only the Linux binary and this profile are mounted into the throwaway container.
    _check(all(',' not in str(p) for p in (home, binary)), 'unavailable')
    name = 'haigong-lark-' + secrets.token_hex(16)
    command, host = _docker(home.parent)
    host['cwd'] = home
    argv = [
        *command,
        'run',
        '-i',
        '--rm',
        '--pull=never',
        '--name',
        name,
        '--platform',
        'linux/amd64',
        '--user',
        '10001:10001',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges',
        '--log-driver',
        'none',
        '--pids-limit',
        '128',
        '--workdir',
        '/tmp',
        '--mount',
        f'type=bind,source={home},target=/profile',
        '--mount',
        f'type=bind,source={binary},target=/usr/local/bin/lark-cli,readonly',
    ]
    if args[0] in ('schema', 'event') or args[:2] in (
        ['auth', 'status'],
        ['config', 'show'],
        ['config', 'remove'],
    ):
        argv.extend(['--network', 'none'])
    for key, value in _env('/profile').items():
        argv.extend(['--env', f'{key}={value}'])
    argv.extend(['--entrypoint', '/usr/local/bin/python', _IMAGE, '-I', '-c', _BOOTSTRAP])
    header = json.dumps(args, ensure_ascii=False).encode() + b'\n'
    _check(len(header) <= 262144)
    return argv, host, header + (body or b''), [*command, 'stop', '-t', '1', name]


def _feed(pipe, body):
    with suppress(OSError, ValueError), pipe:
        pipe.write(body)


def _execute(credential, args, *, body=None, timeout=25, on_line=None, on_start=None):
    """Bound output and runtime. Login events are consumed as they arrive and never logged."""
    try:
        command, options, body, stop_container = _invocation(credential, args, body)
        proc = subprocess.Popen(
            command,
            shell=False,
            **options,
            stdin=subprocess.PIPE if body is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if args[:2] == ['config', 'init'] else subprocess.DEVNULL,
        )
        stopped = threading.Event()

        def stop():
            if stopped.is_set() or proc.poll() is not None:
                return
            stopped.set()
            if stop_container:
                with suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(
                        stop_container,
                        **options,
                        check=False,
                        timeout=5,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
            with suppress(OSError):
                proc.kill()

        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        try:
            if on_start:
                on_start(stop)
            if body is not None:
                threading.Thread(target=_feed, args=(proc.stdin, body), daemon=True).start()
            remaining = apps.MAX_BYTES
            output = bytearray()
            with proc.stdout as stream:
                while line := stream.readline(remaining + 1):
                    remaining -= len(line)
                    _check(remaining >= 0)
                    if on_line:
                        on_line(line)
                    else:
                        output.extend(line)
            code = proc.wait()
            _check(not stopped.is_set(), 'unavailable')
            return code, bytes(output)
        finally:
            timer.cancel()
            stop()
            proc.wait(timeout=6)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise AdapterError('unavailable') from None


def _json_command(credential, args, *, body=None, timeout=25):
    code, output = _execute(credential, args, body=body, timeout=timeout)
    if code:
        if args[:2] == ['auth', 'status'] and code == 3:
            raise AdapterError('expired')
        raise AdapterError({2: 'invalid', 3: 'denied', 6: 'denied', 10: 'denied'}.get(code, 'unavailable'))
    result = apps._json(output)
    if args == ['event', 'list', '--json'] and isinstance(result, list):
        return {'items': result}
    _check(isinstance(result, dict))
    return result


def _current_user(credential: str):
    _check(is_profile(credential), 'expired')
    result = _json_command(credential, ['auth', 'status', '--json'], timeout=12)
    _check(
        result.get('brand') == 'feishu'
        and result.get('identity') == 'user'
        and result.get('verified') is not False,
        'expired',
    )
    identities = result.get('identities')
    user = identities.get('user') if isinstance(identities, dict) else None
    _check(isinstance(user, dict) and user.get('available') is True, 'expired')
    _check(user.get('status') in ('ready', 'needs_refresh') and user.get('verified') is not False, 'expired')
    scopes = user.get('scope', '')
    _check(isinstance(scopes, str) and len(scopes) <= 65536)
    identity = apps._identity(user.get('openId'), user.get('userName') or '飞书用户')
    return {**identity, 'granted_scopes': sorted(set(scopes.split()))}, user['openId']


def status(credential: str) -> dict:
    return _current_user(credential)[0]


def self_recipient(credential: str, subject: str) -> str:
    """仅在已批准的本人消息执行时解析收件人，账号不匹配时禁止发送。"""
    identity, recipient = _current_user(credential)
    _check(identity['subject'] == subject and re.fullmatch(r'ou_[a-zA-Z0-9_-]{1,128}', recipient), 'expired')
    return recipient


def _business_args(args):
    # lark_tools owns the narrower per-skill command policy. Never expose auth/config
    # or interactive, alternate-profile, file and plugin interfaces to that policy.
    _check(isinstance(args, list) and 2 <= len(args) <= 128)
    _check(all(isinstance(v, str) and '\x00' not in v for v in args) and sum(map(len, args)) <= 131072)
    if args[0] == 'event':
        _check(
            args == ['event', 'list', '--json']
            or (
                len(args) == 4
                and args[1] == 'schema'
                and apps.IDENTIFIER.fullmatch(args[2])
                and args[3] == '--json'
            ),
            'denied',
        )
        return args, None
    if args[0] == 'schema':
        _check(len(args) == 2 and apps.IDENTIFIER.fullmatch(args[1]), 'denied')
        return args, None
    _check(
        apps.KEY.fullmatch(args[0])
        and args[0] == args[0].lower()
        and args[0]
        not in {
            'auth',
            'config',
            'profile',
            'plugin',
            'plugins',
            'extension',
            'extensions',
            'doctor',
            'update',
            'upgrade',
            'completion',
            'version',
            'help',
            'mcp',
            'proxy',
            'daemon',
        },
        'denied',
    )
    _check(args.count('--as') == 1 and args[args.index('--as') + 1 :][:1] == ['user'], 'denied')
    for arg in args[1:]:
        _check(
            not arg.startswith('@')
            and not (arg.startswith('-') and '=' in arg)
            and arg
            not in {
                '--',
                '--profile',
                '--workspace',
                '--config',
                '--file',
                '--output',
                '-o',
                '--header',
                '--headers',
                '--token',
                '--access-token',
                '--app-secret',
                '--debug',
            },
            'denied',
        )
    if args[0] == 'api':
        _check(args[1] in ('GET', 'POST') and args[2].startswith('/open-apis/'), 'denied')
        _check(apps._url(apps.FEISHU + args[2].removeprefix('/open-apis')).path == args[2], 'denied')
        _check(
            args[2].split('/')[2]
            in {
                'authen',
                'docx',
                'calendar',
                'im',
                'bitable',
                'sheets',
                'wiki',
                'task',
                'drive',
                'vc',
                'mail',
                'contact',
            },
            'denied',
        )
        if args[2].startswith('/open-apis/authen/'):
            _check(args[1:3] == ['GET', '/open-apis/authen/v1/user_info'], 'denied')
    # Generated resources and the raw API support one JSON field on stdin.
    # Shortcuts define support per flag; never substitute '-' for an ordinary string.
    body = None
    args = list(args)
    if not args[1].startswith('+'):
        flags = ('--data', '--params')
    elif args[:2] in (['im', '+messages-send'], ['im', '+messages-reply']):
        flags = ('--text', '--content', '--markdown')
    elif args[:2] in (['docs', '+create'], ['docs', '+update']):
        flags = ('--content', '--reference-map')
    else:
        flags = ()
    for flag in flags:
        if flag in args:
            i = args.index(flag) + 1
            _check(args.count(flag) == 1 and i < len(args))
            if flag in ('--params', '--data'):
                _check(isinstance(apps._json(args[i]), (dict, list)))
            if body is None:
                body, args[i] = args[i].encode(), '-'
    return args, body


def run(credential: str, args: list[str], *, write=False, deadline=None) -> dict:
    _check(is_profile(credential), 'expired')
    args, body = _business_args(args)
    timeout = 25 if deadline is None else min(25, deadline - time.monotonic())
    _check(timeout > 0, 'unavailable')
    try:
        result = _json_command(credential, args, body=body, timeout=timeout)
        _check(result.get('identity', 'user') == 'user', 'denied')
        return result
    except AdapterError as exc:
        if write and exc.code not in ('denied', 'expired'):
            raise AdapterError('unknown') from None
        raise
