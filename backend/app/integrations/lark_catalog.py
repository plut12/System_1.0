"""固定版本的飞书技能文档。目录只提供说明，不增加可执行命令或授权。"""

import hashlib
import io
import json
import zipfile
from functools import cache
from pathlib import Path

_ROOT = Path(__file__).resolve().with_name('lark_skills')
_MANIFEST_SHA256 = 'd26f84ab08605a9a066d1ec32600efcce7d3a72da1601e686422456946ab1c4d'
_LIMIT = 128 * 1024
_TEXT_ASSETS = ('.html', '.json', '.xml', '.js', '.jsx', '.py')


def revision() -> str:
    """清单固定上游版本、许可、展示信息、资源归档及各文件的 SHA-256。"""
    return _MANIFEST_SHA256


def _verified(name: str, expected: str, limit: int = _LIMIT) -> bytes:
    # 仅在精确匹配固定清单后拼路径。另拒绝目录联接、符号链接及非普通文件。
    path = _ROOT / name
    try:
        if path.resolve(strict=True) == path and path.is_file():
            with path.open('rb') as stream:
                data = stream.read(limit + 1)
            if len(data) <= limit and hashlib.sha256(data).hexdigest() == expected:
                return data
    except (OSError, RuntimeError):
        pass
    raise ValueError('飞书技能资源缺失或校验未通过')


@cache
def _index() -> dict:
    manifest = json.loads(_verified('manifest.json', _MANIFEST_SHA256))
    _verified('LICENSE', manifest['license_sha256'])
    return manifest


def skills() -> list[dict]:
    return [
        {'key': key, 'title': row['title'], 'description': row['description']}
        for key, row in _index()['skills'].items()
    ]


def _asset(name: str, expected: str) -> str:
    # 先核对归档再解析，只在内存里读取指定的纯文本成员，不落地或执行示例。
    raw = _verified('assets.zip', _index()['assets_sha256'], 2 * 1024 * 1024)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            member = archive.getinfo(name)
            if member.compress_type == zipfile.ZIP_STORED and 0 < member.file_size <= 1024 * 1024:
                data = archive.read(member)
                if hashlib.sha256(data).hexdigest() == expected:
                    return data.decode('utf-8')
    except (KeyError, OSError, UnicodeError, zipfile.BadZipFile):
        pass
    raise ValueError('飞书技能资源缺失或校验未通过')


def read(key: str, path: str = 'SKILL.md') -> str:
    """路径从当前技能目录开始。跨技能引用须重新指定技能名，不能用上级目录。"""
    if isinstance(key, str) and isinstance(path, str):
        skill = _index()['skills'].get(key)
        if skill and path in skill['files']:
            return _verified(f'{key}/{path}', skill['files'][path]).decode('utf-8')
        if skill and path.endswith(_TEXT_ASSETS) and path in skill.get('assets', {}):
            return _asset(f'{key}/{path}', skill['assets'][path])
    raise ValueError('未收录该飞书技能或文档')
