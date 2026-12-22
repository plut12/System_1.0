"""检查测试依赖，依次运行后端测试、前端测试与构建、启动器测试，并保存各项结果。

验证流程不启动后台执行器或调用真实模型。
"""
import argparse
from pathlib import Path
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


# 先核对测试所需服务，再执行后端、前端、构建及启动器检查，分别保存日志和退出状态。
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', action='store_true', help='Require API+Vite already running; use isolated browser fixture')
    args = parser.parse_args()
    python = ROOT / 'backend' / 'venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    npm = shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
    if not python.exists() or not npm:
        parser.error('Prepare backend/venv and npm first')
    output = ROOT / 'artifacts' / 'verification'
    output.mkdir(parents=True, exist_ok=True)
    commands = [('backend', [str(python), '-m', 'pytest', '-q', '--durations=15', f'--junitxml={output / "backend.xml"}'], ROOT / 'backend'),
                ('frontend-tests', [npm, 'test'], ROOT / 'frontend'),
                ('frontend-build', [npm, 'run', 'build'], ROOT / 'frontend'),
                ('launcher', [sys.executable, '-m', 'unittest', 'discover', '-s', 'scripts/tests', '-q'], ROOT)]
    if args.browser:
        commands.append(('browser', [str(python), '-m', 'tests.browser_smoke'], ROOT / 'backend'))
    failed = False
    environment = {**os.environ, 'PYTHONIOENCODING': 'utf-8', 'LIVE_QWEN_CONTEXT': '0', 'PLANNING_LIVE_RESEARCH': '0'}
    with (output / 'prerequisites.log').open('w', encoding='utf-8') as log:
        try:
            prerequisites = subprocess.run([str(python), str(ROOT / 'scripts/check_test_dependencies.py')],
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=environment, timeout=20).returncode == 0
        except subprocess.TimeoutExpired:
            prerequisites = False
    if not prerequisites:
        print(f'Integration prerequisites: FAIL ({output / "prerequisites.log"}); backend/browser checks skipped', flush=True)
        failed = True
    for name, command, cwd in commands:
        if name in {'backend', 'browser'} and not prerequisites:
            continue
        with (output / f'{name}.log').open('w', encoding='utf-8') as log:
            result = subprocess.run(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                    env=environment)
        print(f'{name}: {"PASS" if result.returncode == 0 else "FAIL"} ({output / (name + ".log")})', flush=True)
        failed |= result.returncode != 0
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
