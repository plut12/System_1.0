"""使用模拟依赖验证工作台启动器的命令处理与进程管理行为。

测试无需 Docker、真实凭据或实际启动应用进程。
"""
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

spec = importlib.util.spec_from_file_location('workspace_runner', Path(__file__).resolve().parents[2] / 'run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class RunnerTests(unittest.TestCase):
    # 创建临时工作区和受控输出环境，终端入口测试不启动真实 Docker 或应用进程。
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.workspace = runner.Workspace(self.directory.name)
        self.workspace.artifacts.mkdir()
        self.silence = io.StringIO()
        self.output = redirect_stdout(self.silence)
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    # 构造明确归属的进程状态快照，模拟运行、停止和部分就绪场景。
    def states(self, running=()):
        return [dict(name=name, pid=index + 1, state='running' if name in running else 'stopped')
                for index, name in enumerate(runner.SERVICES)]

    # 验证进程归属同时匹配工作区和服务命令特征。
    def test_ownership_requires_workspace_and_service(self):
        root = r'E:\projects\海工'
        python = root + r'\backend\venv\Scripts\python.exe'
        self.assertTrue(runner.command_owned('api', f'"{python}" -m uvicorn app.main:app --port 18000', root))
        self.assertFalse(runner.command_owned('api', r'E:\other\backend\venv\Scripts\python.exe -m uvicorn app.main:app --port 18000', root))
        self.assertFalse(runner.command_owned('agent-worker', f'"{python}" -m app.workers.memory_worker', root))
        self.assertFalse(runner.command_owned('web', root + r'\frontend\node_modules\vite\bin\vite.js --port 5174', root))

    # 验证损坏、非法或重复 PID 的记录不能进入操作路径。
    def test_records_reject_invalid_or_duplicate_pids(self):
        bad_values = [dict(name='api', pid=1), [{'name': 'api', 'pid': True}],
                      [{'name': 'other', 'pid': 5}], [{'name': 'api', 'pid': '5'}],
                      [{'name': 'api', 'pid': -1}], [{'name': 'api', 'pid': 1}] * 2]
        for value in bad_values:
            with self.subTest(value=value):
                self.workspace.records.write_text(json.dumps(value), encoding='utf-8')
                with self.assertRaises(runner.CommandError):
                    self.workspace.read_records()

    # 验证损坏进程记录阻止停止命令，不能猜测归属后误杀。
    def test_corrupt_records_prevent_stop_command(self):
        self.workspace.records.write_text('broken', encoding='utf-8')
        with patch.object(self.workspace, 'script') as script:
            with self.assertRaises(runner.CommandError):
                self.workspace.stop()
            script.assert_not_called()

    # 验证Docker 数据位置不符时，在初始化子命令执行前终止启动。
    @unittest.skipUnless(runner.os.name == 'nt', 'Windows Docker Desktop storage guard')
    def test_storage_mismatch_blocks_start_before_any_commands(self):
        appdata = self.workspace.root / 'roaming'
        (appdata / 'Docker').mkdir(parents=True)
        config = appdata / 'Docker/settings-store.json'
        config.write_text(json.dumps({'CustomWslDistroDir': str(self.workspace.root / 'new-data')}), encoding='utf-8')
        original = config.read_bytes()
        with patch.dict(runner.os.environ, {'APPDATA': str(appdata), 'DOCKER_EXPECTED_WSL_DATA_ROOT': str(self.workspace.root / 'original-data')}), patch.object(
                self.workspace, 'run') as execute:
            with self.assertRaisesRegex(runner.CommandError, '数据目录不匹配'):
                self.workspace.start()
            execute.assert_not_called()
        self.assertEqual(config.read_bytes(), original)

    # 验证启动守卫要求原数据磁盘存在，不自动创建替代数据盘。
    @unittest.skipUnless(runner.os.name == 'nt', 'Windows Docker Desktop storage guard')
    def test_storage_guard_requires_existing_original_disk(self):
        appdata = self.workspace.root / 'roaming'
        (appdata / 'Docker').mkdir(parents=True)
        original = self.workspace.root / 'original data'
        (appdata / 'Docker/settings-store.json').write_text(json.dumps({'CustomWslDistroDir': str(original)}), encoding='utf-8')
        with patch.dict(runner.os.environ, {'APPDATA': str(appdata), 'DOCKER_EXPECTED_WSL_DATA_ROOT': str(original)}):
            with self.assertRaisesRegex(runner.CommandError, '未找到原数据盘'):
                self.workspace.check_docker_storage()
            self.assertFalse(original.exists())

    # 验证本地环境中的磁盘固定值只用于核对，不改写 Docker 设置。
    @unittest.skipUnless(runner.os.name == 'nt', 'Windows Docker Desktop storage guard')
    def test_storage_pin_from_local_env_is_read_only(self):
        appdata = self.workspace.root / 'roaming'
        (appdata / 'Docker').mkdir(parents=True)
        original = self.workspace.root / 'original data'
        (original / 'disk').mkdir(parents=True)
        disk = original / 'disk/docker_data.vhdx'
        disk.write_bytes(b'original-data-placeholder')
        (appdata / 'Docker/settings-store.json').write_text(json.dumps({'CustomWslDistroDir': str(original)}), encoding='utf-8')
        (self.workspace.root / '.env').write_text('DOCKER_EXPECTED_WSL_DATA_ROOT=' + str(original) + '\n', encoding='utf-8')
        with patch.dict(runner.os.environ, {'APPDATA': str(appdata), 'DOCKER_EXPECTED_WSL_DATA_ROOT': ''}):
            self.assertEqual(self.workspace.check_docker_storage(), original)
            self.assertEqual(disk.read_bytes(), b'original-data-placeholder')

    # 验证过期或被复用 PID 不会被当作本项目进程。
    def test_stale_or_reused_pid_is_not_owned(self):
        self.workspace.records.write_text('[{"name":"api","pid":1},{"name":"web","pid":2}]', encoding='utf-8')
        with patch.object(self.workspace, 'powershell', return_value='powershell'), patch.object(
                self.workspace, 'run', return_value=Mock(stdout='{"ProcessId":1,"CommandLine":"unrelated"}')):
            states = self.workspace.process_states()
        self.assertEqual(states[0]['state'], 'unverified')
        self.assertEqual(states[1]['state'], 'stopped')

    # 验证已就绪应用不能被重复启动。
    def test_running_application_is_not_duplicated(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states(runner.SERVICES)), patch.object(
                self.workspace, 'status', return_value={'ready': True}), patch.object(self.workspace, 'script') as script:
            self.assertFalse(self.workspace.start())
            script.assert_not_called()

    # 验证部分服务存活时要求受控重启，避免叠加半套应用。
    def test_partial_application_requires_restart(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states(['api'])), patch.object(self.workspace, 'script') as script:
            with self.assertRaises(runner.CommandError):
                self.workspace.start()
            script.assert_not_called()

    # 验证外部进程占用本项目端口时只报告冲突，不停止未知监听者。
    def test_foreign_listener_is_not_stopped(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states()), patch.object(
                runner, 'port_open', return_value=True), patch.object(self.workspace, 'stop') as stop:
            with self.assertRaises(runner.CommandError):
                self.workspace.start()
            stop.assert_not_called()

    # 验证Docker 不可用时不启动依赖不完整的应用服务。
    def test_docker_unavailable_does_not_start(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states()), patch.object(
                runner, 'port_open', return_value=False), patch.object(self.workspace, 'npm'), patch.object(
                self.workspace, 'run', return_value=Mock(returncode=1)), patch.object(self.workspace, 'script') as script:
            with self.assertRaisesRegex(runner.CommandError, 'Docker'):
                self.workspace.start()
            script.assert_not_called()

    # 验证初始化失败会回收本轮部分启动的进程。
    def test_failed_bootstrap_rolls_back_partial_launch(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states()), patch.object(
                runner, 'port_open', return_value=False), patch.object(self.workspace, 'npm'), patch.object(
                self.workspace, 'run', return_value=Mock(returncode=0)), patch.object(
                self.workspace, 'script', side_effect=runner.CommandError('bootstrap failed')), patch.object(self.workspace, 'stop') as stop:
            with self.assertRaises(runner.CommandError):
                self.workspace.start()
            stop.assert_called_once()

    # 验证进程和 HTTP 正常但缺少 Worker 心跳时不能报告完全就绪。
    def test_status_requires_worker_heartbeats(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states(runner.SERVICES)), patch.object(
                runner, 'http_status', return_value=200), patch.object(self.workspace, 'heartbeats', return_value={'memory-worker': True}):
            value = self.workspace.status(as_json=True)
        self.assertFalse(value['ready'])
        self.assertEqual(json.loads(self.silence.getvalue()), value)

    # 验证必要进程、HTTP 和 Worker 心跳均正常时才报告健康。
    def test_status_healthy(self):
        with patch.object(self.workspace, 'process_states', return_value=self.states(runner.SERVICES)), patch.object(
                runner, 'http_status', return_value=200), patch.object(self.workspace, 'heartbeats',
                return_value={'memory-worker': True, 'agent-worker': True, 'rag-worker': True, 'evaluation-worker': True}):
            self.assertTrue(self.workspace.status()['ready'])

    # 验证工作区锁拒绝并行启动、停止等维护写操作。
    def test_lock_excludes_concurrent_mutations(self):
        other = runner.Workspace(self.directory.name)
        with self.workspace.lock():
            with self.assertRaises(runner.CommandError):
                with other.lock():
                    self.fail('concurrent lock acquired')
        with other.lock():
            pass

    # 验证日志尾读保持 UTF-8 文本完整，并能处理尚不存在的日志文件。
    def test_utf8_log_tail_and_missing_file(self):
        path = self.workspace.artifacts / 'api.stdout.log'
        self.assertEqual(runner.tail(path, 2), '')
        path.write_text('第一行\n第二行\n第三行\n', encoding='utf-8')
        self.assertEqual(runner.tail(path, 2), '第二行\n第三行')

    # 验证退出日志跟随不会停止后台应用。
    def test_leaving_log_follow_does_not_stop_application(self):
        with patch.object(runner.time, 'sleep', side_effect=KeyboardInterrupt), patch.object(self.workspace, 'stop') as stop:
            self.workspace.logs('api', 3, True)
            stop.assert_not_called()

    # 验证退出前台监控会收回本轮开发应用。
    def test_leaving_foreground_stops_application(self):
        with patch.object(runner.time, 'sleep', side_effect=KeyboardInterrupt), patch.object(self.workspace, 'stop') as stop:
            self.workspace.foreground()
            stop.assert_called_once()

    # 验证默认命令进入前台监控，显式后台模式不会阻塞终端。
    def test_default_starts_foreground_and_background_does_not(self):
        with patch.object(runner, 'Workspace', return_value=self.workspace), patch.object(
                self.workspace, 'start', return_value=True) as start, patch.object(self.workspace, 'foreground') as foreground:
            self.assertEqual(runner.main([]), 0)
            foreground.assert_called_once()
            self.assertEqual(runner.main(['--background']), 0)
            self.assertEqual(start.call_count, 2)
            foreground.assert_called_once()

    # 验证测试命令使用项目 venv 并原样传递后续测试参数。
    def test_test_command_uses_venv_and_preserves_arguments(self):
        self.workspace.python.parent.mkdir(parents=True)
        self.workspace.python.touch()
        with patch.object(runner, 'Workspace', return_value=self.workspace), patch.object(
                self.workspace, 'ensure_stopped'), patch.object(self.workspace, 'run') as execute:
            self.assertEqual(runner.main(['test', '--', 'backend/tests/test_agent_harness.py', '-q']), 0)
        self.assertEqual(execute.call_args.args[0], [self.workspace.python, '-m', 'pytest', 'backend/tests/test_agent_harness.py', '-q'])

    # 验证子命令输出正常转发到终端而非被吞掉。
    def test_child_output_is_visible(self):
        result = self.workspace.run([sys.executable, '-c', 'print("child output")'])
        self.assertEqual(result.returncode, 0)
        self.assertIn('child output', self.silence.getvalue())

    # 验证子命令失败转换为非零退出码和明确错误。
    def test_child_failure_returns_error(self):
        with self.assertRaises(runner.CommandError):
            self.workspace.run([sys.executable, '-c', 'raise SystemExit(7)'], capture=True)

    # 验证从其他目录调用帮助仍能定位项目，不要求事先切换工作目录。
    def test_cli_help_from_another_directory(self):
        result = subprocess.run([sys.executable, str(runner.ROOT / 'run.py'), '--help'], cwd=self.directory.name,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0)
        self.assertIn('status', result.stdout)


if __name__ == '__main__':
    unittest.main()
