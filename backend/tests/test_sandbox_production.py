"""Fail closed on deployment drift, including during legacy cleanup."""
import asyncio
import json
import os
import secrets
import time
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.modules.agents import sandbox_execution as execution
from app.sandbox import contract as c, credentials, preflight
from app.sandbox.runner import Engine

IMAGE = 'sha256:' + '3' * 64


@pytest.fixture
def strict(monkeypatch, tmp_path):
    settings = get_settings()
    for key, value in dict(environment='production', sandbox_production=False, cookie_secure=True,
                           sandbox_runner_url='https://runner.invalid', sandbox_runner_token='',
                           sandbox_runner_ledger_id=str(uuid4()), sandbox_runner_image=IMAGE,
                           sandbox_accept_new=None, sandbox_allow_projects=False, sandbox_allow_devices=False).items():
        monkeypatch.setattr(settings, key, value)
    for key in ('token_file', 'client_key', 'client_cert', 'ca'):
        path = tmp_path / key
        with path.open('x') as stream:
            stream.write(secrets.token_urlsafe(48) + '\n')
        if os.name == 'posix':
            path.chmod(0o600)
        monkeypatch.setattr(settings, 'sandbox_runner_' + key, str(path))
    return settings


def test_drain_keeps_transport_and_suppresses_retries(strict):
    from app.services.task_runs import recovery_options
    from types import SimpleNamespace
    assert execution.configured()
    assert not execution.accepting()
    assert all(preflight.check_config(strict, execution).values())
    assert not recovery_options(SimpleNamespace(request={'_sandbox_input': {}}))['can_retry']
    strict.sandbox_accept_new = True
    assert execution.accepting()
    strict.sandbox_allow_devices = True
    assert not preflight.check_config(strict, execution)['scope_consistent']


@pytest.mark.parametrize('field,value', [
    ('url', 'http://127.0.0.1:18185'), ('url', 'https://'), ('url', 'https://runner.invalid:65536'),
    ('url', 'https://runner.invalid/query'), ('url', 'https://runner.invalid?bad'),
    ('ledger_id', ''), ('image', 'python:latest'), ('token_file', ''), ('client_key', 'relative'),
])
def test_configuration_refuses_incomplete_or_insecure_options(strict, field, value):
    setattr(strict, 'sandbox_runner_' + field, value)
    assert not execution.configured()
    with pytest.raises(ModelCallError):
        execution.client()


def test_inline_and_ambiguous_credentials_are_rejected(strict):
    strict.sandbox_runner_token = secrets.token_urlsafe(48)
    assert not execution.configured()
    strict.sandbox_runner_token_file = ''
    assert not execution.configured()
    with pytest.raises(RuntimeError):
        credentials.service_token(strict.sandbox_runner_token, '', production=True)


@pytest.mark.parametrize('fault', ['development', 'ledger', 'capacity', 'clock', 'ok'])
def test_ready_and_pin(strict, monkeypatch, fault):
    monkeypatch.setattr(execution, 'database_time', time.time)

    def request(req):
        if req.url.path == '/health':
            return httpx.Response(200, json={
                'protocol': 2, 'profile': c.digest(c.PROFILE), 'image': IMAGE,
                'server_time': time.time() + (10 if fault == 'clock' else 0),
                'production': fault != 'development',
                'ledger_id': str(uuid4()) if fault == 'ledger' else strict.sandbox_runner_ledger_id})
        assert req.url.path == '/ready'
        busy = fault == 'capacity'
        return httpx.Response(503 if busy else 200, json={
            'protocol': 2, 'ready': not busy, 'reason': 'capacity' if busy else 'ready',
            'capacity': dict(active=0, max_active=12, running=0, max_running=2, state_free_bytes=2**30),
            'backlog': dict(stopping=0, unknown=0, sealed=0)})

    monkeypatch.setattr(execution, 'client', lambda: httpx.AsyncClient(transport=httpx.MockTransport(request),
                                                                      base_url=strict.sandbox_runner_url))
    report = asyncio.run(preflight.check_runner(execution))
    assert report['ok'] == (fault == 'ok')
    assert report['checks']['health_and_db_clock'] == (fault in {'ok', 'capacity'})
    assert report['reason'] == {'development': 'production_required', 'ledger': 'ledger_mismatch',
                                'clock': 'clock_unverified', 'capacity': 'capacity', 'ok': 'ready'}[fault]


def test_slow_clock_sample_repeats_read_only_handshake_once(strict, monkeypatch):
    times = iter([100, 101, 101, 101.1])
    monkeypatch.setattr(execution, 'database_time', lambda: next(times))
    calls = []

    def request(req):
        calls.append((req.method, req.url.path))
        return httpx.Response(200, json={'protocol': 2, 'profile': c.digest(c.PROFILE), 'image': IMAGE,
                                        'server_time': 101, 'production': True,
                                        'ledger_id': strict.sandbox_runner_ledger_id})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(request), base_url=strict.sandbox_runner_url) as http:
            return await execution.negotiate(http)

    assert asyncio.run(exercise()) == strict.sandbox_runner_ledger_id
    assert calls == [('GET', '/health')] * 2


def test_legacy_cleanup_requires_matching_ledger_before_dispatch(strict):
    def request(req):
        assert req.method == 'GET' and req.url.path == '/health'
        return httpx.Response(200, json={'production': True, 'protocol': 2, 'ledger_id': str(uuid4())})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(request), base_url=strict.sandbox_runner_url) as http:
            with pytest.raises(ModelCallError):
                await execution.stop(http, '/attempts/' + str(uuid4()), {'generation': 1})

    asyncio.run(exercise())


def test_legacy_receipt_does_not_mutate_unrelated_ledger(tmp_path):
    engine = Engine(tmp_path, IMAGE, production=True)
    engine.initialize_ledger()
    manifest = {'generation': 1, 'action_id': str(uuid4())}
    ident = str(uuid4())
    output = b'historical result'
    with engine.connection() as db:
        db.execute("INSERT INTO attempts(id,manifest,phase,deadline,output,cleaned,result_sha,result_state) "
                   "VALUES(?,?,'sealed',?,?,1,?,'sealed')",
                   (ident, json.dumps(manifest), time.time() + 3600, output, c.sha(output)))
    with pytest.raises(HTTPException):
        engine.cancel(ident)
    with pytest.raises(HTTPException):
        engine.acknowledge(ident, c.sha(output), str(uuid4()), c.digest(manifest))
    assert engine.status(ident)['phase'] == 'sealed'
    assert engine.acknowledge(ident, c.sha(output), engine.ledger_id, c.digest(manifest))['acknowledged']
    engine.pool.shutdown()
