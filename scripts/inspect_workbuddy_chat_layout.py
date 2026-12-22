"""只读核查 WorkBuddy 起始页、输入工具栏和产物标签；仅输出版本、符号及哈希。"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from inspect_workbuddy import entries

TARGETS = {
    'renderer/assets/home-CidW-kQk.js': ['HomeRoutePage', 'MainHomeSurface', 'useHomeInputDraft', 'wb-home-composer__input-slot'],
    'renderer/assets/src-DbE1_mgM.js': ['InputToolbarImpl', 'afterAddMenuSlot', 'modeSelector', 'InputFooter'],
    'renderer/assets/src-DRFw_ZFg.js': ['ArtifactTabsBar', 'ArtifactTabBody', 'activeTabId', 'onClose', 'onAddTab',
                                        'newTab', 'getSessionTabState', 'updateSessionTabState'],
}


def inspect(resources):
    """按 ASAR 偏移读取指定静态模块，不读取用户目录、数据库或凭据。"""
    result = {'scope': 'packaged_static_chat_layout_code_only', 'package': {}, 'evidence': [],
              'limitations': ['Symbols and bounded code inspection do not prove all runtime paths or cloud schema.',
                              'WorkBuddy newTab supports more types than this system conversation artifact picker.']}
    with (resources / 'app.asar').open('rb') as archive:
        _, header_size, _, json_size = struct.unpack('<4I', archive.read(16))
        files = dict(entries(json.loads(archive.read(json_size))))
        for path in ['package.json', *TARGETS]:
            metadata = files[path]
            if metadata.get('unpacked'):
                raw = (resources / 'app.asar.unpacked' / path).read_bytes()
            else:
                archive.seek(8 + header_size + int(metadata['offset']))
                raw = archive.read(metadata['size'])
            source = raw.decode('utf-8')
            if path == 'package.json':
                package = json.loads(source)
                result['package'] = {key: package.get(key) for key in ('name', 'version')}
            else:
                result['evidence'].append({'file': path, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
                                           'symbols': {marker: source.count(marker) for marker in TARGETS[path] if marker in source}})
    return result


def main():
    """生成可复核的证据摘要；不导出商业源码或修改 WorkBuddy 安装文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('artifacts/workbuddy-research/chat-layout-audit.json'))
    args = parser.parse_args()
    result = inspect(args.resources)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"WorkBuddy {result['package'].get('version')}: {len(result['evidence'])} layout modules audited.")


if __name__ == '__main__':
    main()
