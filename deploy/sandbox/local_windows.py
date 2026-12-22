"""Operate this workstation's existing, provisioned sandbox release without printing credentials."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import yaml
from sqlalchemy.engine import make_url

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import local_code
sys.path.insert(0, str(ROOT / 'backend'))
from app.core.config import get_settings

STATE = Path(os.environ['LOCALAPPDATA']) / 'Haigong' / 'sandbox-local-v2'
PREFIX = 'haigong-local-v2-'
RELEASE = '20261212-sandbox-v2'
SERVER = 'runner.haigong.internal'
WEB = 'http://127.0.0.1:15173'
WEB_TLS = 'https://haigong.localhost:18443'
BIND = '/etc/haigong-runner-client'
INTEGRATION_ENV = (
    'HAIGONG_WORK_APPS',
    'HAIGONG_FEISHU_MODE', 'HAIGONG_FEISHU_CLIENT_ID', 'HAIGONG_FEISHU_CLIENT_SECRET', 'HAIGONG_FEISHU_REDIRECT_URI',
    'HAIGONG_GITHUB_CLIENT_ID', 'HAIGONG_GITHUB_CLIENT_SECRET', 'HAIGONG_GITHUB_REDIRECT_URI',
)
CODE_RELEASE = STATE / 'code-desktop.json'


def command(args, *, data=None, timeout=210):
    proc = subprocess.run(args, input=data, capture_output=True, cwd=STATE, timeout=timeout)
    if proc.returncode:
        raise RuntimeError('Docker command failed')
    return proc.stdout.decode('utf-8').strip()


def docker(*args):
    return command(['docker', *args])


def image(role):
    return f'haigong-{role}:{RELEASE}'


def verify_local():
    if os.environ.get('DOCKER_HOST') or os.environ.get('DOCKER_CONTEXT'):
        raise RuntimeError('Use the local desktop context')
    endpoint = docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
    if not endpoint.startswith('npipe://'):
        raise RuntimeError('Expected a local Windows Docker Engine')
    config = json.loads((STATE / 'deployment.json').read_text())
    if Path(config['workspace']).resolve() != ROOT:
        raise RuntimeError('Deployment belongs to a different checkout')
    for role in ('runner', 'business'):
        template = (STATE / f'{role}.yaml').read_bytes()
        if hashlib.sha256(template).hexdigest() != config['templates'][role]:
            raise RuntimeError('Deployment template changed')
    if config['engine'] != docker('info', '--format', '{{.ID}}'):
        raise RuntimeError('Engine identity changed')
    for role in ('business', 'web', 'runner', 'compute'):
        expected = config['images'][role]
        tag = image(role)
        if role == 'runner' and config.get('runner_revision') == 'clock1':
            tag += '-clock1'
        if docker('image', 'inspect', '--format', '{{.Id}}', tag) != expected:
            raise RuntimeError('Release image changed')
    for suffix in ('client', 'server', 'state'):
        if docker('volume', 'inspect', '--format', '{{index .Labels "io.haigong.local"}}', PREFIX + suffix) != 'v2':
            raise RuntimeError('Local state or credential volume unavailable')
    if CODE_RELEASE.is_file():
        config['code'] = local_code.verify(sys.modules[__name__], config, json.loads(CODE_RELEASE.read_text('utf-8')))
    return config


def external(name):
    return {'external': True, 'name': PREFIX + name}


def mount(name, path, readonly=True):
    return {'type': 'volume', 'source': name, 'target': path, 'read_only': readonly, 'volume': {'nocopy': True}}


def runner(config):
    project = yaml.safe_load((STATE / 'runner.yaml').read_text(encoding='utf-8'))
    node = project['services']['runner']
    node.update(image=config['images']['runner'], group_add=[str(config['socket_gid'])],
                networks={'runner_net': {'aliases': [SERVER]}})
    node.pop('ports')
    # Liveness alone misses a lost clock baseline or an unavailable engine.
    # Keep temporary capacity saturation separate from a broken node.
    probe = node['healthcheck']['test'][-1]
    probe = probe.replace("'/health'", "'/ready'").replace(
        "alive = response.status == 200 and json.loads(response.read(4096)).get('protocol') == 2",
        "info = json.loads(response.read(4096))\n    alive = (info.get('protocol') == 2 and "
        "((response.status == 200 and info.get('ready') is True) or "
        "(response.status == 503 and info.get('reason') == 'capacity')))")
    if "'/ready'" not in probe or "'capacity'" not in probe:
        raise RuntimeError('Unsupported local readiness check')
    compile(probe, '<runner readiness>', 'exec')
    node['healthcheck']['test'][-1] = probe
    node['environment'].update(SANDBOX_RUNNER_IMAGE=config['images']['compute'], RUNNER_HEALTH_SERVER_NAME=SERVER)
    node['volumes'] = [node['volumes'][0], mount('state', '/var/lib/haigong-sandbox', False),
                       mount('server', '/run/haigong')]
    project['volumes'] = {key: external(key) for key in ('state', 'server')}
    project['networks']['runner_net']['name'] = PREFIX + 'transport'
    project['networks']['runner_net']['internal'] = True
    return project


def address(uri, port, *, sql=False):
    address = urlsplit(uri)
    if address.hostname not in ('127.0.0.1', 'localhost', '::1') or address.port != port:
        raise RuntimeError('Unexpected infrastructure endpoint')
    if sql:
        return make_url(uri).set(host='host.docker.internal').render_as_string(hide_password=False)
    credentials = address.netloc[:-len(address.netloc.split('@')[-1])]
    return urlunsplit(address._replace(netloc=f'{credentials}host.docker.internal:{port}'))


def business(config):
    s = get_settings()
    project = yaml.safe_load((STATE / 'business.yaml').read_text(encoding='utf-8'))
    project = {k: v for k, v in project.items() if not k.startswith('x-')}
    project['networks'].update(default={'driver': 'bridge'}, transport=external('transport'))
    project['volumes'] = {'client': external('client')}
    origins = list(dict.fromkeys([WEB, 'http://localhost:15173', *s.allowed_origins]))
    tls = config.get('code', {}).get('web_tls')
    integrations = {name: os.environ[name] for name in INTEGRATION_ENV if os.environ.get(name)}
    tenant = any(k.startswith('HAIGONG_FEISHU_') for k in integrations)
    mode = integrations.setdefault('HAIGONG_FEISHU_MODE', 'oauth' if tenant else 'cli')
    if mode == 'cli':
        project['volumes']['lark'] = {'name': PREFIX + 'lark'}
    if tls:
        import local_github
        project['volumes']['web_tls'] = {'external': True, 'name': tls}
        saved = local_github.settings(STATE)
        if saved and any(name in integrations for name in saved):
            raise RuntimeError('Multiple GitHub App configuration sources')
        integrations.update(saved)
        integrations['HAIGONG_GITHUB_REDIRECT_URI'] = WEB_TLS + '/integrations/callback'
        if mode == 'oauth':
            integrations.setdefault('HAIGONG_FEISHU_REDIRECT_URI', WEB_TLS + '/integrations/callback')
    runtime = dict(APP_NAME=s.app_name, JWT_SECRET=s.jwt_secret,
                   MODEL_ENCRYPTION_KEY=s.model_encryption_key.get_secret_value(),
                   DATABASE_URL=address(s.database_url, 15432, sql=True),
                   REDIS_URL=address(s.redis_url, 16379),
                   MINIO_ENDPOINT=urlsplit(address('http://' + s.minio_endpoint, 19000)).netloc,
                   MINIO_ACCESS_KEY=s.minio_access_key, MINIO_SECRET_KEY=s.minio_secret_key,
                   MINIO_BUCKET=s.minio_bucket, MINIO_SECURE=str(s.minio_secure).lower(),
                   MILVUS_URI=address(s.milvus_uri, 19531), MILVUS_TOKEN=s.milvus_token,
                   ALLOWED_ORIGINS=json.dumps(origins), OLLAMA_NUM_CTX=str(s.ollama_num_ctx))
    sandbox = dict(SANDBOX_RUNNER_URL=f'https://{SERVER}:18185',
                   SANDBOX_RUNNER_IMAGE=config['images']['compute'],
                   SANDBOX_RUNNER_LEDGER_ID=str(UUID(config['ledger_id'])),
                   SANDBOX_RUNNER_CA=BIND+'/server-ca.pem', SANDBOX_RUNNER_CLIENT_CERT=BIND+'/client.pem',
                   SANDBOX_RUNNER_CLIENT_KEY=BIND+'/client.key', SANDBOX_RUNNER_TOKEN_FILE=BIND+'/runner.token',
                   SANDBOX_ACCEPT_NEW='true' if config['accept_new'] else 'false',
                   SANDBOX_ALLOW_PROJECTS='false', SANDBOX_ALLOW_DEVICES='false')
    for key, spec in project['services'].items():
        spec.pop('build', None)
        spec.pop('env_file', None)
        spec['pull_policy'] = 'never'
        if key == 'web':
            spec.update(image=image('web'), ports=['127.0.0.1:15173:8080', '127.0.0.1:18000:8080'])
            if tls:
                spec['ports'].append('127.0.0.1:18443:8443')
                spec['volumes'] = [mount('web_tls', '/etc/haigong-web-tls')]
            continue
        spec['image'] = image('business')
        env = {**spec['environment'], **runtime}
        if key in {'api', 'agent-worker'}:
            env.update(integrations)
            if tls:
                env['ALLOWED_ORIGINS'] = json.dumps(list(dict.fromkeys([*origins, WEB_TLS])))
        if key in {'api', 'agent-worker', 'preflight'}:
            env.update(sandbox)
            spec['volumes'] = [mount('client', BIND)]
            if key != 'preflight' and mode == 'cli':
                # Allow Docker to initialize the empty volume from the image's 10001:10001, 0700 directory.
                spec['volumes'].append({'type': 'volume', 'source': 'lark', 'target': '/var/lib/haigong-lark'})
            spec['networks'] = [*spec.get('networks', ['default']), 'transport']
        if key in {'agent-worker', 'preflight', 'evaluation-worker', 'rag-worker'}:
            env['AGENT_WORKER_DATABASE_URL'] = address(s.agent_worker_database_url, 15432, sql=True)
        if key == 'rag-worker' and s.rag_worker_database_url:
            env['RAG_WORKER_DATABASE_URL'] = address(s.rag_worker_database_url, 15432, sql=True)
        if key == 'memory-worker':
            env['MEMORY_WORKER_DATABASE_URL'] = address(s.memory_worker_database_url, 15432, sql=True)
        if key in {'migrate', 'preflight'}:
            env['MIGRATION_DATABASE_URL'] = address(s.migration_database_url, 15432, sql=True)
        spec['environment'] = {k: v.replace('$', '$$') for k, v in env.items()}
    return local_code.extend(sys.modules[__name__], project, config) if 'code' in config else project


def project_for(config, node):
    if node == 'code':
        return local_code.project(sys.modules[__name__], config)
    return runner(config) if node == 'runner' else business(config)


def compose(config, node, *args, maintenance=False):
    project = project_for(config,node)
    name = 'haigong-local-v3' if node == 'code' else PREFIX + node
    # Feed runtime configuration privately. No rendered secrets on disk or in CLI arguments.
    cmd = ['docker', 'compose', '-p', name, '-f', '-']
    if maintenance:
        cmd.extend(['--profile', 'maintenance'])
    return command([*cmd, *args], data=json.dumps(project, ensure_ascii=False).encode(), timeout=300)


def preflight(config, *args):
    raw = compose(config, 'business', 'run', '--rm', '-T', '--no-deps', 'preflight', *args, maintenance=True)
    report = json.loads(raw)
    if not report['ok']:
        raise RuntimeError('Preflight failed')
    print('preflight', args[0], 'ok', report['gates'], report.get('runner', {}).get('metrics', {}), report.get('probe', {}))


def identity(config):
    return str(UUID(compose(config, 'runner', 'exec', '-T', 'runner', 'python', '-I', '-B', 'ledger_id.py')))


def up(config, node):
    compose(config, node, 'up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', '180')
    if node == 'runner' and config.get('ledger_id') and identity(config) != config['ledger_id']:
        raise RuntimeError('Ledger identity changed')
    if node == 'code' and config['code'].get('ledger') and local_code.identity(sys.modules[__name__], config) != config['code']['ledger']:
        raise RuntimeError('Code ledger identity changed')


def status(config):
    healthy = True
    for node in (('runner', 'code', 'business') if 'code' in config else ('runner', 'business')):
        project = project_for(config,node)
        for key, service in project['services'].items():
            if service.get('profiles'):
                continue
            target = f'haigong-local-v3-{key}-1' if node == 'code' else f'{PREFIX}{node}-{key}-1'
            ident = docker('ps', '-aq', '--filter', 'name=^/' + target + '$')
            state = docker('inspect', '--format', '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}',
                           ident) if ident else 'not started'
            print(key, state)
            healthy &= state == 'running healthy'
    return healthy


def main():
    parser = argparse.ArgumentParser(description='Haigong workstation Compose controls')
    parser.add_argument('action', choices=('start', 'stop', 'status', 'check', 'probe'))
    args = parser.parse_args()
    config = verify_local()
    if args.action == 'stop':
        for node in (('business', 'code', 'runner') if 'code' in config else ('business', 'runner')):
            compose(config, node, 'stop', '--timeout', '90')
        return 0
    if args.action == 'start':
        up(config, 'runner')
        if 'code' in config:
            up(config, 'code')
            local_code.check(sys.modules[__name__], config)
        preflight(config, 'check')
        up(config, 'business')
    if args.action in ('check', 'probe'):
        preflight(config, args.action)
        if 'code' in config:
            local_code.check(sys.modules[__name__], config)
    return 0 if status(config) else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('Operation failed safely:', type(exc).__name__, file=sys.stderr)
        sys.exit(1)
