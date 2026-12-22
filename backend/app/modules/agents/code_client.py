"""业务侧 v3 客户端。执行需要实时授权，原账本的停止与确认可在停机期间继续。"""

import asyncio
import json
import math
import ssl
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.sandbox import code_contract as c
from app.sandbox.credentials import require_private_file, service_token

Authorize = Callable[[], Awaitable[float]]
POLL_SECONDS = 0.5
RENEW_SECONDS = 3
FAILED_CODES = frozenset(
    {
        'CODE_SYNTAX_ERROR',
        'CODE_NAME_ERROR',
        'CODE_TYPE_ERROR',
        'CODE_KEY_ERROR',
        'CODE_VALUE_ERROR',
        'CODE_IMPORT_ERROR',
        'CODE_FILE_ERROR',
        'CODE_RUNTIME_ERROR',
        'CODE_OUTPUT_INVALID',
        'CODE_INPUT_INVALID',
        'SANDBOX_DEADLINE',
        'SANDBOX_ISOLATION_UNAVAILABLE',
    }
)
TRANSPORT_ERRORS = (
    httpx.HTTPError,
    httpx.InvalidURL,
    httpx.StreamError,
    TimeoutError,
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OverflowError,
)


def _production(settings) -> bool:
    return settings.sandbox_production or settings.environment.strip().lower() in ('production', 'prod')


def desktop(settings):
    return (getattr(settings, 'environment', '') == 'desktop' and settings.sandbox_production
            and bool(getattr(settings, 'sandbox_code_desktop_engine', '')))


def _identity(settings):
    """不使用 v2 作为缺省身份。开发模式仅适用于本机回环的合成测试节点。"""
    address = settings.sandbox_code_url
    parts = urlsplit(address)
    production = _production(settings)
    if (
        not parts.hostname
        or parts.port == 0
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ('', '/')
        or '?' in address
        or '#' in address
        or '\\' in address
        or not address.isascii()
        or not address.isprintable()
        or ' ' in address
        or not c.IMAGE.fullmatch(settings.sandbox_code_image)
        or str(UUID(settings.sandbox_code_ledger_id)) != settings.sandbox_code_ledger_id
        or settings.sandbox_code_ledger_id == getattr(settings, 'sandbox_runner_ledger_id', '')
        or address.rstrip('/') == getattr(settings, 'sandbox_runner_url', '').rstrip('/')
    ):
        raise ValueError('invalid code endpoint or pin')
    if not production:
        port = f':{parts.port}' if parts.port else ''
        if parts.netloc not in ('127.0.0.1' + port, '[::1]' + port):
            raise ValueError('synthetic loopback only')
    tls = (settings.sandbox_code_ca, settings.sandbox_code_client_cert, settings.sandbox_code_client_key)
    verify = True
    if parts.scheme == 'https':
        if not all(Path(p).is_absolute() and Path(p).is_file() for p in tls):
            raise ValueError('missing client identity')
        require_private_file(tls[2])
        verify = ssl.create_default_context(cafile=tls[0])
        verify.load_cert_chain(tls[1], tls[2])
    elif production or parts.scheme != 'http' or any(tls):
        raise ValueError('mutual TLS required')
    for suffix in ('token_file', 'client_cert', 'client_key'):
        path = getattr(settings, 'sandbox_code_' + suffix)
        other = getattr(settings, 'sandbox_runner_' + suffix, '')
        if (
            path
            and other
            and (
                Path(path).resolve() == Path(other).resolve()
                or Path(other).is_file()
                and Path(path).samefile(other)
            )
        ):
            raise ValueError('shared service identity')
    token = service_token(settings.sandbox_code_token, settings.sandbox_code_token_file, production=production)
    if token == getattr(settings, 'sandbox_runner_token', ''):
        raise ValueError('shared service identity')
    return verify, token


def configured() -> bool:
    try:
        _identity(get_settings())
        return True
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
        return False


def worker_key(settings):
    signature = c.digest(
        {
            'ledger': settings.sandbox_code_ledger_id,
            'desktop': getattr(settings, 'sandbox_code_desktop_engine', ''),
            'profile': c.PROFILE,
            'url': settings.sandbox_code_url,
            'image': settings.sandbox_code_image,
            'models': sorted(settings.sandbox_code_model_urls),
        }
    )
    return 'hg:v3:code-worker:' + signature


def accepting() -> bool:
    from app.integrations.cache import cache
    from redis.exceptions import RedisError

    settings = get_settings()
    if not settings.sandbox_code_accept_new or settings.sandbox_code_emergency_stop:
        return False
    if not _production(settings):
        return True  # The disposable local harness calls process_one directly.
    try:
        return cache.get(worker_key(settings)) == 'ready'
    except RedisError:
        return False


async def readiness_heartbeat(cache, settings):
    """Advertise only workers that have reached their configured v3 node over mTLS."""
    from app.core.db import SessionFactory
    from sqlalchemy import func, select

    def clock():
        with SessionFactory.begin() as db:
            return db.scalar(select(func.clock_timestamp())).timestamp()

    async def timestamp():
        return await asyncio.to_thread(clock)

    while True:
        try:
            async with asyncio.timeout(25), client(settings) as http:
                await _negotiate(http, settings, timestamp)
                await asyncio.to_thread(cache.setex, worker_key(settings), 35, 'ready')
        except Exception:
            # No heartbeat on failure. Recovery, cancellation and v2 stay available.
            pass
        await asyncio.sleep(10)


def _unavailable():
    return ModelCallError('SANDBOX_UNAVAILABLE', '代码执行节点的身份、配置或时钟未通过校验')


def _unknown():
    return ModelCallError('SANDBOX_OUTCOME_UNKNOWN', '代码执行结果尚未确认，请核对原尝试')


def _invalid():
    return ModelCallError('SANDBOX_INVALID_RESULT', '代码执行回执、清单或产物未通过校验')


def client(settings) -> httpx.AsyncClient:
    try:
        verify, token = _identity(settings)
        return httpx.AsyncClient(
            base_url=settings.sandbox_code_url,
            verify=verify,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(5, connect=2, write=15),
            headers={'Authorization': 'Bearer ' + token, 'Accept-Encoding': 'identity'},
        )
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, httpx.InvalidURL):
        raise _unavailable() from None


def _manifest(value, settings, *, dispatch: bool):
    try:
        data = c.Manifest.model_validate(value).model_dump(mode='json')
        if data != value or data['ledger_id'] != settings.sandbox_code_ledger_id:
            raise _unavailable()
        if dispatch and (data['image'] != settings.sandbox_code_image or data['profile'] != c.digest(c.PROFILE)):
            raise _unavailable()
        return data
    except (ValueError, TypeError, AttributeError):
        raise _unavailable() from None


def _check_inputs(manifest, blobs):
    descriptors = manifest['blobs']
    if not isinstance(blobs, dict) or set(blobs) != {item['slot'] for item in descriptors}:
        raise ModelCallError('SANDBOX_INPUT_INVALID', '本次执行的输入文件与清单不符')
    for item in descriptors:
        raw = blobs[item['slot']]
        if not isinstance(raw, bytes) or len(raw) != item['size'] or c.sha(raw) != item['sha256']:
            raise ModelCallError('SANDBOX_INPUT_INVALID', '文件或程序版本已变化，请重新确认')


async def _time(authorize: Authorize) -> float:
    try:
        value = await authorize()
    except ModelCallError:
        raise
    except Exception:
        # An unexpected database failure can contain statement details. It must
        # neither expose them nor turn into permission to renew the attempt.
        raise ModelCallError('TASK_ACCESS_REVOKED', '本次代码任务的执行授权未能确认') from None
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise _unavailable()
    return value


async def _bounded(response: httpx.Response, limit: int) -> bytes:
    if response.headers.get('content-encoding', 'identity') != 'identity':
        raise _invalid()
    declared = response.headers.get('content-length')
    if declared is not None and (not declared.isdigit() or len(declared) > 10 or int(declared) > limit):
        raise _invalid()
    raw = bytearray()
    async for block in response.aiter_bytes():
        if len(raw) + len(block) > limit:
            raise _invalid()
        raw.extend(block)
    if declared is not None and int(declared) != len(raw):
        raise _invalid()
    return bytes(raw)


async def _json(http, method: str, path: str, *, conflict=False, **kwargs) -> dict | None:
    async with http.stream(method, path, **kwargs) as response:
        if conflict and response.status_code == 409:
            return None
        if response.status_code == 503 and path == '/v3/ready':
            info = json.loads(await _bounded(response, c.METADATA_LIMIT))
            if not isinstance(info, dict) or info.get('reason') != 'capacity':
                raise _unavailable()
            raise ModelCallError('SANDBOX_BUSY', '代码执行节点暂时无可用容量')
        if response.status_code == 429:
            raise ModelCallError('SANDBOX_BUSY', '代码执行节点暂时无可用容量')
        if response.status_code != 200:
            if path in ('/v3/health', '/v3/ready'):
                raise _unavailable()
            raise _unknown()
        raw = await _bounded(response, c.METADATA_LIMIT)
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise _invalid()
        return body


async def _negotiate(http, settings, authorize: Authorize):
    production = _production(settings)
    local = desktop(settings)
    runtime = 'runsc' if production and not local else 'runc'
    try:
        for sample in range(2):
            before = await _time(authorize)
            info = await _json(http, 'GET', '/v3/health')
            after = await _time(authorize)
            server_time = info.get('server_time')
            if (
                info.get('protocol') != c.PROTOCOL
                or info.get('production') is not production
                or info.get('desktop', False) is not local
                or info.get('runtime') != runtime
                or info.get('profile') != c.digest(c.PROFILE)
                or info.get('image') != settings.sandbox_code_image
                or info.get('ledger_id') != settings.sandbox_code_ledger_id
                or info.get('clock_margin_seconds') != c.CLOCK_MARGIN
                or type(server_time) not in (int, float)
                or not math.isfinite(server_time)
            ):
                raise _unavailable()
            if before <= after and max(abs(server_time - before), abs(server_time - after)) <= c.CLOCK_MARGIN:
                break
            if sample or after - before <= c.CLOCK_MARGIN:
                raise _unavailable()
        await _time(authorize)
        ready = await _json(http, 'GET', '/v3/ready', timeout=15)
        if (
            ready.get('protocol') != c.PROTOCOL
            or ready.get('desktop', False) is not local
            or ready.get('runtime') != runtime
            or ready.get('ready') is not True
            or ready.get('reason') != 'ready'
        ):
            raise _unavailable()
    except TRANSPORT_ERRORS:
        raise _unavailable() from None


def _path(manifest):
    return '/v3/attempts/' + manifest['attempt_id']


def _headers(manifest, digest):
    return {
        'X-Ledger-Id': manifest['ledger_id'],
        'X-Manifest-SHA256': c.digest(manifest),
        'X-Result-SHA256': digest,
    }


def _check(status, manifest):
    if (
        not isinstance(status, dict)
        or status.get('protocol') != c.PROTOCOL
        or status.get('ledger_id') != manifest['ledger_id']
        or any(type(status.get(k)) is not bool for k in ('cleaned', 'closed', 'profile_verified'))
        or type(status.get('generation')) is not int
        or status.get('generation') != manifest['generation']
        or status.get('manifest_sha256') != c.digest(manifest)
    ):
        raise _unknown()
    return status


def _status_fields(status):
    # 原始响应包含第三方字段时只返回协议字段。失败信息另行按固定错误码白名单投影。
    return {
        key: status[key]
        for key in (
            'protocol',
            'manifest_sha256',
            'ledger_id',
            'generation',
            'phase',
            'closed',
            'cleaned',
            'profile_verified',
            'result_state',
        )
        if key in status
    }


async def _create(http, manifest, blobs, authorize):
    path = _path(manifest)
    now = await _time(authorize)
    if now >= manifest['create_before'] or manifest['create_before'] > now + c.CREATE_WINDOW + 2:
        raise ModelCallError('SANDBOX_DEADLINE', '本次执行的创建窗口无效或已过期')
    status = await _json(http, 'PUT', path, json=manifest, conflict=True, timeout=15)
    if status is None:
        # 传输回复丢失后只查询原尝试，不把冲突解读为可以启动新一轮。
        await _time(authorize)
        prior = _check(await _json(http, 'GET', path), manifest)
        if prior['phase'] in ('sealed', 'failed'):
            return prior
        raise _unknown()
    _check(status, manifest)
    if status['phase'] == 'created':
        for item in manifest['blobs']:
            await _time(authorize)
            slot = item['slot']
            status = _check(await _json(http, 'PUT', path + '/blobs/' + slot, content=blobs[slot]), manifest)
            if status['phase'] not in ('created', 'input_ready'):
                raise _unknown()
    if status['phase'] not in ('input_ready', 'sealed', 'failed'):
        raise _unknown()
    return status


async def _run(http, manifest, authorize):
    path = _path(manifest)
    sequence, next_renewal = 0, 0.0
    async with asyncio.timeout(c.HARD_SECONDS):
        while True:
            now = await _time(authorize)
            if not sequence or time.monotonic() >= next_renewal:
                sequence += 1
                permit = c.ExecutionPermit(
                    ledger_id=manifest['ledger_id'],
                    manifest_sha256=c.digest(manifest),
                    generation=manifest['generation'],
                    seq=sequence,
                    not_after=now + c.LEASE_SECONDS,
                )
                next_renewal = time.monotonic() + RENEW_SECONDS
                endpoint = path + ('/start' if sequence == 1 else '/renew')
                status = await _json(http, 'POST', endpoint, json=permit.model_dump(mode='json'), conflict=True)
                if status is None:
                    # 失败尝试可能恰在续租前关闭。只认同一清单的最终回执，绝不补签。
                    await _time(authorize)
                    status = _check(await _json(http, 'GET', path), manifest)
                    if status['phase'] not in ('sealed', 'failed'):
                        raise _unknown()
            else:
                status = await _json(http, 'GET', path)
            if _check(status, manifest)['phase'] != 'running':
                return status
            if status.get('closed') is not False:
                raise _unknown()
            await asyncio.sleep(min(POLL_SECONDS, max(0.0, next_renewal - time.monotonic())))


async def _receive(http, manifest, status, authorize):
    if status.get('cleaned') is not True:
        raise _unknown()
    if status.get('phase') == 'failed':
        error, line = status.get('error'), status.get('error_line')
        if (
            status.get('closed') is not True
            or status.get('result_state') != 'none'
            or status.get('result') is not None
            or error not in FAILED_CODES
            or line is not None
            and (type(line) is not int or not 1 <= line <= c.SCRIPT_LIMIT)
        ):
            raise _unknown()
        return {**_status_fields(status), 'error': error, 'error_line': line, 'result': None}, {}
    if (
        status.get('phase') != 'sealed'
        or status.get('closed') is not False
        or status.get('profile_verified') is not True
        or status.get('result_state') != 'sealed'
        or status.get('error') is not None
    ):
        raise _unknown()
    try:
        result = c.validate_receipt(manifest, status['result'])
    except (KeyError, ValueError, TypeError, OverflowError):
        raise _invalid() from None
    files = {}
    for entry in result['files']:
        slot, digest = entry['slot'], entry['sha256']
        await _time(authorize)
        async with http.stream('GET', _path(manifest) + '/results/' + slot, timeout=15) as reply:
            if reply.status_code != 200 or any(
                reply.headers.get(k) != value for k, value in _headers(manifest, digest).items()
            ):
                raise _invalid()
            raw = await _bounded(reply, entry['size'])
        if len(raw) != entry['size'] or c.sha(raw) != digest:
            raise _invalid()
        files[slot] = raw
    return {**_status_fields(status), 'error': None, 'error_line': None, 'result': result}, files


async def execute(manifest: dict, blobs: dict[str, bytes], authorize: Authorize) -> tuple[dict, dict[str, bytes]]:
    """只执行给定代次。每次传输和许可前重新授权；异常交由调用者持久停止并对账。"""
    settings = get_settings()
    data = _manifest(manifest, settings, dispatch=True)
    _check_inputs(data, blobs)
    try:
        async with client(settings) as http:
            async with asyncio.timeout(30):
                await _negotiate(http, settings, authorize)
            async with asyncio.timeout(c.CREATE_WINDOW):
                status = await _create(http, data, blobs, authorize)
            if status['phase'] == 'input_ready':
                status = await _run(http, data, authorize)
            async with asyncio.timeout(c.HARD_SECONDS):
                result = await _receive(http, data, status, authorize)
            await _time(authorize)
            return result
    except TRANSPORT_ERRORS:
        raise _unknown() from None


async def acknowledge(manifest: dict, sha256: str) -> bool:
    """在业务提交后确认整份结果，允许相同回执幂等重试。"""
    if not isinstance(sha256, str) or not c.SHA.fullmatch(sha256):
        return False
    try:
        settings = get_settings()
        data = _manifest(manifest, settings, dispatch=False)
        async with asyncio.timeout(10), client(settings) as http:
            receipt = await _json(http, 'POST', _path(data) + '/ack', headers=_headers(data, sha256))
        return (
            receipt.get('acknowledged') is True
            and receipt.get('ledger_id') == data['ledger_id']
            and receipt.get('manifest_sha256') == c.digest(data)
        )
    except (ModelCallError, *TRANSPORT_ERRORS):
        return False


async def stop(manifest: dict) -> dict | None:
    """失联、账本变化或未确认清理时保持待核对；恢复无需接受新任务或签发运行许可。"""
    try:
        settings = get_settings()
        data = _manifest(manifest, settings, dispatch=False)
        async with asyncio.timeout(15), client(settings) as http:
            for _ in range(12):
                status = _check(await _json(http, 'POST', _path(data) + '/cancel', json=data), data)
                if (
                    status.get('closed') is True
                    and status.get('cleaned') is True
                    and status.get('phase') in ('stopped', 'failed', 'acknowledged')
                    and status.get('result_state') in ('none', 'discarded', 'expired', 'acknowledged')
                ):
                    return _status_fields(status)
                if status.get('phase') not in ('running', 'stopping'):
                    return None
                await asyncio.sleep(0.25)
    except (ModelCallError, *TRANSPORT_ERRORS):
        return None
    return None
