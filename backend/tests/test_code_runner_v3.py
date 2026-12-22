"""Protocol/ledger tests. No real account, Docker connection or model invocation."""
import io
import secrets
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.sandbox import code_contract as c, code_files, code_io
from app.sandbox.code_isolation import options
from app.sandbox.code_runner import Engine, ExecutionPermit, Manifest, create_app

IMAGE = 'sha256:' + 'b' * 64
FILES = {'f001.csv': b'key,qty\n1,2\n', 'main.py': b'# placeholder only\n'}


def make(**changes):
    shape = {k: uuid4() for k in ('ledger_id', 'org_id', 'owner_id', 'run_id', 'action_id', 'attempt_id')}
    shape.update(protocol=3, generation=1, approval_id=str(uuid4()), authorization_sha256='f' * 64,
                 image=IMAGE, profile=c.digest(c.PROFILE), create_before=int(time.time()) + 55,
                 snapshot=0, operation='python', outputs=['report.csv', 'notes.txt'],
                 blobs=[dict(slot=slot, size=len(raw), sha256=c.sha(raw)) for slot, raw in FILES.items()])
    shape.update(changes)
    return Manifest(**shape)


def permit(manifest, seq=1, **changes):
    attrs = dict(seq=seq, ledger_id=manifest.ledger_id, generation=manifest.generation,
                 manifest_sha256=c.digest(manifest.model_dump(mode='json')), not_after=time.time() + 8)
    attrs.update(changes)
    return ExecutionPermit(**attrs)


def result_bytes():
    data = [b'value\n9\n', b'hello']
    files = [dict(slot=slot, sha256=c.sha(raw), size=len(raw), metrics=code_files.metrics(slot, raw, True))
             for slot, raw in zip(('report.csv', 'notes.txt'), data)]
    report = dict(files=files, inputs=[dict(slot='f001.csv', metrics={'columns': 2, 'rows': 1})])
    report['sha256'] = c.digest(report)
    return report, data


@pytest.fixture
def node(tmp_path, monkeypatch):
    runner = Engine(tmp_path, IMAGE)
    runner.initialize_ledger()
    monkeypatch.setattr(runner, 'initialize', lambda: None)
    monkeypatch.setattr(runner, 'cleanup', lambda ident: True)
    monkeypatch.setattr(runner.pool, 'submit', lambda *args: None)
    yield runner
    runner.pool.shutdown()


def setup_attempt(node):
    m = make(ledger_id=node.ledger_id)
    ident = str(m.attempt_id)
    node.create(ident, m)
    for slot, raw in FILES.items():
        node.transfer(ident, slot, raw)
    return m, ident


@pytest.mark.parametrize('change', [
    {'protocol': 2}, {'outputs': ['../../a.csv']}, {'outputs': ['/path']}, {'outputs': ['file.exe']},
    {'outputs': ['report.txt', 'REPORT.txt']}, {'outputs': ['a.csv\n']}, {'operation': 'inspect'},
    {'blobs': [{'slot': 'main.py', 'size': 65537, 'sha256': 'a' * 64}]},
    {'blobs': [{'slot': 'f001.csv', 'size': True, 'sha256': 'a' * 64}]},
    {'blobs': [{'slot': '../x.csv', 'size': 2, 'sha256': 'a' * 64}]},
    {'blobs': [{'slot': '../f001.csv', 'size': 2, 'sha256': 'a' * 64},
               {'slot': 'main.py', 'size': 2, 'sha256': 'a' * 64}]},
    {'authorization_sha256': 'prefix-' + 'a' * 64},
    {'blobs': [{'slot': 'main.py', 'size': 100, 'sha256': 'a' * 64}] * 2},
    {'env': {}}, {'command': []}, {'snapshot': -1}, {'image': 'latest'}, {'runtime': 'anything'},
])
def test_reject_untrusted_shape(change):
    with pytest.raises(ValidationError):
        make(**change)


def test_status_receipt_and_ack_across_restart(node, monkeypatch):
    m, ident = setup_attempt(node)
    report, data = result_bytes()
    monkeypatch.setattr(node, 'execute', lambda *args: (report, data))
    node.start(ident, permit(m))
    node.run(ident)
    fresh = Engine(node.root, IMAGE)
    try:
        fresh.initialize_ledger()
        status = fresh.status(ident)
        assert status['phase'] == 'sealed' and status['cleaned'] and status['profile_verified']
        assert c.validate_receipt(m.model_dump(mode='json'), status['result']) == report
        with pytest.raises(HTTPException):
            fresh.acknowledge(ident, report['files'][0]['sha256'], fresh.ledger_id, status['manifest_sha256'])
        for file, raw in zip(report['files'], data):
            response = fresh.result(ident, file['slot'])
            assert response.body == raw and response.headers['x-result-sha256'] == c.sha(raw)
        for _ in range(2):
            assert fresh.acknowledge(ident, report['sha256'], fresh.ledger_id, status['manifest_sha256'])['acknowledged']
        assert fresh.status(ident)['closed']
        with fresh.connection() as db:
            assert db.execute('SELECT count(*) FROM code_data').fetchone()[0] == 0
        with pytest.raises(HTTPException):
            fresh.result(ident, 'report.csv')
    finally:
        fresh.pool.shutdown()


def test_manifest_collision_cancel_tombstone_and_unclosed_generation(node):
    m, ident = setup_attempt(node)
    with pytest.raises(HTTPException, match='manifest_changed'):
        node.create(ident, m.model_copy(update={'snapshot': 1}))
    with pytest.raises(HTTPException, match='manifest_required'):
        node.cancel(ident)
    next_try = m.model_copy(update={'generation': 2, 'attempt_id': uuid4()})
    with pytest.raises(HTTPException, match='not_closed'):
        node.create(str(next_try.attempt_id), next_try)
    assert node.cancel(ident, m)['cleaned']
    assert node.cancel(str(next_try.attempt_id), next_try)['closed']
    with pytest.raises(HTTPException, match='closed_or_expired'):
        node.create(str(next_try.attempt_id), next_try)


def test_permit_not_reused_and_cancellation_wins_race(node, monkeypatch):
    m, ident = setup_attempt(node)
    with pytest.raises(HTTPException, match='mismatch'):
        node.start(ident, permit(m, manifest_sha256='0' * 64))
    with pytest.raises(HTTPException, match='expired'):
        node.start(ident, permit(m, not_after=time.time() - 1))
    node.start(ident, permit(m))
    node.renew(ident, permit(m, 2))
    with pytest.raises(HTTPException, match='stale'):
        node.renew(ident, permit(m, 1))
    monkeypatch.setattr(node, 'execute', lambda *args: result_bytes())
    assert node.cancel(ident, m)['phase'] == 'stopping'
    node.run(ident)
    status = node.status(ident)
    assert status['phase'] == 'stopped' and status['result'] is None and status['closed']
    with node.connection() as db:
        assert not db.execute('SELECT 1 FROM code_data').fetchone()


def test_uncertain_cleanup_blocks_delivery(node, monkeypatch):
    m, ident = setup_attempt(node)
    node.start(ident, permit(m))
    monkeypatch.setattr(node, 'execute', lambda *args: result_bytes())
    monkeypatch.setattr(node, 'cleanup', lambda _: False)
    node.run(ident)
    status = node.status(ident)
    assert status['phase'] == 'unknown' and not status['cleaned'] and status['result'] is None
    with pytest.raises(HTTPException):
        node.result(ident, 'report.csv')


def test_http_contract_is_distinct_and_only_accepts_bound_bytes(node, monkeypatch):
    token = secrets.token_hex(32)
    m = make(ledger_id=node.ledger_id)
    path = '/v3/attempts/' + str(m.attempt_id)
    with TestClient(create_app(node, token)) as client:
        assert client.get('/v3/health').status_code == 401
        client.headers['Authorization'] = 'Bearer ' + token
        assert client.get('/health').status_code == 404
        assert client.get('/v3/health').json()['protocol'] == 3
        assert client.put(path, json=m.model_dump(mode='json')).json()['phase'] == 'created'
        assert client.put(path + '/blobs/f099.csv', content=b'x').status_code == 404
        assert client.put(path + '/blobs/f001.csv', content=b'x').status_code == 422
        assert client.put(path + '/blobs/f001.csv', content=b'x' * 1024).status_code == 413
        assert client.post(path + '/start', json=permit(m).model_dump(mode='json')).status_code == 409
        for slot, raw in FILES.items():
            for _ in range(2):
                assert client.put(path + '/blobs/' + slot, content=raw).is_success
        assert client.get(path).json()['phase'] == 'input_ready'
        assert client.post(path + '/start', json=permit(m).model_dump(mode='json')).is_success
        monkeypatch.setattr(node, 'execute', lambda *args: result_bytes())
        node.run(str(m.attempt_id))
        status = client.get(path).json()
        assert status['phase'] == 'sealed'
        assert client.get(path + '/results/notes.txt').content == b'hello'
        headers = {'X-Ledger-Id': node.ledger_id, 'X-Result-SHA256': status['result']['sha256'],
                   'X-Manifest-SHA256': status['manifest_sha256']}
        assert client.post(path + '/ack', headers=headers).is_success
        assert client.get(path + '/results/notes.txt').status_code == 409


@pytest.mark.parametrize('raw', [b'x,y\n1\n', b'\xff', b'x\n=1+2\n', b'a\n@SUM(1)\n', b'a\n \t+cmd\n'])
def test_output_csv_rejected(raw):
    with pytest.raises(ValueError):
        code_files.metrics('x.csv', raw, True)


def test_file_metadata_and_error_are_bounded():
    assert code_files.metrics('x.csv', b'x,y\n-3.2,+4\n', True) == {'rows': 1, 'columns': 2}
    error = code_io.failure('python', b'  File "/code/main.py", line 42, in module\nTypeError: personal text')
    assert error.code == 'CODE_TYPE_ERROR' and error.line == 42 and 'personal' not in str(error)
    result, data = result_bytes()
    expected = result['files']
    framed = b''.join(code_io.frames(expected, data))
    assert code_io.read_result(io.BytesIO(framed), 'collect') == (expected, data)
    for invalid in (framed[:-1], framed + b'x', (c.METADATA_LIMIT + 1).to_bytes(4, 'big')):
        with pytest.raises(ValueError):
            code_io.read_result(io.BytesIO(invalid), 'collect')
    expected[0]['metrics'] = {'rows': 'personal text'}
    with pytest.raises(ValueError):
        c.validate_receipt(make().model_dump(mode='json'), result)


def test_production_requires_runsc_and_bounded_storage(node, monkeypatch):
    node.production = True
    from app.sandbox.runner import Engine as BaseEngine
    monkeypatch.setattr(BaseEngine, 'verify_node', lambda self: 'local')
    monkeypatch.setattr(node, 'docker', lambda *args, **kwargs: SimpleNamespace(stdout=b'{"runc":{}}'))
    with pytest.raises(RuntimeError, match='runtime'):
        node.verify_node()
    monkeypatch.setattr(node, 'docker', lambda *args, **kwargs: SimpleNamespace(stdout=b'{"runsc":{"path":"runc"}}'))
    with pytest.raises(RuntimeError, match='runtime'):
        node.verify_node()
    for key in ('work', 'out', 'snapshot'):
        opts = options(key)
        assert opts['type'] == 'tmpfs' and 'size=' in opts['o'] and 'nr_inodes=' in opts['o']
        assert all(flag in opts['o'] for flag in ('noexec', 'nodev', 'nosuid'))


def test_inspect_only_has_no_compute_or_delivery_slots(node, monkeypatch):
    m = make(ledger_id=node.ledger_id, operation='inspect', outputs=[],
             blobs=[{'slot': 'f001.csv', 'sha256': c.sha(FILES['f001.csv']), 'size': len(FILES['f001.csv'])}])
    stages = []
    ident = str(m.attempt_id)
    node.create(ident, m)
    node.transfer(ident, 'f001.csv', FILES['f001.csv'])
    monkeypatch.setattr(node, 'provision', lambda *args: None)
    monkeypatch.setattr(node, 'inspect', lambda *args: {'State': {'Status': 'running'}})

    def process(attempt, stage, *args):
        stages.append(stage)
        if stage == 'inspect':
            return [{'slot': 'f001.csv', 'metrics': {'rows': 1, 'columns': 2}}], []

    monkeypatch.setattr(node, 'process', process)
    node.start(ident, permit(m))
    node.run(ident)
    assert stages == ['hold', 'prepare', 'inspect']
    status = node.status(ident)
    assert status['phase'] == 'sealed' and status['result']['files'] == []
    assert status['result']['inputs'][0]['metrics'] == {'rows': 1, 'columns': 2}
    assert node.acknowledge(ident, status['result']['sha256'], node.ledger_id, status['manifest_sha256'])['acknowledged']


def test_isolation_rejects_invalid_effective_runtime_and_mounts(node, monkeypatch):
    from copy import deepcopy
    from app.sandbox.code_isolation import argv, supervisor
    ident = str(uuid4())
    node.production = True
    node.running[ident] = (time.monotonic() + 10, time.monotonic() + 10)
    spec = {
        'Id': 'f' * 64, 'Image': node.image, 'Path': supervisor('python'), 'Args': argv('python'),
        'Config': {'User': '65534:65534', 'WorkingDir': '/work', 'Tty': False, 'OpenStdin': False,
                   'Entrypoint': [supervisor('python')], 'Cmd': argv('python'),
                   'Labels': {'io.haigong.sandbox.attempt': ident, 'io.haigong.sandbox.ledger': node.ledger_id}},
        'Mounts': [{'Destination': '/' + key, 'Name': node.resource(ident, key),
                    'Type': 'volume', 'RW': key != 'snapshot'} for key in ('snapshot', 'work', 'out')],
        'HostConfig': {
            'Runtime': 'runsc', 'NetworkMode': 'none', 'ReadonlyRootfs': True, 'Privileged': False,
            'PidsLimit': 64, 'Memory': 1024 * c.MIB, 'MemorySwap': 1024 * c.MIB, 'NanoCpus': 10**9,
            'CapDrop': ['ALL'], 'SecurityOpt': ['no-new-privileges:true'], 'LogConfig': {'Type': 'none'},
            'ShmSize': c.MIB, 'IpcMode': 'private', 'CgroupnsMode': 'private',
            'Mounts': [{'VolumeOptions': {'NoCopy': True}}] * 3,
        }
    }
    monkeypatch.setattr(node, 'docker', lambda *args, **kw: None)
    candidate = deepcopy(spec)
    monkeypatch.setattr(node, 'inspect', lambda *args: candidate)
    assert node.launch_spec(ident, 'python') == spec['Id']
    assert supervisor('python') == '/usr/bin/timeout'
    for stage in ('prepare', 'inspect', 'python', 'collect'):
        assert argv(stage)[:3] == ['--signal=KILL', '60s', '/usr/local/bin/python']
    candidate['Config']['Env'] = ['SOME_ADDITIONAL_SETTING=1']
    with pytest.raises(RuntimeError):
        node.launch_spec(ident, 'python')
    for change in ({'Runtime': 'runc'}, {'NetworkMode': 'bridge'}, {'ReadonlyRootfs': False},
                   {'Privileged': True}, {'CgroupnsMode': 'host'}, {'Binds': ['unexpected']}, {'CapAdd': ['SYS_ADMIN']}):
        candidate = deepcopy(spec)
        candidate['HostConfig'].update(change)
        with pytest.raises(RuntimeError):
            node.launch_spec(ident, 'python')
    candidate = deepcopy(spec)
    candidate['Mounts'][0]['RW'] = True
    with pytest.raises(RuntimeError):
        node.launch_spec(ident, 'python')


def test_failed_compute_only_returns_typed_error_and_closure(node, monkeypatch):
    m, ident = setup_attempt(node)

    def fail(*args):
        raise code_io.TaskFailure('CODE_KEY_ERROR', 3)

    monkeypatch.setattr(node, 'execute', fail)
    node.start(ident, permit(m))
    node.run(ident)
    status = node.status(ident)
    assert status['closed'] and status['cleaned'] and status['phase'] == 'failed'
    assert status['error'] == 'CODE_KEY_ERROR' and status['error_line'] == 3 and status['result'] is None
    with node.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM code_data').fetchone()[0] == 0


def test_production_refuses_plaintext_and_redacts_invalid_manifest(node):
    token = secrets.token_hex(32)
    node.production = True
    app = create_app(node, token)
    headers = {'Authorization': 'Bearer ' + token}
    with TestClient(app, headers=headers) as insecure:
        assert insecure.get('/v3/health').status_code == 403
    # TLS identity validation belongs to uvicorn. Here we test the ASGI gate.
    with TestClient(app, base_url='https://testserver', headers=headers) as secure:
        assert secure.get('/v3/health').json()['runtime'] == 'runsc'
        invalid = secure.put('/v3/attempts/' + str(uuid4()), json={'raw': 'untrusted content'})
        assert invalid.status_code == 422 and not invalid.content
        huge = secure.put('/v3/attempts/' + str(uuid4()), content=b'x' * (c.METADATA_LIMIT + 1))
        assert huge.status_code == 413


def test_manifests_and_slots_do_not_cross_attempts(node):
    first = make(ledger_id=node.ledger_id)
    first_id = str(first.attempt_id)
    second = make(ledger_id=node.ledger_id)
    second_id = str(second.attempt_id)
    node.create(first_id, first)
    node.create(second_id, second)
    node.transfer(first_id, 'main.py', FILES['main.py'])
    node.transfer(second_id, 'f001.csv', FILES['f001.csv'])
    for ident, m in ((first_id, first), (second_id, second)):
        with pytest.raises(HTTPException, match='input_not_ready'):
            node.start(ident, permit(m))
        assert node.status(ident)['phase'] == 'created'
    node.cancel(first_id, first)
    assert node.transfer(second_id, 'main.py', FILES['main.py'])['phase'] == 'input_ready'
    with pytest.raises(HTTPException, match='manifest_changed'):
        node.cancel(second_id, second.model_copy(update={'snapshot': 4}))


def test_expiry_clears_partial_upload_and_retained_result(node, monkeypatch):
    m, ident = setup_attempt(node)
    with node.connection() as db:
        db.execute("UPDATE attempts SET deadline=0 WHERE id=?", (ident,))
    assert node.status(ident)['phase'] == 'stopped'
    m, ident = setup_attempt(node)
    monkeypatch.setattr(node, 'execute', lambda *args: result_bytes())
    node.start(ident, permit(m))
    node.run(ident)
    with node.connection() as db:
        db.execute("UPDATE attempts SET deadline=0 WHERE id=?", (ident,))
    assert node.status(ident)['result_state'] == 'expired'
    with node.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM code_data').fetchone()[0] == 0


def test_synthetic_listener_must_be_explicit_and_loopback(monkeypatch):
    from app.sandbox import code_runner, credentials
    from app.sandbox.code_runner import main
    monkeypatch.setattr(credentials, 'is_production', lambda: False)
    env = {'SANDBOX_BIND_HOST': '127.0.0.1'}
    monkeypatch.setattr(code_runner, 'os', SimpleNamespace(environ=env))
    with pytest.raises(RuntimeError, match='synthetic-only'):
        main()
    env.update(SANDBOX_BIND_HOST='0.0.0.0', SANDBOX_CODE_SYNTHETIC_ONLY='1')
    with pytest.raises(RuntimeError, match='loopback'):
        main()


DESKTOP = {'ENVIRONMENT': 'desktop', 'SANDBOX_PRODUCTION': 'true', 'SANDBOX_CODE_DESKTOP_ENGINE': 'desktop-fixture'}


@pytest.mark.parametrize('change', [
    {'ENVIRONMENT': 'production'}, {'ENVIRONMENT': 'prod'}, {'ENVIRONMENT': ' Production '},
    {'ENVIRONMENT': 'dev'}, {'SANDBOX_PRODUCTION': 'false'}, {'SANDBOX_PRODUCTION': '1'},
    {'SANDBOX_CODE_DESKTOP_ENGINE': ''}, {'SANDBOX_CODE_DESKTOP_ENGINE': ' '},
])
def test_desktop_mode_never_downgrades_production(change):
    from app.sandbox.code_runner import desktop_pin
    with pytest.raises(RuntimeError, match='Desktop'):
        desktop_pin(True, {**DESKTOP, **change})
    with pytest.raises(RuntimeError, match='Desktop'):
        desktop_pin(False, DESKTOP)
    assert not desktop_pin(True, {'ENVIRONMENT': 'production'})


def test_desktop_requires_tls_and_rejects_wrong_daemons(tmp_path, monkeypatch):
    from app.sandbox import code_runner, credentials, runner
    monkeypatch.setattr(code_runner, 'os', SimpleNamespace(environ=DESKTOP))
    monkeypatch.setattr(credentials, 'is_production', lambda: True)
    with pytest.raises(RuntimeError, match='TLS'):
        code_runner.main()
    with pytest.raises(RuntimeError, match='Desktop'):
        Engine(tmp_path, IMAGE, desktop=True)
    node = Engine(tmp_path, IMAGE, production=True, desktop=True)
    engine = {'id': 'desktop-fixture', 'os': b'"Docker Desktop"', 'runtimes': b'{"runc":{"path":"runc"}}'}
    monkeypatch.setattr(runner.Engine, 'verify_node', lambda self: engine['id'])

    def docker(*args, **kwargs):
        assert args[:2] == ('info', '--format')
        return SimpleNamespace(stdout=engine['os' if args[2] == '{{json .OperatingSystem}}' else 'runtimes'])

    monkeypatch.setattr(node, 'docker', docker)
    monkeypatch.setattr(node, 'inspect', lambda *args: {'Config': {'WorkingDir': '/work'}})
    try:
        assert node.verify_node() == engine['id']
        engine['id'] = 'other'
        with pytest.raises(RuntimeError, match='identity'):
            node.verify_node()
        engine.update(id='desktop-fixture', os=b'"Debian"')
        with pytest.raises(RuntimeError, match='identity'):
            node.verify_node()
        engine.update(os=b'"Docker Desktop"', runtimes=b'{"runc":{"path":"unapproved"}}')
        with pytest.raises(RuntimeError, match='runtime'):
            node.verify_node()
    finally:
        node.pool.shutdown()


def test_desktop_health_requires_production_and_an_independent_ledger(tmp_path, monkeypatch):
    from app.sandbox import code_runner
    monkeypatch.setattr(code_runner, 'os', SimpleNamespace(environ=DESKTOP))
    node = Engine(tmp_path, IMAGE, production=True, desktop=True)
    node.initialize_ledger()
    monkeypatch.setattr(node, 'initialize', lambda: None)
    monkeypatch.setattr(node, 'verify_node', lambda: 'desktop-fixture')
    node.daemon_id = 'desktop-fixture'
    token = secrets.token_hex(32)
    with TestClient(create_app(node, token), base_url='https://testserver',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        for path in ('/v3/health', '/v3/ready'):
            resp = client.get(path)
            assert resp.status_code == 200
            body = resp.json()
            assert body['desktop'] is True and body['production'] is True and body['runtime'] == 'runc'
            assert 'desktop-fixture' not in resp.text
    for production in (False, True):
        other = Engine(tmp_path, IMAGE, production=production)
        try:
            with pytest.raises(RuntimeError, match='ledger execution mode'):
                other.initialize_ledger()
        finally:
            other.pool.shutdown()
    fresh = Engine(tmp_path, IMAGE, production=True, desktop=True)
    try:
        fresh.initialize_ledger()
        assert fresh.ledger_id == node.ledger_id
    finally:
        fresh.pool.shutdown()
