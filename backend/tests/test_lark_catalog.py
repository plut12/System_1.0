"""验证随发行包提供的离线文档。测试不执行 CLI、脚本或网络访问。"""

import hashlib
import io
import json
import posixpath
import re
import stat
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from app.integrations import lark_catalog as catalog


def test_pinned_release_and_public_metadata():
    data = (catalog._ROOT / 'manifest.json').read_bytes()
    assert hashlib.sha256(data).hexdigest() == catalog.revision()
    manifest = json.loads(data)
    assert manifest['version'] == 'v1.0.98'
    assert manifest['commit'] == 'ac81f5056ab88f37d581d25916f3dab85abfca76'
    assert (catalog._ROOT / 'LICENSE').read_text(encoding='utf-8').startswith('MIT License')
    entries = catalog.skills()
    assert len(entries) == len(manifest['skills']) == 28
    for entry in entries:
        assert set(entry) == {'key', 'title', 'description'}
        assert entry['title'] and entry['description']
        key = entry['key']
        doc = catalog.read(key)
        assert doc.startswith(f'---\nname: {key}\n')
        if key in {'lark-vc', 'lark-vc-agent', 'lark-minutes', 'lark-note'}:
            assert '../lark-meeting/SKILL.md' in doc
    entries[0]['title'] = 'changed'
    assert catalog.skills()[0]['title'] != 'changed'


def test_every_markdown_file_and_relative_reference_is_available():
    paths = {p.relative_to(catalog._ROOT).as_posix() for p in catalog._ROOT.glob('lark-*/**/*') if p.is_file()}
    assert len(paths) == 514
    assert paths == {f'{key}/{path}' for key, entry in catalog._index()['skills'].items() for path in entry['files']}
    for name in paths:
        key, path = name.split('/', 1)
        text = catalog.read(key, path)
        assert text and '\x00' not in text
        # 引用按源文件位置解析。运行时只允许传入解析后的技能名和清单内相对路径。
        for link in re.findall(r'\[[^\]\n]*\]\(([^)\n]+)\)', text):
            target = urlsplit(link)
            if target.scheme or target.netloc or not target.path.endswith('.md'):
                continue
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(target.path)))
            assert resolved in paths, (name, resolved)


def test_all_companion_files_are_static_verified_archive_members():
    index = catalog._index()
    assets = {
        f'{key}/{path}': digest
        for key, item in index['skills'].items() for path, digest in item.get('assets', {}).items()
    }
    raw = (catalog._ROOT / 'assets.zip').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == index['assets_sha256']
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        assert len(assets) == len(archive.infolist()) == 37
        assert archive.namelist() == sorted(assets)
        for member in archive.infolist():
            assert member.compress_type == zipfile.ZIP_STORED
            assert member.external_attr >> 16 == stat.S_IFREG | 0o444
            assert not member.filename.startswith('/') and '..' not in member.filename.split('/')
            data = archive.read(member)
            assert hashlib.sha256(data).hexdigest() == assets[member.filename]
            key, path = member.filename.split('/', 1)
            if path.endswith('.png'):
                assert data.startswith(b'\x89PNG')
                with pytest.raises(ValueError, match='未收录'):
                    catalog.read(key, path)
            else:
                assert catalog.read(key, path).encode('utf-8') == data


def test_archive_checked_before_parsing_and_members_checked_before_reading(monkeypatch):
    key, path = 'lark-slides', 'scripts/xml_lint.py'
    assert catalog.read(key, path)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', lambda *args, **kwargs: io.BytesIO(b'changed'))
        patch.setattr(zipfile, 'ZipFile', lambda *args: pytest.fail('不可解析未核验的归档'))
        with pytest.raises(ValueError, match='校验'):
            catalog.read(key, path)
    monkeypatch.setitem(catalog._index()['skills'][key]['assets'], path, '0' * 64)
    with pytest.raises(ValueError, match='校验'):
        catalog.read(key, path)


@pytest.mark.parametrize(('key', 'path'), [
    ('lark-im', '../lark-meeting/SKILL.md'), ('lark-im', '/SKILL.md'),
    ('lark-im', r'C:\SKILL.md'), ('lark-im', r'..\lark-im\SKILL.md'),
    ('lark-im', 'SKILL.md:alternate.md'), ('lark-im', 'SKILL.md\x00.md'),
    ('lark-im', '%2e%2e/lark-im/SKILL.md'), ('lark-im', 'references/../SKILL.md'),
    ('lark-im', 'MISSING.md'), ('lark-im', 'skill.md'), ('lark-im', 'manifest.json'),
    ('lark-meeting/../lark-im', 'SKILL.md'), ('lark-slides', 'scripts/../scripts/xml_lint.py'),
    ('lark-slides', r'scripts\xml_lint.py'), ('lark-slides', 'scripts/xml_lint.PY'),
    ('lark-sheets', 'scripts/xml_lint.py'), ('lark-apps', 'creative-design/agents/assets/vision-probe.png'),
    ('lark-unknown', 'SKILL.md'), ('lark-im', None), ([], 'SKILL.md'),
])
def test_rejects_unlisted_names_before_accessing_disk(monkeypatch, key, path):
    catalog.skills()
    monkeypatch.setattr(Path, 'open', lambda *args, **kwargs: pytest.fail('不应访问磁盘'))
    with pytest.raises(ValueError, match='未收录'):
        catalog.read(key, path)


def test_rechecks_bytes_and_rejects_redirected_files(monkeypatch):
    catalog.read('lark-im')
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', lambda *args, **kwargs: io.BytesIO(b'changed'))
        with pytest.raises(ValueError, match='校验'):
            catalog.read('lark-im')
        with pytest.raises(ValueError, match='校验'):
            catalog._index.__wrapped__()
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'resolve', lambda path, **kwargs: path.with_name('redirected.md'))
        patch.setattr(Path, 'open', lambda *args, **kwargs: pytest.fail('不应读取指向其他文件的链接'))
        with pytest.raises(ValueError, match='校验'):
            catalog.read('lark-im')
