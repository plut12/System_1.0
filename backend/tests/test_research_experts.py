"""科研专家的分阶段安装、组织隔离、版本确认与冲突保护。"""
import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import fail
from app.models.catalog import Agent, ExpertRelease
from app.models.entities import AuditLog
from app.services import expert_releases, research_experts
from tests.test_expert_releases import ok

pytestmark = pytest.mark.current_experts
BASE = '/api/v1/admin/research-experts/'
CATALOG = '/api/v1/agents/catalog'


def preview(admin, scope='pilot'):
    result = admin.get(BASE + 'preview', params={'scope': scope})
    assert 'no-store' in result.headers['cache-control']
    return ok(result)


def action(admin, plan, operation='drafts', status=200):
    return ok(admin.post(BASE + operation, json={
        'scope': plan['scope'], 'expected_digest': plan['digest']}), status)


def test_delivered_profiles_match_approved_files():
    catalog, roles, skills, _ = research_experts._load('all')
    assert len(roles) == 5 and len(skills) == 16
    assert len(catalog['skills']) == 12 and sum(len(r['skills']) for r in roles) == 29
    assert [len(r['guide']['choices']) for r in roles] == [3, 3, 4, 3, 3]
    for role in roles:
        assert len(set(role['skills'])) == len(role['skills'])
        assert all(c['name'] and c['instruction'] for c in role['guide']['choices'])
    reference = Path(__file__).resolve().parents[2] / 'docs/科研五位专家配置草案-2026-12-15.json'
    if reference.is_file():
        source = json.loads(reference.read_text(encoding='utf-8'))
        assert source['new_skills'] == catalog['skills']
        for raw, role in zip(source['experts'], roles, strict=True):
            assert raw['expert_draft'] == role['definition']
            assert raw['linked_skill_keys'] == role['skills']
            assert raw['tool_keys'] == role['tool_keys']
            assert all(raw[k] == role['guide'][k] for k in ('code', 'inputs', 'outputs'))


def test_pilot_then_all_without_republishing_or_leaking(environment, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    other = environment.client('two_admin')
    assert member.get(BASE + 'preview').status_code == 403
    pilot = preview(admin)
    assert pilot['can_create'] and not pilot['can_publish'] and not pilot['issues']
    assert [v['code'] for v in pilot['agents']] == ['R04', 'R12']
    assert len(pilot['skills']) == 9
    assert preview(admin)['digest'] == pilot['digest']
    action(other, pilot, status=409)
    action(member, pilot, status=403)
    action(admin, pilot, 'publish', 409)
    assert admin.post(BASE + 'drafts', json={'scope': 'pilot', 'expected_digest': pilot['digest'],
                                             'tool_keys': ['web_search']}).status_code == 422
    staged = action(admin, pilot)
    assert staged['can_publish'] and not staged['can_create'] and not staged['issues']
    assert all(v['status'] == 'draft' for v in staged['agents'])
    assert sum(v['status'] == 'draft' for v in staged['skills']) == 6
    assert not ok(member.get(CATALOG))['items']
    action(admin, pilot, status=409)
    action(member, staged, 'publish', 403)
    first = action(admin, staged, 'publish')
    assert not first['issues'] and not first['can_publish']
    action(admin, staged, 'publish', 409)
    ids = {v['key']: v['release_id'] for v in ok(member.get(CATALOG))['items']}
    assert set(ids) == {'project-mandate', 'project-evidence-audit'}
    all_roles = preview(admin, 'all')
    assert all_roles['can_create'] and len(all_roles['skills']) == 16
    assert [len(r['skills']) for r in all_roles['agents']] == [6, 6, 7, 6, 4]
    assert len(all_roles['blocks']) == 4
    staged_all = action(admin, all_roles)
    assert staged_all['can_publish']
    final = action(admin, staged_all, 'publish')
    assert not final['issues'] and not final['can_publish'] and not final['can_create']
    assert all(r['status'] == 'published' for r in final['agents'])
    assert all(r['status'] in ('published', 'builtin') for r in final['skills'])
    cards = ok(member.get(CATALOG))['items']
    assert len(cards) == 5 and ids.items() <= {c['key']: c['release_id'] for c in cards}.items()
    assert {c['key']: c['research_guide'] for c in cards} == {
        a['key']: a['research_guide'] for a in final['agents']}
    assert not ok(environment.client('two_member').get(CATALOG))['items']
    assert all(r['status'] == 'missing' for r in preview(other)['agents'])
    with Session(owner_engine) as db:
        assert len(list(db.scalars(select(AuditLog).where(AuditLog.action == research_experts.CREATED)))) == 18
        for role in final['agents']:
            record = db.get(Agent, role['id'])
            snapshot = db.get(ExpertRelease, record.published_release_id).snapshot['profile']
            assert [s['key'] for s in snapshot['skills']] == role['skills']
            tools = set(snapshot['tool_keys'])
            assert tools == {'list_files', 'read_file', 'record_material_note', 'load_skill', 'save_markdown',
                             'read_package_resource' if role['code'] == 'R12' else 'export_document'}


def test_manual_change_invalidates_preview_and_blocks_batch(environment):
    admin = environment.client('one_admin')
    staged = action(admin, preview(admin))
    agent = staged['agents'][0]
    path = '/api/v1/admin/agents/' + agent['id']
    ok(admin.patch(path, json={'expected_version': 1, 'instructions': '人工修订版本。'}))
    action(admin, staged, 'publish', 409)
    now = preview(admin, 'all')
    assert now['agents'][0]['status'] == 'conflict'
    assert now['issues'] and not now['can_publish'] and not now['can_create']
    action(admin, now, status=409)
    assert not ok(environment.client('one_member').get(CATALOG))['items']


def test_conflicting_key_never_takes_over_manual_draft(environment):
    admin = environment.client('one_admin')
    plan = preview(admin)
    _, _, _, agents = research_experts._load('pilot')
    spec = agents['project-mandate'].model_dump(mode='json')
    ok(admin.post('/api/v1/admin/agents', json=spec), 201)
    action(admin, plan, status=409)
    fresh = preview(admin)
    assert not fresh['can_create'] and fresh['agents'][0]['status'] == 'conflict'
    action(admin, fresh, status=409)


def test_existing_evidence_preset_must_be_published_by_its_owner_first(environment):
    from tests.test_skill_releases import publish

    admin = environment.client('one_admin')
    preset = ok(admin.post('/api/v1/admin/skills/presets/technical-report-evidence-review'), 201)
    blocked = preview(admin)
    assert not blocked['can_create'] and any(preset['key'] in issue for issue in blocked['issues'])
    original = publish(admin, preset)
    ready = preview(admin)
    assert ready['can_create'] and not ready['issues']
    staged = action(admin, ready)
    assert sum(v['status'] == 'draft' for v in staged['skills']) == 5
    assert not action(admin, staged, 'publish')['issues']
    assert ok(admin.get('/api/v1/admin/skills/' + preset['id']))['active_release_id'] == original['id']


def test_writing_skill_change_does_not_mix_pilot_and_expansion_versions(environment):
    from tests.test_definition_catalog import definitions, patch

    admin = environment.client('one_admin')
    member = environment.client('one_member')
    action(admin, action(admin, preview(admin)), 'publish')
    pilot = ok(member.get(CATALOG + '/project-mandate'))
    full = preview(admin, 'all')
    skill = next(s for s in definitions(admin, 'skills') if s['key'] == 'manuscript-plan')
    patch(admin, 'skills', skill, instructions='组织新版提纲规程，请按原件核对。')
    action(admin, full, status=409)
    refresh = preview(admin, 'all')
    assert not refresh['can_create'] and refresh['agents'][0]['status'] == 'conflict'
    assert ok(member.get(CATALOG + '/project-mandate'))['release_id'] == pilot['release_id']


def test_late_publish_failure_rolls_back_skills_and_agents(environment, monkeypatch):
    admin = environment.client('one_admin')
    staged = action(admin, preview(admin))
    publish = expert_releases.publish

    def fail_second(db, agent, *args, **kwargs):
        if agent.key == 'project-evidence-audit':
            fail(409, 'TEST_CONFLICT', '拒绝第二位专家')
        return publish(db, agent, *args, **kwargs)

    monkeypatch.setattr(expert_releases, 'publish', fail_second)
    assert action(admin, staged, 'publish', 409)['error']['code'] == 'TEST_CONFLICT'
    assert preview(admin)['digest'] == staged['digest']
    assert not ok(environment.client('one_member').get(CATALOG))['items']
