"""定位 WorkBuddy 包中的侧栏活动代码，记录文件哈希和相关代码范围供比对。"""
import hashlib
import os
import json
import re
import struct
from pathlib import Path

from inspect_workbuddy import entries


# 从静态包中定位与侧栏活动有关的实现，输出有限代码范围和哈希供复核。
def inspect():
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    target = local / 'Programs' / 'WorkBuddy' / 'resources' / 'app.asar'
    out = Path(__file__).resolve().parents[1] / 'artifacts/conversation-activity/workbuddy'
    out.mkdir(parents=True, exist_ok=True)
    markers = ['unread', 'hasUnread', 'markSessionRead', 'isSessionRunning', 'runningSession', 'lastRead', 'markAsRead']
    inventory = []
    with target.open('rb') as archive:
        _, header_size, _, size = struct.unpack('<4I', archive.read(16))
        files = dict(entries(json.loads(archive.read(size))))
        for path, metadata in files.items():
            if not path.startswith('renderer/assets/') or not path.endswith('.js') or metadata.get('unpacked'):
                continue
            archive.seek(8 + header_size + int(metadata['offset']))
            raw = archive.read(metadata['size'])
            source = raw.decode('utf-8')
            counts = {marker: len(re.findall(marker, source, re.IGNORECASE)) for marker in markers}
            if not any(counts.values()):
                continue
            inventory.append({'path': path, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(), 'counts': counts})
            # 只检查随包发布的静态资源，不读取用户会话内容。
            (out / Path(path).name).write_bytes(raw)
    (out / 'inventory.json').write_text(json.dumps(inventory, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(inventory, ensure_ascii=True))


if __name__ == '__main__':
    inspect()
