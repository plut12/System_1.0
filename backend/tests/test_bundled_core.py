"""首批五位科研专家从向导版本迁移到 WorkBuddy 私有包。"""
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from app.integrations.models import ModelCallError
from app.models.catalog import Agent, ExpertRelease
from app.services import expert_releases, research_experts
from tests.test_autonomous_tasks import get, isolated_worker, reply, work
from tests.test_bundled_experts import preview, publish
from tests.test_chat_runs import configured, mocked
from tests.test_expert_releases import new_agent, ok, preview as manual_preview
from tests.test_research_experts import CATALOG, action, preview as native_preview

pytestmark = pytest.mark.current_experts


def install_native(admin):
    staged = action(admin, native_preview(admin, 'all'))
    installed = action(admin, staged, 'publish')
    assert len(installed['agents']) == 5 and not installed['issues']


def public_skills(admin):
    page = ok(admin.get('/api/v1/admin/skills', params={'page_size': 100}))
    assert len(page['items']) == page['total']
    return {item['key']: item for item in page['items']}


def cards(member):
    return {card['key']: card for card in ok(member.get(CATALOG))['items']}


def check_versions(admin, engine, current, previous=None):
    roles = research_experts._load('all')[1]
    assert set(current) == {role['definition']['key'] for role in roles}
    wizard = native_preview(admin, 'all')
    assert wizard['bundled'] and not wizard['issues'] and not wizard['can_publish'] and not wizard['can_create']
    assert {a['key']: a['id'] for a in wizard['agents']} == {key: card['id'] for key, card in current.items()}
    with Session(engine) as db:
        for role in roles:
            key = role['definition']['key']
            card = current[key]
            release = db.get(ExpertRelease, UUID(card['release_id']))
            profile = release.snapshot['profile']
            assert release.snapshot['_catalog_folder']['bundle'] == 'core'
            assert card['research_guide'] == role['guide']
            assert set(profile['tool_keys']) == set(role['tool_keys']) | {'read_package_resource'}
            assert profile['package']['name'] == key
            # 实例带包命名空间，原始技能标识保存在 source_name。
            assert {s['source_name'] for s in profile['skills']} == set(role['skills'])
            assert all(s['package_id'] == profile['package']['id'] for s in profile['skills'])
            if role['code'] == 'R12':
                preset = next(s for s in profile['skills'] if s['source_name'] == 'technical-report-evidence-review')
                assert {'files:read', 'files:write'} <= set(preset['required_permissions'])
                agent = db.get(Agent, release.agent_id)
                for missing in ('files:read', 'files:write'):
                    with pytest.raises(ModelCallError) as denied:
                        expert_releases.checked_profile(db, agent, release, set(preset['required_permissions']) - {missing})
                    assert denied.value.code == 'AGENT_SKILL_DISABLED'
            if previous:
                former = previous[key]
                original = db.get(ExpertRelease, UUID(former['release_id']))
                assert card['id'] == former['id'] and release.agent_id == original.agent_id
                assert release.id != original.id and original.revoked_at is None
                assert original.content_sha256 == former['content_sha256'] == expert_releases.digest(original.snapshot)
                assert not original.snapshot['profile']['package']
                for prior, private in zip(original.snapshot['profile']['skills'], profile['skills'], strict=True):
                    assert set(prior['required_permissions']) == set(private['required_permissions'])


def test_core_fresh_install_has_private_skills_and_original_tool_scopes(environment, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    before = public_skills(admin)
    plan = preview(admin, 'core')
    assert plan['can_publish'] and len(plan['items']) == 5
    assert all(item['action'] == 'create' for item in plan['items'])
    assert ok(publish(admin, 'core', plan))['published'] == 5
    assert public_skills(admin) == before
    check_versions(admin, owner_engine, cards(member))


def test_core_upgrades_in_place_without_rebinding_existing_conversations(environment, owner_engine, monkeypatch):
    admin, member, model, _ = configured(environment, 'api')
    install_native(admin)
    before, public = cards(member), public_skills(admin)

    def conversation(card):
        return ok(member.post('/api/v1/conversations', json={'client_request_id': str(uuid4()),
            'model_config_id': model['id'], 'agent_key': card['key'], 'expected_expert_release_id': card['release_id']}), 201)

    old = conversation(before['project-mandate'])
    plan = preview(admin, 'core')
    assert plan['can_publish'] and all(item['action'] == 'update' for item in plan['items'])
    assert ok(publish(admin, 'core', plan))['published'] == 5
    assert publish(admin, 'core', plan).status_code == 409
    clean = preview(admin, 'core')
    assert not clean['can_publish'] and all(item['action'] == 'unchanged' for item in clean['items'])
    assert ok(publish(admin, 'core', clean))['published'] == 0
    current = cards(member)
    assert public_skills(admin) == public
    check_versions(admin, owner_engine, current, before)

    def model_reply(request):
        messages = json.loads(request.content)['messages']
        if '独立交付检查员' in messages[0]['content']:
            return reply({'passed': True, 'findings': [], 'next_action': '交付'})
        context = json.loads(messages[1]['content'])
        assert context['package']['name'] == package
        task = context['tasks'][0]
        if task['status'] != 'completed':
            return reply({'action': 'update_tasks', 'summary': '已核对', 'tasks': [{**task, 'status': 'completed'}]})
        return reply({'action': 'reflect', 'summary': '核对摘录', 'arguments': {'candidate': '仅批准一套目录。'}})

    isolated_worker(monkeypatch, environment)
    mocked(monkeypatch, model_reply)
    # 两类会话均在迁移完成后执行任务，旧会话仍使用原来已经确认的版本。
    for package, card in [(None, before['project-mandate']), *current.items()]:
        conv = old if package is None else conversation(card)
        run = ok(member.post(f'/api/v1/conversations/{conv["id"]}/task-runs', json={
            'client_request_id': str(uuid4()), 'expected_expert_release_id': card['release_id'],
            'content': '仅依据摘录“批准一套目录”核对数量，直接回复。'}), 201)
        assert run['expert']['release_id'] == card['release_id']
        work(owner_engine)
        assert get(member, run['id'])['status'] == 'completed'


def test_core_conflicts_do_not_overwrite_manual_disabled_or_edited_agents(environment):
    admin = environment.client('one_admin')
    install_native(admin)
    original = cards(environment.client('one_member'))
    pending = preview(admin, 'core')
    for key, patch in [('project-mandate', {'is_enabled': False}), ('project-opening', {'instructions': '本组织校订稿'})]:
        card = original[key]
        ok(admin.patch('/api/v1/admin/agents/' + card['id'], json={'expected_version': int(card['version']), **patch}))
    assert publish(admin, 'core', pending).status_code == 409
    other = environment.client('two_admin')
    path, body = manual_preview(other, new_agent(other, key='project-mandate'))
    manual = ok(other.post(path, json=body), 201)
    for client, keys in [(admin, {'project-mandate', 'project-opening'}), (other, {'project-mandate'})]:
        plan = preview(client, 'core')
        assert not plan['can_publish']
        assert keys <= {item['key'] for item in plan['items'] if item['action'] == 'conflict'}
        assert publish(client, 'core', plan).status_code == 409
    for card in original.values():
        row = ok(admin.get('/api/v1/admin/agents/' + card['id']))
        assert row['published_release_id'] == card['release_id'] and not row['package_id']
    other_cards = cards(environment.client('two_member'))
    assert list(other_cards) == ['project-mandate'] and other_cards['project-mandate']['release_id'] == manual['release_id']
