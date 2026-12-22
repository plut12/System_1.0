"""Offline tests: every HTTP request terminates in MockTransport."""
import asyncio
import io
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.sandbox import contract as c, csv_program, probe
from app.sandbox.runner import Manifest, ExecutionPermit


IMAGE = 'sha256:' + 'a' * 64
PRIVATE = 'example-private-diagnostic'


class Runner:
    def __init__(self, monkeypatch, fault=''):
        self.ledger = str(uuid4())
        self.fault = fault
        self.attempts = {}
        self.cancelled = []
        self.two_started = asyncio.Event()
        self.starts = 0
        self.running = self.peak = 0
        monkeypatch.setattr(probe, 'get_settings', lambda: SimpleNamespace(sandbox_runner_image=IMAGE,
            sandbox_runner_ledger_id='', sandbox_production=False, environment='test'))
        monkeypatch.setattr(probe.execution, 'client', lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(self.request), base_url='https://probe.invalid'))
        monkeypatch.setattr(probe.execution, 'database_time', lambda: pytest.fail('probe called business database'))
        monkeypatch.setattr(probe, 'POLL_SECONDS', 0)

    async def request(self, req):
        path = req.url.path
        if path == '/health':
            return httpx.Response(200, json={'protocol': 2, 'profile': c.digest(c.PROFILE), 'image': IMAGE,
                'ledger_id': self.ledger, 'server_time': time.time() + (10 if self.fault == 'clock' else 0)})
        _, _, ident, *suffix = path.split('/')
        stage = suffix[0] if suffix else ''
        if req.method == 'PUT' and not stage:
            manifest = Manifest.model_validate_json(req.content).model_dump(mode='json')
            assert manifest['ledger_id'] == self.ledger
            assert manifest['generation'] == 1
            self.attempts[ident] = {'manifest': manifest, 'phase': 'created', 'seq': 0}
        row = self.attempts[ident]
        manifest = row['manifest']
        status = {'protocol': 2, 'ledger_id': self.ledger, 'manifest_sha256': c.digest(manifest), 'generation': 1}
        if stage == 'input':
            assert c.sha(req.content) == manifest['input_sha256']
            row['output'] = csv_program.calculate(io.StringIO(req.content.decode()))
            row['phase'] = 'input_ready'
        elif stage in {'start', 'renew'}:
            permit = ExecutionPermit.model_validate_json(req.content)
            assert permit.seq == row['seq'] + 1 and permit.manifest_sha256 == c.digest(manifest)
            assert time.time() < permit.not_after <= time.time() + c.LEASE_SECONDS
            row['seq'] = permit.seq
            if stage == 'start':
                self.starts += 1
                if self.starts == 2:
                    self.two_started.set()
                if self.fault == 'cancel_run':
                    await asyncio.Future()
                if self.fault == 'timeout':
                    await asyncio.sleep(5)
                if self.fault == 'busy':
                    return httpx.Response(429, json={'detail': PRIVATE})
                self.running += 1
                self.peak = max(self.peak, self.running)
                row['phase'] = 'running'
                if self.fault == 'binding':
                    status['ledger_id'] = str(uuid4())
            else:
                self.running -= 1
                row['phase'] = 'sealed'
                status.update(profile_verified=True, cleaned=True, result_state='sealed',
                              result={'size': len(row['output']), 'sha256': c.sha(row['output'])})
        elif stage == 'result':
            if row['phase'] == 'acknowledged' and self.fault != 'retained':
                return httpx.Response(409)
            headers = {'X-Result-SHA256': c.sha(row['output']), 'X-Manifest-SHA256': c.digest(manifest),
                       'X-Ledger-Id': self.ledger}
            return httpx.Response(200, content=row['output'] if self.fault != 'output' else b'invalid', headers=headers)
        elif stage == 'ack':
            assert req.headers['X-Result-SHA256'] == c.sha(row['output'])
            assert req.headers['X-Ledger-Id'] == self.ledger and req.headers['X-Manifest-SHA256'] == c.digest(manifest)
            row['phase'] = 'acknowledged'
            return httpx.Response(200, json={**status, 'acknowledged': self.fault != 'ack'})
        elif stage == 'cancel':
            assert json.loads(req.content) == manifest
            self.cancelled.append(ident)
            if self.fault == 'cancel_unconfirmed':
                return httpx.Response(503, json={'detail': PRIVATE})
            row['phase'] = 'stopped'
            status.update(closed=True, cleaned=True)
        elif req.method == 'GET' and not stage:
            status.update(closed=True, cleaned=self.fault != 'cancel_unconfirmed', result_state='acknowledged')
        return httpx.Response(200, json={**status, 'phase': row['phase']})


def test_boundary_fixture_matches_row_and_byte_limits():
    raw, expected = probe.fixture(123456789, True)
    assert len(raw) == c.INPUT_LIMIT and raw.count(b'\n') == c.MAX_ROWS + 1
    assert csv_program.calculate(io.StringIO(raw.decode())) == expected


def test_parallel_synthetic_inputs_have_independent_payloads_and_receipts(monkeypatch):
    runner = Runner(monkeypatch)
    report = asyncio.run(probe.run_probe(jobs=4, concurrency=2))
    assert report['ok'] and report['passed'] == 4 and report['failed'] == 0
    assert report['cleanup'] == {'confirmed': 4} and not report['failure_codes']
    assert 1 < runner.peak <= 2 and not runner.cancelled
    assert len({r['manifest']['input_sha256'] for r in runner.attempts.values()}) == 4
    assert len({r['manifest']['org_id'] for r in runner.attempts.values()}) == 1
    assert all(r['phase'] == 'acknowledged' for r in runner.attempts.values())
    assert report['latency_ms']['p50'] <= report['latency_ms']['p95'] <= report['latency_ms']['max']


@pytest.mark.parametrize(('fault', 'code'), [('clock', 'CLOCK_UNVERIFIED'), ('binding', 'ATTEMPT_BINDING_MISMATCH'),
    ('output', 'RESULT_VALUE_MISMATCH'), ('ack', 'ACK_BINDING_MISMATCH'), ('retained', 'RESULT_RELEASE_UNCONFIRMED'),
    ('cancel_unconfirmed', 'CLEANUP_UNCONFIRMED'), ('timeout', 'ATTEMPT_TIMEOUT'), ('busy', 'RUNNER_BUSY')])
def test_failures_cancel_only_created_attempts_and_redact_reports(monkeypatch, fault, code):
    runner = Runner(monkeypatch, fault)
    if fault == 'timeout':
        monkeypatch.setattr(probe, 'ATTEMPT_SECONDS', 0.1)
    report = asyncio.run(probe.run_probe())
    assert not report['ok'] and report['failure_codes'] == {code: 1}
    assert runner.cancelled == list(runner.attempts)
    assert report['cleanup'] == {('not_started' if fault == 'clock' else
                                  'unknown' if fault == 'cancel_unconfirmed' else 'confirmed'): 1}
    assert PRIVATE not in json.dumps(report) and runner.ledger not in json.dumps(report)


@pytest.mark.parametrize(('jobs', 'concurrency'), [(0, 1), (probe.MAX_JOBS + 1, 1), (1, 0),
    (1, probe.MAX_CONCURRENCY + 1), (True, True)])
def test_invalid_limits_never_initialize_a_client(monkeypatch, jobs, concurrency):
    monkeypatch.setattr(probe.execution, 'client', lambda: pytest.fail('invalid arguments issued a request'))
    assert asyncio.run(probe.run_probe(jobs, concurrency))['error_code'] == 'INVALID_LIMITS'


def test_batch_deadline_keeps_waiting_cases_off_runner(monkeypatch):
    runner = Runner(monkeypatch)
    monkeypatch.setattr(probe, 'BATCH_SECONDS', 0)
    report = asyncio.run(probe.run_probe(3, 1))
    assert report['failure_codes'] == {'BATCH_TIMEOUT': 3} and report['cleanup'] == {'not_started': 3}
    assert not runner.attempts


def test_external_cancellation_finishes_targeted_cleanup_before_client_closes(monkeypatch):
    async def interrupted():
        runner = Runner(monkeypatch, 'cancel_run')
        task = asyncio.create_task(probe.run_probe(3, 2))
        await asyncio.wait_for(runner.two_started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(runner.attempts) == 2 and set(runner.cancelled) == set(runner.attempts)

    asyncio.run(interrupted())
