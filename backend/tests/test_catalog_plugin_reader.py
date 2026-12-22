"""目录插件在临时组织中扫描，不需要数据库、登录信息或 WorkBuddy 安装。"""
from hashlib import sha256
import io
import json
import os
from uuid import uuid4
import zipfile

import pytest
from starlette.exceptions import HTTPException

from app.modules import catalog_folders as catalog
from app.modules.workbuddy.packages import parse_package


def write(folder, path, body):
    file = folder / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(body if isinstance(body, bytes) else body.encode())
    return file


def package(folder, *, team=False, manifest='.codebuddy-plugin', **extras):
    config = {'name': 'report-tools', 'version': '1.2.3', 'agentName': 'writer',
              'expertType': 'team' if team else 'agent', 'skills': ['./skills/check']}
    if team:
        config['teamInfo'] = {'leadAgent': 'writer', 'memberAgents': ['editor', 'planner']}
        for member in ('editor', 'planner'):
            write(folder, f'agents/{member}.md', f'---\nname: {member}\n---\n协助主理人。')
    write(folder, 'agents/writer.md', '---\nname: writer\nprofession: 起草专家\nskills: [check]\n---\n撰写。')
    write(folder, 'skills/check/SKILL.md', '---\nname: check\n---\n复核。')
    write(folder, 'skills/check/references/rules.md', '规则')
    return write(folder, f'{manifest}/plugin.json', json.dumps({**config, **extras}))


def invalid(tmp_path, org):
    with pytest.raises(HTTPException) as caught:
        catalog.scan(tmp_path, org)
    error = caught.value
    assert error.status_code == 422 and error.detail['code'] == 'CATALOG_FOLDER_INVALID'
    assert str(tmp_path) not in error.detail['message'] and '不应返回' not in error.detail['message']
    return error.detail['message']


@pytest.mark.parametrize(('category', 'manifest'), [
    ('plugins', '.codebuddy-plugin'), ('experts', '.workbuddy-plugin'),
])
def test_plugin_archive_and_import_parser_agree(tmp_path, category, manifest):
    org = uuid4()
    folder = tmp_path / str(org) / category / 'draft'
    package(folder, manifest=manifest)
    image = write(folder, 'avatars/expert.png', b'\x89PNG\x00\xff' + bytes(1100000))
    write(folder, 'scripts/prepare.py', 'raise RuntimeError("never execute")')
    source, = catalog.scan(tmp_path, org)
    assert (source.kind, source.key, source.name, source.instructions) == ('expert', 'draft', '起草专家', '撰写。')
    assert source.path == f'{category}/draft/{manifest}/plugin.json'
    assert source.members == source.skills == [] and source.execution == 'sequential'
    data, parsed = source.plugin.archive, source.plugin.parsed
    assert sha256(data).hexdigest() == source.digest == parsed['package']['sha256']
    assert parse_package(data, 'draft.zip', parsed['package']['namespace']) == parsed
    assert parsed['agents'][0]['preload_skills'] == ['check']
    assert parsed['skills'][0]['instructions'] == '复核。'
    assert parsed['files']['skills/check/references/rules.md'] == '规则'
    assert parsed['warnings'] and not parsed['blockers']
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.read('avatars/expert.png') == image.read_bytes()
    # 缓存标记和文件时间戳不影响版本，资源实际内容改变则产生新摘要。
    write(folder, '.downloaded_at', '时间')
    write(folder, '.in_use/123', '临时标记')
    write(folder, 'avatars/.gitkeep', '')
    os.utime(image, (1_700_000_000, 1_700_000_000))
    assert catalog.scan(tmp_path, org) == [source]
    write(folder, 'skills/check/references/rules.md', '新规则')
    assert catalog.scan(tmp_path, org)[0].digest != source.digest


def test_default_private_skills_alongside_declared_paths_and_large_avatar(tmp_path):
    org = uuid4()
    folder = tmp_path / str(org) / 'plugins/draft'
    package(folder, avatar='./avatars/expert.png')
    write(folder, 'avatars/expert.png', bytes(1100000))
    write(folder, 'skills/second/SKILL.md', '---\nname: second\n---\n第二份。')
    write(folder, 'SKILL.md', '---\nname: root-method\n---\n根技能。')
    source, = catalog.scan(tmp_path, org)
    parsed = source.plugin.parsed
    assert [item['source_name'] for item in parsed['skills']] == ['check', 'second', 'root-method']
    assert not parsed['has_avatar'] and any('1 MiB' in warning for warning in parsed['warnings'])


def test_mixed_catalog_orders_sources_and_keeps_private_names_separate(tmp_path):
    org = uuid4()
    base = tmp_path / str(org)
    package(base / 'experts/group', team=True, haigong={'teamExecution': 'parallel'})
    package(base / 'teams/another', team=True)
    package(base / 'plugins/draft', haigong={'publicSkills': ['shared']})
    write(base, 'skills/shared/SKILL.md', '---\nname: 公共技能\n---\n复核。')
    write(base, 'experts/legacy/EXPERT.md', '---\nname: 旧版专家\n---\n存档。')
    sources = catalog.scan(tmp_path, org)
    assert [item.key for item in sources] == ['shared', 'draft', 'legacy', 'another', 'group']
    assert sources[1].skills == ['shared'] and sources[2].plugin is None
    assert sources[3].kind == sources[4].kind == 'team'
    assert sources[3].execution == 'sequential' and sources[4].execution == 'parallel'
    assert sources[4].members == []
    assert sources[4].plugin.parsed['manifest']['teamInfo']['memberAgents'] == ['editor', 'planner']
    assert sources[1].plugin.parsed['skills'][0]['key'] != sources[3].plugin.parsed['skills'][0]['key']


@pytest.mark.parametrize('team_info', [
    None, [], {'memberAgents': None}, {'memberAgents': 'editor'},
    {'memberAgents': ['editor', None]}, {'memberAgents': [' ']},
], ids=['null-team', 'array-team', 'null-members', 'string-members', 'null-member', 'blank-member'])
def test_team_manifest_invalid_structure_is_rejected(tmp_path, team_info):
    org = uuid4()
    package(tmp_path / str(org) / 'plugins/group', team=True, teamInfo=team_info)
    invalid(tmp_path, org)


@pytest.mark.parametrize(('team_info', 'reason'), [
    ({'leadAgent': 'writer'}, '至少需要一位成员'),
    ({'memberAgents': []}, '至少需要一位成员'),
    ({'memberAgents': ['editor', 'editor']}, '重复'),
    ({'memberAgents': ['writer', 'planner']}, '包含负责人'),
    ({'memberAgents': ['missing']}, '不存在的成员角色'),
    ({'leadAgent': 'planner', 'memberAgents': ['editor']}, '指向不同的负责人'),
], ids=['missing-members', 'empty-members', 'duplicate', 'self', 'unresolved', 'lead-mismatch'])
def test_team_manifest_invalid_references_are_preview_blockers(tmp_path, team_info, reason):
    org = uuid4()
    package(tmp_path / str(org) / 'plugins/group', team=True, teamInfo=team_info)
    source, = catalog.scan(tmp_path, org)
    parsed = source.plugin.parsed
    assert source.kind == 'team' and not parsed['supported']
    assert any(reason in blocker for blocker in parsed['blockers'])
    assert parse_package(source.plugin.archive, 'group.zip')['blockers'] == parsed['blockers']


def test_team_lead_fallback_and_single_member_execution(tmp_path):
    org = uuid4()
    path = package(tmp_path / str(org) / 'plugins/group', team=True,
                   teamInfo={'leadAgent': 'writer', 'memberAgents': ['editor']})
    manifest = json.loads(path.read_text(encoding='utf-8'))
    del manifest['agentName']
    path.write_text(json.dumps(manifest), encoding='utf-8')
    source, = catalog.scan(tmp_path, org)
    assert source.execution == 'sequential' and source.plugin.parsed['supported']
    assert source.plugin.parsed['package']['agent_name'] == 'writer'
    manifest['haigong'] = {'teamExecution': 'parallel'}
    path.write_text(json.dumps(manifest), encoding='utf-8')
    assert '并行' in invalid(tmp_path, org)


def test_mcp_blocks_without_reading_configuration(tmp_path):
    org = uuid4()
    folder = tmp_path / str(org) / 'plugins/editor'
    package(folder)
    write(folder, '.mcp.json', b'\xffinvalid')
    source, = catalog.scan(tmp_path, org)
    assert not source.plugin.parsed['supported'] and source.plugin.parsed['blockers']
    assert '.mcp.json' not in source.plugin.parsed['files']
    with zipfile.ZipFile(io.BytesIO(source.plugin.archive)) as archive:
        assert '.mcp.json' not in archive.namelist()


@pytest.mark.parametrize('path', [
    'team.json', 'EXPERT.md', 'SKILL.md', '.workbuddy-plugin/plugin.json', '.env',
    '.git/config', 'skills/check/.env.local', 'resources/credentials.json', 'resources/private.pem',
    'agents/writer.md', '.codebuddy-plugin/plugin.json',
])
def test_unsafe_or_mixed_package_is_rejected(tmp_path, path):
    org = uuid4()
    folder = tmp_path / str(org) / 'plugins/draft'
    package(folder)
    write(folder, path, '---\nname: 不应返回\nname: 重复\n---\n')
    invalid(tmp_path, org)


@pytest.mark.parametrize('config', [
    {'teamExecution': 'parallel'}, {'publicSkills': ['../outside']}, {'publicSkills': ['a1', 'a1']},
    {'publicSkills': [f'item{i}' for i in range(20)]}, {'tools': ['unexpected']}, None,
])
def test_private_dependencies_and_extensions_are_bounded(tmp_path, config):
    org = uuid4()
    package(tmp_path / str(org) / 'plugins/draft', haigong=config)
    invalid(tmp_path, org)


def test_reject_wrong_type_and_duplicate_key(tmp_path):
    org = uuid4()
    base = tmp_path / str(org)
    package(base / 'teams/draft')
    assert 'teams' in invalid(tmp_path, org)
    package(base / 'teams/draft', team=True)
    package(base / 'plugins/draft')
    assert 'plugins/draft' in invalid(tmp_path, org)


def test_bounds_and_hard_links(tmp_path, monkeypatch):
    org = uuid4()
    base = tmp_path / str(org)
    package(base / 'plugins/draft')
    with monkeypatch.context() as patch:
        patch.setattr(catalog, 'MAX_PLUGIN_TOTAL_ITEMS', 2)
        invalid(tmp_path, org)
    with monkeypatch.context() as patch:
        patch.setattr(catalog, 'MAX_PLUGIN_TOTAL_BYTES', 5)
        invalid(tmp_path, org)
    outside = write(tmp_path, 'outside.txt', '不应返回')
    os.link(outside, base / 'plugins/draft/skills/check/references/link.txt')
    invalid(tmp_path, org)


def test_plugin_resource_directory_cannot_redirect(tmp_path):
    org = uuid4()
    folder = tmp_path / str(org) / 'plugins/draft'
    package(folder)
    target = tmp_path / 'external'
    write(target, 'outside.txt', '不应返回')
    link = folder / 'skills/check/templates'
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, 'winerror', None) != 1314:
            raise
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    invalid(tmp_path, org)
