"""验证能力包预览与导入的组织权限、冲突检查、原件保留和执行快照。"""
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelCallError
from app.models.catalog import Agent, CapabilityLibrary, Skill
from app.models.entities import Conversation
from app.modules.agents import loop_tools
from app.services import definition_catalog as definitions
from app.services import chat_skills


# 在内存中组装可配置依赖项的专家能力包。
def bundle(*, name='test-role', dependency=False, skill=True) -> bytes:
    manifest = {'name': name, 'version': '1.0.0', 'expertType': 'agent', 'agentName': 'writer',
                'agents': ['./agents/writer.md'], 'skills': ['./skills/research'] if skill else [],
                'profession': {'zh': '测试写作专家'}}
    if dependency:
        manifest['dependencies'] = {'mcpServers': ['unknown-required-server']}
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('.codebuddy-plugin/plugin.json', json.dumps(manifest))
        archive.writestr('agents/writer.md', '---\nname: writer\ndescription: Write from evidence\n---\n只根据材料提供写作建议。')
        if skill:
            archive.writestr('skills/research/SKILL.md', '---\nname: research\ndescription: Evidence workflow\n---\n按 references/rules.md 核对证据。')
            archive.writestr('skills/research/references/rules.md', '必须标明真实来源，不编造引文。')
    return output.getvalue()


# 上传包进行预检并返回响应，供断言解析结果与内容哈希。
def preview(client, data, namespace='test-package'):
    return client.post('/api/v1/admin/capability-packages/preview', files={'file': ('expert.zip', data, 'application/zip')},
                       data={'namespace': namespace})


# 按需先预检取得哈希，再提交对应命名空间的导入请求。
def import_package(client, data, namespace='test-package', *, enable=True, sha=None):
    if sha is None:
        response = preview(client, data, namespace)
        assert response.status_code == 200, response.text
        sha = response.json()['package']['sha256']
    return client.post('/api/v1/admin/capability-packages', files={'file': ('expert.zip', data, 'application/zip')},
        data={'namespace': namespace, 'expected_sha256': sha, 'enable': str(enable).lower()})


# 验证仅组织管理员可导入，且导入后保留原始包。
def test_import_is_org_scoped_admin_only_and_retains_original(environment):
    admin = environment.client('one_admin')
    member = environment.client('one_member')
    other = environment.client('two_admin')
    data = bundle()
    assert preview(member, data).status_code == 403
    first = import_package(admin, data)
    assert first.status_code == 201, first.text
    result = first.json()
    assert len(result['agents']) == 1 and len(result['skills']) == 1
    assert admin.get('/api/v1/admin/capability-packages/' + result['package']['id'] + '/archive').content == data
    assert member.get('/api/v1/admin/capability-packages').status_code == 403
    assert other.get('/api/v1/admin/capability-packages/' + result['package']['id'] + '/archive').status_code == 404
    assert other.get('/api/v1/admin/capability-packages').json()['items'] == []
    repeat = import_package(admin, data)
    assert repeat.status_code == 201 and repeat.json()['reused']
    assert repeat.json()['agents'][0]['id'] == result['agents'][0]['id']


def test_expert_package_skills_are_scoped_to_their_expert(environment, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    actor = environment.accounts['one_member']
    result = import_package(admin, bundle()).json()
    skill = result['skills'][0]
    skill_id = UUID(skill['id'])
    conversation = member.post('/api/v1/conversations', json={'title': '已有技能会话'}).json()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as output:
        output.writestr('SKILL.md', '---\nname: standalone-method\ndescription: Standalone workflow\n---\n独立方法。')
    standalone = import_package(admin, archive.getvalue(), namespace='standalone-method').json()['skills'][0]
    with Session(owner_engine) as db, db.begin():
        row = db.get(Skill, skill_id)
        assert not row.is_visible and row.is_enabled
        # 复现旧版本的显示、收藏和会话绑定数据。
        row.is_visible = True
        db.add(CapabilityLibrary(org_id=actor.org_id, owner_id=actor.member_id, skill_id=skill_id, added_version=1))
        db.get(Conversation, UUID(conversation['id'])).skill_id = skill_id
        _, _, public_skills = loop_tools.available(db, actor.org_id, {'skills:use'})
        assert skill['key'] not in {item['key'] for item in public_skills}
        action = SimpleNamespace(action='tool', name='load_skill', arguments={'skill_key': skill['key']})
        run = SimpleNamespace(org_id=actor.org_id, request={})
        with pytest.raises(ModelCallError, match='能力不存在'):
            loop_tools.validate_action(db, run, action, {'skills:use'})

    for rows in (member.get('/api/v1/skills').json(),
                 member.get('/api/v1/conversations/options').json()['skills'],
                 admin.get('/api/v1/admin/skills').json()['items']):
        ids = {item['id'] for item in rows}
        assert skill['id'] not in ids and standalone['id'] in ids
    library = '/api/v1/capability-library'
    assert member.get(library).json()['items'] == []
    assert member.post(f'{library}/skills/{skill["id"]}').status_code == 409
    assert member.post(f'{library}/skills/{standalone["id"]}').status_code == 200
    assert member.post('/api/v1/conversations', json={'skill_id': skill['id']}).status_code == 404
    old = member.get(f'/api/v1/conversations/{conversation["id"]}').json()['selected_skill']
    assert not old['chat_available'] and '随专家包使用' in old['chat_unavailable_reason']
    assert member.patch(f'/api/v1/conversations/{conversation["id"]}/skill', json={'skill_id': None}).status_code == 200
    assert admin.post('/api/v1/admin/agents', json={'key': 'different-expert', 'name': '其他专家',
        'executor_key': 'workbuddy', 'instructions': '测试跨包关联', 'is_enabled': True,
        'skill_ids': [skill['id']]}).json()['error']['code'] == 'SKILL_PACKAGE_SCOPE'


# 验证哈希或命名空间冲突时不会覆盖已有内容。
def test_hash_and_namespace_conflicts_do_not_overwrite(environment):
    admin = environment.client('one_admin')
    data = bundle()
    assert import_package(admin, data, sha='0' * 64).status_code == 409
    first = import_package(admin, data).json()
    different = bundle(name='other-source')
    response = import_package(admin, different)
    assert response.status_code == 409
    assert admin.get('/api/v1/admin/capability-packages').json()['items'][0]['sha256'] == first['package']['sha256']


# 验证运行快照冻结资源，没有技能的角色仍可运行。
def test_snapshot_freezes_resources_and_zero_skill_roles_are_runnable(environment):
    admin = environment.client('one_admin')
    result = import_package(admin, bundle()).json()
    actor = environment.accounts['one_admin']
    with SessionFactory.begin() as db:
        set_memory_scope(db, actor.org_id, actor.member_id)
        row = db.get(Agent, UUID(result['agents'][0]['id']))
        skill = db.get(Skill, UUID(result['skills'][0]['id']))
        saved = definitions.snapshot(db, row, {'skills:use'})
        frozen_skill = chat_skills.freeze(skill)
        assert saved['package']['agent_name'] == 'writer'
        assert saved['package']['agents'][0]['instructions'] == row.instructions
        assert saved['package']['resources']['skills/research/references/rules.md'].startswith('必须')
        assert frozen_skill['base_path'] == 'skills/research'
        assert 'skills/research/references/rules.md' in frozen_skill['resources']
        row.instructions = '后续修改不应改变已提交快照'
        assert saved['instructions'] != row.instructions
    empty = import_package(admin, bundle(name='no-skill', skill=False), namespace='zero-skill')
    assert empty.status_code == 201, empty.text
    cards = environment.client('one_member').get('/api/v1/agents/catalog').json()['items']
    assert empty.json()['agents'][0]['key'] in {item['key'] for item in cards}


# 验证切换启用状态不能绕过必需依赖。
def test_required_dependencies_cannot_be_enabled_by_toggle(environment):
    admin = environment.client('one_admin')
    data = bundle(dependency=True)
    response = preview(admin, data)
    assert response.status_code == 200 and response.json()['blockers']
    assert import_package(admin, data).status_code == 422
    result = import_package(admin, data, enable=False)
    assert result.status_code == 201, result.text
    ident = result.json()['agents'][0]['id']
    detail = admin.get('/api/v1/admin/agents/' + ident).json()
    enabled = admin.patch('/api/v1/admin/agents/' + ident, json={'expected_version': detail['version'], 'is_enabled': True})
    assert enabled.status_code == 422


# 验证导入真实写作专家后保留其身份及无技能配置。
def test_real_writing_expert_import_preserves_identity_and_no_skill(environment):
    path = Path(__file__).resolve().parents[2] / 'artifacts/workbuddy-integration/writing-expert-original.zip'
    admin = environment.client('one_admin')
    result = import_package(admin, path.read_bytes(), namespace='writing-guide')
    assert result.status_code == 201, result.text
    value = result.json()
    assert value['package']['name'] == 'thesis-writing-guide' and value['package']['version'] == '1.0.0'
    assert value['skills'] == []
    detail = admin.get('/api/v1/admin/agents/' + value['agents'][0]['id']).json()
    assert detail['source_name'] == 'thesis-writing-guide' and '选题' in detail['instructions']


def test_catalog_localizes_imported_display_and_limits_avatar_access(environment):
    raw = (Path(__file__).resolve().parents[2] / 'artifacts/workbuddy-paper-reviewer/paper-review-1.0.0.zip').read_bytes()
    admin, member = environment.client('one_admin'), environment.client('one_member')
    response = import_package(admin, raw, namespace='paper-review')
    assert response.status_code == 201, response.text
    agent = response.json()['agents'][0]
    path = '/api/v1/agents/catalog/' + agent['key']
    card = member.get(path).json()
    assert card['presentation']['description'].startswith('核心期刊外审经验')
    assert card['presentation']['alias'] == 'Horizon'
    assert card['presentation']['author'] == 'Horizon215'
    assert card['presentation']['source_version'] == '1.0.0'
    assert card['presentation']['category_label'] == '内容创作'
    assert member.get('/api/v1/agents/catalog', params={'q': '五维体检'}).json()['items'][0]['key'] == agent['key']
    avatar = member.get(path + '/avatar')
    assert avatar.status_code == 200 and avatar.headers['Content-Type'] == 'image/png'
    assert avatar.content.startswith(b'\x89PNG\r\n\x1a\n')
    assert environment.client('two_admin').get(path + '/avatar').status_code == 404
    assert environment.client('one_auditor').get(path + '/avatar').status_code == 403
    update = admin.patch('/api/v1/admin/agents/' + agent['id'],
        json={'expected_version': 1, 'description': '组织编辑的审校范围。', 'is_visible': False})
    assert update.status_code == 200, update.text
    assert member.get(path + '/avatar').status_code == 404
    shown = admin.patch('/api/v1/admin/agents/' + agent['id'], json={'expected_version': 2, 'is_visible': True})
    assert shown.status_code == 200, shown.text
    assert member.get(path).json()['presentation']['description'] == '组织编辑的审校范围。'


# 验证所有收集的归档均可导入，且定义仍能管理。
def test_all_collected_archives_import_and_definitions_remain_manageable(environment):
    from tests.test_workbuddy_package_parser import _real_archives
    admin = environment.client('one_admin')
    paths = _real_archives()
    assert len(paths) >= 9
    for index, path in enumerate(paths):
        raw = path.read_bytes()
        response = import_package(admin, raw, namespace=f'real-package-{index}')
        assert response.status_code == 201, (path.name, response.text)
        imported = response.json()
        download = admin.get('/api/v1/admin/capability-packages/' + imported['package']['id'] + '/archive')
        assert download.content == raw
        assert imported['agents'] or imported['skills']
        for kind in ('agents', 'skills'):
            for item in imported[kind]:
                changed = admin.patch(f'/api/v1/admin/{kind}/{item["id"]}',
                    json={'expected_version': 1, 'is_visible': False})
                assert changed.status_code == 200, (path.name, item['key'], changed.text)
