"""只读检查 WorkBuddy 打包的制品预览代码；输出哈希和符号，不导出源码或业务数据。"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from inspect_workbuddy import entries

TARGETS = {
    'contexts-': ['useArtifactsManager', 'handleArtifactUpdate', 'PresentFiles', 'selectedArtifactId', 'saveSessionPreviewPool'],
    'artifact-slot-panel-': ['isMarkdownArtifact', 'text/markdown', 'canonicalArtifactFilePath'],
    'markdown-editor-': ['readFile', 'subscribeFileChange', 'onRegisterMarkdownSource', 'MediaPreviewContext'],
    'src-': ['ArtifactTabsBar', 'activeTabId', 'onReorder', 'useCustomArtifactContent', 'loadedUri', 'DocumentPreviewKeepAlivePool'],
    'automation-run-group-': ['shouldAutoOpenRunGroupArtifact', 'resolveRunGroupArtifactLayout', 'fullscreen', 'panelWidth'],
}


# 使用真实 ASAR 偏移及 unpacked 标记读取静态资源，不访问 WorkBuddy 用户目录。
def inspect(resources):
    result = {'scope': 'packaged_static_preview_code_only', 'package': {}, 'evidence': [],
              'limitations': ['Static symbols are not proof of every runtime branch.',
                              'No cloud service, user database, conversation or credentials were accessed.']}
    with (resources / 'app.asar').open('rb') as archive:
        _, header_size, _, json_size = struct.unpack('<4I', archive.read(16))
        header = json.loads(archive.read(json_size))
        for path, metadata in entries(header):
            markers = next((values for prefix, values in TARGETS.items()
                            if path.startswith('renderer/assets/' + prefix) and path.endswith('.js')), None)
            if path != 'package.json' and not markers:
                continue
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
                matches = {marker: source.count(marker) for marker in markers if marker in source}
                if path.startswith('renderer/assets/src-') and not any(
                        key in matches for key in ('ArtifactTabsBar', 'useCustomArtifactContent', 'DocumentPreviewKeepAlivePool')):
                    continue
                if matches:
                    result['evidence'].append({'file': path, 'bytes': len(raw),
                                               'sha256': hashlib.sha256(raw).hexdigest(), 'symbols': matches})
    return result


# 保存可复核证据摘要；所有操作仅针对安装包和指定的审计输出目录。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('artifacts/workbuddy-research/preview-audit.json'))
    args = parser.parse_args()
    result = inspect(args.resources)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"Audited {len(result['evidence'])} preview modules; package {result['package'].get('version')}; no user data accessed.")


if __name__ == '__main__':
    main()
