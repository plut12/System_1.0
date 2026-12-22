"""顺序执行浏览器验收，保存逐项日志及机器可读结果。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODULES = [
    'browser_smoke',
    'browser_rag',
    'browser_file_races',
    'browser_account_settings', 'browser_management_navigation', 'browser_model_library',
    'browser_conversation_composer', 'browser_chat_streaming', 'browser_chat_layout',
    'browser_chat_positions', 'browser_chat_skills', 'browser_prompt_enhancement',
    'browser_message_feedback', 'browser_memory', 'browser_manuscript_agent',
    'browser_agent_conversation', 'browser_agent_harness', 'browser_definition_management',
    'browser_capability_catalog', 'browser_expert_picker', 'browser_document_preview',
    'browser_autonomous_tasks',
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('modules', nargs='*', help='不含 tests. 前缀的浏览器模块')
    parser.add_argument('--timeout', type=int, default=240)
    args = parser.parse_args()
    modules = args.modules or DEFAULT_MODULES
    output = ROOT / 'artifacts' / 'system-evaluation'
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / 'browser-suite.json'
    results = json.loads(report_path.read_text(encoding='utf-8')) if report_path.exists() else []
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    # 启动进程是异步操作，先等两个 HTTP 服务就绪再进入真实浏览器断言。
    deadline = time.monotonic() + 30
    for url in ['http://127.0.0.1:18000/health/ready', 'http://127.0.0.1:15173']:
        while True:
            try:
                with opener.open(url, timeout=2) as response:
                    if response.status == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            if time.monotonic() >= deadline:
                print(f'服务未就绪：{url}', flush=True)
                return 1
            time.sleep(.25)
    for module in modules:
        if module not in DEFAULT_MODULES:
            parser.error(f'不支持的模块：{module}')
        started = time.monotonic()
        print(f'RUN {module}', flush=True)
        with (output / f'{module}.log').open('w', encoding='utf-8') as log:
            try:
                result = subprocess.run([sys.executable, '-u', '-m', f'tests.{module}'],
                    cwd=ROOT / 'backend', env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                    stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
                status = 'passed' if result.returncode == 0 else 'failed'
            except subprocess.TimeoutExpired:
                status = 'timeout'
        record = {'module': module, 'status': status, 'seconds': round(time.monotonic() - started, 2)}
        results = [item for item in results if item['module'] != module] + [record]
        report_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'{status.upper()} {module} ({record["seconds"]}s)', flush=True)
    return int(any(item['status'] != 'passed' for item in results))


if __name__ == '__main__':
    sys.exit(main())
