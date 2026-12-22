"""Check a rendered production Compose project from stdin. No daemon, files or network."""
import argparse
import hashlib
import ipaddress
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


CLIENT_DIR = '/etc/haigong/runner-client'
CLIENT_MOUNT = '/etc/haigong-runner-client'
POLICY_DIR = Path(__file__).absolute().parent
BUILDDIR = POLICY_DIR / 'business' if POLICY_DIR.parts[-2:] == ('deploy', 'sandbox') else POLICY_DIR
STATE = '/var/lib/haigong-sandbox'
SOCKET = '/var/run/docker.sock'
RUNNER_FILES = ('runner.token', 'server.key', 'server.pem', 'client-ca.pem',
                'health-client.key', 'health-client.pem', 'server-ca.pem')
BUSINESS = {'web', 'api', 'agent-worker', 'memory-worker', 'rag-worker', 'evaluation-worker', 'migrate', 'preflight'}
CLIENTS = {'api', 'agent-worker', 'preflight'}
FEISHU_CLIENTS = {'api', 'agent-worker'}
FEISHU_STATE = '/var/lib/haigong-lark'
FEISHU_ENV = {'HAIGONG_FEISHU_MODE', 'HAIGONG_FEISHU_CLIENT_ID',
              'HAIGONG_FEISHU_CLIENT_SECRET', 'HAIGONG_FEISHU_REDIRECT_URI'}
DISPATCHERS = {'agent-worker', 'rag-worker', 'evaluation-worker', 'preflight'}
IMAGE_ID = re.compile(r'sha256:[0-9a-f]{64}\Z')
SERVICE_FIELDS = set('image environment command entrypoint user init cap_drop security_opt read_only tmpfs volumes '
                     'ports networks restart profiles depends_on healthcheck stop_grace_period'.split())
RUNNER_FIELDS = set('group_add logging pull_policy mem_limit pids_limit cpus platform memswap_limit ulimits'.split())
TLS = {'SANDBOX_RUNNER_CA': 'server-ca.pem', 'SANDBOX_RUNNER_CLIENT_CERT': 'client.pem',
       'SANDBOX_RUNNER_CLIENT_KEY': 'client.key', 'SANDBOX_RUNNER_TOKEN_FILE': 'runner.token'}
CODE_TLS = {key.replace('_RUNNER_', '_CODE_'): 'code/' + filename for key, filename in TLS.items()}
CODE_ENV = set(CODE_TLS) | set('SANDBOX_CODE_URL SANDBOX_CODE_IMAGE SANDBOX_CODE_LEDGER_ID '
                              'SANDBOX_CODE_ACCEPT_NEW SANDBOX_CODE_EMERGENCY_STOP SANDBOX_CODE_MODEL_URLS'.split())
CLIENT_ENV = set(TLS) | set('SANDBOX_RUNNER_URL SANDBOX_RUNNER_IMAGE SANDBOX_RUNNER_LEDGER_ID SANDBOX_ACCEPT_NEW '
                           'SANDBOX_ALLOW_PROJECTS SANDBOX_ALLOW_DEVICES SANDBOX_PRODUCTION'.split())
BASE_ENV = set('DATABASE_URL JWT_SECRET MODEL_ENCRYPTION_KEY REDIS_URL MINIO_ENDPOINT MINIO_ACCESS_KEY MINIO_SECRET_KEY '
               'MINIO_BUCKET MINIO_SECURE MILVUS_URI MILVUS_TOKEN ALLOWED_ORIGINS ENVIRONMENT COOKIE_SECURE '
               'LOCAL_DESKTOP_ENABLED SANDBOX_PRODUCTION'.split())
# Existing application tuning inputs contain no transport, TLS, or privileged database identity overrides.
TUNING = set('APP_NAME MODEL_CONNECT_TIMEOUT_SECONDS MODEL_REQUEST_TIMEOUT_SECONDS CHAT_REQUEST_TIMEOUT_SECONDS '
             'MODEL_STREAM_MAX_BYTES MODEL_STREAM_MAX_LINE_BYTES MODEL_STREAM_MAX_EVENT_BYTES ACADEMIC_EVIDENCE_MAX_OUTPUT_TOKENS '
             'OLLAMA_NUM_CTX ASK_FILE_QA_ENABLED KNOWLEDGE_ACADEMIC_HANDOFF_ENABLED AGENT_WORKER_CONCURRENCY '
             'MEMBER_TASK_QUEUE_CAPACITY EVALUATION_WORKER_CONCURRENCY RAG_RETRIEVAL_CONCURRENCY RAG_RETRIEVAL_TIMEOUT_SECONDS '
             'RAG_INDEX_CACHE_BYTES RAG_CONTEXT_BUDGET RAG_ANSWER_EVIDENCE_LIMIT RAG_ANSWER_EVIDENCE_MAX_CHARACTERS '
             'RAG_JOB_TIMEOUT_SECONDS RAG_MODEL_TIMEOUT_SECONDS RAG_MAX_PAGES RAG_MAX_CHUNKS RAG_QUEUE_CAPACITY '
             'AGENT_MODEL_TIMEOUT_SECONDS AGENT_RUN_TIMEOUT_SECONDS AGENT_SYNTHESIS_RESERVED_ROUNDS AGENT_CONTROL_ROUND_LIMIT '
             'AGENT_COORDINATOR_PLANNING_TOKENS AGENT_COORDINATOR_EXECUTION_TOKENS AGENT_COORDINATOR_REVIEW_TOKENS '
             'ACADEMIC_RUN_TIMEOUT_SECONDS DOCUMENT_CJK_FONT_PATH MEMORY_MODEL_TIMEOUT_SECONDS MEMORY_RETRIEVAL_BUDGET_SECONDS '
             'MEMORY_RECENT_TURNS MEMORY_SUMMARY_BATCH_TOKENS MAX_UPLOAD_BYTES'.split())
RUNNER_ENV = set('ENVIRONMENT SANDBOX_PRODUCTION SANDBOX_BIND_HOST SANDBOX_BIND_PORT SANDBOX_RUNNER_STATE '
                 'SANDBOX_RUNNER_IMAGE SANDBOX_RUNNER_TOKEN_FILE SANDBOX_TLS_CA SANDBOX_TLS_CERT SANDBOX_TLS_KEY '
                 'DOCKER_HOST RUNNER_HEALTH_SERVER_NAME'.split())
PRIVATE_V4 = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
RUNNER_HEALTH_SCRIPT = 'bbcb047fc11249ed980893f9ccdd825b032b0a7dc214482b981e7735f07b98b8'
RUNNER_LOGGING = {'driver': 'local', 'options': {'max-file': '3', 'max-size': '10m'}}


def canonical_path(path):
    if not isinstance(path, str) or not path.startswith('/') or path.startswith('//'):
        return False
    parsed = PurePosixPath(path)
    return '..' not in parsed.parts and str(parsed) == path


def approved_client_dir(path):
    if not canonical_path(path):
        return False
    parsed = PurePosixPath(path)
    reserved = ('/var/run', '/run/docker', '/run/docker.sock', '/proc', '/sys', '/dev',
                '/var/lib/docker', STATE, '/etc/haigong-sandbox', '/var/lib/haigong-code', '/etc/haigong-code')
    return (len(parsed.parts) >= 3 and not any(parsed.is_relative_to(p) for p in reserved)
            and not parsed.is_relative_to(FEISHU_STATE) and not PurePosixPath(FEISHU_STATE).is_relative_to(parsed))


def mounts_ok(entries, expected):
    if not isinstance(entries, list) or len(entries) != len(expected):
        return False
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {'source', 'target', 'type', 'read_only', 'bind'}:
            return False
        dst = entry.get('target')
        if not isinstance(dst, str) or dst not in expected or dst in seen or entry.get('type') != 'bind':
            return False
        source, readonly = expected[dst]
        if entry.get('source') != source or entry.get('read_only', False) is not readonly:
            return False
        opts = entry.get('bind', {})
        if (not isinstance(opts, dict) or set(opts) - {'create_host_path', 'propagation'}
                or opts.get('create_host_path', False) is not False or opts.get('propagation', 'rprivate') != 'rprivate'):
            return False
        seen.add(dst)
    return True


def private_ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
        return any(address in network for network in PRIVATE_V4)
    except (ValueError, TypeError):
        return False


def port_ok(ports, name):
    if name not in ('web', 'runner'):
        return not ports
    if not isinstance(ports, list) or len(ports) != 1 or not isinstance(ports[0], dict):
        return False
    port = ports[0]
    if (set(port) - {'mode', 'host_ip', 'target', 'published', 'protocol'}
            or port.get('protocol', 'tcp') != 'tcp' or port.get('mode', 'ingress') != 'ingress'):
        return False
    if name == 'runner':
        return private_ipv4(port.get('host_ip')) and port.get('target') == 18185 and str(port.get('published')) == '18185'
    published = str(port.get('published', ''))
    return port.get('host_ip') == '127.0.0.1' and port.get('target') == 8080 and published.isascii() and published.isdigit() and 1 <= int(published) <= 65535


def runner_url_ok(value, port=18185):
    try:
        if (not isinstance(value, str) or not value.isascii() or not value.isprintable()
                or any(ch in value for ch in (' ', '?', '#', '\\'))):
            return False
        url = urlsplit(value)
        host = url.hostname
        if not (host and re.fullmatch(r'[a-z0-9.-]+', host) and url.scheme == 'https' and url.port == port
                and url.username is None and url.password is None and url.path in ('', '/') and not url.query and not url.fragment):
            return False
        try:
            return private_ipv4(ipaddress.ip_address(host))
        except ValueError:
            labels = host.removesuffix('.').split('.')
            return (len(labels) > 1 and labels[-1] != 'localhost' and not labels[-1].isdigit()
                    and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels))
    except (TypeError, ValueError):
        return False


def code_client_ok(env):
    """A v2-only release has no code keys. A drained v3 still needs its original identity."""
    enabled = env.get('SANDBOX_CODE_ACCEPT_NEW', 'false')
    emergency = env.get('SANDBOX_CODE_EMERGENCY_STOP', 'false')
    if enabled not in ('true', 'false') or emergency not in ('true', 'false'):
        return False
    try:
        models = json.loads(env.get('SANDBOX_CODE_MODEL_URLS', '[]'))
        if not isinstance(models, list) or (enabled == 'true' and not models):
            return False
        for address in models:
            if (not isinstance(address, str) or not address.isprintable()
                    or any(ch in address for ch in (' ', '?', '#', '\\'))):
                return False
            url = urlsplit(address)
            if (url.scheme not in ('https', 'http') or not url.hostname or url.port == 0
                    or url.username is not None or url.password is not None):
                return False
    except (TypeError, ValueError):
        return False
    endpoint = env.get('SANDBOX_CODE_URL', '')
    image = env.get('SANDBOX_CODE_IMAGE', '')
    ledger = env.get('SANDBOX_CODE_LEDGER_ID', '')
    configured = enabled == 'true' or any(value != '' for value in (endpoint, image, ledger))
    if configured or any(env.get(key, '') != '' for key in CODE_TLS):
        if any(env.get(key) != CLIENT_MOUNT + '/' + name for key, name in CODE_TLS.items()):
            return False
    if not configured:
        return True
    return (runner_url_ok(endpoint, port=18186)
            and isinstance(image, str) and bool(IMAGE_ID.fullmatch(image)) and image != env.get('SANDBOX_RUNNER_IMAGE')
            and isinstance(ledger, str) and bool(re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', ledger))
            and ledger != str(env.get('SANDBOX_RUNNER_LEDGER_ID')).lower())


def networks_ok(project, expected):
    nets = project.get('networks')
    if not isinstance(nets, dict) or set(nets) != expected:
        return False
    for net, config in nets.items():
        if not isinstance(config, dict) or set(config) - {'name', 'driver', 'internal', 'external', 'ipam'}:
            return False
        if (config.get('driver', 'bridge') != 'bridge' or config.get('external', False) is not False
                or config.get('internal', False) is not False or config.get('ipam', {}) != {}
                or config.get('name') != f"{project.get('name')}_{net}"):
            return False
    return True


def business_process(name):
    if name == 'web':
        return None, None, ['CMD', 'wget', '-q', '--spider', 'http://127.0.0.1:8080/index.html']
    if name == 'api':
        command = ['python', '-m', 'uvicorn', 'app.main:app', '--host', '0.0.0.0', '--port', '8000',
                   '--forwarded-allow-ips', '*']
        check = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3).close()"
        return None, command, ['CMD', 'python', '-c', check]
    if name == 'migrate':
        return ['python', '-m', 'alembic'], ['upgrade', 'head'], None
    if name == 'preflight':
        return ['python', '-m', 'app.sandbox.preflight'], ['check'], None
    command = ['python', '-m', 'app.workers.' + name.replace('-', '_')]
    if name == 'agent-worker':
        command += ['--queue', 'all']
    check = f"from app.integrations.cache import cache; raise SystemExit(not cache.exists('hg:v1:{name}:heartbeat'))"
    return None, command, ['CMD', 'python', '-c', check]


def build_ok(build, context, name):
    if build is None:
        return True  # Deploying prebuilt images is also supported.
    context = Path(context)
    if not context.is_absolute() or context == Path(context.anchor) or '..' in context.parts:
        return False
    web = name == 'web'
    arg = 'NGINX_BASE' if web else 'PYTHON_BASE'
    base = 'nginx:alpine' if web else 'python:3.12-slim-bookworm'
    if not isinstance(build, dict) or set(build) != {'context', 'dockerfile', 'args'}:
        return False
    if build['context'] != str(context) or build['dockerfile'] != ('web.Dockerfile' if web else 'Dockerfile'):
        return False
    args = build['args']
    if not isinstance(args, dict) or set(args) != {arg} or not isinstance(args[arg], str):
        return False
    reference, delimiter, digest = args[arg].partition('@')
    return reference == base and delimiter == '@' and bool(IMAGE_ID.fullmatch(digest))


def runner_checks(service, errors):
    env = service.get('environment', {})
    paths = {'SANDBOX_TLS_KEY': 'server.key', 'SANDBOX_TLS_CERT': 'server.pem',
             'SANDBOX_TLS_CA': 'client-ca.pem', 'SANDBOX_RUNNER_TOKEN_FILE': 'runner.token'}
    if (set(env) - RUNNER_ENV or env.get('ENVIRONMENT') != 'production' or env.get('SANDBOX_PRODUCTION') != 'true'
            or env.get('SANDBOX_BIND_HOST') != '0.0.0.0' or str(env.get('SANDBOX_BIND_PORT')) != '18185'
            or env.get('DOCKER_HOST') != 'unix:///var/run/docker.sock'
            or any(env.get(k) != '/run/haigong/' + name for k, name in paths.items())
            or not re.fullmatch(r'[A-Za-z0-9.-]+', str(env.get('RUNNER_HEALTH_SERVER_NAME', '')))):
        errors.add('RUNNER_ENVIRONMENT')
    mounts = {'/run/haigong/' + f: ('/etc/haigong-sandbox/' + f, True) for f in RUNNER_FILES}
    mounts.update({STATE: (STATE, False), SOCKET: (SOCKET, True)})
    if env.get('SANDBOX_RUNNER_STATE') != STATE or not mounts_ok(service.get('volumes', []), mounts):
        errors.add('RUNNER_MOUNTS')
    image = service.get('image', '')
    image_name, separator, digest = image.rpartition('@')
    compute = env.get('SANDBOX_RUNNER_IMAGE') or ''
    if (not IMAGE_ID.fullmatch(digest) or not IMAGE_ID.fullmatch(compute) or digest == compute
            or (separator and not re.fullmatch(r'[a-z0-9][a-z0-9._/:-]*', image_name))
            or service.get('pull_policy') != 'never'):
        errors.add('RUNNER_IMAGES')
    if (service.get('user') != '65532:65532' or len(service.get('group_add', [])) != 1
            or not re.fullmatch(r'[1-9][0-9]{0,9}', str(service['group_add'][0]))
            or service.get('command') is not None or service.get('entrypoint') is not None):
        errors.add('RUNNER_IDENTITY')
    test = service.get('healthcheck', {}).get('test')
    if (not isinstance(test, list) or len(test) != 6 or test[:5] != ['CMD', '/opt/venv/bin/python', '-I', '-B', '-c']
            or not isinstance(test[5], str)
            or hashlib.sha256(test[5].replace('\r\n', '\n').encode()).hexdigest() != RUNNER_HEALTH_SCRIPT):
        errors.add('RUNNER_HEALTHCHECK')
    if (service.get('logging') != RUNNER_LOGGING or service.get('platform') != 'linux/amd64'
            or service.get('profiles') or service.get('depends_on')):
        errors.add('RUNNER_SETTINGS')
    limits = service.get('ulimits', {})
    if (not isinstance(limits, dict) or set(limits) != {'core', 'nofile'}
            or limits['core'] not in ({}, {'hard': 0, 'soft': 0}, 0)
            or limits['nofile'] != {'soft': 2048, 'hard': 2048}
            or str(service.get('mem_limit')) != '1073741824' or str(service.get('memswap_limit')) != '1073741824'
            or service.get('cpus') != 1 or service.get('pids_limit') != 256):
        errors.add('RUNNER_RESOURCE_LIMITS')


def feishu_client_ok(env):
    mode = env.get('HAIGONG_FEISHU_MODE')
    if mode in ('cli', 'personal'):
        return FEISHU_ENV.intersection(env) == {'HAIGONG_FEISHU_MODE'}
    if mode != 'oauth':
        return False
    callback = env.get('HAIGONG_FEISHU_REDIRECT_URI') or ''
    return bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', env.get('HAIGONG_FEISHU_CLIENT_ID') or '')
                and re.fullmatch(r'[\x21-\x7e]{1,8192}', env.get('HAIGONG_FEISHU_CLIENT_SECRET') or '')
                and re.fullmatch(r'https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}/integrations/callback', callback)
                and len(urlsplit(callback).netloc) <= 253)


def business_checks(name, service, errors, client_dir, build_context):
    env = service.get('environment', {})
    allowed = (BASE_ENV | TUNING) if name != 'web' else set()
    if name in CLIENTS:
        allowed |= CLIENT_ENV | CODE_ENV
        if not code_client_ok(env):
            errors.add('BUSINESS_CODE_CLIENT')
        if (not runner_url_ok(env.get('SANDBOX_RUNNER_URL')) or env.get('SANDBOX_PRODUCTION') != 'true'
                or not IMAGE_ID.fullmatch(env.get('SANDBOX_RUNNER_IMAGE') or '')
                or any(env.get(key) != CLIENT_MOUNT + '/' + f for key, f in TLS.items())
                or not re.fullmatch(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', str(env.get('SANDBOX_RUNNER_LEDGER_ID', '')))):
            errors.add('BUSINESS_RUNNER_CLIENT')
    if name in DISPATCHERS:
        allowed |= {'AGENT_WORKER_DATABASE_URL'}
    if name in FEISHU_CLIENTS:
        allowed |= FEISHU_ENV
        if not feishu_client_ok(env):
            errors.add('BUSINESS_FEISHU_CLIENT')
    if name == 'rag-worker':
        allowed |= {'RAG_WORKER_DATABASE_URL'}
    if name in {'migrate', 'preflight'}:
        allowed |= {'MIGRATION_DATABASE_URL'}
    if name == 'memory-worker':
        allowed |= {'MEMORY_WORKER_DATABASE_URL'}
    if set(env) - allowed:
        errors.add('BUSINESS_CREDENTIAL_SCOPE')
    if name != 'web' and (env.get('ENVIRONMENT') != 'production' or env.get('COOKIE_SECURE') != 'true' or env.get('LOCAL_DESKTOP_ENABLED') != 'false'):
        errors.add('BUSINESS_ENVIRONMENT')
    expected = {CLIENT_MOUNT: (client_dir, True)} if name in CLIENTS else {}
    if name in FEISHU_CLIENTS:
        expected[FEISHU_STATE] = (FEISHU_STATE, False)
    if not mounts_ok(service.get('volumes', []), expected):
        errors.add('BUSINESS_MOUNTS')
    if 'group_add' in service or service.get('user') != ('101:101' if name == 'web' else '10001:10001'):
        errors.add('BUSINESS_IDENTITY')
    entrypoint, command, health = business_process(name)
    if (service.get('entrypoint') != entrypoint or service.get('command') != command
            or service.get('healthcheck', {}).get('test') != health):
        errors.add('BUSINESS_PROCESS')
    profiles = ['maintenance'] if name in {'migrate', 'preflight'} else []
    if service.get('profiles', []) != profiles or (profiles and service.get('restart') != 'no'):
        errors.add('BUSINESS_PROFILE')
    if not build_ok(service.get('build'), build_context, name):
        errors.add('BUSINESS_BUILD')
    depends = service.get('depends_on', {})
    if name == 'web':
        if depends not in ({'api': {'condition': 'service_healthy', 'required': True}},
                           {'api': {'condition': 'service_healthy'}}):
            errors.add('BUSINESS_DEPENDENCIES')
    elif depends:
        errors.add('BUSINESS_DEPENDENCIES')


def inspect(project, node, client_dir=CLIENT_DIR, build_context=BUILDDIR):
    """Return stable codes only; never interpolate input keys, values or parser errors."""
    errors = set()
    services = project.get('services') if isinstance(project, dict) else None
    expected = BUSINESS if node == 'business' else {'runner'}
    if not isinstance(services, dict) or set(services) != expected:
        return ['SERVICE_SET']
    if not approved_client_dir(client_dir):
        return ['CLIENT_MOUNT_SOURCE']
    nets = {'default', 'ingress'} if node == 'business' else {'runner_net'}
    if not networks_ok(project, nets) or any(k not in {'name', 'services', 'networks'} and not k.startswith('x-') for k in project):
        errors.add('PROJECT_RESOURCES')
    if node == 'business':
        apps = {s.get('image') for n, s in services.items() if n != 'web' and isinstance(s, dict)}
        web = services['web']
        computes = {services[n].get('environment', {}).get('SANDBOX_RUNNER_IMAGE') for n in CLIENTS}
        code = {services[n].get('environment', {}).get('SANDBOX_CODE_IMAGE') for n in CLIENTS}
        api_env = services['api'].get('environment', {})
        if any(services['agent-worker'].get('environment', {}).get(k) != api_env.get(k) for k in FEISHU_ENV):
            errors.add('FEISHU_CLIENT_DRIFT')
        if any(services[name].get('environment', {}).get(k) != api_env.get(k) for k in CODE_ENV for name in CLIENTS):
            errors.add('CODE_CLIENT_DRIFT')
        images = apps | {web.get('image')} if isinstance(web, dict) else apps
        if (len(apps) != 1 or len(images) != 2 or len(computes) != 1 or any(
                not isinstance(img, str) or not img or img.rsplit('@', 1)[-1] in computes | code for img in images)):
            errors.add('BUSINESS_IMAGES')
    for name, service in services.items():
        if not isinstance(service, dict) or not isinstance(service.get('environment', {}), dict) or not isinstance(service.get('image'), str):
            errors.add('SERVICE_SHAPE')
            continue
        if set(service) - (SERVICE_FIELDS | (RUNNER_FIELDS if name == 'runner' else {'build'})):
            errors.add('UNAPPROVED_SERVICE_FEATURE')
        net = 'runner_net' if name == 'runner' else 'ingress' if name in {'web', 'api'} else 'default'
        networks = service.get('networks', {})
        if not isinstance(networks, dict) or set(networks) != {net} or networks[net] not in ({}, None):
            errors.add('SERVICE_NETWORK')
        if not port_ok(service.get('ports', []), name):
            errors.add('PORT_EXPOSURE')
        if service.get('read_only') is not True or service.get('cap_drop') != ['ALL'] or service.get('security_opt') not in (
                ['no-new-privileges:true'], ['no-new-privileges=true'], ['no-new-privileges']):
            errors.add('SERVICE_HARDENING')
        tmpfs = service.get('tmpfs', [])
        expected_tmpfs = '/tmp:rw,nosuid,nodev,mode=1777'
        if name == 'runner':
            expected_tmpfs = '/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777'
        elif name == 'web':
            expected_tmpfs = '/tmp:rw,nosuid,nodev,noexec,mode=1777'
        if tmpfs != [expected_tmpfs]:
            errors.add('TEMPORARY_MOUNT')
        health = service.get('healthcheck', {})
        if not isinstance(health, dict) or health.get('disable', False) is not False:
            errors.add('SERVICE_HEALTHCHECK')
            continue
        if name == 'runner':
            runner_checks(service, errors)
        else:
            business_checks(name, service, errors, client_dir, build_context)
    return sorted(errors)


def unique_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError('duplicate key')
        values[key] = value
    return values


def rollout_checks(project, initial):
    services = project['services']
    errors = set()
    shared = ('DATABASE_URL', 'REDIS_URL', 'JWT_SECRET', 'MODEL_ENCRYPTION_KEY',
              'MINIO_ENDPOINT', 'MINIO_ACCESS_KEY', 'MINIO_SECRET_KEY', 'MINIO_BUCKET',
              'MILVUS_URI', 'ALLOWED_ORIGINS')
    api = services['api']['environment']
    for name in BUSINESS - {'web'}:
        env = services[name]['environment']
        if any(not env.get(k) or env[k] != api[k] for k in shared):
            errors.add('RUNTIME_CONFIGURATION')
        if name in DISPATCHERS and not env.get('AGENT_WORKER_DATABASE_URL'):
            errors.add('DISPATCHER_CONFIGURATION')
        if name == 'memory-worker' and not env.get('MEMORY_WORKER_DATABASE_URL'):
            errors.add('MEMORY_CONFIGURATION')
        if name in {'preflight', 'migrate'} and not env.get('MIGRATION_DATABASE_URL'):
            errors.add('MAINTENANCE_CONFIGURATION')
        if name in CLIENTS and any(env.get(k) != api.get(k) for k in CLIENT_ENV):
            errors.add('RUNNER_CLIENT_DRIFT')
        if name != 'api' and services[name]['image'] != services['api']['image']:
            errors.add('BUSINESS_IMAGE_DRIFT')
    gates = tuple(api.get(k) for k in ('SANDBOX_ACCEPT_NEW', 'SANDBOX_ALLOW_PROJECTS', 'SANDBOX_ALLOW_DEVICES'))
    if (any(v not in ('true', 'false') for v in gates) or gates[1:] == ('false', 'true')
            or initial and (gates != ('false', 'false', 'false') or api.get('SANDBOX_CODE_ACCEPT_NEW', 'false') != 'false')):
        errors.add('ROLLOUT_GATES')
    if any('.invalid' in api.get(key, '').lower() for key in
           ('SANDBOX_RUNNER_URL', 'SANDBOX_CODE_URL', 'SANDBOX_CODE_MODEL_URLS', 'ALLOWED_ORIGINS')):
        errors.add('EXAMPLE_ADDRESS')
    return errors


def main(argv=None, stream=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', required=True, choices=['business', 'runner'])
    parser.add_argument('--business-client-dir', default=CLIENT_DIR, help='Approved absolute directory on the business host')
    parser.add_argument('--business-build-context', type=Path, default=BUILDDIR, help='Approved business release directory')
    parser.add_argument('--env-file', type=Path, help='Run Compose config privately in this release directory')
    parser.add_argument('--initial', action='store_true', help='Require all business rollout switches to be closed')
    args = parser.parse_args(argv)
    limit = 2 * 1024 * 1024
    try:
        if args.env_file:
            folder = POLICY_DIR if (POLICY_DIR / 'compose.yaml').is_file() else POLICY_DIR / args.node
            cmd = ['docker', 'compose', '--env-file', str(args.env_file.resolve()), '-f', 'compose.yaml',
                   '--profile', 'maintenance', 'config', '--format', 'json']
            process = subprocess.run(cmd, cwd=folder, capture_output=True, timeout=30)
            if process.returncode:
                raise ValueError('render')
            raw = process.stdout
        else:
            raw = (stream if stream is not None else sys.stdin.buffer).read(limit + 1)
        if len(raw) > limit:
            raise ValueError('limit')
        project = json.loads(raw, object_pairs_hook=unique_keys)
        errors = inspect(project, args.node, args.business_client_dir, args.business_build_context.absolute())
        if not errors and args.node == 'business' and (args.initial or args.env_file):
            errors = sorted(rollout_checks(project, args.initial))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError, OSError, subprocess.SubprocessError):
        errors = ['INVALID_RENDERED_CONFIG']
    print(json.dumps({'ok': not errors, 'node': args.node, 'errors': errors}, separators=(',', ':')))
    return int(bool(errors))


if __name__ == '__main__':
    sys.exit(main())
