# 提供工作台的命令行入口，用于安装、迁移、启停服务、查看日志和执行诊断。
"""海工工作台终端入口；仅使用 Python 标准库，无需预先激活 venv。"""
from __future__ import annotations

import argparse
import codecs
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
SERVICES = ('api', 'web', 'memory-worker', 'agent-worker', 'rag-worker', 'evaluation-worker')
URLS = {'api': 'http://127.0.0.1:18000/health/ready', 'web': 'http://127.0.0.1:15173'}


class CommandError(Exception):
    pass


# 同时检查工作目录和服务命令特征，禁止仅凭 PID 判断进程归属。
def command_owned(name, command, root):
    """核对工作区和服务标识来确认进程归属，避免仅凭 PID 判断。"""
    command = command.casefold().replace('/', '\\')
    root = str(root).casefold().replace('/', '\\')
    if name == 'web':
        return root + '\\frontend\\node_modules\\vite\\bin\\vite.js' in command and '--port 15173' in command
    marker = {'api': '-m uvicorn app.main:app', 'memory-worker': '-m app.workers.memory_worker',
              'agent-worker': '-m app.workers.agent_worker', 'rag-worker': '-m app.workers.rag_worker',
              'evaluation-worker': '-m app.workers.evaluation_worker'}.get(name)
    return bool(marker and root + '\\backend\\venv\\scripts\\python.exe' in command
                and marker in command and (name != 'api' or '--port 18000' in command))


# 有界探测本项目本地端口；发现监听只报告占用，不主动停止未知服务。
def port_open(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.5):
            return True
    except OSError:
        return False


# 禁用环境代理检测本地 HTTP 状态，网络不可达时返回未知而非就绪。
def http_status(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=3) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (OSError, urllib.error.URLError):
        return None


# 从文件尾部有界读取 UTF-8 日志，避免为查看末尾几行载入整个日志。
def tail(path, lines):
    if not path.exists():
        return ''
    with path.open('rb') as file:
        position = file.seek(0, os.SEEK_END)
        content = b''
        while position and content.count(b'\n') <= lines and len(content) < 4 * 1024 * 1024:
            count = min(position, 16384)
            position -= count
            file.seek(position)
            content = file.read(count) + content
    return '\n'.join(content.decode('utf-8', errors='replace').splitlines()[-lines:])


class Workspace:
    # 解析项目绝对路径及 venv、前端和进程记录位置，不立即启动任何服务。
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.backend, self.frontend = self.root / 'backend', self.root / 'frontend'
        self.artifacts = self.root / 'artifacts'
        self.python = self.backend / 'venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        self.vite = self.frontend / 'node_modules/vite/bin/vite.js'
        self.records = self.artifacts / 'dev-processes.json'

    # 只读核对固定的 Docker WSL 数据位置，拒绝误用新磁盘而不修改 Desktop 设置。
    def check_docker_storage(self):
        """检查预先指定的 WSL 虚拟磁盘位置，不改写 Docker Desktop 设置。"""
        if os.name != 'nt':
            return None
        key = 'DOCKER_EXPECTED_WSL_DATA_ROOT'
        expected = os.environ.get(key)
        env_file = self.root / '.env'
        if not expected and env_file.is_file():
            for line in env_file.read_text(encoding='utf-8-sig').splitlines():
                name, separator, value = line.partition('=')
                if separator and name.strip() == key:
                    expected = value.strip().strip('\"\'')
                    break
        if not expected:
            return None
        expected = Path(expected).resolve()
        settings_file = Path(os.environ.get('APPDATA', '')) / 'Docker/settings-store.json'
        try:
            settings = json.loads(settings_file.read_text(encoding='utf-8-sig'))
            current = settings.get('CustomWslDistroDir') or settings.get('customWslDistroDir')
            if not current:
                current = str(Path(os.environ['LOCALAPPDATA']) / 'Docker/wsl')
        except (OSError, ValueError, KeyError, AttributeError):
            raise CommandError('无法核对 Docker Desktop 数据目录，已停止操作。请先检查 Desktop 设置。') from None
        if Path(current).resolve() != expected:
            raise CommandError(f'Docker 数据目录不匹配：当前 {current}；预期 {expected}。已停止操作，请先恢复原数据位置。')
        if not (expected / 'disk/docker_data.vhdx').is_file():
            raise CommandError(f'预期目录未找到原数据盘：{expected}。已停止操作，不会初始化新卷。')
        return expected

    # 在指定工作目录运行子命令并转发输出，失败时保留退出码供上层回滚。
    def run(self, args, *, cwd=None, capture=False, timeout=None, check=True):
        env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        env['PYTHONPATH'] = str(self.backend) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        try:
            command = [str(arg) for arg in args]
            options = dict(cwd=cwd or self.root, env=env, text=True, encoding='utf-8', errors='replace',
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            if capture:
                result = subprocess.run(command, **options, capture_output=True, timeout=timeout)
            else:
                # PowerShell 后台子进程可能继承辅助进程的句柄。使用普通文件，
                # 即可监测辅助进程 PID，无需等待管道抵达文件尾。
                self.artifacts.mkdir(exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self.artifacts, prefix='command-', suffix='.log', delete=False) as log:
                    log_path = Path(log.name)
                    try:
                        with subprocess.Popen(command, **options, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT) as process, log_path.open('rb') as reader:
                            decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                            deadline = time.monotonic() + timeout if timeout is not None else None
                            try:
                                while True:
                                    output = reader.read(1024 * 1024)
                                    if output:
                                        print(decoder.decode(output), end='', flush=True)
                                    elif process.poll() is not None:
                                        print(decoder.decode(b'', final=True), end='', flush=True)
                                        break
                                    if deadline is not None and time.monotonic() >= deadline:
                                        raise subprocess.TimeoutExpired(command, timeout)
                                    time.sleep(.1)
                            except BaseException:
                                process.terminate()
                                try:
                                    process.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    process.kill()
                                    process.wait()
                                raise
                            result = subprocess.CompletedProcess(command, process.returncode)
                    finally:
                        log.close()
                        try:
                            log_path.unlink()
                        except OSError:
                            pass  # 后台子进程继承的句柄可能比辅助进程存活更久。
        except FileNotFoundError:
            raise CommandError(f'找不到 {args[0]}，请运行 python run.py doctor 检查环境。') from None
        except subprocess.TimeoutExpired:
            raise CommandError(f'命令执行超时：{Path(str(args[0])).name}') from None
        if check and result.returncode:
            raise CommandError(f'命令执行失败（退出码 {result.returncode}）：{Path(str(args[0])).name}。请查看终端输出或日志。')
        return result

    # 通过统一 PowerShell 参数调用受控脚本，保持错误和编码处理一致。
    @staticmethod
    def powershell():
        if os.name != 'nt':
            raise CommandError('当前启停脚本适用于 Windows；其他系统请参考 README 的分步启动说明。')
        path = shutil.which('powershell.exe')
        if not path:
            raise CommandError('找不到 Windows PowerShell。')
        return path

    # 以项目路径解析 PowerShell 脚本，避免当前终端目录影响启动或停止。
    def script(self, name, *args):
        return self.run([self.powershell(), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                         '-File', self.root / 'scripts' / name, *args])

    # 在前端目录执行 npm 子命令，处理 Windows 可执行文件定位。
    def npm(self, *args):
        node, npm = shutil.which('node'), shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
        if not node or not npm:
            raise CommandError('请安装 Node.js 22 或以上（包含 npm），并重新打开终端。')
        # 直接启动可执行文件，避开 .cmd 引号解析和 PowerShell 执行策略差异。
        cli = Path(npm).parent / 'node_modules/npm/bin/npm-cli.js' if os.name == 'nt' else Path(npm).resolve()
        if not cli.is_file():
            raise CommandError('未找到 npm-cli.js，请检查 npm 安装。')
        return [node, str(cli), *args]

    # 读取并校验本项目进程记录，损坏或重复 PID 不进入停止流程。
    def read_records(self):
        if not self.records.exists():
            return []
        try:
            rows = json.loads(self.records.read_text(encoding='utf-8-sig'))
            if not isinstance(rows, list) or len(rows) > len(SERVICES) or len({row['name'] for row in rows}) != len(rows):
                raise ValueError
            if any(row['name'] not in SERVICES or type(row['pid']) is not int or row['pid'] <= 0 for row in rows):
                raise ValueError
            return rows
        except (ValueError, TypeError, KeyError):
            raise CommandError('进程记录格式异常，请核实 artifacts/dev-processes.json；不会操作未知进程。') from None

    # 结合记录与实际命令行判定服务状态，PID 被其他进程复用时不得认领。
    def process_states(self):
        rows, processes = self.read_records(), {}
        if rows:
            ids = ','.join(str(row['pid']) for row in rows)  # 只有已校验的整数可进入此查询。
            code = ('[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); '
                f'$ids = @({ids}); @(foreach ($targetId in $ids) {{ '
                'Get-CimInstance Win32_Process -Filter ("ProcessId = " + $targetId) -ErrorAction Stop '
                '| Select-Object ProcessId,CommandLine }) | ConvertTo-Json -Compress')
            result = self.run([self.powershell(), '-NoProfile', '-NonInteractive', '-Command', code], capture=True, timeout=15)
            if result.stdout.strip():
                data = json.loads(result.stdout)
                processes = {item['ProcessId']: item for item in (data if isinstance(data, list) else [data])}
        states = []
        for name in SERVICES:
            row = next((row for row in rows if row['name'] == name), None)
            process = processes.get(row['pid']) if row else None
            state = 'running' if process and command_owned(name, process.get('CommandLine') or '', self.root) else 'unverified' if process else 'stopped'
            states.append({'name': name, 'pid': row['pid'] if row else None, 'state': state})
        return states

    # 检查三类 Worker 的健康心跳，进程存在不能替代工作循环已就绪。
    def heartbeats(self):
        if not self.python.is_file() or not (self.root / '.env').is_file():
            return {}
        code = ('import json; from app.integrations.cache import cache; '
            'print(json.dumps({name:bool(cache.get("hg:v1:"+name+":heartbeat")) '
            'for name in ("memory-worker","agent-worker","rag-worker","evaluation-worker")}))')
        try:
            result = self.run([self.python, '-c', code], capture=True, timeout=8, check=False)
            return json.loads(result.stdout) if result.returncode == 0 else {}
        except (ValueError, CommandError):
            return {}

    # 汇总进程、HTTP 和 Worker 信号，只有必要条件都满足才报告就绪。
    def status(self, *, as_json=False):
        processes = self.process_states()
        endpoints, beats = {name: http_status(url) for name, url in URLS.items()}, self.heartbeats()
        ready = all(row['state'] == 'running' for row in processes) and all(code == 200 for code in endpoints.values()) and all(beats.get(name) for name in ('memory-worker', 'agent-worker', 'rag-worker', 'evaluation-worker'))
        value = {'ready': ready, 'processes': processes, 'http': endpoints, 'worker_heartbeats': beats}
        if as_json:
            print(json.dumps(value, ensure_ascii=False, indent=2))
        else:
            print('服务状态：' + ('已就绪' if ready else '未全部就绪'))
            labels = {'running': '运行中', 'stopped': '已停止', 'unverified': 'PID 归属不匹配（不会操作）'}
            for row in processes:
                print(f"  {row['name']:<15} PID {str(row['pid'] or '-'):>7}  {labels[row['state']]}")
            print(f"  HTTP API: {endpoints['api'] or '不可达'}；前端: {endpoints['web'] or '不可达'}")
            print('  Worker 心跳：' + '；'.join(f"{name}={'正常' if beats.get(name) else '不可用'}" for name in ('memory-worker', 'agent-worker', 'rag-worker', 'evaluation-worker')))
        return value

    # 以项目操作锁排斥并发启停与初始化，退出上下文时释放锁。
    @contextmanager
    def lock(self):
        self.artifacts.mkdir(exist_ok=True)
        with (self.artifacts / 'run.lock').open('a+b') as file:
            if file.seek(0, os.SEEK_END) == 0:
                file.write(b'0')
                file.flush()
            file.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise CommandError('另一个启停或安装命令正在执行，请稍后再试。') from None
            try:
                yield
            finally:
                file.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(file.fileno(), fcntl.LOCK_UN)

    # 执行安装或迁移前确认应用已停止，避免旧 Worker 与维护操作并行。
    def ensure_stopped(self):
        if any(row['state'] == 'running' for row in self.process_states()):
            raise CommandError('请先执行 python run.py stop；测试和安装需暂停应用，Docker 数据服务会保留。')

    # 在已确认的基础设施上准备依赖、执行迁移和幂等初始化，复用已有配置。
    def setup(self):
        if sys.version_info < (3, 12):
            raise CommandError('需要 Python 3.12 或以上。')
        self.npm('--version')
        if not self.python.is_file():
            self.run([sys.executable, '-m', 'venv', self.backend / 'venv'])
        self.run([self.python, '-m', 'pip', 'install', '-r', self.backend / 'requirements-dev.txt'])
        self.run(self.npm('ci', '--no-audit', '--no-fund'), cwd=self.frontend)
        self.run([sys.executable, self.root / 'scripts/init_env.py'])

    # 仅停止归属已确认的本项目应用进程，保留 Docker 容器和持久数据。
    def stop(self, *, infrastructure=False):
        self.read_records()
        self.script('stop-dev.ps1')
        if infrastructure:
            self.run(['docker', 'compose', 'stop'])

    # 验证运行条件后启动服务，失败时回收本轮已启动进程，避免遗留半启动状态。
    def start(self, *, skip_install=False, install=False):
        if sys.version_info < (3, 12):
            raise CommandError('需要 Python 3.12 或以上。')
        data_root = self.check_docker_storage()
        if data_root:
            print('Docker 数据目录已核对：' + str(data_root), flush=True)
        states = self.process_states()
        running = [row for row in states if row['state'] == 'running']
        if len(running) == len(SERVICES):
            if not self.status()['ready']:
                raise CommandError('进程已存在但未就绪，请查看 logs 或执行 restart。')
            print('应用已运行，没有重复创建进程。')
            return False
        if running:
            raise CommandError('部分应用进程仍在运行，请执行 python run.py restart。')
        if any(port_open(port) for port in (18000, 15173)):
            raise CommandError('18000 或 15173 被其他进程占用；请先核实，脚本不会结束未知进程。')
        self.npm('--version')
        docker = self.run(['docker', 'info', '--format', '{{.ServerVersion}}'], capture=True, timeout=15, check=False)
        if docker.returncode:
            raise CommandError('Docker 引擎未运行，请先启动 Docker Desktop。')
        prepared = self.python.is_file() and self.vite.is_file()
        if skip_install and not prepared:
            raise CommandError('依赖未准备好，请运行 python run.py setup，或移除 --skip-install。')
        # 复用已有 venv 和前端依赖时，仍可首次安装飞书 CLI。显式跳过安装只做离线校验。
        params = []
        if skip_install:
            params.append('-SkipInstall')
        elif prepared and not install:
            params.append('-SkipAppInstall')
        try:
            self.script('start-dev.ps1', *params, '-PythonExe', sys.executable)
            if not self.status()['ready']:
                raise CommandError('服务未全部就绪，请查看 python run.py logs。')
        except (CommandError, KeyboardInterrupt):
            self.stop()
            raise
        return True

    # 以前台监控方式保持开发服务，收到退出信号时停止本轮应用。
    def foreground(self):
        print('\n前台监控中；Ctrl+C 停止应用，保留 Docker 与数据。', flush=True)
        print('可另开终端执行 python run.py logs --follow 查看日志。', flush=True)
        try:
            while True:
                time.sleep(4)
                if not self.records.exists():
                    return
                if any(row['state'] != 'running' for row in self.process_states()):
                    raise CommandError('应用进程已退出，请查看 python run.py logs。')
        except KeyboardInterrupt:
            print('\n正在停止应用…', flush=True)
            self.stop()
        except CommandError:
            self.stop()
            raise

    # 展示或跟随指定服务日志；退出日志跟随不会停止后台应用。
    def logs(self, service, lines, follow):
        paths = [self.artifacts / f'{name}.{stream}.log' for name in (SERVICES if service == 'all' else [service]) for stream in ('stdout', 'stderr')]
        positions = {}
        for path in paths:
            print(f'\n[{path.name}]\n' + (tail(path, lines) or '暂无日志。'))
            positions[path] = path.stat().st_size if path.exists() else 0
        if follow:
            print('\n持续读取；Ctrl+C 结束查看（不会停止服务）。', flush=True)
            try:
                while True:
                    time.sleep(.5)
                    for path in paths:
                        if not path.exists():
                            continue
                        size = path.stat().st_size
                        if size < positions[path]:
                            positions[path] = 0
                        if size > positions[path]:
                            with path.open('rb') as file:
                                file.seek(positions[path]); value = file.read(1024 * 1024); positions[path] = file.tell()
                            print(f'[{path.name}]\n' + value.decode('utf-8', errors='replace'), end='', flush=True)
            except KeyboardInterrupt:
                return

    # 按顺序汇总环境、端口和依赖诊断，避免把单项健康误认为系统可用。
    def doctor(self):
        checks = []
        # 记录一项诊断的名称、状态和说明，供最终汇总与退出码判断。
        def record(label, ok, info):
            checks.append(ok); print(f"[{'正常' if ok else '缺失'}] {label}: {info}")
        record('Python', sys.version_info >= (3, 12), sys.version.split()[0])
        try:
            data_root = self.check_docker_storage()
            if data_root:
                record('Docker 数据位置', True, str(data_root))
        except CommandError as error:
            record('Docker 数据位置', False, str(error))
        for name, args in [('Node.js', ['node', '--version']), ('Docker Compose', ['docker', 'compose', 'version', '--short']), ('Docker 引擎', ['docker', 'info', '--format', '{{.ServerVersion}}'])]:
            try:
                result = self.run(args, capture=True, timeout=15, check=False)
                ok = result.returncode == 0
                if ok and name == 'Node.js':
                    ok = int(result.stdout.strip().lstrip('v').split('.')[0]) >= 22
                record(name, ok, result.stdout.strip() if ok else '请检查安装或 Docker Desktop 状态')
            except (CommandError, ValueError):
                record(name, False, '请检查安装或 Docker Desktop 状态')
        record('后端 venv', self.python.is_file(), str(self.python))
        record('前端依赖', self.vite.is_file(), str(self.vite.parent))
        record('本地配置', (self.root / '.env').is_file(), '.env 已存在' if (self.root / '.env').is_file() else '首次启动将自动生成')
        print('日志目录：' + str(self.artifacts))
        return all(checks)


# 定义终端子命令及参数，未指定动作时沿用默认前台启动语义。
def parser():
    cli = argparse.ArgumentParser(description='海工工作台终端入口；直接 python run.py 即启动。')
    sub = cli.add_subparsers(dest='command')
    for name in ('start', 'restart'):
        item = sub.add_parser(name, help='启动并前台监控' if name == 'start' else '重启应用')
        group = item.add_mutually_exclusive_group()
        group.add_argument('--skip-install', action='store_true', help='明确跳过依赖安装')
        group.add_argument('--install', action='store_true', help='强制更新前后端依赖')
        item.add_argument('--background', action='store_true', help='后台运行并退出入口命令')
    item = sub.add_parser('stop', help='停止应用，保留数据服务')
    item.add_argument('--infra', action='store_true', help='同时停止 Compose 容器，保留数据卷')
    item = sub.add_parser('status', help='进程、HTTP 就绪及 Worker 心跳')
    item.add_argument('--json', action='store_true')
    item = sub.add_parser('logs', help='查看应用日志')
    item.add_argument('service', nargs='?', choices=('all', *SERVICES), default='all')
    item.add_argument('--lines', type=int, default=60, choices=range(1, 2001), metavar='1..2000')
    item.add_argument('--follow', '-f', action='store_true')
    sub.add_parser('doctor', help='只读环境检查')
    sub.add_parser('storage-check', help='核对已配置的 Docker WSL 数据位置，不修改设置')
    sub.add_parser('setup', help='安装/更新依赖，生成缺失配置')
    sub.add_parser('migrate', help='数据库迁移与幂等初始化')
    sub.add_parser('build', help='前端类型检查与生产构建')
    item = sub.add_parser('test', help='后端测试（先 stop，保留 Docker）')
    item.add_argument('pytest_args', nargs=argparse.REMAINDER, help='在 -- 后追加 pytest 参数')
    item = sub.add_parser('infra', help='管理本项目 Docker 服务')
    item.add_argument('action', choices=('up', 'stop', 'status'))
    return cli


# 解析参数、定位工作区并分派命令，将可预期维护失败转换为清晰退出码。
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ('--background', '--skip-install', '--install'):
        argv.insert(0, 'start')
    args, workspace = parser().parse_args(argv), Workspace()
    try:
        if args.command in ('start', 'restart'):
            with workspace.lock():
                if args.command == 'restart':
                    workspace.stop()
                started = workspace.start(skip_install=args.skip_install, install=args.install)
            if started and not args.background:
                workspace.foreground()
        elif args.command == 'stop':
            with workspace.lock():
                workspace.stop(infrastructure=args.infra)
        elif args.command == 'status':
            return 0 if workspace.status(as_json=args.json)['ready'] else 1
        elif args.command == 'doctor':
            return 0 if workspace.doctor() else 1
        elif args.command == 'storage-check':
            data_root = workspace.check_docker_storage()
            print('Docker 数据目录已核对：' + str(data_root) if data_root else '未配置 DOCKER_EXPECTED_WSL_DATA_ROOT。')
        elif args.command == 'logs':
            workspace.logs(args.service, args.lines, args.follow)
        elif args.command in ('setup', 'migrate', 'test'):
            with workspace.lock():
                workspace.ensure_stopped()
                if args.command == 'setup':
                    workspace.setup()
                else:
                    workspace.check_docker_storage()
                    if not workspace.python.is_file():
                        raise CommandError('请先运行 python run.py setup。')
                    if args.command == 'migrate':
                        workspace.run([sys.executable, workspace.root / 'scripts/init_env.py'])
                        workspace.run([workspace.python, '-m', 'alembic', 'upgrade', 'head'], cwd=workspace.backend)
                        workspace.run([workspace.python, '-m', 'app.bootstrap'], cwd=workspace.backend)
                    else:
                        parameters = args.pytest_args
                        if parameters and parameters[0] == '--':
                            parameters = parameters[1:]
                        workspace.run([workspace.python, '-m', 'pytest', *(parameters or ['backend/tests', '-q'])])
        elif args.command == 'build':
            if not workspace.vite.is_file():
                raise CommandError('请先运行 python run.py setup。')
            workspace.run(workspace.npm('run', 'build'), cwd=workspace.frontend)
        elif args.command == 'infra':
            with workspace.lock():
                if args.action == 'up':
                    workspace.check_docker_storage()
                    workspace.run([sys.executable, workspace.root / 'scripts/init_env.py'])
                    workspace.run(['docker', 'compose', 'up', '-d', '--wait', '--wait-timeout', '180'])
                elif args.action == 'stop':
                    workspace.ensure_stopped()
                    workspace.run(['docker', 'compose', 'stop'])
                else:
                    workspace.run(['docker', 'compose', 'ps'])
        return 0
    except CommandError as error:
        print('错误：' + str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\n操作已取消。', file=sys.stderr)
        return 130


if __name__ == '__main__':
    for output in (sys.stdout, sys.stderr):
        if hasattr(output, 'reconfigure'):
            output.reconfigure(encoding='utf-8', errors='replace')
    raise SystemExit(main())
