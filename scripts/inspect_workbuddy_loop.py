"""只读汇总 WorkBuddy 自规划相关静态证据，不读取会话行、密钥或账号配置。"""
import argparse
import hashlib
import json
import struct
from pathlib import Path

from inspect_workbuddy import entries


# 按 ASAR 标志读取指定包文件；只导出摘要和标识出现次数，不复制商业源码。
def inspect(resources):
    with (resources / 'app.asar').open('rb') as archive:
        _, size, _, length = struct.unpack('<4I', archive.read(16))
        header = json.loads(archive.read(length))
        files = dict(entries(header))
        wanted = [name for name in files if name.startswith('resources/plugins/workbuddy-builtin/interactionmode/')
                  and name.endswith(('/agent-loop.md', '/task-management.md')) and files[name]['size']]
        wanted += [name for name in files if name in {'main/tar.js', 'package.json'} or name.startswith('renderer/assets/exit-plan-mode-floating-') and name.endswith('.js')]
        result = {'scope': 'static_packaged_code_only', 'files': [], 'limitations': ['Not a dynamic trace or a cloud database audit.']}
        for name in wanted:
            metadata = files[name]
            if metadata.get('unpacked'):
                raw = (resources / 'app.asar.unpacked' / name).read_bytes()
            else:
                archive.seek(8 + size + int(metadata['offset'])); raw = archive.read(metadata['size'])
            source = raw.decode('utf-8')
            if name == 'package.json':
                result['version'] = json.loads(source)['version']; continue
            markers = ['agent_loop', 'TaskCreate', 'TaskGet', 'TaskUpdate', 'TaskList', 'AskUserQuestion',
                       'EnterPlanMode', 'ExitPlanMode', 'respondToPermission', 'bypassPermissions',
                       'permissionModeBeforePlan', 'observation', 'subagent']
            result['files'].append({'file': name, 'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
                                    'marker_counts': {key: source.count(key) for key in markers if key in source}})
        return result


# 以指定安装路径运行只读核查，证据文件仅包含元数据。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('artifacts/workbuddy-research/loop-audit.json'))
    args = parser.parse_args()
    result = inspect(args.resources)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"WorkBuddy {result['version']}: {len(result['files'])} packaged files audited (metadata only).")


if __name__ == '__main__':
    main()
