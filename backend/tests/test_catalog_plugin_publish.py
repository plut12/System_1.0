"""在隔离组织中通过目录同步 API 验证 WorkBuddy 包的发布、权限和版本。"""
import hashlib
import json
from pathlib import Path
import shutil
from uuid import UUID, uuid4

import pytest
from PIL import Image
from sqlalchemy.orm import Session

from app.models.catalog import ExpertRelease, Skill
from app.models.tasks import TaskRun
from app.modules.agents import loop_tools
from app.modules.workbuddy.runtime import child_instructions, role_policy
from app.services.expert_releases import member_profile
from scripts.export_catalog_plugins import export_catalog
from tests.test_catalog_folders import actions, data, definitions, preview, publish, skill, write
from tests.test_catalog_folders import folder as folder
from tests.test_chat_runs import configured

pytestmark = pytest.mark.current_experts

CATALOG = '/api/v1/agents/catalog'
PACKAGES = '/api/v1/admin/capability-packages'
REFERENCE = 'skills/method/references/guide.md'
EXAMPLES = Path(__file__).resolve().parents[2] / 'examples'


def plugin(root, key, *, team=False, blocked=False):
    """目录标识、包名和负责人名称各不相同，验证各自的用途。"""
    base = root / 'plugins' / key
    manifest = {
        'name': 'review-bundle', 'version': '1.0.0', 'agentName': 'lead',
        'expertType': 'team' if team else 'agent', 'displayName': {'zh': '审校'},
        'agents': ['./agents/lead.md'], 'skills': ['./skills/method'],
        'avatar': './avatars/expert.png',
    }
    if team:
        manifest['teamInfo'] = {'leadAgent': 'lead', 'memberAgents': ['reviewer']}
        manifest['agents'].append('./agents/reviewer.md')
        write(base, 'agents/reviewer.md', '---\nname: reviewer\n---\n检查数字。')
    if blocked:
        manifest['dependencies'] = {'connectors': ['unsupported']}
    write(base, '.codebuddy-plugin/plugin.json', json.dumps(manifest))
    write(base, 'agents/lead.md', '---\nname: lead\nskills: [method]\n---\n汇总审校结果。')
    write(base, 'skills/method/SKILL.md', '---\nname: method\n---\n按参考资料核对来源。')
    write(base, REFERENCE, '参考资料第一版')
    (base / 'avatars').mkdir(exist_ok=True)
    Image.new('RGB', (4, 4), 'blue').save(base / 'avatars' / 'expert.png')
    return base


def test_plugin_publish_preserves_archive_avatar_and_private_skill(environment, folder):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    plugin(folder, 'editor')
    plan = preview(admin)
    assert actions(plan) == {'editor': 'create'}
    info = plan['items'][0]['plugin']
    assert info['name'] == 'review-bundle' and info['entry'] == 'lead'
    assert info['skills'] == ['method'] and not info['blockers']
    assert not data(admin.get(PACKAGES))['items']
    assert not data(member.get(CATALOG))['items']
    assert data(publish(admin, plan))['published'] == 1

    card = data(member.get(CATALOG + '/editor'))
    assert card['expert_type'] == 'agent' and card['release_id']
    assert card['presentation']['source_version'] == info['version']
    avatar = member.get(CATALOG + '/editor/avatar', params={'release_id': card['release_id']})
    assert avatar.is_success and avatar.headers['content-type'] == 'image/png'
    agent = definitions(admin, 'agents')['editor']
    private_id, = agent['skill_ids']
    assert private_id not in {item['id'] for item in data(member.get('/api/v1/skills'))}
    assert private_id not in {item['id'] for item in definitions(admin, 'skills').values()}
    assert member.post('/api/v1/capability-library/skills/' + private_id).is_client_error
    archive = admin.get(f'{PACKAGES}/{agent["package_id"]}/archive')
    assert archive.is_success and hashlib.sha256(archive.content).hexdigest() == info['sha256']
    assert not data(environment.client('two_admin').get(CATALOG))['items']

    clean = preview(admin)
    assert actions(clean) == {'editor': 'unchanged'}
    assert data(publish(admin, clean))['published'] == 0
    assert len(data(admin.get(PACKAGES))['items']) == 1
    assert data(member.get(CATALOG + '/editor'))['release_id'] == card['release_id']


def test_plugin_team_pins_member_and_resource_across_updates_and_reverts(environment, folder, owner_engine):
    admin, member, model, _ = configured(environment, 'api')
    base = plugin(folder, 'editor-team', team=True)
    path = CATALOG + '/editor-team'
    plan = preview(admin)
    assert plan['items'][0]['plugin']['members'] == ['reviewer']
    assert data(publish(admin, plan))['published'] == 1
    original = data(member.get(path))
    assert original['expert_type'] == 'team' and len(original['members']) == 1
    assert [row['key'] for row in data(member.get(CATALOG))['items']] == ['editor-team']

    def create(card):
        return data(member.post('/api/v1/conversations', json={
            'agent_key': card['key'], 'expected_expert_release_id': card['release_id'],
            'model_config_id': model['id'], 'client_request_id': str(uuid4())}))

    first = create(original)
    # 只修改参考资料，包版本字段和主角色正文都不变。
    write(base, REFERENCE, '参考资料第二版')
    stale = preview(admin)
    assert actions(stale) == {'editor-team': 'update'}
    write(base, 'agents/reviewer.md', '---\nname: reviewer\n---\n检查日期。')
    assert publish(admin, stale).status_code == 409
    assert data(member.get(path))['release_id'] == original['release_id']
    assert data(publish(admin, preview(admin)))['published'] == 1
    revised = data(member.get(path))
    assert revised['id'] == original['id'] and revised['release_id'] != original['release_id']
    second = create(revised)

    plugin(folder, 'editor-team', team=True)
    assert preview(admin)['items'][0]['plugin']['sha256'] == plan['items'][0]['plugin']['sha256']
    assert data(publish(admin, preview(admin)))['published'] == 1
    restored = data(member.get(path))
    assert restored['id'] == original['id'] and restored['release_id'] != revised['release_id']
    assert actions(preview(admin)) == {'editor-team': 'unchanged'}

    # 新版、还原版上线后，两次历史会话仍可各自创建固定版本的任务。
    for chat, card, instruction, reference in (
        (first, original, '检查数字。', '参考资料第一版'),
        (second, revised, '检查日期。', '参考资料第二版'),
    ):
        task = data(member.post(f'/api/v1/conversations/{chat["id"]}/task-runs', json={
            'client_request_id': str(uuid4()), 'content': '核对材料',
            'expected_expert_release_id': card['release_id']}))
        with Session(owner_engine) as db:
            saved = db.get(TaskRun, UUID(task['id']))
            assert str(saved.expert_release_id) == card['release_id']
            profile = saved.request['_expert']
            role, = profile['package']['agents']
            assert role['source_name'] == 'reviewer' and role['instructions'] == instruction
            assert profile['package']['resources'][REFERENCE] == reference
            assert '按参考资料核对来源。' in role_policy(profile)
            assert '按参考资料核对来源。' not in child_instructions(member_profile(profile, role))
            _, roles, skills = loop_tools.available(db, saved.org_id, {'agents:use', 'skills:use'}, profile=profile)
            assert [item['key'] for item in roles] == [role['key']]
            assert [item['key'] for item in skills] == [profile['skills'][0]['key']]


def test_plugin_blocker_stops_whole_batch(environment, folder):
    admin = environment.client('one_admin')
    write(folder, 'experts/other/EXPERT.md', '---\nname: 其他专家\n---\n提供意见。')
    plugin(folder, 'editor', blocked=True)
    plan = preview(admin)
    assert not plan['can_publish'] and actions(plan)['editor'] == 'conflict'
    assert next(row for row in plan['items'] if row['key'] == 'editor')['plugin']['blockers']
    assert publish(admin, plan).is_client_error
    assert not definitions(admin, 'agents')
    assert not data(admin.get(PACKAGES))['items']


def test_legacy_folder_can_upgrade_same_expert_without_changing_identity(environment, folder):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    write(folder, 'experts/editor/EXPERT.md', '---\nname: 原专家\n---\n检查拼写。')
    assert data(publish(admin, preview(admin)))['published'] == 1
    original = data(member.get(CATALOG + '/editor'))
    (folder / 'experts' / 'editor').rename(folder.parent / 'previous-editor')
    plugin(folder, 'editor')
    plan = preview(admin)
    assert actions(plan) == {'editor': 'update'}
    assert data(publish(admin, plan))['published'] == 1
    current = data(member.get(CATALOG + '/editor'))
    assert current['id'] == original['id'] and current['release_id'] != original['release_id']
    assert current['presentation']['source_name'] == 'lead'
    assert actions(preview(admin)) == {'editor': 'unchanged'}


def test_moved_plugin_invalidates_preview(environment, folder):
    admin = environment.client('one_admin')
    plugin(folder, 'editor')
    before = preview(admin)
    (folder / 'plugins').rename(folder / 'experts')
    assert publish(admin, before).status_code == 409
    assert not definitions(admin, 'agents')
    assert data(publish(admin, preview(admin)))['published'] == 1


def test_plugin_and_public_skill_update_and_private_drift(environment, folder, owner_engine):
    admin = environment.client('one_admin')
    skill(folder)
    base = plugin(folder, 'editor')
    path = '.codebuddy-plugin/plugin.json'
    manifest = json.loads((base / path).read_text(encoding='utf-8'))
    manifest['haigong'] = {'publicSkills': ['check-source']}
    write(base, path, json.dumps(manifest))
    assert data(publish(admin, preview(admin)))['published'] == 2
    first = definitions(admin, 'agents')['editor']
    skill(folder, '第二次核对。')
    plan = preview(admin)
    assert actions(plan) == {'editor': 'update', 'check-source': 'update'}
    assert data(publish(admin, plan))['published'] == 2
    second = definitions(admin, 'agents')['editor']
    assert first['package_id'] == second['package_id'] and first['version'] == second['version']
    assert first['published_release_id'] != second['published_release_id']
    assert len(data(admin.get(PACKAGES))['items']) == 1
    skill(folder, '再更新。')
    pending = preview(admin)
    with Session(owner_engine) as db:
        profile = db.get(ExpertRelease, UUID(second['published_release_id'])).snapshot['profile']
        private, public = profile['skills']
        assert '第二次核对。' in public['instructions']
        assert '第二次核对。' not in role_policy(profile)
        db.get(Skill, UUID(private['id'])).version += 1
        db.commit()
    assert publish(admin, pending).status_code == 409
    assert actions(preview(admin))['editor'] == 'conflict'


def test_upgrade_all_examples_and_preload_only_for_declared_member(environment, folder, owner_engine):
    admin = environment.client('one_admin')
    shutil.copytree(EXAMPLES / 'catalog-folders', folder)
    assert data(publish(admin, preview(admin)))['published'] == 4
    prior = definitions(admin, 'agents')
    folder.rename(folder.parent / 'legacy')
    shutil.copytree(EXAMPLES / 'workbuddy-catalog', folder)
    plan = preview(admin)
    assert actions(plan) == {'report-writer': 'update', 'report-reviewer': 'update',
                             'report-team': 'update', 'evidence-check': 'unchanged'}
    assert data(publish(admin, plan))['published'] == 3
    current = definitions(admin, 'agents')
    # 管理员可以审计隐藏定义，成员目录只显示三个原入口。
    original_ids = {k: v['id'] for k, v in prior.items()}
    assert original_ids == {k: v['id'] for k, v in current.items() if v['is_visible']}
    assert len([v for v in current.values() if not v['is_visible']]) == 2
    member = environment.client('one_member')
    assert original_ids == {v['key']: v['id'] for v in data(member.get(CATALOG))['items']}
    assert not preview(admin)['can_publish']
    with Session(owner_engine) as db:
        release = db.get(ExpertRelease, UUID(current['report-team']['published_release_id']))
        profile = release.snapshot['profile']
        assert profile['team_execution'] == 'parallel'
        roles = {role['source_name']: member_profile(profile, role) for role in profile['package']['agents']}
        method = profile['skills'][0]['instructions']
        assert method in child_instructions(roles['report-reviewer'])
        assert method not in child_instructions(roles['report-writer'])
        assert method not in role_policy(profile)


def test_plugin_limits_preloaded_methods(environment, folder):
    admin = environment.client('one_admin')
    base = plugin(folder, 'editor')
    write(base, 'skills/method/SKILL.md', '---\nname: method\n---\n' + '核对' * 12001)
    plan = preview(admin)
    assert not plan['can_publish'] and '预载技能正文' in plan['items'][0]['reason']


def test_exported_legacy_packages_keep_public_links_and_pin_member_methods(environment, folder, owner_engine):
    admin = environment.client('one_admin')
    shutil.copytree(EXAMPLES / 'catalog-folders', folder)
    assert data(publish(admin, preview(admin)))['published'] == 4
    original = definitions(admin, 'agents')
    converted = export_catalog(folder, folder.parent / 'staging')
    folder.rename(folder.parent / 'original')
    converted.rename(folder)
    plan = preview(admin)
    assert actions(plan) == {'report-writer': 'update', 'report-reviewer': 'update',
                             'report-team': 'update', 'evidence-check': 'unchanged'}
    assert data(publish(admin, plan))['published'] == 3
    current = definitions(admin, 'agents')
    for key, previous in original.items():
        assert current[key]['id'] == previous['id']
        assert current[key]['instructions'] == previous['instructions']
        if key != 'report-team':
            assert current[key]['skill_ids'] == previous['skill_ids']
    with Session(owner_engine) as db:
        profile = db.get(ExpertRelease, UUID(current['report-team']['published_release_id'])).snapshot['profile']
        method = profile['skills'][0]['instructions']
        assert 'references/checklist.md' in method
        assert len(profile['package']['agents']) == 2
        for role in profile['package']['agents']:
            assert method in child_instructions(member_profile(profile, role))
    assert set(actions(preview(admin)).values()) == {'unchanged'}
    write(folder, 'skills/evidence-check/references/checklist.md', '再核对单位。')
    assert actions(preview(admin)) == {'report-writer': 'update', 'report-reviewer': 'update',
                                       'report-team': 'unchanged', 'evidence-check': 'update'}
