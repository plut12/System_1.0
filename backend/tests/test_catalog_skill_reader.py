"""独立 WorkBuddy 目录的归档、元数据及与旧目录的兼容边界。"""
from hashlib import sha256
import io
import json
import os
from uuid import uuid4
import zipfile

from PIL import Image
import pytest
from starlette.exceptions import HTTPException

from app.modules.catalog_folders import scan
from app.modules.workbuddy import packages


def put(folder, path, data):
    target = folder / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data if isinstance(data, bytes) else data.encode())
    return target


@pytest.fixture
def skill(tmp_path):
    org = uuid4()
    folder = tmp_path / str(org) / 'skills' / 'review__skillhub'
    put(folder, 'SKILL.md', '---\nname: review\ndisplay_name: 复核\nversion: 1.0.0\n'
        'description: Review\ndescription_zh: 核查证据\nallowed-tools: [Read, Bash]\n'
        'disable-model-invocation: true\nuser-invocable: true\n---\n按需核对。\n')
    return folder, lambda: scan(tmp_path, org)[0]


def test_skill_source_preserves_identity_resources_and_archive(skill):
    folder, read = skill
    put(folder, '_skillhub_meta.json', json.dumps({
        'name': '市场标题', 'version': '2.0.1', 'examples_zh': ['核对样本'],
        'iconLocalPath': '不应保存', 'iconDownloadedFrom': '不应保存',
        'market_source': {'provider': '不应保存'}, 'installedAt': '不应保存',
    }, ensure_ascii=False))
    put(folder, 'README.md', '说明')
    resource = put(folder, 'references/a/b/guide.md', '二级资料')
    put(folder, 'templates/draft.json', '{"title": "模板"}')
    put(folder, 'assets/image.png', b'\xff')
    put(folder, 'scripts/job.py', 'raise RuntimeError("不可执行")')
    put(folder, 'scripts/lookup.json', b'0' * (packages.MAX_TOTAL_TEXT_BYTES + 1))
    put(folder, 'examples/query.py', 'raise RuntimeError("不可执行")')
    item = read()
    assert (item.kind, item.key, item.path) == ('skill', folder.name, f'skills/{folder.name}/SKILL.md')
    assert (item.name, item.description, item.instructions) == ('复核', '核查证据', '按需核对。')
    assert item.plugin is None and not item.skills and not item.members
    archive, parsed = item.skill_package.archive, item.skill_package.parsed
    assert sha256(archive).hexdigest() == item.digest == parsed['package']['sha256']
    assert packages.parse_package(archive, 'review.zip', parsed['package']['namespace'], folder_skill=True) == parsed
    assert parsed['package']['kind'] == 'skill' and parsed['package']['version'] == '2.0.1'
    assert parsed['files']['references/a/b/guide.md'] == '二级资料'
    assert not any(p.startswith('scripts/') or p.endswith('.py') for p in parsed['files'])
    assert parsed['script_count'] == 2 and parsed['supported']
    entry, = parsed['skills']
    assert entry['source_name'] == 'review' and entry['examples'] == ['核对样本']
    assert entry['source_runtime'] == {'allowed-tools': ['Read', 'Bash'], 'disable-model-invocation': True,
                                       'user-invocable': True}
    assert any('脚本' in msg for msg in parsed['warnings'])
    assert '不应保存' not in str(parsed)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        assert z.namelist() == sorted(z.namelist())
        assert z.read('scripts/job.py').startswith(b'raise')
        assert '不应保存' not in z.read('_skillhub_meta.json').decode()
    os.utime(resource, (1700000000, 1700000000))
    put(folder, '_skillhub_meta.json', json.dumps({
        'version': '2.0.1', 'name': '市场标题', 'examples_zh': ['核对样本'], 'installedAt': '变化',
    }))
    assert read() == item
    put(folder, 'references/a/b/guide.md', '更新')
    assert read().digest != item.digest


def test_local_configuration_is_not_read_or_archived(skill):
    folder, read = skill
    original = read()
    put(folder, 'config.json', b'\xff' * (packages.MAX_TEXT_BYTES + 1))
    item = read()
    assert item.skill_package.archive == original.skill_package.archive
    assert any('本地配置' in msg for msg in item.skill_package.parsed['warnings'])


@pytest.mark.parametrize('ext', ['png', 'jpg', 'webp'])
def test_local_icon_reencoded_as_thumbnail(skill, ext):
    folder, read = skill
    name = f'_icon.{ext}'
    Image.new('RGB', (320, 180), 'blue').save(folder / name)
    put(folder, 'scripts/lookup.json', b'0' * (packages.MAX_TOTAL_TEXT_BYTES + 1))
    src = read().skill_package
    assert src.parsed['manifest']['avatar'] == name and src.parsed['has_avatar']
    with Image.open(io.BytesIO(packages.avatar_png(src.archive, name))) as png:
        assert png.format == 'PNG' and png.size == (160, 90)
    assert packages.avatar_png(src.archive, '../' + name) is None


def test_metadata_defaults_and_large_icon(skill):
    folder, read = skill
    put(folder, '_knot_meta.json', '{"name":"展示标题","version":"2","description_zh":"资料核对"}')
    put(folder, 'SKILL.md', '---\nname: review\n---\n核对。')
    put(folder, '_icon.png', bytes(packages.MAX_AVATAR_BYTES + 1))
    item = read()
    assert (item.name, item.description) == ('展示标题', '资料核对')
    assert not item.skill_package.parsed['has_avatar']
    assert any('1 MiB' in warning for warning in item.skill_package.parsed['warnings'])


@pytest.mark.parametrize('override,disabled', [('', True), ('disable-model-invocation: false\n', False)])
def test_workbuddy_visibility_legacy_flag_and_explicit_override(skill, override, disabled):
    folder, read = skill
    put(folder, 'SKILL.md', f'---\nname: review\ndisable: true\n{override}---\n规程。')
    entry, = read().skill_package.parsed['skills']
    assert entry['source_runtime']['disable-model-invocation'] is disabled


@pytest.mark.parametrize('header,warning', [
    ('<!-- Copyright -->\nname: review\ndescription: 信息', '注释'),
    ('name: review\ndescription: "信息', '双引号'),
])
def test_narrow_header_repair_only_for_market_folders(skill, header, warning):
    folder, read = skill
    put(folder, 'SKILL.md', f'---\n{header}\n---\n核查。')
    with pytest.raises(HTTPException):
        read()
    put(folder, '_skillhub_meta.json', '{"version":"1.0"}')
    result = read()
    assert result.description == '信息' and result.instructions == '核查。'
    assert any(warning in item for item in result.skill_package.parsed['warnings'])
    with pytest.raises(HTTPException):
        packages.parse_package(result.skill_package.archive, 'regular.zip')


@pytest.mark.parametrize('header', [
    'name: review\nname: other', '<!-- Comment -->\nname: review\nname: other',
    'name: &bad review\ndescription: *bad', 'name: review\ndescription: "信息\nversion: 1',
    'name: review\nmcpServers: [external]', 'name: review\nuser-invocable: "false"',
    'name: review\nskills: [other]', 'name: review\ndescription: !!python/object:unsafe {}',
])
def test_market_header_is_still_safely_validated(skill, header):
    folder, read = skill
    put(folder, '_skillhub_meta.json', '{}')
    put(folder, 'SKILL.md', f'---\n{header}\n---\n核对。')
    with pytest.raises(HTTPException):
        read()


@pytest.mark.parametrize('path', [
    '.codebuddy-plugin/plugin.json', '.workbuddy-plugin/plugin.json', 'agents/entry.md', 'team.json', 'EXPERT.md',
    '.env', 'assets/.mcp.json', 'scripts/credentials.json', 'scripts/id_rsa', 'scripts/private.pem', '.mcp.json',
    'assets/SKILL.md', 'references/nested/skill.md', 'scripts/config.json', 'scripts/_skillhub_meta.json',
])
def test_unsafe_or_mixed_package_is_rejected_before_publish(skill, path):
    folder, read = skill
    put(folder, path, '不应输出')
    with pytest.raises(HTTPException) as exc:
        read()
    assert '不应输出' not in exc.value.detail['message'] and exc.value.status_code == 422


@pytest.mark.parametrize('body', ['{"name":"one","name":"two"}', '[]', '{', b'\xff'])
def test_invalid_sidecar_is_rejected(skill, body):
    folder, read = skill
    put(folder, '_skillhub_meta.json', body)
    with pytest.raises(HTTPException):
        read()


def test_machine_name_with_nested_resources_and_no_sidecar(skill):
    folder, read = skill
    put(folder, 'SKILL.md', '---\nname: review\ndescription: 核查\n---\n核对。')
    flat = put(folder, 'references/flat.md', '说明')
    old = read()
    assert old.skill_package is None and old.instructions.endswith('说明')
    put(folder, 'references/nested/check.md', '规则')
    new = read()
    assert new.skill_package and new.instructions == '核对。'
    os.link(flat, folder / 'references' / 'linked.md')
    with pytest.raises(HTTPException):
        read()
