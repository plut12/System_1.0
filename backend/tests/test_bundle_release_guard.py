"""内置专家从目录升级，普通版本入口保留历史、激活和撤回。"""
import json
import shutil
from uuid import UUID, uuid4

import pytest

from app.core.db import SessionFactory, set_memory_scope
from app.models.catalog import Agent
from app.modules.agents.bundled_experts import GROUPS
from app.services import expert_releases
from tests.test_bundled_experts import preview as bundle_preview, publish as bundle_publish
from tests.test_expert_releases import new_agent, ok, preview
from tests.test_workbuddy_package_parser import archive

pytestmark = pytest.mark.current_experts


def assert_managed(admin, path, group):
    history = ok(admin.get(path))
    reason = history['publish_block_reason']
    assert '目录同步' in reason and GROUPS.get(group, group) in reason
    # 默认版可能不在本页，分页不改变归属。
    assert ok(admin.get(path + '?page=2'))['publish_block_reason'] == reason
    active = next(item for item in history['items'] if item['is_current'])
    body = {'expected_version': active['definition_revision'], 'tool_keys': active['tool_keys']}
    for response in (admin.post(path + '/preview', json=body),
                     admin.post(path, json={**body, 'tool_keys': [], 'client_request_id': str(uuid4()),
                                           'expected_dependency_digest': '0' * 64})):
        error = ok(response, 409)['error']
        assert error['code'] == 'EXPERT_BUNDLE_MANAGED' and error['message'] == reason
    assert ok(admin.get(path)) == history
    return active


def test_bundle_release_guard_preserves_tools_and_history(environment):
    admin = environment.client('one_admin')
    member = environment.client('one_member')
    ok(bundle_publish(admin, 'research', bundle_preview(admin, 'research')))
    card = ok(member.get('/api/v1/agents/catalog/project-analysis'))
    path = f'/api/v1/admin/agents/{card["id"]}/releases'
    assert member.get(path).status_code == 403
    assert environment.client('two_admin').get(path).status_code == 404
    active = assert_managed(admin, path, 'research')
    assert 'research_rate' in active['tool_keys']
    # 归档的包名、入口和类型均匹配，仍须拒绝将它作为内置专家的手工修订。
    packages = '/api/v1/admin/capability-packages'
    key = card['key']
    revision = archive({
        '.codebuddy-plugin/plugin.json': json.dumps({'name': key, 'version': '2.0.0', 'expertType': 'agent',
            'agentName': key, 'agents': [f'./agents/{key}.md'], 'skills': []}),
        f'agents/{key}.md': f'---\nname: {key}\ndescription: 独立修订\n---\n核查摘录。',
    })
    files = {'file': ('revision.zip', revision, 'application/zip')}
    staged = ok(admin.post(packages + '/preview', files=files))
    assert staged['supported']
    target = {'target_agent_id': card['id'], 'expected_version': str(active['definition_revision'])}
    for response in (admin.post(packages + '/preview', data=target, files=files),
                     admin.post(packages, data={**target, 'expected_sha256': staged['package']['sha256']}, files=files)):
        assert ok(response, 409)['error']['code'] == 'EXPERT_BUNDLE_MANAGED'
    assert all(item['action'] == 'unchanged' for item in bundle_preview(admin, 'research')['items'])
    assert ok(admin.post(f'{path}/{active["release_id"]}/revoke', json={'reason': '测试撤回'}))['revoked']
    assert assert_managed(admin, path, 'research')['revoked']


def test_bundle_resume_and_replacement_require_an_intact_definition(environment, tmp_path, monkeypatch):
    from app.modules.agents import bundled_experts as catalog
    admin, member = environment.client('one_admin'), environment.client('one_member')
    ok(bundle_publish(admin, 'special', bundle_preview(admin, 'special')))
    card = ok(member.get('/api/v1/agents/catalog/history-accounts'))
    path = '/api/v1/admin/agents/' + card['id']
    version = int(card['version'])

    def status():
        return next(i['action'] for i in bundle_preview(admin, 'special')['items'] if i['key'] == card['key'])

    for enabled, expected in [(False, 'conflict'), (True, 'unchanged')]:
        row = ok(admin.patch(path, json={'expected_version': version, 'is_enabled': enabled}))
        version = row['version']
        assert status() == expected
    ok(admin.post(path + '/releases/' + card['release_id'] + '/revoke', json={'reason': '要求修订'}))
    assert status() == 'conflict'
    root = tmp_path / 'fixed'
    shutil.copytree(catalog.ROOT, root)
    monkeypatch.setattr(catalog, 'ROOT', root)
    role = root / 'plugins/history-accounts/agents/history-accounts.md'
    role.write_text(role.read_text(encoding='utf-8') + '\n逐条核对出处。\n', encoding='utf-8')
    assert status() == 'update'
    assert ok(bundle_publish(admin, 'special', bundle_preview(admin, 'special')))['published'] == 1
    versions = ok(admin.get(path + '/releases'))['items']
    assert len(versions) == 2 and versions[0]['is_current'] and versions[1]['revoked']
    ok(admin.patch(path, json={'expected_version': version + 1, 'name': '另行校订的名称'}))
    assert status() == 'conflict'


def test_manual_agent_and_mixed_release_history(environment):
    admin = environment.client('one_admin')
    agent = new_agent(admin, key='project-analysis')
    path, request = preview(admin, agent, [])
    first = ok(admin.post(path, json=request), 201)['release_id']
    assert ok(admin.get(path))['publish_block_reason'] is None
    choices = ok(admin.post(path + '/preview', json={'expected_version': agent['version']}))['tool_options']
    assert 'research_rate' not in {item['key'] for item in choices}

    # 构造兼容旧系统的混合历史。内置归属由发布快照决定，不能按专家 key 推断。
    actor = environment.accounts['one_admin']

    def historical_release(source):
        with SessionFactory.begin() as db:
            set_memory_scope(db, actor.org_id, actor.member_id)
            row = db.get(Agent, UUID(agent['id']))
            snapshot = expert_releases.draft(db, row, row.version, [], folder_source=source)
            version, _ = expert_releases.publish(db, row, actor.member_id, row.version, [], uuid4(),
                                                expert_releases.digest(snapshot), folder_source=source)
            return str(version.id)

    second = historical_release({'bundle': 'core'})
    ok(admin.post(f'{path}/{first}/activate', json={'expected_current_release_id': second}))
    assert assert_managed(admin, path, 'core')['release_id'] == first
    third = historical_release(None)
    ok(admin.post(f'{path}/{second}/activate', json={'expected_current_release_id': third}))
    assert assert_managed(admin, path, 'core')['release_id'] == second
