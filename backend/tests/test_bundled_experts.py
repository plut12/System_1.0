"""系统随版本提供的目录与管理员维护的插件目录是两个独立发布来源。"""
import json
import shutil
from dataclasses import replace
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.models.catalog import ExpertRelease
from app.modules.agents import bundled_experts as bundles
from app.modules.agents.research_rate import RateInput
from app.modules.workbuddy.runtime import role_policy
from tests.test_catalog_folders import preview as folder_preview, publish as folder_publish
from tests.test_expert_releases import ok

pytestmark = pytest.mark.current_experts
BASE = '/api/v1/admin/expert-bundles/'


def preview(admin, name):
    return ok(admin.get(BASE + name + '/preview'))


def publish(admin, name, plan):
    return admin.post(BASE + name + '/publish', json={'expected_digest': plan['digest']})


def test_release_bundles_are_independent_and_freeze_private_methods(environment, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), 'catalog_folders_root', str(tmp_path))
    admin, member, other = (environment.client(k) for k in ('one_admin', 'one_member', 'two_admin'))
    assert member.get(BASE + 'research/preview').status_code == 403
    assert admin.get(BASE + 'unknown/preview').status_code == 422
    before = ok(admin.get('/api/v1/admin/skills'))['total']
    for group, count in (('core', 5), ('research', 7), ('special', 4), ('teams', 3), ('funding', 3)):
        plan = preview(admin, group)
        assert len(plan['items']) == count and plan['can_publish']
        assert all(i['action'] == 'create' and i['plugin']['skills'] for i in plan['items'])
        assert publish(member, group, plan).status_code == 403
        assert publish(other, group, plan).status_code == 409
        assert publish(admin, 'special' if group != 'special' else 'teams', plan).status_code == 409
        assert admin.post(BASE + group + '/publish', json={'expected_digest': plan['digest'], 'tool_keys': []}).status_code == 422
        assert ok(publish(admin, group, plan))['published'] == count
        assert publish(admin, group, plan).status_code == 409
        clean = preview(admin, group)
        assert all(i['action'] == 'unchanged' for i in clean['items'])
        assert not clean['can_publish'] and ok(publish(admin, group, clean))['published'] == 0
        assert not folder_preview(admin)['items']
        for item in plan['items']:
            card = ok(member.get('/api/v1/agents/catalog/' + item['key']))
            assert card['research_guide'] == item['research_guide']
            assert len(card['members']) == (6 if group == 'teams' else 0)
            assert card['expert_type'] == ('team' if group == 'teams' else 'agent')
            with SessionFactory.begin() as db:
                set_memory_scope(db, environment.accounts['one_admin'].org_id, environment.accounts['one_admin'].member_id)
                snap = db.get(ExpertRelease, UUID(card['release_id'])).snapshot
                profile = snap['profile']
                assert snap['_catalog_folder']['bundle'] == group
                assert profile['package']['sha256'] == item['plugin']['sha256']
                assert set(profile['tool_keys']) == set(item['tool_keys'])
                assert ('research_rate' in profile['tool_keys']) == (item['key'] == 'project-analysis')
                assert ('project_field_check' in profile['tool_keys']) == (item['key'] == 'project-evidence-audit')
                assert ('project_budget' in profile['tool_keys']) == (item['key'] == 'project-budget-indicators')
                assert '已固定的技能规程' in role_policy(profile)
                entry = bundles.ENTRIES[item['key']]
                if entry.fields:
                    assert [field['key'] for field in card['research_guide']['fields']] == [f[0] for f in entry.fields]
                    assert any('\u4e00' <= letter <= '\u9fff' for letter in card['description'])
                    assert card['category'] == entry.category and card['presentation']['has_avatar']
                    assert len(card['tags']) == len(card['examples']) == 3
                    avatar = member.get('/api/v1/agents/catalog/' + item['key'] + '/avatar')
                    assert avatar.status_code == 200 and avatar.headers['content-type'] == 'image/png'
    assert ok(admin.get('/api/v1/admin/skills'))['total'] == before
    listed = [r['key'] for r in ok(member.get('/api/v1/agents/catalog'))['items'] if r['key'] in bundles.ENTRIES]
    assert len(listed) == 22 and set(listed) == set(bundles.ENTRIES)


@pytest.mark.parametrize('first', ['folder', 'bundled'])
def test_organization_folder_cannot_substitute_a_distribution(environment, tmp_path, monkeypatch, first):
    monkeypatch.setattr(get_settings(), 'catalog_folders_root', str(tmp_path))
    admin = environment.client('one_admin')
    path = 'plugins/project-topic'
    shutil.copytree(bundles.ROOT / path, tmp_path / str(environment.accounts['one_admin'].org_id) / path)
    if first == 'folder':
        assert ok(folder_publish(admin, folder_preview(admin)))['published'] == 1
        plan = preview(admin, 'research')
        result = publish(admin, 'research', plan)
    else:
        assert ok(publish(admin, 'research', preview(admin, 'research')))['published'] == 7
        plan = folder_preview(admin)
        result = folder_publish(admin, plan)
    assert not plan['can_publish'] and result.status_code == 409
    assert [i['key'] for i in plan['items'] if i['action'] == 'conflict'] == ['project-topic']


def test_reworked_entries_upgrade_in_place_and_keep_previous_release(environment, tmp_path, monkeypatch):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    keys = {'project-topic', 'project-proposal', 'project-mandate', 'project-evidence-audit'}
    groups = ['core', 'research']
    old_root = tmp_path / 'old-experts'
    shutil.copytree(bundles.ROOT, old_root)
    with monkeypatch.context() as previous:
        previous.setattr(bundles, 'ROOT', old_root)
        for key in keys:
            manifest = old_root / 'plugins' / key / '.codebuddy-plugin' / 'plugin.json'
            version = json.loads(manifest.read_text(encoding='utf-8'))
            version['version'] = '1.0.0'
            manifest.write_text(json.dumps(version, ensure_ascii=False), encoding='utf-8')
            previous.setitem(bundles.ENTRIES, key, replace(bundles.ENTRIES[key], fields=(), category=''))
        for group in groups:
            assert ok(publish(admin, group, preview(admin, group)))['published']
    detail = '/api/v1/agents/catalog/'
    before = {key: ok(member.get(detail + key)) for key in keys}
    changed = set()
    for group in groups:
        plan = preview(admin, group)
        updates = {row['key'] for row in plan['items'] if row['action'] != 'unchanged'}
        assert updates == {key for key in keys if bundles.ENTRIES[key].group == group}
        assert all(row['action'] == 'update' for row in plan['items'] if row['key'] in updates)
        assert ok(publish(admin, group, plan))['published'] == len(updates)
        changed.update(updates)
    assert changed == keys
    account = environment.accounts['one_admin']
    with SessionFactory.begin() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        for key, prior in before.items():
            card = ok(member.get(detail + key))
            assert card['id'] == prior['id'] and card['release_id'] != prior['release_id']
            assert card['research_guide']['fields'] and 'fields' not in prior['research_guide']
            old = db.get(ExpertRelease, UUID(prior['release_id']))
            new = db.get(ExpertRelease, UUID(card['release_id']))
            assert old.revoked_at is None and 'fields' not in old.snapshot['card']['research_guide']
            assert old.snapshot['profile']['package']['sha256'] != new.snapshot['profile']['package']['sha256']


def test_rate_requires_consistent_counts_and_explicit_basis():
    values = dict(total=100, missing=10, qualified=72, denominator='valid', source='核算表 V2 第二行')
    assert RateInput(**values).calculate()['percent'] == '80.00'
    assert RateInput(**{**values, 'denominator': 'all'}).calculate()['percent'] == '72.00'
    for altered in ({'total': True}, {'total': 0}, {'missing': -1}, {'qualified': 91}, {'source': ' '},
                    {'denominator': 'none'}, {'missing': 100, 'qualified': 0}, {'formula': 'free text'}):
        with pytest.raises(ValidationError):
            RateInput(**{**values, **altered})
