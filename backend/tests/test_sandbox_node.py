"""Production Runner admission and monitoring using synthetic engine metadata and private test ledgers."""
import json
import secrets
import ssl
from pathlib import PurePosixPath
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.sandbox import runner


IMAGE = 'sha256:' + 'a' * 64


def engine_info():
    return {'ID': 'local-engine', 'OSType': 'linux', 'NCPU': 1, 'MemTotal': 1024**3,
            'SecurityOptions': ['name=seccomp,profile=builtin'],
            **dict.fromkeys(('MemoryLimit', 'SwapLimit', 'CpuCfsPeriod', 'CpuCfsQuota', 'PidsLimit'), True)}


def answer(value):
    return SimpleNamespace(stdout=json.dumps(value).encode(), returncode=0)


@pytest.fixture
def engine(tmp_path):
    node = runner.Engine(tmp_path, IMAGE, production=True)
    try:
        yield node
    finally:
        node.pool.shutdown()


@pytest.mark.parametrize('changed', [{'OSType': 'windows'}, {'NCPU': 0}, {'MemTotal': 128}, {'PidsLimit': False},
                                    {'MemoryLimit': False}, {'SwapLimit': False}, {'CpuCfsQuota': False},
                                    {'CpuCfsPeriod': False}, {'SecurityOptions': ['name=seccomp,profile=unconfined']}])
def test_node_requires_enforced_limits_and_linux_engine(engine, monkeypatch, changed):
    monkeypatch.setattr(engine, 'docker', lambda *args, **kwargs: answer(engine_info() | changed))
    with pytest.raises(RuntimeError, match='isolation or resource'):
        engine.verify_node()


def test_node_verifies_pinned_local_image_and_engine_identity(engine, monkeypatch):
    monkeypatch.setattr(engine, 'docker', lambda *args, **kwargs: answer(engine_info()))
    details = {'Id': IMAGE, 'Os': 'linux'}
    monkeypatch.setattr(engine, 'inspect', lambda *args: details)
    assert engine.verify_node() == 'local-engine'
    for field, value in (('Os', 'windows'), ('Id', 'sha256:' + 'b' * 64)):
        with monkeypatch.context() as temp:
            temp.setitem(details, field, value)
            with pytest.raises(RuntimeError, match='Pinned'):
                engine.verify_node()
    engine.daemon_id = 'another-engine'
    with pytest.raises(RuntimeError, match='identity changed'):
        engine.verify_node()


@pytest.mark.parametrize('endpoint', ['tcp://127.0.0.1:2375', 'ssh://some-node', 'unix://remote/path',
                                      'npipe:////./pipe/docker_engine'])
def test_non_unix_local_endpoints_are_denied_before_use(endpoint):
    with pytest.raises(RuntimeError, match='local Unix'):
        runner.local_endpoint(endpoint)


def test_remote_context_never_contacts_its_daemon(engine, monkeypatch):
    monkeypatch.setattr(runner.sys, 'platform', 'linux')
    monkeypatch.delenv('DOCKER_HOST', raising=False)
    calls = []

    def context(*args, **kwargs):
        calls.append(args[:2])
        return SimpleNamespace(stdout=b'ssh://remote.example')

    monkeypatch.setattr(engine, 'docker', context)
    with pytest.raises(RuntimeError, match='local Unix'):
        engine.pin_local_engine()
    assert calls == [('context', 'inspect')]


def test_pinned_endpoint_is_reused_for_commands_and_stream_attachment(engine, monkeypatch):
    monkeypatch.setattr(runner.sys, 'platform', 'linux')
    monkeypatch.setenv('DOCKER_HOST', 'unix:///synthetic.sock')
    monkeypatch.delenv('DOCKER_CONTEXT', raising=False)
    monkeypatch.setenv('SANDBOX_RUNNER_TOKEN', secrets.token_hex(32))
    monkeypatch.setattr(runner, 'local_endpoint', lambda endpoint: endpoint)
    engine.pin_local_engine()
    assert engine.docker_args == ['docker', '--host', 'unix:///synthetic.sock']
    assert 'DOCKER_HOST' not in engine.docker_env and 'SANDBOX_RUNNER_TOKEN' not in engine.docker_env
    observed = []
    monkeypatch.setattr(runner.subprocess, 'run', lambda args, **kw: observed.append((args, kw['env'])))
    monkeypatch.setattr(runner, 'attached', lambda args, data, permitted, **kw: observed.append((args, kw['env'])))
    monkeypatch.setattr(engine, 'permitted', lambda ident: None)
    monkeypatch.setattr(engine, 'inspect', lambda *args: {'State': {'Status':'exited','ExitCode':0}})
    engine.docker('info')
    engine.process('test', 'verified-id')
    assert all(args[:3] == engine.docker_args and env is engine.docker_env for args, env in observed)
    assert observed[1][0][-1] == 'verified-id'


def test_inventory_prevents_recovery_from_touching_mislabelled_resource(engine, monkeypatch):
    engine.initialize_ledger()
    ident = str(uuid4())
    name = engine.names(ident)[0]
    with engine.connection() as db:
        db.execute("INSERT INTO attempts(id,manifest,phase,deadline) VALUES(?,?,'running',0)",
                   (ident, json.dumps({'protocol':2, 'ledger_id':engine.ledger_id})))
    monkeypatch.setattr(engine, 'pin_local_engine', lambda: None)
    monkeypatch.setattr(engine, 'verify_node', lambda: 'local-engine')
    monkeypatch.setattr(engine, 'docker', lambda *args, **kwargs:
                        SimpleNamespace(stdout=name.encode() if args[0]=='volume' and 'name=' in args[-3] else b''))
    monkeypatch.setattr(engine, 'inspect', lambda *args: {'Labels': {'io.haigong.sandbox.attempt':ident,
                                                                    'io.haigong.sandbox.ledger':str(uuid4())}})
    monkeypatch.setattr(engine, 'cancel', lambda *args, **kwargs: pytest.fail('recovery must not run'))
    with pytest.raises(RuntimeError, match='ownership'):
        engine.initialize()


def test_restart_rejects_different_daemon_even_with_empty_inventory(engine, monkeypatch):
    monkeypatch.setattr(engine, 'pin_local_engine', lambda: None)
    monkeypatch.setattr(engine, 'docker', lambda *args, **kwargs: SimpleNamespace(stdout=b''))
    monkeypatch.setattr(engine, 'verify_node', lambda: 'first-engine')
    engine.initialize()
    monkeypatch.setattr(engine, 'verify_node', lambda: 'different-engine')
    with pytest.raises(RuntimeError, match='another Docker engine'):
        engine.initialize()


def test_readiness_is_authenticated_and_reports_aggregate_capacity(engine, monkeypatch):
    token = secrets.token_hex(32)
    engine.initialize_ledger()
    engine.daemon_id = 'test-node'
    monkeypatch.setattr(engine, 'verify_node', lambda: engine.daemon_id)
    app = runner.create_app(engine, token)
    http = TestClient(app, base_url='http://localhost')
    https = TestClient(app, base_url='https://localhost')
    headers = {'Authorization': 'Bearer ' + token}
    assert http.get('/ready', headers=headers).status_code == 403
    assert https.get('/ready').status_code == 401
    response = https.get('/ready', headers=headers)
    assert response.status_code == 200 and response.json()['ready']
    assert response.json()['capacity']['max_running'] == runner.MAX_RUNNING
    ident = str(uuid4())
    with engine.connection() as db:
        db.execute("INSERT INTO attempts(id,manifest,phase,deadline) VALUES(?,'{}','unknown',0)", (ident,))
    response = https.get('/ready', headers=headers)
    assert response.status_code == 503 and response.json()['reason'] == 'recovery'
    assert response.json()['backlog'] == {'stopping':0,'unknown':1,'sealed':0}
    assert ident not in response.text and engine.ledger_id not in response.text
    assert https.get('/health', headers=headers).json()['ledger_id'] == engine.ledger_id
    with pytest.raises(HTTPException, match='runner_not_ready'):
        engine.require_node()


def test_degraded_ready_redacts_docker_and_service_metadata(engine, monkeypatch):
    engine.daemon_id, engine.ledger_id = 'test-node', str(uuid4())
    def unavailable():
        raise RuntimeError('synthetic detail must stay private')
    monkeypatch.setattr(engine, 'verify_node', unavailable)
    result = engine.readiness()
    assert result['reason'] == 'node_unavailable' and not result['ready']
    assert 'synthetic detail' not in json.dumps(result)


def test_full_node_still_serves_existing_attempts_and_reports_capacity(engine, monkeypatch):
    engine.initialize_ledger()
    engine.daemon_id = 'test-node'
    monkeypatch.setattr(engine, 'verify_node', lambda: engine.daemon_id)
    engine.running = {str(uuid4()): (1, 2) for _ in range(runner.MAX_RUNNING)}
    status = engine.readiness()
    assert status['reason'] == 'capacity' and status['capacity']['running'] == runner.MAX_RUNNING
    engine.require_node()
    engine.running.clear()
    monkeypatch.setattr(runner.shutil, 'disk_usage', lambda path: SimpleNamespace(free=1))
    status = engine.readiness()
    assert status['reason'] == 'capacity' and status['capacity']['state_free_bytes'] == 1


def test_production_loopback_requires_complete_mtls(monkeypatch):
    monkeypatch.setenv('SANDBOX_PRODUCTION', 'true')
    monkeypatch.setenv('SANDBOX_BIND_HOST', '127.0.0.1')
    for key in ('SANDBOX_TLS_KEY', 'SANDBOX_TLS_CERT', 'SANDBOX_TLS_CA'):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(RuntimeError, match='mutually authenticated TLS'):
        runner.main()


@pytest.mark.parametrize('value', [None, '', 'relative/directory'])
def test_production_requires_explicit_state(value):
    with pytest.raises(RuntimeError, match='explicit absolute'):
        runner.persistent_directory(value)


def test_private_persistent_mount_resolves_nested_and_escaped_mounts():
    metadata = ('1 0 8:1 / / rw - overlay overlay rw\n'
                r'2 1 8:2 / /var/lib/storage\040space rw - ext4 /dev/a rw' '\n'
                r'3 2 0:1 / /var/lib/storage\040space/volatile rw - tmpfs tmpfs rw')
    runner.verify_state_mount(PurePosixPath('/var/lib/storage space/runner'), metadata)
    for path in ('/var/lib/storage space/volatile/private', '/home/user', '/tmp/data'):
        with pytest.raises(RuntimeError):
            runner.verify_state_mount(PurePosixPath(path), metadata)


def test_production_enrollment_rejects_unbound_live_attempt(engine, monkeypatch):
    monkeypatch.setattr(engine, 'pin_local_engine', lambda: None)
    monkeypatch.setattr(engine, 'verify_node', lambda: 'current-engine')
    monkeypatch.setattr(engine, 'docker', lambda *args, **kwargs: SimpleNamespace(stdout=b''))
    engine.initialize_ledger()
    with engine.connection() as db:
        db.execute("INSERT INTO attempts(id,manifest,phase,deadline) VALUES(?,'{}','running',0)", (str(uuid4()),))
    monkeypatch.setattr(engine, 'cancel', lambda *args, **kwargs: pytest.fail('Unbound node attempted cleanup'))
    with pytest.raises(RuntimeError, match='original Docker engine'):
        engine.initialize()


def test_production_cli_enables_certificate_verification_on_loopback(tmp_path, monkeypatch):
    import uvicorn
    from app.sandbox import credentials

    monkeypatch.setattr(runner.sys, 'platform', 'linux')
    monkeypatch.setattr(runner, 'persistent_directory', lambda path: tmp_path)
    monkeypatch.setattr(credentials, 'runner_token', lambda: secrets.token_hex(32))
    checked = []
    monkeypatch.setattr(credentials, 'require_private_file', checked.append)
    for key, value in {'SANDBOX_PRODUCTION':'true', 'SANDBOX_BIND_HOST':'127.0.0.1', 'SANDBOX_RUNNER_IMAGE':IMAGE,
                       'SANDBOX_TLS_KEY':'private.key', 'SANDBOX_TLS_CERT':'public.crt', 'SANDBOX_TLS_CA':'ca.crt'}.items():
        monkeypatch.setenv(key, value)
    config = {}
    monkeypatch.setattr(uvicorn, 'run', lambda app, **options: config.update(options))
    runner.main()
    assert checked == ['private.key']
    assert config['ssl_cert_reqs'] == ssl.CERT_REQUIRED and config['proxy_headers'] is False
    assert all(config[key] for key in ('ssl_keyfile','ssl_ca_certs','ssl_certfile'))
