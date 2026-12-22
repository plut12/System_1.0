"""组织文件目录读取、变更识别和拒绝条件。所有输入都来自临时目录或项目样例。"""
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

import pytest
from starlette.exceptions import HTTPException

from app.modules import catalog_folders
from app.modules.catalog_folders import scan

EXAMPLE = Path(__file__).resolve().parents[2] / 'examples' / 'catalog-folders'
MARKDOWN = '---\nname: 测试\n---\n核对材料。'


def write(root, org, relative, data):
    path = root / str(org) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def invalid(root, org):
    with pytest.raises(HTTPException) as info:
        scan(root, org)
    assert info.value.status_code == 422
    assert info.value.detail['code'] == 'CATALOG_FOLDER_INVALID'
    message = info.value.detail['message']
    assert str(root) not in message and '仅供测试的内容' not in message
    return message


def test_examples_and_digest_changes_are_scoped(tmp_path):
    org = uuid4()
    assert scan(tmp_path / 'absent', org) == []
    assert not (tmp_path / 'absent').exists()
    shutil.copytree(EXAMPLE, tmp_path / str(org))
    assert scan(tmp_path, uuid4()) == []
    before = scan(tmp_path, org)
    assert before == scan(tmp_path, org)
    skill, review, writer, team = before
    assert [(item.kind, item.key) for item in before] == [
        ('skill', 'evidence-check'), ('expert', 'report-reviewer'), ('expert', 'report-writer'), ('team', 'report-team')]
    assert team.execution == 'parallel' and team.members == [writer.key, review.key]
    assert team.path == 'teams/report-team/team.json' and '矛盾' in team.instructions
    assert review.skills == writer.skills == [skill.key]
    assert skill.instructions.index('references/checklist.md') < skill.instructions.index('templates/findings.md')
    assert all(len(item.digest) == 64 for item in before)
    write(tmp_path, org, 'skills/evidence-check/templates/findings.md', '修改后的模板')
    after = scan(tmp_path, org)
    assert after[0].digest != skill.digest and after[0].instructions.endswith('修改后的模板')
    assert after[1:] == before[1:]


def test_team_inline_or_markdown(tmp_path):
    org = uuid4()
    write(tmp_path, org, 'teams/research/team.json',
          json.dumps(dict(name='专家团', members=['writer'], instructions='检查结果', skills=['review'])))
    write(tmp_path, org, 'teams/other/team.json', '{"members":["writer"]}')
    write(tmp_path, org, 'teams/other/EXPERT.md', '\ufeff' + MARKDOWN.replace('\n', '\r\n'))
    other, inline = scan(tmp_path, org)
    assert inline.execution == 'sequential' and inline.instructions == '检查结果' and inline.skills == ['review']
    assert other.instructions == '核对材料。' and other.name == '测试'
    write(tmp_path, org, 'teams/research/EXPERT.md', '重复的正文')
    assert 'teams/research/team.json' in invalid(tmp_path, org)


@pytest.mark.parametrize('relative,body', [
    ('other/valid/EXPERT.md', MARKDOWN),
    ('experts/Abc/EXPERT.md', MARKDOWN),
    ('experts/x/EXPERT.md', MARKDOWN),
    ('experts/writer/EXPERT.md', '没有名称'),
    ('experts/writer/EXPERT.md', '---\nname: 仅供测试的内容\nname: 重复\n---\n正文'),
    ('experts/writer/EXPERT.md', '---\nname: 测试\nskills: [example, example]\n---\n正文'),
    ('experts/writer/EXPERT.md', '---\nname: 测试\nskills: ["../other"]\n---\n正文'),
    ('experts/writer/EXPERT.md', '---\nname: 测试\ntools: [write_file]\n---\n正文'),
    ('skills/review/SKILL.md', '---\nname: 测试\n---\n'),
    ('skills/review/SKILL.md', '---\nname: 测试\nskills: [other]\n---\n正文'),
    ('skills/review/SKILL.md', '---\nname: &name 测试\ndescription: *name\n---\n正文'),
    ('skills/review/SKILL.md', '---\nname: !!python/object:unsafe {}\n---\n正文'),
    ('skills/review/SKILL.md', '---\nname: !!bool invalid\n---\n正文'),
    ('skills/review/SKILL.md', '---\nname: !!int ""\n---\n正文'),
    ('skills/review/SKILL.md', '---\nname: !!timestamp "x"\n---\n正文'),
    ('skills/review/SKILL.md', b'\xff'),
    ('skills/review/SKILL.md', MARKDOWN + '\x00'),
    pytest.param('skills/review/SKILL.md', MARKDOWN + '文' * 12000, id='instruction-limit'),
    pytest.param('skills/review/SKILL.md', ' ' * (64 * 1024 + 1), id='file-size-limit'),
    ('teams/lead/team.json', '{"name":"甲","name":"乙","members":["writer"],"instructions":"要求"}'),
    ('teams/lead/team.json', '{"name":"团队","members":["writer"],"execution":"parallel","instructions":"要求"}'),
    ('teams/lead/team.json', '{"name":"团队","members":["writer","writer"],"instructions":"要求"}'),
    ('teams/lead/team.json', '{"name":"团队","members":[],"instructions":"要求"}'),
    ('teams/lead/team.json', '{"name":"团队","members":["writer"],"instructions":"要求","hooks":[]}'),
    ('teams/lead/team.json', '{"name":"团队","members":["writer"],"instructions":"\\ud800"}'),
])
def test_invalid_documents(tmp_path, relative, body):
    org = uuid4()
    write(tmp_path, org, relative, body)
    invalid(tmp_path, org)


@pytest.mark.parametrize('extra,body', [
    ('scripts/job.py', '仅供测试的内容'),
    ('templates/unsafe.js', '仅供测试的内容'),
    ('references/nested/hidden.md', '仅供测试的内容'),
    pytest.param('references/check.md', '长' * 12000, id='combined-limit'),
    ('references/check.md', '    '),
])
def test_extra_files(tmp_path, extra, body):
    org = uuid4()
    write(tmp_path, org, 'skills/review/SKILL.md', MARKDOWN)
    write(tmp_path, org, 'skills/review/' + extra, body)
    invalid(tmp_path, org)


def test_duplicate_agent_and_team_keys(tmp_path):
    org = uuid4()
    write(tmp_path, org, 'experts/writer/EXPERT.md', MARKDOWN)
    write(tmp_path, org, 'teams/writer/team.json', '{"name":"团队","members":["other"],"instructions":"要求"}')
    assert 'teams/writer' in invalid(tmp_path, org)


def test_bounded_reads(tmp_path, monkeypatch):
    org = uuid4()
    write(tmp_path, org, 'skills/writer/SKILL.md', MARKDOWN)
    write(tmp_path, org, 'experts/writer/EXPERT.md', MARKDOWN)
    assert len(scan(tmp_path, org)) == 2
    with monkeypatch.context() as patch:
        patch.setattr(catalog_folders, 'MAX_SOURCES', 1)
        invalid(tmp_path, org)
    with monkeypatch.context() as patch:
        patch.setattr(catalog_folders, 'MAX_TOTAL_BYTES', len(MARKDOWN.encode()) + 1)
        invalid(tmp_path, org)
    for index in range(21):
        write(tmp_path, org, f'skills/writer/references/{index}.txt', '正文')
    invalid(tmp_path, org)


def test_hard_link_is_rejected(tmp_path):
    org = uuid4()
    source = write(tmp_path, uuid4(), 'skills/review/SKILL.md', MARKDOWN)
    folder = tmp_path / str(org) / 'skills' / 'review'
    folder.mkdir(parents=True)
    os.link(source, folder / 'SKILL.md')
    assert 'skills/review/SKILL.md' in invalid(tmp_path, org)


@pytest.mark.parametrize('level', ['org', 'entry', 'resource'])
def test_redirected_path_is_rejected(tmp_path, level):
    org = uuid4()
    external_org = uuid4()
    source = write(tmp_path, external_org, 'skills/review/SKILL.md', MARKDOWN)
    destination = tmp_path / str(org)
    if level == 'org':
        target = tmp_path / str(external_org)
    else:
        folder = destination / 'skills' / 'review'
        folder.mkdir(parents=True)
        if level == 'entry':
            destination, target = folder / 'SKILL.md', source
        else:
            write(tmp_path, org, 'skills/review/SKILL.md', MARKDOWN)
            destination, target = folder / 'references', source.parent
    try:
        destination.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        if getattr(exc, 'winerror', None) != 1314:
            raise
        # 普通 Windows 用户可创建目录联接，同样属于必须拒绝的重解析点。
        import _winapi
        _winapi.CreateJunction(str(target if target.is_dir() else target.parent), str(destination))
        assert destination.is_junction()
    invalid(tmp_path, org)
