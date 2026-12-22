"""只读检查 WorkBuddy 专家选择弹窗；仅导出静态符号、包版本和哈希。"""
import argparse
import hashlib
import json
from pathlib import Path
import struct

from inspect_workbuddy import entries

TARGETS = {
    'wb-input-add-': ['input.wbAdd.experts.summonMore', 'handleSummonMore', 'onSummonMore'],
    'expert-picker-': ['ExpertPicker', 'createPortal', 'ec-picker-overlay', 'ec-picker-panel', 'selectedIds',
                       'useExpertPickerMarketExperts', 'filterLocalExpertsForPicker', 'i===`single`',
                       'picker.confirm', 'picker.cancel'],
    'builtin-expert-picker-': ['BuiltinExpertPicker', 'selectedIds', 'onSelect', 'onClose', 'hideTeamTab'],
}


# 正确处理 ASAR 数据偏移及 unpacked 文件，完全不接触 WorkBuddy 用户目录。
def inspect(resources):
    result = {'scope': 'packaged_static_expert_picker_code_only', 'package': {}, 'evidence': [],
              'limitations': ['Static code does not prove every runtime branch or cloud database design.',
                              'No conversations, credentials, user databases or remote services were accessed.']}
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
                result['evidence'].append({'file': path, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
                                           'symbols': {marker: source.count(marker) for marker in markers if marker in source}})
    return result


# 写入可复核证据摘要，不导出商业源代码或修改安装文件。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('artifacts/workbuddy-research/expert-picker-audit.json'))
    args = parser.parse_args()
    result = inspect(args.resources)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"WorkBuddy {result['package'].get('version')}: {len(result['evidence'])} picker modules audited; no user data accessed.")


if __name__ == '__main__':
    main()
