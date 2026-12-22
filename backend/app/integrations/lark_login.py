"""Two user approvals for the Feishu CLI, with no device codes in process arguments."""

import atexit
import re
import secrets
import threading
from contextlib import suppress
from urllib.parse import parse_qsl, urlencode, urlsplit

from app.integrations import feishu
from app.integrations import lark_runtime as runtime
from app.integrations import work_apps as apps
from app.integrations.work_apps import AdapterError, _check

_REGISTER = 'https://open.feishu.cn/page/cli'
_LOGIN = 'https://accounts.feishu.cn/oauth/v1/device/verify'
_LOCK = threading.Lock()
_JOBS = {}
_START_TIMEOUT = 25


def _verification(base, url, user_code=None):
    _check(isinstance(url, str) and len(url) <= 2048 and url.isprintable())
    _check((url == base or url.startswith(base + '?')) and '#' not in url, 'denied')
    pairs = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    values = dict(pairs)
    _check(len(pairs) == len(values))
    if base == _REGISTER:
        _check(values.keys() <= {'user_code', 'lpv', 'ocv', 'from'})
        values = {'user_code': values.get('user_code')}
    else:
        _check(
            values.keys() <= {'flow_id', 'user_code'}
            and values.setdefault('user_code', user_code) == user_code
        )
    _check(all(isinstance(v, str) and re.fullmatch(r'[a-zA-Z0-9._~-]{1,512}', v) for v in values.values()))
    return base + '?' + urlencode(values)


class _Job:
    def __init__(self, profile, stage, actions, requested_scopes=None):
        self.id = secrets.token_hex(16)
        self.profile = profile
        self.stage = stage
        self.actions = frozenset(actions)
        self.requested_scopes = requested_scopes
        self.ttl = 600 if stage == 'register' else 240
        self.url = self.subject = self.error = self.stop = None
        self.ready = threading.Event()
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.timer = None

    def challenge(self):
        return {
            'profile': self.profile,
            'job': self.id,
            'stage': self.stage,
            'url': self.url,
            'interval': 2,
            'ttl': self.ttl,
        }

    def _started(self, stop):
        self.stop = stop
        if self.cancelled.is_set():
            stop()

    def _line(self, raw):
        line = raw.decode('utf-8', errors='replace').strip()
        if self.stage == 'register':
            if not line.startswith('https://'):
                return
            _check(not self.url, 'denied')
            self.url = _verification(_REGISTER, line)
        else:
            event = apps._json(line)
            _check(isinstance(event, dict))
            if event.get('event') == 'authorization_complete':
                _check(self.url and not self.subject, 'denied')
                self.subject = apps._digest(apps._short(event.get('user_open_id'), 256))
                return
            _check(event.get('event') == 'device_authorization' and not self.url, 'denied')
            ttl = event.get('expires_in')
            _check(type(ttl) is int and ttl > 0)
            self.ttl = min(self.ttl, ttl)
            self.url = _verification(
                _LOGIN,
                event.get('verification_uri_complete') or event.get('verification_uri'),
                event.get('user_code'),
            )
        self.ready.set()

    def run(self):
        try:
            if self.stage == 'register':
                args = ['config', 'init', '--new', '--lang', 'en']
            elif self.requested_scopes:
                # Only the existing grants plus the missing IM scopes, no changing domain defaults.
                args = ['auth', 'login', '--scope', ' '.join(self.requested_scopes), '--json']
            else:
                # --no-wait would require exposing --device-code to the process list.
                args = ['auth', 'login', '--recommend', '--json']
                if self.actions & {'send_self', 'lark-im'}:
                    args.extend(['--scope', 'im:message.send_as_user'])
            code, _ = runtime._execute(
                self.profile,
                args,
                timeout=self.ttl,
                on_line=self._line,
                on_start=self._started,
            )
            if self.stage == 'register':
                _check(code == 0 and self.url, 'denied')
            else:
                # Exit 3 can indicate partial grants. Require a fresh completed login
                # and independently match its user to auth status in poll().
                _check(code in (0, 3) and self.subject, 'denied')
        except AdapterError as exc:
            self.error = exc.code
        except Exception:  # noqa: BLE001
            # Never let the worker's exception printer expose command output or arguments.
            self.error = 'unavailable'
        finally:
            self.done.set()
            self.ready.set()


def _release(job):
    with _LOCK:
        if _JOBS.pop(job.id, None) is not job:
            return False
        if job.timer:
            job.timer.cancel()
        return True


def discard_staged(profile):
    with suppress(AdapterError, OSError):
        runtime._discard(profile)


def _abort(job):
    if not _release(job):
        return
    job.cancelled.set()
    if job.stop:
        job.stop()
    if job.done.wait(7):
        discard_staged(job.profile)


def _start(profile, stage, actions, requested_scopes=None):
    job = _Job(profile, stage, actions, requested_scopes)
    with _LOCK:
        _check(len(_JOBS) < 64, 'unavailable')
        _JOBS[job.id] = job
    threading.Thread(target=job.run, daemon=True).start()
    try:
        _check(job.ready.wait(_START_TIMEOUT), 'unavailable')
        _check(job.url and not job.error, job.error or 'denied')
        job.timer = threading.Timer(job.ttl, _abort, args=(job,))
        job.timer.daemon = True
        job.timer.start()
        return job.challenge()
    except AdapterError:
        _abort(job)
        raise


def _login(profile, actions):
    config = runtime._json_command(profile, ['config', 'show'], timeout=12)
    _check(config.get('brand') == 'feishu' and config.get('appId'), 'denied')
    # This diagnostic can be denied in some tenants. It never proves user authorization.
    with suppress(AdapterError):
        runtime._json_command(profile, ['auth', 'scopes', '--json'], timeout=8)
    return _start(profile, 'login', actions)


def begin(actions, previous=None):
    """Stage a new profile even on reconnect. The active account stays untouched."""
    _check(actions, 'denied')
    if previous is not None and not runtime._exists(previous):
        previous = None
    profile = runtime._create(previous)
    try:
        if previous is not None:
            return _login(profile, actions)
        return _start(profile, 'register', actions)
    except AdapterError:
        discard_staged(profile)
        raise


def begin_send(actions, current):
    """Stage a grant for the very same app. Never fall back to registration or a broad login."""
    previous = current['credential']
    _check(set(actions) & {'send_self', 'lark-im'} and feishu.missing_send_scopes(current), 'denied')
    _check(runtime._exists(previous), 'expired')
    scopes = sorted(set(current.get('granted_scopes', [])) | set(feishu.SCOPES['send_self']))
    _check(all(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,155}', scope) for scope in scopes), 'invalid')
    profile = runtime._create(previous)
    try:
        return _start(profile, 'login', actions, scopes)
    except AdapterError:
        discard_staged(profile)
        raise


def _find(challenge):
    if not isinstance(challenge, dict) or not isinstance(challenge.get('job'), str):
        return None
    with _LOCK:
        job = _JOBS.get(challenge['job'])
        if job and job.profile == challenge.get('profile') and job.stage == challenge.get('stage'):
            return job
    return None


def poll(challenge, actions):
    job = _find(challenge)
    _check(job, 'expired')
    if job.actions != frozenset(actions) or job.url != challenge.get('url'):
        raise AdapterError('denied')
    if not job.done.is_set():
        return challenge
    if job.error:
        _abort(job)
        raise AdapterError(job.error)
    if job.stage == 'register':
        _check(_release(job), 'expired')
        try:
            return _login(job.profile, actions)
        except AdapterError:
            discard_staged(job.profile)
            raise
    try:
        identity = runtime.status(job.profile)
        _check(identity['subject'] == job.subject, 'denied')
        _check(_release(job), 'expired')
        return {**identity, 'credential': job.profile}
    except AdapterError as exc:
        if exc.code != 'unavailable':
            _abort(job)
        raise


def cancel(challenge):
    job = _find(challenge)
    if job:
        _abort(job)


def disconnect(credential):
    """Called only for the confirmed old account, never to cancel pending attempts."""
    _check(runtime.is_profile(credential), 'expired')
    if not runtime._exists(credential):
        return
    code, _ = runtime._execute(credential, ['config', 'remove'], timeout=12)
    _check(code == 0, 'unavailable')
    try:
        runtime._discard(credential)
    except OSError:
        raise AdapterError('unavailable') from None


@atexit.register
def _shutdown():
    with _LOCK:
        jobs = list(_JOBS.values())
    for job in jobs:
        _abort(job)
