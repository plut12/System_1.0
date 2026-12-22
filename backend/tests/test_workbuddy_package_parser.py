"""用构造归档和实际能力包验证 WorkBuddy 清单解析、资源约束及异常包处理。

仅解析归档，不连接数据库或执行目标程序。
"""
import io
import json
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.modules.workbuddy import packages


MANIFEST = {'name': 'example-expert', 'version': '1.0.0', 'expertType': 'agent',
            'agentName': 'writer', 'agents': ['./agents/writer.md'], 'skills': []}
AGENT = '---\nname: writer\nprofession: 论文专家\ndescription: Review supplied evidence.\n---\nUse evidence; identify uncertainty.'
SKILL = '---\nname: review-coach\ndisplay_name: 审稿规程\ndescription: Check evidence.\n---\nRead references/checklist.md.'


# 按指定归档格式在内存生成测试文件包。
def archive(entries: dict[str, str | bytes], *, kind: str = 'zip') -> bytes:
    target = io.BytesIO()
    if kind == 'zip':
        with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as output:
            for path, value in entries.items():
                output.writestr(path, value.encode() if isinstance(value, str) else value)
    else:
        with tarfile.open(fileobj=target, mode='w:gz') as output:
            for path, value in entries.items():
                raw = value.encode() if isinstance(value, str) else value
                member = tarfile.TarInfo(path)
                member.size = len(raw)
                output.addfile(member, io.BytesIO(raw))
    return target.getvalue()


# 根据包清单、专家正文与前缀组装导入样本。
def plugin(*, manifest=None, agent=AGENT, prefix='', extra=None, kind='zip') -> bytes:
    entries = {prefix + '.codebuddy-plugin/plugin.json': json.dumps(manifest or MANIFEST),
               prefix + 'agents/writer.md': agent}
    entries.update({prefix + path: raw for path, raw in (extra or {}).items()})
    return archive(entries, kind=kind)


# 调用能力包解析入口，核对拒绝时的 HTTP 状态与业务错误。
def rejects(data: bytes, code: str | None = None, namespace: str | None = None) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        packages.parse_package(data, 'example.zip', namespace)
    error = caught.value
    assert error.status_code in (413, 422)
    if code:
        assert error.detail['code'] == code
    return error


# 验证无技能专家和额外根目录下的资源均能保留。
@pytest.mark.parametrize('kind', ['zip', 'tar'])
def test_zero_skill_expert_and_wrapped_root_preserve_resources(kind):
    raw = plugin(prefix='wrapper/', kind=kind, extra={'assets/avatar.png': b'\x89PNG\x00', 'notes.md': '真实资料'})
    value = packages.parse_package(raw, 'example.tar.gz', 'wb-custom')
    assert value['supported'] and value['package']['kind'] == 'agent'
    assert value['package']['file_count'] == 4
    assert value['agents'][0]['name'] == '论文专家'
    assert value['agents'][0]['key'] == 'wb-custom-writer'
    assert value['agents'][0]['is_entry'] and value['skills'] == []
    assert value['files']['notes.md'] == '真实资料'
    assert 'assets/avatar.png' not in value['files']
    assert not any(path.startswith('wrapper/') for path in value['files'])


# 验证可导入独立技能，且声明的技能映射到正确资源。
def test_standalone_skill_and_declared_skill_mapping():
    standalone = packages.parse_package(archive({'skill/SKILL.md': SKILL,
                                                'skill/references/checklist.md': 'Verify citations.'}), 'skill.zip')
    assert standalone['package']['kind'] == 'skill' and standalone['agents'] == []
    assert standalone['skills'][0]['base_path'] == ''
    assert 'references/checklist.md' in standalone['files']
    manifest = {**MANIFEST, 'skills': './skills/review'}
    combined = packages.parse_package(plugin(manifest=manifest, extra={'skills/review/SKILL.md': SKILL}), 'example.zip')
    assert combined['agents'][0]['skill_keys'] == [combined['skills'][0]['key']]


# 验证团队采用声明的负责人，无需额外提供专家文件路径。
def test_team_uses_declared_leader_without_requiring_agent_paths():
    manifest = {'name': 'team-example', 'version': '1.0.0', 'expertType': 'team',
                'teamInfo': {'leadAgent': 'writer', 'memberAgents': ['reviewer']}}
    result = packages.parse_package(plugin(manifest=manifest, extra={'agents/reviewer.md': AGENT.replace('name: writer', 'name: reviewer')}), 'team.zip')
    assert result['package']['kind'] == 'team' and len(result['agents']) == 2
    assert [x['source_name'] for x in result['agents'] if x['is_entry']] == ['writer']
    assert any('同步' in text for text in result['warnings'])


# 验证包成员路径在读取资源前完成校验。
@pytest.mark.parametrize('path', ['/outside.txt', '../outside.txt', 'folder/../../outside', 'C:/outside',
                                 r'\\server\share', 'folder\\outside', 'a/../outside', 'CON.txt',
                                 'folder/aux', 'folder/file.', 'folder /file', 'folder//file'])
def test_rejects_paths_before_resource_processing(path):
    raw = plugin(extra={path: 'x'})
    if '\\' in path:
        # Windows 上的 zipfile 写入时会规范化路径分隔符；
        # 此处恢复测试所需的原始中央目录和本地头部字节。
        raw = raw.replace(path.replace('\\', '/').encode(), path.encode())
    rejects(raw, 'PACKAGE_PATH_INVALID')


# 验证大小写别名、重复名称及文件与目录重名会被拒绝。
def test_rejects_case_aliases_duplicate_and_file_directory_collisions():
    rejects(plugin(extra={'References/check.md': 'a', 'references/other.md': 'b'}), 'PACKAGE_DUPLICATE_PATH')
    rejects(plugin(extra={'folder': 'a', 'folder/file.md': 'b'}), 'PACKAGE_DUPLICATE_PATH')
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as target:
        target.writestr('a.md', 'first')
        with pytest.warns(UserWarning):
            target.writestr('a.md', 'second')
    rejects(out.getvalue(), 'PACKAGE_DUPLICATE_PATH')


# 验证导入归档拒绝软链接与硬链接成员。
@pytest.mark.parametrize('kind', ['zip', 'tar'])
def test_rejects_symlinks_and_hardlinks(kind):
    out = io.BytesIO()
    if kind == 'zip':
        with zipfile.ZipFile(out, 'w') as target:
            member = zipfile.ZipInfo('linked')
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            target.writestr(member, '/etc/passwd')
    else:
        with tarfile.open(fileobj=out, mode='w:gz') as target:
            member = tarfile.TarInfo('linked')
            member.type = tarfile.LNKTYPE
            member.linkname = '../outside'
            target.addfile(member)
    rejects(out.getvalue(), 'PACKAGE_MEMBER_UNSUPPORTED')


# 验证导入时拒绝不安全或无效的 YAML 元数据。
@pytest.mark.parametrize('metadata', [
    'name: writer\nname: duplicate',
    'name: !!python/object/apply:os.system ["must-not-execute"]',
    'name: &n writer\nskills: [*n]',
    'name: [unclosed',
    'name: writer\nextra: ' + '[' * 40 + '1' + ']' * 40,
])
def test_rejects_unsafe_or_invalid_yaml(metadata):
    rejects(plugin(agent='---\n' + metadata + '\n---\nRole body.'), 'PACKAGE_YAML_INVALID')


# 验证未闭合的头部元数据与空字符会被拒绝。
def test_rejects_unclosed_frontmatter_and_nul():
    rejects(plugin(agent='---\nname: writer\nRole body.'), 'PACKAGE_YAML_INVALID')
    rejects(plugin(extra={'refs/invalid.md': b'bad\x00text'}))


# 验证 JSON 解码后，键和值都不能含空字符。
@pytest.mark.parametrize('metadata', [
    {'name': 'example', 'version': '1.0.0', 'extra': {'value': '\x00'}},
    {'name': 'example', 'version': '1.0.0', 'extra': {'bad\x00key': 'value'}},
])
def test_decoded_json_nul_values_and_keys_are_rejected(metadata):
    rejects(archive({'.codebuddy-plugin/plugin.json': json.dumps(metadata),
                     'agents/writer.md': AGENT}), 'PACKAGE_MANIFEST_INVALID')


# 验证 JSON 解码后拒绝键和值中的孤立代理字符。
@pytest.mark.parametrize('surrogate', ['\ud800', '\udfff'])
@pytest.mark.parametrize('in_key', [False, True], ids=['value', 'key'])
def test_decoded_json_surrogate_values_and_keys_are_rejected(surrogate, in_key):
    metadata = {**MANIFEST, 'extra': {surrogate: 'value'} if in_key else {'value': surrogate}}
    error = rejects(plugin(manifest=metadata), 'PACKAGE_MANIFEST_INVALID')
    assert error.status_code == 422


# 验证 JSON 数字解码后若不是有限值则拒绝导入。
def test_decoded_nonfinite_json_exponent_is_rejected():
    body = '{"name":"example","version":"1.0.0","extra":{"number":1e400}}'
    rejects(archive({'.codebuddy-plugin/plugin.json': body, 'agents/writer.md': AGENT}), 'PACKAGE_MANIFEST_INVALID')


# 验证 YAML 解码后检查空字符和非有限值。
@pytest.mark.parametrize('line', ['extra: "\\0"', '"bad\\0key": value', 'extra: .inf'])
def test_decoded_yaml_nul_and_nonfinite_values_are_rejected(line):
    rejects(plugin(agent='---\nname: writer\n' + line + '\n---\nRole body.'), 'PACKAGE_YAML_INVALID')


# 验证 YAML 解码后拒绝键和值中的孤立代理字符。
@pytest.mark.parametrize('escape', [r'\uD800', r'\uDFFF'])
@pytest.mark.parametrize('in_key', [False, True], ids=['value', 'key'])
def test_decoded_yaml_surrogate_values_and_keys_are_rejected(escape, in_key):
    line = f'"{escape}": value' if in_key else f'extra: "{escape}"'
    error = rejects(plugin(agent='---\nname: writer\n' + line + '\n---\nRole body.'), 'PACKAGE_YAML_INVALID')
    assert error.status_code == 422


# 验证合法 Unicode 元数据可原样保留并编码为 UTF-8。
def test_valid_unicode_metadata_is_preserved_and_utf8_serializable():
    metadata = {**MANIFEST, 'extra': {'资料🙂': '证据😀'}}
    value = packages.parse_package(plugin(manifest=metadata, agent=AGENT.replace(
        'name: writer', 'name: writer\n"资料🙂": "证据😀"')), 'example.zip')
    assert value['manifest']['extra'] == metadata['extra']
    assert json.dumps(value, ensure_ascii=False).encode('utf-8')


# 验证清单含歧义、入口缺失或 JSON 键重复时拒绝导入。
def test_rejects_ambiguous_manifest_missing_entry_and_duplicate_json_keys():
    rejects(plugin(extra={'nested/.codebuddy-plugin/plugin.json': json.dumps(MANIFEST)}), 'PACKAGE_MANIFEST_AMBIGUOUS')
    rejects(plugin(manifest={**MANIFEST, 'agentName': 'absent'}), 'PACKAGE_ENTRY_MISSING')
    rejects(archive({'.codebuddy-plugin/plugin.json': '{"name":"a","name":"b"}', 'agents/writer.md': AGENT}), 'PACKAGE_MANIFEST_INVALID')
    rejects(plugin(manifest={**MANIFEST, 'agentName': ['invalid']}))


# 验证上传体积、展开大小、成员数量以及文本长度各自受限。
def test_limits_upload_expansion_members_and_text(monkeypatch):
    raw = plugin(extra={'data.bin': b'0' * 8192})
    monkeypatch.setattr(packages, 'MAX_ARCHIVE_BYTES', len(raw) - 1)
    rejects(raw, 'PACKAGE_TOO_LARGE')
    monkeypatch.setattr(packages, 'MAX_ARCHIVE_BYTES', 16 * 1024 * 1024)
    monkeypatch.setattr(packages, 'MAX_EXPANDED_BYTES', 4096)
    rejects(raw, 'PACKAGE_EXPANDED_TOO_LARGE')
    monkeypatch.setattr(packages, 'MAX_EXPANDED_BYTES', 40 * 1024 * 1024)
    monkeypatch.setattr(packages, 'MAX_MEMBERS', 2)
    rejects(raw, 'PACKAGE_TOO_MANY_FILES')
    monkeypatch.setattr(packages, 'MAX_MEMBERS', 512)
    monkeypatch.setattr(packages, 'MAX_TEXT_BYTES', 10)
    rejects(plugin(), 'PACKAGE_TEXT_TOO_LARGE')
    monkeypatch.setattr(packages, 'MAX_TEXT_BYTES', 256 * 1024)
    monkeypatch.setattr(packages, 'MAX_TOTAL_TEXT_BYTES', 50)
    rejects(plugin(), 'PACKAGE_TEXT_TOO_LARGE')


# 验证无法满足的 MCP 依赖会阻止启用，同时保留已导入的数据。
def test_mcp_dependency_blocks_enable_but_still_preserves_data():
    value = packages.parse_package(plugin(manifest={**MANIFEST, 'dependencies': {'mcpServers': ['unknown-server']}},
                                         extra={'scripts/helper.py': 'raise RuntimeError("do not execute")'}), 'source.zip')
    assert not value['supported'] and value['blockers'] and value['warnings']
    assert value['files']['scripts/helper.py'].startswith('raise RuntimeError')


# 验证缺少预加载技能时无法启用，命名空间也受长度等约束。
def test_missing_preloaded_skill_blocks_enable_and_namespace_is_bounded():
    value = packages.parse_package(plugin(agent=AGENT.replace('name: writer', 'name: writer\nskills: [absent]')), 'example.zip')
    assert not value['supported']
    rejects(plugin(), 'PACKAGE_NAMESPACE_INVALID', '../escape')
    first = packages.definition_key('my-package', 'x' * 128)
    second = packages.definition_key('my-package', 'x' * 127 + 'y')
    assert first != second and len(first) <= 64 and len(second) <= 64
    assert packages.definition_key('my-package', 'Some_Name') != packages.definition_key('my-package', 'some-name')


# 验证损坏或无法识别的归档会返回可公开的错误。
def test_corrupt_and_unrecognized_archives_have_safe_errors():
    rejects(b'not an archive', 'PACKAGE_FORMAT_UNSUPPORTED')
    rejects(b'\x1f\x8b' + b'invalid gzip')


# 验证不支持的压缩方式映射为受控错误。
def test_unknown_zip_compression_method_has_safe_error():
    raw = bytearray(plugin())
    with zipfile.ZipFile(io.BytesIO(raw)) as source:
        local_offset = source.infolist()[0].header_offset
    central_offset = raw.index(b'PK\x01\x02')
    # 保持本地头与中央目录记录一致，仅指定不受支持的压缩方式，
    # 以区分压缩方法校验和单纯的 CRC 损坏。
    raw[local_offset + 8:local_offset + 10] = (99).to_bytes(2, 'little')
    raw[central_offset + 10:central_offset + 12] = (99).to_bytes(2, 'little')
    error = rejects(bytes(raw), 'PACKAGE_INVALID')
    assert error.status_code == 422


# 收集仓库中已有的真实样本包，供参数化导入测试复用。
def _real_archives() -> list[Path]:
    root = Path(__file__).resolve().parents[2]
    paths = [root / 'artifacts/workbuddy-integration/writing-expert-original.zip']
    paths += sorted((root / 'artifacts/workbuddy-source-collection/archives').glob('*.zip'))
    paths += sorted((root / 'artifacts/workbuddy-source-collection/upstream').glob('*.tar.gz'))
    return [path for path in paths if path.exists()]


# 验证收集的真实能力包均可解析入口及其资源。
@pytest.mark.parametrize('path', _real_archives(), ids=lambda p: p.name)
def test_real_collected_packages_have_resolvable_entry_and_resources(path):
    value = packages.parse_package(path.read_bytes(), path.name)
    assert value['supported'] and value['package']['name'] and value['files']
    assert sum(agent['is_entry'] for agent in value['agents']) == 1
    assert all(agent['source_path'] in value['files'] for agent in value['agents'])
    assert all(skill['source_path'] in value['files'] for skill in value['skills'])
    if value['package']['name'] == 'thesis-writing-guide':
        assert len(value['agents']) == 1 and not value['skills']
    if value['package']['name'] == 'software-company':
        assert len(value['agents']) == 5 and not value['skills']
