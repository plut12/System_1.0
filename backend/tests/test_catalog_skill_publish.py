"""通过组织目录同步 API 验证独立技能包的发布、资源读取及版本隔离。"""
from hashlib import sha256
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.catalog import ExpertRelease, SkillRelease
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from app.modules.agents.loop_contracts import LoopAction
from app.services import skill_releases
from tests.test_catalog_folders import actions, assert_conflict, data, definitions, preview, publish, skill, write
from tests.test_catalog_folders import folder as folder
from tests.test_chat_runs import configured

pytestmark = pytest.mark.current_experts

SKILLS = '/api/v1/skills'
PACKAGES = '/api/v1/admin/capability-packages'
GUIDE = 'references/section/guide.md'
TEMPLATE = 'templates/demo.md'
SCRIPT = 'scripts/demo.py'
FIRST = '第一版指南，复核数字。'
SECOND = '第二版指南，复核日期。'


def package(folder, key='check-source', *, blocked=False):
    """目录名与包内名称分离，源工具声明不直接授予权限。"""
    base = folder / 'skills' / key
    extra = 'user-invocable: false\n' if blocked else ''
    write(base, 'SKILL.md', '---\nname: sample-method\ndisplay_name: 资料复核\nversion: 1.2.0\n'
          'description: 核验所给资料。\nallowed-tools: [Read, Bash]\n'
          f'{extra}---\n按指南核对资料，按模板整理结果。')
    write(base, GUIDE, FIRST)
    write(base, TEMPLATE, '表格模板正文。')
    write(base, SCRIPT, 'raise RuntimeError("archived only")\n')
    Image.new('RGB', (4, 4), 'blue').save(base / '_icon.png')
    return base


def expert(folder):
    write(folder, 'experts/editor/EXPERT.md', '---\nname: 审校专家\nskills: [check-source]\n---\n核实来源。')


def test_skill_package_publishes_archive_icon_and_only_indexed_text(environment, folder, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    other = environment.client('two_admin')
    base = package(folder)
    plan = preview(admin)
    assert actions(plan) == {'check-source': 'create'} and plan['can_publish']
    entry, = plan['items']
    info = entry['skill_package']
    assert entry['name'] == '资料复核' and info['name'] == 'sample-method'
    assert info['version'] == '1.2.0' and info['file_count'] == 5 and info['has_icon']
    assert set(info['resources']) == {GUIDE, TEMPLATE} and info['scripts'] == 1
    assert info['warnings'] and not info['blockers']
    assert FIRST not in str(plan) and 'archived only' not in str(plan)
    assert not data(admin.get(PACKAGES))['items']
    assert 'check-source' not in definitions(admin, 'skills')
    assert publish(member, plan).status_code == 403
    assert data(publish(admin, plan))['published'] == 1

    row = definitions(admin, 'skills')['check-source']
    assert row['is_visible'] and row['is_enabled'] and row['uses_releases']
    assert row['source_name'] == 'sample-method' and row['package_id']
    detail = f'{SKILLS}/{row["id"]}'
    card = data(member.get(detail))
    assert card['name'] == entry['name'] and card['release_id'] == row['active_release_id']
    assert card['source_version'] == info['version'] and card['usage_modes'] == ['plan']
    assert card['has_icon'] is True
    assert card['runtime']['mode'] == 'tool_guided'
    assert card['runtime']['required_tool_keys'] == ['read_package_resource']
    assert not card['runtime']['optional_tool_keys'] and card['runtime']['max_attachments'] == 0
    assert {item['path'] for item in card['runtime']['resources']} == {GUIDE, TEMPLATE}
    assert row['id'] in {item['id'] for item in data(member.get(SKILLS + '/catalog'))['items']}
    assert FIRST not in str(card) and 'archived only' not in str(card)
    params = {'release_id': card['release_id']}
    icon = member.get(detail + '/icon', params=params)
    assert icon.is_success and icon.headers['content-type'] == 'image/png'
    assert other.get(detail + '/icon', params=params).is_client_error
    assert other.get(detail).status_code == 404
    path = f'{PACKAGES}/{row["package_id"]}/archive'
    assert member.get(path).is_client_error and other.get(path).is_client_error
    archive = admin.get(path)
    assert archive.is_success and sha256(archive.content).hexdigest() == info['sha256']
    with ZipFile(BytesIO(archive.content)) as files:
        for name in ('SKILL.md', GUIDE, TEMPLATE, SCRIPT, '_icon.png'):
            assert files.read(name) == (base / name).read_bytes()

    with Session(owner_engine) as db:
        release = db.get(SkillRelease, UUID(card['release_id']))
        saved = skill_releases.snapshot(release)
        assert set(saved['required_permissions']) == {'agents:use', 'skills:use'}
        assert FIRST not in str(saved) and '表格模板正文' not in str(saved) and 'archived only' not in str(saved)
        assert skill_releases.resource(db, release.org_id, saved, GUIDE)['content'] == FIRST
        assert skill_releases.resource(db, release.org_id, saved, TEMPLATE)['content'] == '表格模板正文。'
        for name in (SCRIPT, 'SKILL.md', '_icon.png', 'references/missing.md', 'references/../SKILL.md'):
            with pytest.raises(ModelCallError):
                skill_releases.resource(db, release.org_id, saved, name)
        with pytest.raises(ModelCallError):
            skill_releases.resource(db, environment.accounts['two_admin'].org_id, saved, GUIDE)
        with pytest.raises(ModelCallError):
            skill_releases.resource(db, release.org_id, {**saved, 'sha256': '0' * 64}, GUIDE)
    clean = preview(admin)
    assert actions(clean) == {'check-source': 'unchanged'}
    assert data(publish(admin, clean))['published'] == 0
    assert len(data(admin.get(PACKAGES))['items']) == 1


def test_reference_only_change_republishes_expert_and_pins_old_task(environment, folder, owner_engine):
    admin, member, _, conversation = configured(environment, 'api')
    base = package(folder)
    expert(folder)
    initial = preview(admin)
    assert data(publish(admin, initial))['published'] == 2
    first = definitions(admin, 'skills')['check-source']
    old_agent = definitions(admin, 'agents')['editor']
    selection = {'kind': 'skill', 'definition_id': first['id'], 'key': first['key'],
                 'version': first['version'], 'release_id': first['active_release_id']}
    task = data(member.post(f'/api/v1/conversations/{conversation}/task-runs', json={
        'content': '核对报告数据', 'selection': selection, 'client_request_id': str(uuid4())}))
    write(base, GUIDE, SECOND)
    stale = preview(admin)
    assert actions(stale) == {'check-source': 'update', 'editor': 'update'}
    write(base, GUIDE, '预览后临时变更。')
    assert publish(admin, stale).status_code == 409
    assert definitions(admin, 'skills')['check-source']['active_release_id'] == first['active_release_id']
    assert len(data(admin.get(PACKAGES))['items']) == 1
    write(base, GUIDE, SECOND)
    assert data(publish(admin, preview(admin)))['published'] == 2
    second = definitions(admin, 'skills')['check-source']
    new_agent = definitions(admin, 'agents')['editor']
    assert first['id'] == second['id'] and first['package_id'] != second['package_id']
    assert first['active_release_id'] != second['active_release_id']
    assert member.get(f"{SKILLS}/{first['id']}/icon",
                      params={'release_id': first['active_release_id']}).status_code == 404
    assert old_agent['id'] == new_agent['id'] and old_agent['version'] == new_agent['version']
    assert old_agent['published_release_id'] != new_agent['published_release_id']

    # 回到第一份文件内容也要形成新发布，历史任务和专家继续读取自己绑定的资源。
    write(base, GUIDE, FIRST)
    restored = preview(admin)
    assert restored['items'][0]['skill_package']['sha256'] == initial['items'][0]['skill_package']['sha256']
    assert data(publish(admin, restored))['published'] == 2
    third = definitions(admin, 'skills')['check-source']
    assert first['id'] == third['id'] and third['active_release_id'] not in {
        first['active_release_id'], second['active_release_id']}
    assert set(actions(preview(admin)).values()) == {'unchanged'}

    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(task['id']))
        assert run.request['_selection']['action'] == 'skill_workflow'
        action = LoopAction(action='tool', name='read_package_resource', summary='读取原始指南',
                            arguments={'skill_key': first['key'], 'path': GUIDE})
        with pytest.raises(ModelCallError):
            loop_tools.validate_action(db, run, action, {'agents:use'})
        args = loop_tools.validate_action(db, run, action, {'agents:use', 'skills:use'})
        assert args['_versioned_resource'] and args['_skill']['release_id'] == first['active_release_id']
        assert skill_releases.resource(db, run.org_id, args['_skill'], GUIDE)['content'] == FIRST
        for agent, row, text in ((old_agent, first, FIRST), (new_agent, second, SECOND)):
            profile = db.get(ExpertRelease, UUID(agent['published_release_id'])).snapshot['profile']
            assert set(profile['tool_keys']) == {'load_skill', 'read_package_resource'}
            saved, = profile['skills']
            assert saved['release_id'] == row['active_release_id']
            assert skill_releases.resource(db, run.org_id, saved, GUIDE)['content'] == text

    url = f'/api/v1/admin/skills/{first["id"]}/releases/{first["active_release_id"]}/revoke'
    data(admin.post(url, json={'expected_active_release_id': third['active_release_id'], 'reason': '撤回旧指南'}))
    with Session(owner_engine) as db:
        run = db.get(TaskRun, UUID(task['id']))
        with pytest.raises(ModelCallError) as invalid:
            skill_releases.resource(db, run.org_id, run.request['_selection']['_skill'], GUIDE)
        assert invalid.value.code == 'SKILL_RELEASE_REVOKED'


def test_old_skill_upgrades_in_place_and_manual_rollback_is_preserved(environment, folder):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    skill(folder)
    assert data(publish(admin, preview(admin)))['published'] == 1
    original = definitions(admin, 'skills')['check-source']
    detail = f'{SKILLS}/{original["id"]}'
    assert 'ask' in data(member.get(detail))['usage_modes']
    package(folder)
    plan = preview(admin)
    assert actions(plan) == {'check-source': 'update'}
    assert data(publish(admin, plan))['published'] == 1
    current = definitions(admin, 'skills')['check-source']
    assert current['id'] == original['id'] and current['package_id']
    assert current['active_release_id'] != original['active_release_id']
    assert actions(preview(admin)) == {'check-source': 'unchanged'}
    url = f'/api/v1/admin/skills/{original["id"]}/releases/{original["active_release_id"]}/activate'
    data(admin.post(url, json={'expected_active_release_id': current['active_release_id']}))
    assert_conflict(admin, 'check-source')
    card = data(member.get(detail))
    assert card['release_id'] == original['active_release_id'] and 'ask' in card['usage_modes']


def test_same_source_name_in_distinct_directories_keeps_separate_releases(environment, folder):
    admin = environment.client('one_admin')
    package(folder, 'method-one')
    other = package(folder, 'method-two')
    assert data(publish(admin, preview(admin)))['published'] == 2
    rows = definitions(admin, 'skills')
    first, second = rows['method-one'], rows['method-two']
    assert first['source_name'] == second['source_name'] == 'sample-method'
    assert first['id'] != second['id'] and first['package_id'] != second['package_id']
    # 手工 ZIP 按源名称匹配升级目标时，不得选中任一目录管理的版本。
    upload = BytesIO()
    with ZipFile(upload, 'w') as archive:
        archive.writestr('SKILL.md', (other / 'SKILL.md').read_bytes())
    incoming = data(admin.post(PACKAGES + '/preview', files={'file': ('method.zip', upload.getvalue())}))
    assert incoming['package']['name'] == 'sample-method' and not incoming.get('source_match')
    write(other, TEMPLATE, '另一目录的模板。')
    plan = preview(admin)
    assert actions(plan) == {'method-one': 'unchanged', 'method-two': 'update'}
    assert data(publish(admin, plan))['published'] == 1
    refreshed = definitions(admin, 'skills')
    assert refreshed['method-one']['active_release_id'] == first['active_release_id']
    assert refreshed['method-two']['active_release_id'] != second['active_release_id']


def test_skill_without_readable_resources_keeps_ask_and_plan(environment, folder, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    base = folder / 'skills' / 'quick-note'
    write(base, 'SKILL.md', '---\nname: quick-note\ndisplay_name: 快速笔记\nversion: 2.1.0\n---\n简要概述。')
    write(base, 'README.md', '仅供查看的安装说明。')
    plan = preview(admin)
    assert plan['items'][0]['skill_package']['resources'] == []
    assert data(publish(admin, plan))['published'] == 1
    row = definitions(admin, 'skills')['quick-note']
    card = data(member.get(f'{SKILLS}/{row["id"]}'))
    assert card['usage_modes'] == ['ask', 'plan'] and not card.get('runtime')
    with Session(owner_engine) as db:
        release = db.get(SkillRelease, UUID(card['release_id']))
        saved = skill_releases.snapshot(release)
        assert saved['instructions'] == '简要概述。' and not saved.get('resource_index')
        with pytest.raises(ModelCallError):
            skill_releases.resource(db, release.org_id, saved, 'README.md')


def test_long_instructions_and_guide_read_back_losslessly_by_part(environment, folder, owner_engine):
    admin = environment.client('one_admin')
    base = folder / 'skills' / 'long-method'
    body = '核对🔍' * 7200 + '尾部待核。'
    guide = '检查🔍纸' * 2000 + '参考结尾。'
    write(base, 'SKILL.md', f'---\nname: long-method\nversion: 1.2.0\n---\n{body}')
    write(base, GUIDE, guide)
    plan = preview(admin)
    info = plan['items'][0]['skill_package']
    assert info['warnings'] and not info['blockers']
    assert data(publish(admin, plan))['published'] == 1
    row = definitions(admin, 'skills')['long-method']
    with Session(owner_engine) as db:
        release = db.get(SkillRelease, UUID(row['active_release_id']))
        saved = skill_releases.snapshot(release)
        assert '尾部待核' not in str(saved) and '参考结尾' not in str(saved)
        index = saved['resource_index']
        assert [part['path'] for part in index] == info['resources']
        for name, original in (('SKILL.md', body), (GUIDE, guide)):
            parts = [part for part in index if part['archive_path'] == name]
            assert len(parts) > 1
            prefix = original[:parts[0]['start']]
            if name == 'SKILL.md':
                assert prefix and saved['instructions'].startswith(prefix)
            else:
                assert not prefix
            rebuilt = prefix
            for part in parts:
                result = skill_releases.resource(db, release.org_id, saved, part['path'])
                raw = result['content'].encode()
                assert 0 < len(raw) == part['size'] <= 16000
                assert sha256(raw).hexdigest() == part['sha256']
                rebuilt += result['content']
            assert rebuilt == original
            with pytest.raises(ModelCallError):
                skill_releases.resource(db, release.org_id, saved, name)


def test_delegated_directory_member_receives_complete_method_without_tools(environment, folder, owner_engine):
    admin = environment.client('one_admin')
    base = package(folder)
    body = '核' * 17000 + '最后一步。'
    write(base, 'SKILL.md', f'---\nname: sample-method\nversion: 1.0.0\n---\n{body}')
    expert(folder)
    write(folder, 'teams/review-team/team.json',
          '{"name":"复核组","instructions":"综合成员意见。","members":["editor"]}')
    assert data(publish(admin, preview(admin)))['published'] == 3
    team = definitions(admin, 'agents')['review-team']
    with Session(owner_engine) as db:
        profile = db.get(ExpertRelease, UUID(team['published_release_id'])).snapshot['profile']
        member, = profile['team_members']
        method, = member['folder_methods']
        assert method['instructions'].startswith(body)
        assert FIRST in method['instructions'] and '表格模板正文。' in method['instructions']
        assert 'archived only' not in str(member) and 'read_package_resource' not in method['instructions']
        assert 'tool_keys' not in member
    write(base, GUIDE, '长' * 8000)
    assert_conflict(admin, 'review-team')
    assert definitions(admin, 'agents')['review-team']['published_release_id'] == team['published_release_id']


def test_non_invocable_skill_blocks_entire_batch(environment, folder):
    admin = environment.client('one_admin')
    package(folder, blocked=True)
    expert(folder)
    package(folder, 'other-method')
    plan = assert_conflict(admin, 'check-source', 'editor')
    entry = next(item for item in plan['items'] if item['key'] == 'check-source')
    assert entry['skill_package']['blockers']
    assert not data(admin.get(PACKAGES))['items']
    assert 'other-method' not in definitions(admin, 'skills')
    assert 'editor' not in definitions(admin, 'agents')


def test_failure_publishing_dependent_expert_rolls_back_package(environment, folder):
    admin = environment.client('one_admin')
    package(folder)
    expert(folder)
    plan = preview(admin)

    def reject_expert(session, _context, _instances):
        if any(isinstance(row, ExpertRelease) and row.org_id == environment.accounts['one_admin'].org_id
               for row in session.new):
            fail(409, 'TEST_EXPERT_CONFLICT', '模拟专家发布失败')

    event.listen(Session, 'before_flush', reject_expert)
    try:
        result = publish(admin, plan)
        assert result.status_code == 409 and result.json()['error']['code'] == 'TEST_EXPERT_CONFLICT'
    finally:
        event.remove(Session, 'before_flush', reject_expert)
    assert not data(admin.get(PACKAGES))['items']
    assert 'check-source' not in definitions(admin, 'skills')
    assert 'editor' not in definitions(admin, 'agents')
    assert data(publish(admin, plan))['published'] == 2
