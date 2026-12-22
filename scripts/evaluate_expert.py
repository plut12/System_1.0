"""从命令行以认证身份运行专家评测，并用退出码表示通过、失败或待定结果。

退出码 0 表示通过，1 表示失败，2 表示尚无定论。
"""
import argparse
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.request


# 解析评测参数，提交并跟踪评测运行，用退出码区分通过、失败和待定。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:18000/api/v1')
    parser.add_argument('--token-env', default='HAIGONG_EVAL_TOKEN', help='Environment variable containing an access token')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--run-id')
    source.add_argument('--config', type=Path, help='JSON request for POST /evaluations/runs')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--wait-seconds', type=int, default=1800)
    args = parser.parse_args()
    token = os.environ.get(args.token_env)
    if not token:
        parser.error('Set the access-token environment variable before running')
    if not 0 <= args.wait_seconds <= 7200:
        parser.error('--wait-seconds must be between 0 and 7200')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # 向给定 API 路径发送带认证的 JSON 请求，设置超时并解析响应。
    def request(path, body=None):
        req = urllib.request.Request(args.base_url.rstrip('/') + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        with opener.open(req, timeout=15) as response:
            return json.load(response)

    try:
        ident = args.run_id
        if args.config:
            body = json.loads(args.config.read_text(encoding='utf-8-sig'))
            ident = request('/evaluations/runs', body)['id']
        deadline = time.monotonic() + args.wait_seconds
        while True:
            run = request('/evaluations/runs/' + ident)
            if run['status'] in ('completed', 'failed', 'cancelled') or time.monotonic() >= deadline:
                break
            time.sleep(min(5, max(0, deadline - time.monotonic())))
        report = request('/evaluations/runs/' + ident + '/report')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'run_id': ident, 'status': run['status'], 'verdict': run['verdict']}, ensure_ascii=False))
        return 0 if run['verdict'] == 'pass' else 1 if run['verdict'] == 'fail' else 2
    except (OSError, ValueError, KeyError, urllib.error.URLError) as error:
        print('Evaluation request or report failed:', type(error).__name__)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
