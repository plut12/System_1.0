"""Explicit synthetic acceptance test of the configured Runner. No business rows or files."""
import asyncio
import math
import time
from collections import Counter
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx

from app.core.config import get_settings
from app.modules.agents import sandbox_execution as execution
from app.sandbox import contract as c


MAX_JOBS = 32
MAX_CONCURRENCY = 8
BATCH_SECONDS = 180
ATTEMPT_SECONDS = c.HARD_SECONDS + 20
CLEANUP_SECONDS = 8
POLL_SECONDS = 0.5
# All probe invocations share one synthetic tenant and obey the same per-tenant capacity limit.
PROBE_ORG = str(uuid5(NAMESPACE_URL, 'urn:haigong:sandbox-probe:org'))
PROBE_OWNER = str(uuid5(NAMESPACE_URL, 'urn:haigong:sandbox-probe:owner'))


class ProbeFailure(Exception):
    """Only fixed, locally defined codes are returned to callers."""


def require(condition, code):
    if not condition:
        raise ProbeFailure(code)


async def json_request(http, method, path, code, **kwargs):
    response = await http.request(method, path, **kwargs)
    require(response.status_code != 429, 'RUNNER_BUSY')
    require(response.is_success, code)
    try:
        data = response.json()
    except ValueError:
        raise ProbeFailure('INVALID_RESPONSE') from None
    require(isinstance(data, dict), 'INVALID_RESPONSE')
    return data


async def handshake(http, image):
    before = time.time()
    info = await json_request(http, 'GET', '/health', 'HEALTH_FAILED')
    after = time.time()
    require(info.get('protocol') == c.PROTOCOL and info.get('profile') == c.digest(c.PROFILE)
            and info.get('image') == image, 'PROFILE_MISMATCH')
    clock = info.get('server_time')
    require(type(clock) in (int, float) and math.isfinite(clock) and before <= after
            and max(abs(clock - before), abs(clock - after)) <= c.CLOCK_MARGIN, 'CLOCK_UNVERIFIED')
    try:
        ledger = str(UUID(info['ledger_id']))
        settings = get_settings()
        pin = settings.sandbox_runner_ledger_id
        require(not execution.production(settings) or info.get('production') is True, 'PRODUCTION_REQUIRED')
        require(not pin or pin == ledger, 'LEDGER_MISMATCH')
        return ledger
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ProbeFailure('INVALID_LEDGER') from None


async def verify_output(http, path, manifest, expected):
    digest = c.sha(expected)
    async with http.stream('GET', path + '/result') as response:
        require(response.is_success and response.headers.get('content-encoding', 'identity') == 'identity'
                and response.headers.get('X-Result-SHA256') == digest
                and response.headers.get('X-Manifest-SHA256') == c.digest(manifest)
                and response.headers.get('X-Ledger-Id') == manifest['ledger_id'], 'RESULT_BINDING_MISMATCH')
        data = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=1024):
            require(len(data) + len(chunk) <= len(expected), 'RESULT_VALUE_MISMATCH')
            data.extend(chunk)
        require(data == expected and c.sha(data) == digest, 'RESULT_VALUE_MISMATCH')
    headers = {'X-Result-SHA256': digest, 'X-Ledger-Id': manifest['ledger_id'], 'X-Manifest-SHA256': c.digest(manifest)}
    ack = await json_request(http, 'POST', path + '/ack', 'ACK_FAILED', headers=headers)
    require(ack.get('acknowledged') is True and ack.get('ledger_id') == manifest['ledger_id']
            and ack.get('manifest_sha256') == c.digest(manifest), 'ACK_BINDING_MISMATCH')
    final = await json_request(http, 'GET', path, 'CLEANUP_UNCONFIRMED')
    require(execution.matches(final, manifest) and final.get('closed') is True and final.get('cleaned') is True
            and final.get('phase') == 'acknowledged' and final.get('result_state') == 'acknowledged', 'CLEANUP_UNCONFIRMED')
    async with http.stream('GET', path + '/result') as deleted:
        require(deleted.status_code == 409, 'RESULT_RELEASE_UNCONFIRMED')


async def exercise(http, path, manifest, source, expected):
    async def transition(method, suffix, code, **kwargs):
        status = await json_request(http, method, path + suffix, code, **kwargs)
        require(execution.matches(status, manifest), 'ATTEMPT_BINDING_MISMATCH')
        return status

    created = await transition('PUT', '', 'CREATE_FAILED', json=manifest)
    require(created.get('phase') == 'created', 'CREATE_FAILED')
    ready = await transition('PUT', '/input', 'INPUT_FAILED', content=source)
    require(ready.get('phase') == 'input_ready', 'INPUT_FAILED')
    sequence = 1
    while True:
        permit = {'ledger_id': manifest['ledger_id'], 'generation': manifest['generation'],
                  'manifest_sha256': c.digest(manifest), 'seq': sequence, 'not_after': time.time() + c.LEASE_SECONDS}
        status = await transition('POST', '/start' if sequence == 1 else '/renew', 'EXECUTION_FAILED', json=permit)
        if status.get('phase') != 'running':
            break
        sequence += 1
        await asyncio.sleep(POLL_SECONDS)
    require(status.get('phase') == 'sealed' and status.get('profile_verified') is True
            and status.get('cleaned') is True and status.get('result_state') == 'sealed', 'ISOLATION_UNCONFIRMED')
    require(status.get('result') == {'size': len(expected), 'sha256': c.sha(expected)}, 'RESULT_VALUE_MISMATCH')
    await verify_output(http, path, manifest, expected)


def fixture(number, boundary):
    if not boundary:
        return (f'value,note\n{number},x\n{number + 4},\n,tag\n'.encode(),
                (f'column,rows,missing,numeric,min,max,mean\n1,3,1,2,{number},{number + 4},{number + 2}\n'
                 '2,3,1,0,,,\n').encode())
    header, prefix = b'value,note\n', f'{number},'.encode()
    width, extra = divmod(c.INPUT_LIMIT - len(header), c.MAX_ROWS)
    row = prefix + b'x' * (width - len(prefix) - 1)
    source = b''.join((header, (row + b'x\n') * extra, (row + b'\n') * (c.MAX_ROWS - extra)))
    expected = (f'column,rows,missing,numeric,min,max,mean\n'
                f'1,{c.MAX_ROWS},0,{c.MAX_ROWS},{number},{number},{number}\n2,{c.MAX_ROWS},0,0,,,\n').encode()
    return source, expected


async def sample(http, image, number, deadline, boundary):
    start = time.monotonic()
    path = f'/attempts/{uuid4()}'
    manifest = None
    cleanup = 'not_started'
    code = None
    try:
        remaining = deadline - start
        require(remaining > 0, 'BATCH_TIMEOUT')
        async with asyncio.timeout(min(ATTEMPT_SECONDS, remaining)):
            ledger = await handshake(http, image)
            source, expected = fixture(number, boundary)
            manifest = {**{field: str(uuid4()) for field in ('run_id', 'action_id', 'approval_id')},
                        'org_id': PROBE_ORG, 'owner_id': PROBE_OWNER,
                        'protocol': c.PROTOCOL, 'generation': 1, 'ledger_id': ledger, 'profile': c.digest(c.PROFILE),
                        'image': image, 'create_before': int(time.time()) + c.CREATE_WINDOW,
                        'input_sha256': c.sha(source), 'input_size': len(source),
                        'arguments_sha256': c.digest({'probe': number}), 'authorization_sha256': c.digest({'probe': path}),
                        'delivery_sha256': c.digest({'delivery': 'synthetic-probe'})}
            await exercise(http, path, manifest, source, expected)
            cleanup = 'confirmed'
    except ProbeFailure as error:
        code = error.args[0]
    except TimeoutError:
        code = 'ATTEMPT_TIMEOUT'
    except httpx.HTTPError:
        code = 'TRANSPORT_FAILED'
    except Exception:
        code = 'PROBE_FAILED'
    finally:
        if manifest is not None and cleanup != 'confirmed':
            cleanup = 'unknown'
            try:
                async with asyncio.timeout(CLEANUP_SECONDS):
                    if await execution.stop(http, path, manifest):
                        cleanup = 'confirmed'
            except Exception:
                pass
    return code, round((time.monotonic() - start) * 1000), cleanup


async def run_probe(jobs: int = 1, concurrency: int = 1, *, boundary=False) -> dict:
    """Exercise synthetic attempts only; concurrency, total runtime and output are bounded."""
    if type(jobs) is not int or not 1 <= jobs <= MAX_JOBS or type(concurrency) is not int or not 1 <= concurrency <= MAX_CONCURRENCY:
        return {'ok': False, 'error_code': 'INVALID_LIMITS', 'max_jobs': MAX_JOBS, 'max_concurrency': MAX_CONCURRENCY}
    start = time.monotonic()
    slots = asyncio.Semaphore(concurrency)
    # Each attempt has different expected values, allowing concurrent cases to detect mixed inputs.
    first = (uuid4().int % 10**9) * MAX_JOBS + 1

    async def run_one(http, image, index):
        async with slots:
            return await sample(http, image, first + index, start + BATCH_SECONDS, boundary)

    try:
        image = get_settings().sandbox_runner_image
        async with execution.client() as http:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(run_one(http, image, index)) for index in range(jobs)]
            outcomes = [task.result() for task in tasks]
    except Exception:
        outcomes = [('CLIENT_UNAVAILABLE', 0, 'not_started')] * jobs
    failures = Counter(code for code, _, _ in outcomes if code)
    durations = sorted(ms for _, ms, _ in outcomes)
    failed = sum(failures.values())
    return {'ok': failed == 0, 'jobs': jobs, 'concurrency': concurrency, 'passed': jobs - failed, 'boundary': boundary,
            'failed': failed, 'failure_codes': dict(failures), 'cleanup': dict(Counter(state for _, _, state in outcomes)),
            'elapsed_ms': round((time.monotonic() - start) * 1000),
            'latency_ms': {'p50': durations[math.ceil(jobs * .50) - 1], 'p95': durations[math.ceil(jobs * .95) - 1],
                           'max': durations[-1]}}
