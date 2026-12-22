"""只在临时目录验证旧格式副本的离线导出。"""
from pathlib import Path
import shutil
import sys
from uuid import uuid4

import pytest

from app.modules.catalog_folders import scan
from scripts.export_catalog_plugins import export_catalog, main

EXAMPLES = Path(__file__).resolve().parents[2] / 'examples' / 'catalog-folders'


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


def test_export_legacy_catalog_cli(tmp_path, monkeypatch, capsys):
    org = uuid4()
    source = shutil.copytree(EXAMPLES, tmp_path / 'legacy' / str(org))
    root = tmp_path / 'new' / 'catalog'
    # 确认公共原件保留 BOM 和换行，不把规范化正文当作源文件覆盖。
    notes = source / 'skills/evidence-check/references/checklist.md'
    notes.write_bytes(b'\xef\xbb\xbf' + '旧版审核规则\r\n'.encode())
    before = snapshot(source)
    original = {item.key: item for item in scan(source.parent, org)}
    monkeypatch.setattr(sys, 'argv', ['export_catalog_plugins', str(source), str(root)])
    main()
    out = capsys.readouterr()
    assert '尚未发布' in out.out and '旧版审核规则' not in out.out + out.err
    assert snapshot(source) == before
    target = root / str(org)
    assert snapshot(target / 'skills') == snapshot(source / 'skills')
    assert {p.name for p in target.iterdir()} == {'plugins', 'skills'}
    converted = {item.key: item for item in scan(root, org)}
    assert converted.keys() == original.keys()
    for key, item in original.items():
        new = converted[key]
        assert (new.name, new.instructions, new.skills) == (item.name, item.instructions, item.skills)
        if item.kind == 'expert':
            assert new.plugin.parsed['manifest']['haigong']['publicSkills'] == ['evidence-check']
            assert not new.plugin.parsed['skills']
    team = converted['report-team']
    assert team.execution == 'parallel'
    parsed = team.plugin.parsed
    assert parsed['manifest']['teamInfo'] == {
        'leadAgent': 'report-team', 'memberAgents': original['report-team'].members}
    assert [role['source_name'] for role in parsed['agents']] == ['report-team', *original['report-team'].members]
    for role in parsed['agents'][1:]:
        assert role['instructions'] == original[role['source_name']].instructions
        assert role['preload_skills'] == ['evidence-check']
    private, = parsed['skills']
    assert private['instructions'] == original['evidence-check'].instructions
    assert '旧版审核规则' in private['instructions'] and 'templates/findings.md' in private['instructions']
    with pytest.raises(FileExistsError):
        export_catalog(source, root)
    assert snapshot(source) == before


@pytest.mark.parametrize('problem', ['skill', 'member', 'plugin', 'skill-package', 'nested', 'existing'])
def test_stop_before_writing_on_conflict(tmp_path, problem):
    org = uuid4()
    source = shutil.copytree(EXAMPLES, tmp_path / 'legacy' / str(org))
    root = tmp_path / 'output'
    if problem == 'skill':
        (source / 'experts/report-writer/EXPERT.md').write_text(
            '---\nname: 起草\nskills: [missing]\n---\n编写。', encoding='utf-8')
    elif problem == 'member':
        path = source / 'teams/report-team/team.json'
        path.write_text(path.read_text(encoding='utf-8').replace('report-writer', 'absent'), encoding='utf-8')
    elif problem == 'plugin':
        folder = source / 'plugins/extra'
        (folder / '.codebuddy-plugin').mkdir(parents=True)
        (folder / '.codebuddy-plugin/plugin.json').write_text('{"name": "extra"}', encoding='utf-8')
        (folder / 'agents').mkdir()
        (folder / 'agents/extra.md').write_text('其他角色。', encoding='utf-8')
    elif problem == 'skill-package':
        (source / 'skills/evidence-check/README.md').write_text('独立技能说明', encoding='utf-8')
    elif problem == 'nested':
        root = source / 'inside'
    else:
        (root / str(org)).mkdir(parents=True)
        (root / str(org) / 'existing.txt').write_bytes(b'unchanged')
    before = snapshot(tmp_path)
    with pytest.raises(FileExistsError if problem == 'existing' else ValueError):
        export_catalog(source, root)
    assert snapshot(tmp_path) == before
    if problem != 'existing':
        assert not root.exists()
