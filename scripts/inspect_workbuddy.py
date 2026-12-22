"""只读检查 WorkBuddy 的安装与文件结构，汇总结构信息供项目集成核对。

只导出结构、包元数据、静态 IPC 通道和模式检查。ASAR 外置条目从 app.asar.unpacked 读取。
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import struct


# 递归枚举 ASAR 中的真实文件，跳过链接项并保留归档相对路径。
def entries(directory, prefix=''):
    for name, metadata in directory.get('files', {}).items():
        path = prefix + name
        if 'files' in metadata:
            yield from entries(metadata, path + '/')
        elif 'link' not in metadata:
            yield path, metadata


# 只读检查 SQLite schema 和安装包静态代码，不读取业务会话、令牌或模型凭据。
def inspect(resources, home):
    database = home / 'workbuddy.db'
    connection = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        schema = [{'name': name, 'sql': sql} for name, sql in connection.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")]
    finally:
        connection.close()
    with (resources / 'app.asar').open('rb') as archive:
        prefix = archive.read(16)
        _, header_size, _, json_size = struct.unpack('<4I', prefix)
        header = json.loads(archive.read(json_size))

        # 依据 unpacked 标志选择磁盘文件或正确 ASAR 数据偏移，避免把包头误当源码。
        def read(path, metadata):
            if metadata.get('unpacked'):
                return (resources / 'app.asar.unpacked' / path).read_text(encoding='utf-8')
            archive.seek(8 + header_size + int(metadata['offset']))
            return archive.read(metadata['size']).decode('utf-8')

        package, channels, components, modes = {}, [], [], {}
        for path, metadata in entries(header):
            if path == 'package.json':
                raw = json.loads(read(path, metadata))
                package = {key: raw.get(key) for key in ('name', 'version', 'main')}
            if path == 'main/netdrive-env-route.js':
                source = read(path, metadata)
                channels = sorted(set(re.findall(
                    r'[`"]((?:expert|skill|skillhub|builtin-market|connector):[A-Za-z0-9:_-]+)[`"]', source)))
            if path.startswith('renderer/assets/skills-market-') and path.endswith('.js'):
                source = read(path, metadata)
                components.append({'file': path, 'functions': sorted(set(re.findall(
                    r'function ([A-Z][A-Za-z0-9_$]+)\(', source)))})
            if path.startswith('renderer/assets/wb-input-add-') and path.endswith('.js'):
                source = read(path, metadata)
                modes['menu'] = {'file': path, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
                    'default_craft': bool(re.search(r'currentMode\?\?`craft`', source)),
                    'active_toggle_returns_craft': bool(re.search(r'===\w+\?`craft`:', source))}
            if path == 'main/tar.js':
                source = read(path, metadata)
                modes['runtime'] = {'file': path, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
                    'default_craft': 'mode:e.mode??`craft`' in source,
                    'ask_readonly_allowlist': 'ask:[`Read`,`WebFetch`,`WebSearch`,`Glob`,`Grep`]' in source,
                    'plan_sets_permission_plan': 'e.mode===`plan`?`plan`' in source,
                    'retains_permission_before_plan': 'permissionModeBeforePlan' in source,
                    'has_exit_plan_tool': '`EnterPlanMode`,`ExitPlanMode`' in source}
            if path.startswith('resources/plugins/workbuddy-builtin/interactionmode/') and path.endswith(('/current-mode.md', '/agent-loop.md')) and metadata['size']:
                source = read(path, metadata)
                modes.setdefault('fragments', []).append({'file': path,
                    'sha256': hashlib.sha256(source.encode()).hexdigest(), 'bytes': metadata['size']})
    return {'scope': 'schema_and_packaged_code_only_no_business_rows', 'package': package,
            'sqlite_tables': schema, 'ipc_channels': channels, 'skill_ui_components': components,
            'mode_evidence': modes,
            'limitations': ['Remote service database schema is not accessible from this audit.',
                            'Static code paths are not proof every runtime branch executed.']}


# 解析审计路径与输出参数，写入结构证据摘要，不修改 WorkBuddy 用户数据。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', type=Path, required=True, help='WorkBuddy resources directory containing app.asar')
    parser.add_argument('--home', type=Path, default=Path.home() / '.workbuddy')
    parser.add_argument('--output', type=Path, default=Path('artifacts/workbuddy-research/structure-audit.json'))
    args = parser.parse_args()
    result = inspect(args.resources, args.home)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"WorkBuddy {result['package']['version']}: {len(result['sqlite_tables'])} local tables; "
          f"{len(result['ipc_channels'])} IPC channels. Exported {args.output.name}.")


if __name__ == '__main__':
    main()
