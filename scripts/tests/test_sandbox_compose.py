"""Local policy and redaction tests. Compose rendering never starts a service."""
import contextlib
import copy
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / 'deploy' / 'sandbox'
spec = importlib.util.spec_from_file_location('sandbox_compose_policy', POLICY / 'check_compose.py')
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
IMAGE_A = 'sha256:' + 'a' * 64
IMAGE_B = 'sha256:' + 'b' * 64
SENTINEL = 'SYNTHETIC_PRIVATE_VALUE_NEVER_ECHO'
CODE_DISABLED = {
    **{k: policy.CLIENT_MOUNT + '/' + v for k, v in policy.CODE_TLS.items()},
    'SANDBOX_CODE_ACCEPT_NEW': 'false', 'SANDBOX_CODE_EMERGENCY_STOP': 'false',
    'SANDBOX_CODE_MODEL_URLS': '[]', 'SANDBOX_CODE_URL': '', 'SANDBOX_CODE_IMAGE': '', 'SANDBOX_CODE_LEDGER_ID': '',
}
CODE_ACTIVE = {
    **CODE_DISABLED, 'SANDBOX_CODE_ACCEPT_NEW': 'true', 'SANDBOX_CODE_URL': 'https://192.168.30.23:18186',
    'SANDBOX_CODE_IMAGE': 'sha256:' + 'c' * 64, 'SANDBOX_CODE_LEDGER_ID': '8735bced-c0fa-4168-a5a4-d02320c93464',
    'SANDBOX_CODE_MODEL_URLS': '["https://model.internal.example/v1"]',
}


def render_template(node, directory):
    """Copy only the public deployment template into an empty project."""
    directory = Path(directory)
    shutil.copyfile(POLICY / node / 'compose.yaml', directory / 'compose.yaml')
    (directory / 'docker-config').mkdir(exist_ok=True)
    (directory / 'interpolation.env').write_text('', encoding='utf-8')
    def write_env(filename, values):
        (directory / filename).write_text(''.join(f'{k}={v}\n' for k, v in values.items()), encoding='utf-8')
    write_env('sandbox.env', {
        **{k: policy.CLIENT_MOUNT + '/' + v for k, v in policy.TLS.items()},
        'SANDBOX_PRODUCTION': 'true', 'SANDBOX_RUNNER_URL': 'https://runner.example.invalid:18185',
        'SANDBOX_RUNNER_IMAGE': IMAGE_B, 'SANDBOX_RUNNER_LEDGER_ID': 'c878235e-9adf-47e7-a54e-e6e7d0b74356',
        'SANDBOX_ACCEPT_NEW': 'false', 'SANDBOX_ALLOW_PROJECTS': 'false', 'SANDBOX_ALLOW_DEVICES': 'false',
    })
    write_env('runtime.env', {'DATABASE_URL': SENTINEL, 'JWT_SECRET': SENTINEL})
    write_env('dispatcher.env', {'AGENT_WORKER_DATABASE_URL': SENTINEL})
    write_env('maintenance.env', {'MIGRATION_DATABASE_URL': SENTINEL})
    write_env('memory.env', {'MEMORY_WORKER_DATABASE_URL': SENTINEL})
    write_env('rag.env', {'RAG_WORKER_DATABASE_URL': SENTINEL})
    process_env = {k: v for k, v in os.environ.items() if k.upper() in {
        'PATH', 'SYSTEMROOT', 'PATHEXT', 'TEMP', 'TMP', 'WINDIR', 'PROGRAMFILES', 'PROGRAMDATA'}}
    process_env.update({
        'DOCKER_CONFIG': str(directory / 'docker-config'), 'COMPOSE_CONVERT_WINDOWS_PATHS': '0',
        'BUSINESS_CONFIG_DIR': str(directory), 'RUNNER_CLIENT_DIR': policy.CLIENT_DIR,
        'PYTHON_BASE': 'python:3.12-slim-bookworm@' + IMAGE_A, 'NGINX_BASE': 'nginx:alpine@' + IMAGE_B,
        'BUSINESS_IMAGE': 'haigong-business:synthetic', 'WEB_IMAGE': 'haigong-web:synthetic',
        'RUNNER_SOCKET_GID': '123', 'RUNNER_BIND_IP': '192.168.100.10',
        'RUNNER_HEALTH_SERVER_NAME': 'runner.example.invalid', 'SANDBOX_RUNNER_IMAGE': IMAGE_B,
        'RUNNER_SERVICE_IMAGE': IMAGE_A,
    })
    cmd = ['docker', 'compose', '--project-directory', str(directory), '--env-file', 'interpolation.env',
           '--profile', 'maintenance', '-f', 'compose.yaml', 'config', '--format', 'json']
    proc = subprocess.run(cmd, cwd=directory, env=process_env, capture_output=True, timeout=30, check=False)
    if proc.returncode:
        raise AssertionError('Synthetic Compose rendering failed')
    return json.loads(proc.stdout)


def check_cli(node, data, *args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        status = policy.main(['--node', node, *args], io.BytesIO(data))
    return status, output.getvalue()


class StdinContract(unittest.TestCase):
    def test_invalid_input_is_redacted(self):
        for raw in (SENTINEL, '{"secret":"' + SENTINEL + '","secret":0}', ' ' * (2 * 1024 * 1024 + 1)):
            with self.subTest(size=len(raw)):
                status, output = check_cli('runner', raw.encode())
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(output), {'ok': False, 'node': 'runner', 'errors': ['INVALID_RENDERED_CONFIG']})

    def test_unknown_service_name_is_redacted(self):
        status, output = check_cli('business', json.dumps({'services': {SENTINEL: {}}}).encode())
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output)['errors'], ['SERVICE_SET'])
        self.assertNotIn(SENTINEL, output)

    def test_client_source_must_be_canonical_dedicated_path(self):
        for value in ('/', '/etc', '/proc/self/root', '/var/run', '/etc/haigong-sandbox',
                      '/etc/haigong-code', '/var/lib/haigong-code',
                      '/etc/haigong/../docker', '//server/share', 'C:/anything'):
            self.assertFalse(policy.approved_client_dir(value))
        self.assertTrue(policy.approved_client_dir('/srv/deploy/runner-client'))

    def test_only_private_or_named_https_runner_endpoints(self):
        for bad in ('http://runner.example.invalid:18185', 'https://127.0.0.1:18185', 'https://8.8.8.8:18185',
                    'https://127.1:18185', 'https://runner..internal:18185', 'https://127.0.0.1.:18185',
                    'https://private:token@runner.example.invalid:18185', 'https://runner.example.invalid:18185/v2'):
            self.assertFalse(policy.runner_url_ok(bad))
        self.assertTrue(policy.runner_url_ok('https://10.0.0.2:18185'))

    def test_code_configuration_is_optional_but_not_partial(self):
        for fields in ({}, CODE_DISABLED, CODE_ACTIVE, {**CODE_ACTIVE, 'SANDBOX_CODE_ACCEPT_NEW': 'false'}):
            self.assertTrue(policy.code_client_ok(fields))
        for key in (*policy.CODE_TLS, 'SANDBOX_CODE_IMAGE', 'SANDBOX_CODE_URL', 'SANDBOX_CODE_LEDGER_ID'):
            self.assertFalse(policy.code_client_ok({**CODE_ACTIVE, key: ''}))
        for key, value in (
                ('SANDBOX_CODE_ACCEPT_NEW', 'yes'), ('SANDBOX_CODE_EMERGENCY_STOP', '0'),
                ('SANDBOX_CODE_MODEL_URLS', '[]'), ('SANDBOX_CODE_MODEL_URLS', 'null'),
                ('SANDBOX_CODE_MODEL_URLS', '["https://user@host"]'), ('SANDBOX_CODE_MODEL_URLS', 'invalid'),
                ('SANDBOX_CODE_URL', 'http://10.0.0.2:18186'), ('SANDBOX_CODE_URL', 'https://10.0.0.2:18185'),
                ('SANDBOX_CODE_URL', 'https://10.0.0.2:18186?'), ('SANDBOX_CODE_IMAGE', 'compute:latest'),
                ('SANDBOX_CODE_LEDGER_ID', 'not-a-uuid')):
            with self.subTest(key=key):
                self.assertFalse(policy.code_client_ok({**CODE_ACTIVE, key: value}))


@unittest.skipUnless(shutil.which('docker'), 'Docker Compose CLI not installed')
class RenderedDeployment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.projects = {}
        cls.directories = {}
        for node in ('business', 'runner'):
            directory = Path(cls.temp.name) / node
            directory.mkdir()
            cls.directories[node] = str(directory)
            cls.projects[node] = render_template(node, directory)

    def assert_policy(self, node, project, code=None):
        status, output = check_cli(node, json.dumps(project).encode(), '--business-build-context', self.directories[node])
        response = json.loads(output)
        self.assertNotIn(SENTINEL, output)
        if code is None:
            self.assertEqual(response, {'ok': True, 'node': node, 'errors': []})
            self.assertEqual(status, 0)
        else:
            self.assertIn(code, response['errors'])
            self.assertEqual(status, 1)

    def test_closed_first_rollout_and_shared_settings(self):
        project = copy.deepcopy(self.projects['business'])
        services = project['services']
        for name, service in services.items():
            if name != 'web':
                env = service['environment']
                for k in ('MINIO_ACCESS_KEY', 'MINIO_BUCKET', 'MINIO_SECRET_KEY', 'MODEL_ENCRYPTION_KEY',
                          'REDIS_URL', 'MINIO_ENDPOINT', 'MILVUS_URI', 'ALLOWED_ORIGINS'):
                    env[k] = SENTINEL
                if name in policy.CLIENTS:
                    env['SANDBOX_RUNNER_URL'] = 'https://192.168.30.20:18185'
        self.assertEqual(policy.rollout_checks(project, True), set())
        services['api']['environment']['SANDBOX_ACCEPT_NEW'] = 'true'
        self.assertEqual(policy.rollout_checks(project, True), {'ROLLOUT_GATES', 'RUNNER_CLIENT_DRIFT'})
        for name in policy.CLIENTS:
            services[name]['environment']['SANDBOX_ACCEPT_NEW'] = 'true'
        self.assertEqual(policy.rollout_checks(project, False), set())
        services['preflight']['environment']['MIGRATION_DATABASE_URL'] = ''
        self.assertEqual(policy.rollout_checks(project, False), {'MAINTENANCE_CONFIGURATION'})

    def change(self, node, name, path, value, code):
        project = copy.deepcopy(self.projects[node])
        target = project['services'][name]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        self.assert_policy(node, project, code)

    def test_offline_rendered_templates_pass(self):
        for node, project in self.projects.items():
            with self.subTest(node=node):
                self.assert_policy(node, project)

    def test_code_client_identity_and_credential_scope(self):
        project = copy.deepcopy(self.projects['business'])
        clients = [project['services'][name]['environment'] for name in policy.CLIENTS]
        for fields in (CODE_DISABLED, CODE_ACTIVE):
            for env in clients:
                env.update(fields)
            self.assert_policy('business', project)
        clients[0]['SANDBOX_CODE_EMERGENCY_STOP'] = 'true'
        self.assert_policy('business', project, 'CODE_CLIENT_DRIFT')
        clients[0].update(CODE_ACTIVE)
        for key in (*policy.CODE_TLS, 'SANDBOX_CODE_LEDGER_ID', 'SANDBOX_CODE_IMAGE'):
            clients[0][key] = clients[0][key.replace('_CODE_', '_RUNNER_')]
            self.assert_policy('business', project, 'BUSINESS_CODE_CLIENT')
            clients[0].update(CODE_ACTIVE)
        self.change('business', 'api', ['environment', 'SANDBOX_CODE_TOKEN'], SENTINEL, 'BUSINESS_CREDENTIAL_SCOPE')
        for name in policy.BUSINESS - policy.CLIENTS:
            project = copy.deepcopy(self.projects['business'])
            project['services'][name].setdefault('environment', {})['SANDBOX_CODE_TOKEN_FILE'] = SENTINEL
            self.assert_policy('business', project, 'BUSINESS_CREDENTIAL_SCOPE')
        self.change('runner', 'runner', ['environment', 'SANDBOX_CODE_CLIENT_KEY'], SENTINEL, 'RUNNER_ENVIRONMENT')

    def test_code_first_rollout_is_closed(self):
        project = copy.deepcopy(self.projects['business'])
        for name in policy.CLIENTS:
            project['services'][name]['environment'].update(CODE_ACTIVE)
        self.assertIn('ROLLOUT_GATES', policy.rollout_checks(project, True))
        self.assertNotIn('ROLLOUT_GATES', policy.rollout_checks(project, False))

    def test_sidecar_or_shared_project_is_rejected(self):
        projects = copy.deepcopy(self.projects)
        projects['business']['services'].update(projects['runner']['services'])
        self.assert_policy('business', projects['business'], 'SERVICE_SET')

    def test_host_privilege_and_remote_daemon_overrides(self):
        for node, name in (('business', 'api'), ('runner', 'runner')):
            for key, value in (('privileged', True), ('pid', 'host'), ('ipc', 'host'), ('network_mode', 'host'),
                               ('cap_add', ['SYS_ADMIN']), ('devices', ['/dev/example']),
                               ('extra_hosts', {'local': 'host-gateway'}), ('volumes_from', ['shared'])):
                with self.subTest(node=node, key=key):
                    self.change(node, name, [key], value, 'UNAPPROVED_SERVICE_FEATURE')
        self.change('business', 'api', ['environment', 'DOCKER_CONTEXT'], SENTINEL, 'BUSINESS_CREDENTIAL_SCOPE')
        self.change('runner', 'runner', ['environment', 'DOCKER_HOST'], 'tcp://daemon.invalid:2375', 'RUNNER_ENVIRONMENT')

    def test_mount_authority_and_socket_aliases(self):
        for key, value in (('source', policy.SOCKET), ('target', policy.SOCKET), ('source', '/etc/haigong-sandbox'),
                           ('read_only', False), ('type', 'volume'), ('bind', {'propagation': 'rshared'})):
            with self.subTest(key=key, value=value):
                self.change('business', 'api', ['volumes', 0, key], value, 'BUSINESS_MOUNTS')
        self.change('business', 'memory-worker', ['volumes'], [
            {'type': 'bind', 'source': '/tmp', 'target': '/mnt', 'read_only': True}], 'BUSINESS_MOUNTS')
        mounts = self.projects['runner']['services']['runner']['volumes']
        state = next(i for i, v in enumerate(mounts) if v['target'] == policy.STATE)
        for key, value in (('source', '/tmp'), ('type', 'tmpfs'), ('read_only', True)):
            self.change('runner', 'runner', ['volumes', state, key], value, 'RUNNER_MOUNTS')

    def test_network_boundary_and_ports(self):
        for node, service, address in (('business', 'web', '0.0.0.0'), ('runner', 'runner', '0.0.0.0'),
                                       ('runner', 'runner', '8.8.8.8'), ('runner', 'runner', '127.0.0.1')):
            self.change(node, service, ['ports', 0, 'host_ip'], address, 'PORT_EXPOSURE')
        for net, value in (('driver', 'macvlan'), ('external', True), ('name', 'shared-network')):
            project = copy.deepcopy(self.projects['business'])
            project['networks']['ingress'][net] = value
            self.assert_policy('business', project, 'PROJECT_RESOURCES')
        self.change('business', 'agent-worker', ['networks'], {'ingress': None}, 'SERVICE_NETWORK')

    def test_tls_credentials_and_scope(self):
        for key, value in (('SANDBOX_PRODUCTION', 'false'), ('SANDBOX_TLS_CA', ''),
                           ('SANDBOX_TLS_KEY', '/dev/null'), ('DATABASE_URL', SENTINEL), ('JWT_SECRET', SENTINEL),
                           ('SANDBOX_RUNNER_TOKEN', SENTINEL)):
            self.change('runner', 'runner', ['environment', key], value, 'RUNNER_ENVIRONMENT')
        self.change('business', 'api', ['environment', 'SANDBOX_RUNNER_CLIENT_KEY'], '', 'BUSINESS_RUNNER_CLIENT')
        for name, key in (('api', 'MIGRATION_DATABASE_URL'), ('evaluation-worker', 'RAG_WORKER_DATABASE_URL'),
                          ('memory-worker', 'SANDBOX_RUNNER_TOKEN_FILE'), ('web', 'JWT_SECRET')):
            self.change('business', name, ['environment'] if name == 'web' else ['environment', key],
                        {key: SENTINEL} if name == 'web' else SENTINEL, 'BUSINESS_CREDENTIAL_SCOPE')

    def test_executable_and_image_identity(self):
        self.change('runner', 'runner', ['image'], 'example/compute@' + IMAGE_B, 'RUNNER_IMAGES')
        self.change('runner', 'runner', ['entrypoint'], ['alternate'], 'RUNNER_IDENTITY')
        self.change('runner', 'runner', ['logging'], {'driver': 'fluentd'}, 'RUNNER_SETTINGS')
        self.change('runner', 'runner', ['healthcheck', 'test'], ['CMD', 'true'], 'RUNNER_HEALTHCHECK')
        self.change('runner', 'runner', ['build'], {'context': '.'}, 'UNAPPROVED_SERVICE_FEATURE')
        self.change('business', 'api', ['command'], ['alternate'], 'BUSINESS_PROCESS')
        self.change('business', 'preflight', ['profiles'], [], 'BUSINESS_PROFILE')
        self.change('business', 'api', ['image'], IMAGE_B, 'BUSINESS_IMAGES')

    def test_build_secrets_context_and_pinning(self):
        for fields in ({'context': '/'}, {'dockerfile': '../Dockerfile'}, {'additional_contexts': [SENTINEL]},
                       {'secrets': ['example']}, {'args': {'PYTHON_BASE': 'python:latest'}}):
            project = copy.deepcopy(self.projects['business'])
            project['services']['api'].setdefault('build', {}).update(fields)
            self.assert_policy('business', project, 'BUSINESS_BUILD')


if __name__ == '__main__':
    unittest.main()
