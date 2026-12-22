"""Offline release checks using synthetic services, no login or container startup."""
import copy
import importlib.util
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

if __package__:
    from .test_sandbox_compose import POLICY, ROOT, SENTINEL, check_cli, policy, render_template
else:
    from test_sandbox_compose import POLICY, ROOT, SENTINEL, check_cli, policy, render_template


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load(POLICY / 'build_release.py')
installer = load(ROOT / 'scripts/install_lark_cli.py')


class LarkRelease(unittest.TestCase):
    def test_offline_install_checks_both_hashes_and_never_replaces_files(self):
        binary = b'\x7fELF\r\n'
        source = io.BytesIO()
        with tarfile.open(fileobj=source, mode='w:gz') as tar:
            for name in ('lark-cli', '../ignored'):
                entry = tarfile.TarInfo(name)
                entry.size = len(binary)
                tar.addfile(entry, io.BytesIO(binary))
        archive = source.getvalue()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / build.LARK_CLI
            path = root / 'release.tar.gz'
            path.write_bytes(archive)
            with patch.multiple(installer, TARGET=target, urlopen=Mock(side_effect=AssertionError)):
                with self.assertRaises(FileNotFoundError):
                    installer.install(check=True)
                with self.assertRaises(ValueError):
                    installer.install(archive=path)
                with patch.object(installer, 'ARCHIVE_SHA256', build.digest(archive)):
                    with self.assertRaises(ValueError):
                        installer.install(archive=path)
                    self.assertFalse(target.exists())
                    with patch.object(installer, 'BINARY_SHA256', build.digest(binary)):
                        installer.install(archive=path)
                        installed = target.stat()
                        installer.install()
                        installer.install(check=True)
                        self.assertEqual(target.stat().st_mtime_ns, installed.st_mtime_ns)
                with self.assertRaises(ValueError):
                    installer.install()
                self.assertFalse((target.parent.parent / 'ignored').exists())
                self.assertEqual(build.read(root, build.LARK_CLI), binary)

    def test_business_archive_includes_verified_lark_files_and_no_profiles(self):
        modules = ('lark_tools.py', 'lark_catalog.py', 'lark_runtime.py')
        sources = {build.INTEGRATIONS + x: build.read(ROOT, build.INTEGRATIONS + x) for x in modules}
        self.assertIn(installer.BINARY_SHA256.encode(), sources[build.INTEGRATIONS + 'lark_runtime.py'])
        self.assertIn(installer.BINARY_SHA256.encode(), build.read(POLICY / 'business', 'Dockerfile'))
        # CI does not need the executable, a network connection or any local profile.
        binary = b'\x7fELF\r\n'
        sources[build.INTEGRATIONS + 'lark_runtime.py'] = f"_SHA256 = '{build.digest(binary)}'".encode()
        read = build.read
        with patch.object(build, 'read', side_effect=lambda root, name: binary if name == build.LARK_CLI else read(root, name)):
            files = build.lark_files(sources)
            with patch.object(build, 'read', side_effect=lambda root, name: b'changed' if name == build.LARK_ASSETS else files[name]):
                with self.assertRaisesRegex(ValueError, 'assets.zip'):
                    build.lark_files(sources)
            sources[build.INTEGRATIONS + 'lark_tools.py'] = "INDEX_HASH = 'invalid'".encode()
            with self.assertRaisesRegex(ValueError, 'lark_commands.json'):
                build.lark_files(sources)
        self.assertEqual([name for name in files if '/.lark-cli/' in name], [build.LARK_CLI])
        self.assertEqual(sum(name.endswith('/SKILL.md') for name in files), 28)
        self.assertEqual(sum('/lark_skills/lark-' in name for name in files), 514)
        self.assertIn(build.INTEGRATIONS + 'lark_skills/LICENSE', files)
        self.assertEqual(files[build.LARK_ASSETS], (ROOT / build.LARK_ASSETS).read_bytes())
        self.assertFalse(any(name.endswith(('.js', '.jsx', '.py', '.html', '.xml', '.png')) for name in files))
        with tempfile.TemporaryDirectory() as folder:
            with tarfile.open(build.archive(Path(folder), 'business', files)) as archive:
                self.assertEqual(archive.getmember('business/' + build.LARK_CLI).mode, 0o555)
                self.assertEqual(archive.extractfile('business/SHA256SUMS').read(), build.manifest(files))

    def test_prepared_frontend_does_not_skip_first_cli_install(self):
        module = load(ROOT / 'run.py')
        workspace = module.Workspace('synthetic')
        with patch.object(workspace, 'process_states', return_value=[]), patch.object(workspace, 'script') as script, \
                patch.object(workspace, 'check_docker_storage', return_value=None), patch.object(module, 'port_open', return_value=False), \
                patch.object(workspace, 'status', return_value={'ready': True}), patch.object(workspace, 'npm'), \
                patch.object(workspace, 'run', return_value=Mock(returncode=0)), patch.object(Path, 'is_file', return_value=True):
            for skip, flag in ((False, '-SkipAppInstall'), (True, '-SkipInstall')):
                workspace.start(skip_install=skip)
                script.assert_called_with('start-dev.ps1', flag, '-PythonExe', sys.executable)

    def test_desktop_default_mode_and_persistent_volume(self):
        with patch.dict(os.environ, {'LOCALAPPDATA': 'synthetic'}, clear=True), patch.object(sys, 'path', sys.path.copy()):
            desktop = load(POLICY / 'local_windows.py')
        desktop.get_settings = Mock(return_value=Mock(allowed_origins=[], minio_endpoint='localhost', minio_secure=False))
        desktop.address = Mock(return_value='http://localhost')
        desktop.STATE = MockState()
        config = {'images': {'compute': 'synthetic'}, 'ledger_id': '8735bced-c0fa-4168-a5a4-d02320c93464', 'accept_new': False}
        for overrides, mode in (({}, 'cli'), ({'HAIGONG_FEISHU_MODE': 'personal'}, 'personal'),
                                ({'HAIGONG_FEISHU_CLIENT_ID': 'synthetic'}, 'oauth')):
            with patch.dict(os.environ, overrides, clear=True):
                project = desktop.business(config)
            self.assertEqual('lark' in project['volumes'], mode == 'cli')
            for role, spec in project['services'].items():
                shared = role in policy.FEISHU_CLIENTS
                self.assertEqual(spec.get('environment', {}).get('HAIGONG_FEISHU_MODE'), mode if shared else None)
                mounted = [v for v in spec.get('volumes', []) if v['target'] == policy.FEISHU_STATE]
                self.assertEqual(bool(mounted), shared and mode == 'cli')
                if mounted:
                    self.assertEqual(mounted, [{'type': 'volume', 'source': 'lark', 'target': policy.FEISHU_STATE}])

    @unittest.skipUnless(shutil.which('docker'), 'Docker Compose CLI not installed')
    def test_only_api_and_agent_can_use_the_approved_state_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            project = render_template('business', folder)

            def errors(data):
                _, output = check_cli('business', json.dumps(data).encode(), '--business-build-context', folder)
                self.assertNotIn(SENTINEL, output)
                return json.loads(output)['errors']

            self.assertEqual(errors(project), [])
            api = project['services']['api']
            self.assertEqual(api['environment']['HAIGONG_FEISHU_MODE'], 'cli')
            volume = next(v for v in api['volumes'] if v['target'] == policy.FEISHU_STATE)
            self.assertFalse(policy.approved_client_dir(policy.FEISHU_STATE + '/child'))
            self.assertFalse(policy.approved_client_dir('/var/lib'))
            for role in policy.BUSINESS - policy.FEISHU_CLIENTS:
                spec = copy.deepcopy(project)
                service = spec['services'][role]
                service.setdefault('volumes', []).append(volume)
                service.setdefault('environment', {})['HAIGONG_FEISHU_CLIENT_SECRET'] = SENTINEL
                self.assertIn('BUSINESS_MOUNTS', errors(spec))
                self.assertIn('BUSINESS_CREDENTIAL_SCOPE', errors(spec))
            for change in ({'source': '/tmp'}, {'read_only': True}, {'bind': {'create_host_path': True}}):
                spec = copy.deepcopy(project)
                next(v for v in spec['services']['api']['volumes'] if v['target'] == policy.FEISHU_STATE).update(change)
                self.assertIn('BUSINESS_MOUNTS', errors(spec))
            api['environment']['HAIGONG_FEISHU_CLIENT_SECRET'] = SENTINEL
            self.assertIn('BUSINESS_FEISHU_CLIENT', errors(project))
            self.assertIn('FEISHU_CLIENT_DRIFT', errors(project))
            for role in policy.FEISHU_CLIENTS:
                project['services'][role]['environment'].update(
                    HAIGONG_FEISHU_MODE='oauth', HAIGONG_FEISHU_CLIENT_ID='synthetic', HAIGONG_FEISHU_CLIENT_SECRET=SENTINEL,
                    HAIGONG_FEISHU_REDIRECT_URI='https://app.example.org/integrations/callback')
            self.assertEqual(errors(project), [])


class MockState:
    def __truediv__(self, name):
        if name != 'business.yaml':
            raise AssertionError
        return POLICY / 'business/compose.yaml'
