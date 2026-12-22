"""v3 客户端的离线协议测试。无需真实端点、业务数据、Docker 或模型调用。"""
import asyncio
import json
import secrets
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.integrations.models import ModelCallError
from app.modules.agents import code_client as client
from app.sandbox import code_contract as c

IMAGE = 'sha256:' + 'c' * 64
PRIVATE = 'untrusted-diagnostic'
SOURCE = {'f001.csv': b'k\n42\n', 'f002.txt': b'note', 'main.py': b'# simulated only'}
OUTPUT = {'one.csv': b'a\n42\n', 'two.txt': b'ok'}


def synthetic(settings, *, inspect=False):
    blobs = {k: v for k, v in SOURCE.items() if not inspect or k != 'main.py'}
    plan = c.Manifest(
        protocol=3, ledger_id=settings.sandbox_code_ledger_id, org_id=uuid4(), owner_id=uuid4(),
        run_id=uuid4(), action_id=uuid4(), attempt_id=uuid4(), generation=1, approval_id=uuid4().hex,
        authorization_sha256='1' * 64, image=IMAGE, profile=c.digest(c.PROFILE),
        create_before=int(time.time()) + 55, snapshot=0, operation='inspect' if inspect else 'python',
        blobs=[{'slot': slot, 'size': len(data), 'sha256': c.sha(data)} for slot, data in blobs.items()],
        outputs=[] if inspect else list(OUTPUT))
    return plan.model_dump(mode='json'), blobs


def receipt(manifest):
    value = {
        'inputs': [{'slot': b['slot'], 'metrics': {'rows': 1}} for b in manifest['blobs'] if b['slot'] != 'main.py'],
        'files': [{'slot': slot, 'size': len(OUTPUT[slot]), 'sha256': c.sha(OUTPUT[slot]),
                   'metrics': {'rows': 1}} for slot in manifest['outputs']]}
    return {**value, 'sha256': c.digest(value)}


@pytest.fixture
def settings(monkeypatch):
    cfg = SimpleNamespace(
        sandbox_production=False, environment='test', sandbox_code_url='http://127.0.0.1:18186',
        sandbox_code_token=secrets.token_hex(32), sandbox_code_token_file='',
        sandbox_code_ca='', sandbox_code_client_cert='', sandbox_code_client_key='',
        sandbox_code_image=IMAGE, sandbox_code_ledger_id=str(uuid4()))
    monkeypatch.setattr(client, 'get_settings', lambda: cfg)
    monkeypatch.setattr(client, 'POLL_SECONDS', .001)
    return cfg


class Endpoint:
    def __init__(self, cfg, monkeypatch, fault=''):
        self.plan, self.blobs = synthetic(cfg)
        self.cfg, self.fault = cfg, fault
        self.path = '/v3/attempts/' + self.plan['attempt_id']
        self.requests, self.permits = [], []
        self.allowed, self.pending = 0, False
        self.revoked = False
        self.clock = time.time()
        self.retrieved = 0
        mock = httpx.MockTransport(self.request)
        original = httpx.AsyncClient

        def construct(**kwargs):
            assert kwargs.get('trust_env') is False and kwargs.get('follow_redirects') is False
            return original(transport=mock, **kwargs)
        monkeypatch.setattr(client.httpx, 'AsyncClient', construct)
        monkeypatch.setattr(client, 'RENEW_SECONDS', 0.)

    async def authorize(self):
        if self.revoked:
            raise ModelCallError('TASK_ACCESS_REVOKED', 'revoked')
        self.allowed += 1
        self.pending = True
        return self.clock

    def status(self, phase, **fields):
        return httpx.Response(200, json={
            'protocol': 3, 'phase': phase, 'manifest_sha256': c.digest(self.plan),
            'ledger_id': self.plan['ledger_id'], 'generation': self.plan['generation'],
            'profile_verified': phase == 'sealed', 'closed': phase in ('failed', 'stopped'),
            'cleaned': phase in ('failed', 'sealed', 'stopped'), 'result_state': 'sealed' if phase == 'sealed' else 'none',
            'result': receipt(self.plan) if phase == 'sealed' else None, 'diagnostics': PRIVATE, **fields})

    async def request(self, req):
        path, fault = req.url.path, self.fault
        assert req.headers['Authorization'] == 'Bearer ' + self.cfg.sandbox_code_token
        if not path.endswith(('/ack', '/cancel')):
            assert self.pending
            self.pending = False
        self.requests.append((req.method, path))
        if fault == 'offline':
            raise httpx.ReadTimeout(PRIVATE)
        if path == '/v3/health':
            info = dict(protocol=3, production=False, runtime='runc', image=IMAGE, profile=c.digest(c.PROFILE),
                        ledger_id=self.plan['ledger_id'], server_time=self.clock, clock_margin_seconds=c.CLOCK_MARGIN)
            if self.cfg.environment == 'production':
                info.update(production=True, runtime='runc' if fault == 'downgrade' else 'runsc')
            if fault == 'clock':
                info['server_time'] += 10
            if fault in ('protocol', 'production', 'image', 'ledger_id', 'runtime', 'profile'):
                info[fault] = PRIVATE
            return httpx.Response(200, json=info)
        if path == '/v3/ready':
            if fault == 'capacity':
                return httpx.Response(503, json={'reason': 'capacity'})
            runtime = 'runsc' if self.cfg.environment == 'production' else 'runc'
            return httpx.Response(200, json=dict(protocol=3, ready=True, reason='ready', runtime=runtime))
        assert path.startswith(self.path)
        suffix = path[len(self.path):]
        if not suffix and req.method == 'PUT':
            assert json.loads(req.content) == self.plan
            if fault == 'wrong_generation':
                return self.status('created', generation=2)
            if fault == 'oversize':
                return httpx.Response(200, content=b'x' * (c.METADATA_LIMIT + 1))
            return self.status('created')
        if suffix.startswith('/blobs/'):
            slot = suffix.rsplit('/', 1)[1]
            assert req.method == 'PUT' and req.content == self.blobs[slot]
            if fault == 'revoke_upload':
                self.revoked = True
            return self.status('input_ready' if slot == 'main.py' else 'created')
        if suffix in ('/start', '/renew'):
            permit = c.ExecutionPermit.model_validate_json(req.content)
            assert (str(permit.ledger_id) == self.plan['ledger_id']
                    and permit.manifest_sha256 == c.digest(self.plan) and permit.generation == 1
                    and permit.not_after == self.clock + c.LEASE_SECONDS)
            self.permits.append(permit.seq)
            if suffix == '/start':
                if fault == 'revoke_running':
                    self.revoked = True
                return self.status('running')
            if fault == 'failed_race':
                return httpx.Response(409)
            if fault == 'unknown':
                return self.status('unknown')
            if fault == 'unclean':
                return self.status('sealed', cleaned=False)
            if fault == 'unverified':
                return self.status('sealed', profile_verified=False)
            if fault == 'receipt':
                return self.status('sealed', result={**receipt(self.plan), 'sha256': '2' * 64})
            if fault == 'closed_untrusted':
                return self.status('failed', error=PRIVATE)
            return self.status('sealed')
        if not suffix and req.method == 'GET':
            return self.status('failed', error='CODE_VALUE_ERROR', error_line=9)
        if suffix.startswith('/results/'):
            slot = suffix.rsplit('/', 1)[1]
            original = OUTPUT[slot]
            headers = {'X-Ledger-Id': self.plan['ledger_id'], 'X-Manifest-SHA256': c.digest(self.plan),
                       'X-Result-SHA256': c.sha(original)}
            if fault == 'wrong_header':
                headers['X-Manifest-SHA256'] = '9' * 64
            if fault == 'encoding':
                headers['Content-Encoding'] = 'br'
                return httpx.Response(200, headers=headers, stream=httpx.ByteStream(original))
            if fault == 'revoke_download':
                self.revoked = True
            self.retrieved += 1
            data = b'x' * len(original) if fault == 'tamper' else original
            return httpx.Response(200, content=data + b'!' if fault == 'over' else data, headers=headers)
        if suffix == '/ack':
            assert req.headers['X-Result-SHA256'] == receipt(self.plan)['sha256']
            assert req.headers['X-Ledger-Id'] == self.plan['ledger_id']
            assert req.headers['X-Manifest-SHA256'] == c.digest(self.plan)
            return httpx.Response(200, json={'acknowledged': True, 'ledger_id': self.plan['ledger_id'],
                'manifest_sha256': c.digest(self.plan) if fault != 'bad_ack' else 'e' * 64})
        if suffix == '/cancel':
            assert json.loads(req.content) == self.plan
            if fault == 'unknown':
                return self.status('unknown')
            return self.status('stopped', cleaned=fault != 'unclean')
        pytest.fail('unexpected mock request')


def test_end_to_end_transport_and_closure(settings, monkeypatch):
    target = Endpoint(settings, monkeypatch)
    assert client.configured()
    status, files = asyncio.run(client.execute(target.plan, target.blobs, target.authorize))
    assert target.permits == [1, 2] and files == OUTPUT and status['phase'] == 'sealed'
    assert target.retrieved == 2 and PRIVATE not in json.dumps(status)
    assert asyncio.run(client.acknowledge(target.plan, status['result']['sha256']))
    closure = asyncio.run(client.stop(target.plan))
    assert closure['closed'] and closure['cleaned'] and PRIVATE not in json.dumps(closure)


@pytest.mark.parametrize('fault', [
    'clock', 'protocol', 'production', 'image', 'ledger_id', 'runtime', 'profile', 'capacity',
    'wrong_generation', 'oversize', 'unknown', 'unclean', 'unverified', 'receipt', 'closed_untrusted',
    'wrong_header', 'encoding', 'tamper', 'over', 'offline',
])
def test_invalid_or_unconfirmed_results(settings, monkeypatch, fault):
    target = Endpoint(settings, monkeypatch, fault)
    with pytest.raises(ModelCallError) as exc:
        asyncio.run(client.execute(target.plan, target.blobs, target.authorize))
    if fault in ('clock', 'protocol', 'production', 'image', 'ledger_id', 'runtime', 'profile', 'capacity'):
        assert all(method == 'GET' for method, path in target.requests)
    assert PRIVATE not in str(exc.value) + str(exc.value.details)
    assert not any(path.endswith('/ack') for _, path in target.requests)


@pytest.mark.parametrize('fault, permits, downloaded', [
    ('revoke_upload', [], 0), ('revoke_running', [1], 0), ('revoke_download', [1, 2], 1),
])
def test_authorization_rechecked_for_each_request(settings, monkeypatch, fault, permits, downloaded):
    target = Endpoint(settings, monkeypatch, fault)
    with pytest.raises(ModelCallError) as exc:
        asyncio.run(client.execute(target.plan, target.blobs, target.authorize))
    assert exc.value.code == 'TASK_ACCESS_REVOKED'
    assert target.permits == permits and target.retrieved == downloaded
    assert asyncio.run(client.stop(target.plan))['closed']


def test_race_on_failure_requires_matching_closed_receipt(settings, monkeypatch):
    target = Endpoint(settings, monkeypatch, 'failed_race')
    status, raw = asyncio.run(client.execute(target.plan, target.blobs, target.authorize))
    assert status['phase'] == 'failed' and status['error'] == 'CODE_VALUE_ERROR' and status['error_line'] == 9
    assert status['closed'] and status['cleaned'] and not raw and PRIVATE not in json.dumps(status)


@pytest.mark.parametrize('fault', ['unknown', 'offline', 'unclean'])
def test_stop_does_not_claim_unconfirmed_closure(settings, monkeypatch, fault):
    target = Endpoint(settings, monkeypatch, fault)
    assert asyncio.run(client.stop(target.plan)) is None


def test_original_ledger_remains_recoverable_after_profile_upgrade(settings, monkeypatch):
    target = Endpoint(settings, monkeypatch)
    settings.sandbox_code_image = 'sha256:' + 'd' * 64
    assert asyncio.run(client.stop(target.plan))['closed']
    target.fault = 'bad_ack'
    assert not asyncio.run(client.acknowledge(target.plan, receipt(target.plan)['sha256']))
    settings.sandbox_code_ledger_id = str(uuid4())
    assert asyncio.run(client.stop(target.plan)) is None
    assert not asyncio.run(client.acknowledge(target.plan, receipt(target.plan)['sha256']))


def test_invalid_input_refused_before_network(settings, monkeypatch):
    target = Endpoint(settings, monkeypatch)
    with pytest.raises(ModelCallError) as exc:
        asyncio.run(client.execute(target.plan, {**target.blobs, 'main.py': b'changed'}, target.authorize))
    assert exc.value.code == 'SANDBOX_INPUT_INVALID'
    assert target.requests == []


@pytest.mark.parametrize('address', ['http://localhost', 'http://runner.invalid', 'http://127.0.0.1/path',
                                    'http://127.0.0.1?a', 'http://127.0.0.1#bad', 'http://127.0.0.1:0'])
def test_plaintext_loopback_only(settings, address):
    settings.sandbox_code_url = address
    assert not client.configured()


def test_production_requires_private_mtls_and_separate_identity(settings):
    settings.environment = 'production'
    assert not client.configured()
    settings.sandbox_code_url = 'https://runner.internal:18186'
    assert not client.configured()
    settings.environment = 'test'
    settings.sandbox_code_url = 'http://127.0.0.1:18186'
    settings.sandbox_runner_ledger_id = settings.sandbox_code_ledger_id
    assert not client.configured()


def test_production_refuses_downgrade_before_manifest(settings, monkeypatch):
    settings.environment = 'production'
    settings.sandbox_code_url = 'https://runner.internal:18186'
    # TLS credentials are not required by the in-memory transport.
    monkeypatch.setattr(client, '_identity', lambda cfg: (True, cfg.sandbox_code_token))
    target = Endpoint(settings, monkeypatch, 'downgrade')
    with pytest.raises(ModelCallError) as exc:
        asyncio.run(client.execute(target.plan, target.blobs, target.authorize))
    assert exc.value.code == 'SANDBOX_UNAVAILABLE'
    assert target.requests == [('GET', '/v3/health')]
    target.fault = ''
    status, files = asyncio.run(client.execute(target.plan, target.blobs, target.authorize))
    assert files == OUTPUT and status['phase'] == 'sealed'


@pytest.mark.parametrize('inspect', [True, False])
def test_in_process_runner_protocol(tmp_path, settings, monkeypatch, inspect):
    """Exercise real HTTP routes and a disposable ledger. No model, program or Docker endpoint."""
    from app.sandbox.code_runner import Engine, create_app

    runner = Engine(tmp_path, IMAGE)
    runner.initialize_ledger()
    settings.sandbox_code_ledger_id = runner.ledger_id
    plan, blobs = synthetic(settings, inspect=inspect)
    expected = {} if inspect else OUTPUT

    def simulated_execution(ident, manifest, parts):
        assert manifest == plan and ident == plan['attempt_id'] and parts == list(blobs.values())
        return receipt(plan), list(expected.values())

    async def authorize():
        return time.time()

    monkeypatch.setattr(runner, 'initialize', lambda: None)
    monkeypatch.setattr(runner, 'cleanup', lambda ident: True)
    monkeypatch.setattr(runner, 'execute', simulated_execution)
    monkeypatch.setattr(runner, 'readiness', lambda: dict(
        protocol=c.PROTOCOL, runtime=runner.runtime, ready=True, reason='ready'))
    app = create_app(runner, settings.sandbox_code_token)
    original = httpx.AsyncClient
    monkeypatch.setattr(client.httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.ASGITransport(app=app), **kwargs))
    try:
        status, files = asyncio.run(client.execute(plan, blobs, authorize))
        assert files == expected and status['result'] == receipt(plan)
        assert asyncio.run(client.acknowledge(plan, status['result']['sha256']))
        closure = asyncio.run(client.stop(plan))
        assert closure['closed'] and closure['cleaned']
    finally:
        runner.pool.shutdown(wait=True)
