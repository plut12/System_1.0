"""End-to-end authorization, snapshots and live projections in fixture organizations."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.models.access import AccessGroup, AccessGroupMember
from app.models.catalog_layout import BlockItem, LayoutHead, Revision
from app.models.entities import AuditLog

ADMIN = '/api/v1/admin/catalog-layouts/'
PUBLIC = '/api/v1/catalog-layouts/'


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def expected(state):
    return dict(base_revision_id=state['base_revision_id'], expected_version=state['draft_version'])


def save(client, path, state, layout):
    return ok(client.put(path + '/draft', json=dict(expected(state), layout=layout)))


def confirmation(client, path, state):
    view = ok(client.post(path + '/preview', json={'layout': state['draft']}))
    assert not view['issues']
    return dict(expected(state), request_id=str(uuid4()), reason='调整板块', expected_digest=view['expected_digest'])


def section(surface, title, *keys, **options):
    return {'surface': surface, 'id': str(uuid4()), 'title': title, 'kind': 'category',
            'items': [{'id': key} for key in keys], **options}


def custom(*blocks):
    return dict(mode='custom', blocks=list(blocks))


@pytest.mark.parametrize('module', ['agents', 'skills', 'tools'])
def test_default_seed_publish_and_replay(environment, owner_engine, module):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    other = environment.client('two_admin')
    path = ADMIN + module
    assert member.get(path).status_code == 403
    assert environment.client('one_auditor').get(PUBLIC + module).status_code == 403
    start = ok(admin.get(path))
    assert start['current'] == {'mode': 'default', 'blocks': []}
    assert not start['has_draft'] and start['draft_version'] == 0 and start['candidates']
    assert not start['issues']
    with Session(owner_engine) as db:
        assert not db.get(LayoutHead, (environment.org_ids[0], module))
    draft = save(admin, path, start, start['draft'])
    assert draft['has_draft'] and draft['draft_version'] == 1
    assert admin.put(path + '/draft', json=dict(expected(start), layout=start['draft'])).status_code == 409
    assert ok(member.get(PUBLIC + module)) == dict(version=0, custom=False, blocks=[])
    account = environment.accounts['one_member']
    with SessionFactory() as db:
        set_memory_scope(db, account.org_id, account.member_id)
        assert not db.scalar(select(Revision))
        assert not db.scalar(select(BlockItem))
    body = confirmation(admin, path, draft)
    assert admin.post(path + '/publish', json={**body, 'expected_digest': '0' * 64}).status_code == 409
    assert member.post(path + '/publish', json=body).status_code == 403
    published = ok(admin.post(path + '/publish', json=body))
    assert published['version'] == 1 and not published['has_draft']
    assert ok(admin.post(path + '/publish', json=body))['version'] == 1
    assert admin.post(path + '/publish', json={**body, 'reason': '不同操作'}).status_code == 409
    response = member.get(PUBLIC + module)
    assert 'no-store' in response.headers['Cache-Control']
    view = ok(response)
    assert view['version'] == 1 and view['custom']
    assert all('rule' not in row and 'group_ids' not in row for row in view['blocks'])
    assert ok(other.get(path))['version'] == 0
    assert not ok(other.get(path + '/revisions'))['items']
    with Session(owner_engine) as db:
        logged = db.scalars(select(AuditLog).where(AuditLog.org_id == account.org_id,
                                                    AuditLog.action == 'catalog.layout.published')).all()
        assert len(logged) == 1 and logged[0].details['version'] == 1


def test_rule_group_schedule_and_restore(environment, owner_engine):
    admin, member = environment.client('one_admin'), environment.client('one_member')
    account = environment.accounts['one_member']
    group_id = uuid4()
    with Session(owner_engine) as db, db.begin():
        db.add(AccessGroup(org_id=account.org_id, id=group_id, name='试点组'))
        db.flush()
        db.add(AccessGroupMember(org_id=account.org_id, group_id=group_id, membership_id=account.member_id))
    path = ADMIN + 'skills'
    state = ok(admin.get(path))
    choices = [c for c in state['candidates'] if c['surface'] == 'recommended']
    a, b = choices[:2]
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    layout = custom(section('recommended', '科研', a['id'], b['id']),
                    section('recommended', '试点', group_ids=[str(group_id)], rule={'stage': a['stage']}),
                    section('recommended', '未到时间', a['id'], starts_at=later),
                    section('recommended', '隐藏', a['id'], visible=False))
    layout['blocks'][0]['items'][1].update(note='先读', pinned=True)
    draft = save(admin, path, state, layout)
    published = ok(admin.post(path + '/publish', json=confirmation(admin, path, draft)))
    assert len(ok(admin.get(PUBLIC + 'skills'))['blocks']) == 1
    rows = ok(member.get(PUBLIC + 'skills'))['blocks']
    assert [row['title'] for row in rows] == ['科研', '试点']
    assert rows[0]['items'][0] == dict(id=b['id'], note='先读', pinned=True)
    assert a['id'] in [item['id'] for item in rows[1]['items']]
    reset = save(admin, path, published, dict(mode='default', blocks=[]))
    current = ok(admin.post(path + '/publish', json=confirmation(admin, path, reset)))
    assert ok(member.get(PUBLIC + 'skills')) == dict(version=2, custom=False, blocks=[])
    restore = path + '/revisions/' + published['base_revision_id'] + '/restore-preview'
    assert environment.client('two_admin').post(restore).status_code == 404
    cached = ok(admin.post(restore))
    assert not ok(admin.get(path))['has_draft']
    draft = save(admin, path, current, cached['layout'])
    assert ok(admin.post(path + '/publish', json=confirmation(admin, path, draft)))['version'] == 3
    versions = ok(admin.get(path + '/revisions'))['items']
    assert [row['version'] for row in versions] == [3, 2, 1]
    assert versions[0]['layout'] == versions[-1]['layout']


def test_unavailable_and_malformed_references(environment):
    admin = environment.client('one_admin')
    path = ADMIN + 'skills'
    state = ok(admin.get(path))
    other = ok(environment.client('two_admin').get(path))['candidates'][0]['id']
    for block in (section('apps', '错页面'), section('recommended', '全部'),
                  section('recommended', '重复', other, other), section('hub', '超限', *map(str, range(25))),
                  section('recommended', '不可注入参数', url='bad')):
        assert admin.put(path + '/draft', json=dict(expected(state), layout=custom(block))).status_code == 422
    draft = save(admin, path, state, custom(section('recommended', '无效引用', other)))
    assert draft['issues']
    view = ok(admin.post(path + '/preview', json={'layout': draft['draft']}))
    assert view['issues'] and not view['preview']['blocks']
    result = admin.post(path + '/publish', json=dict(expected(draft), expected_digest=view['expected_digest'],
                                                     reason='无效引用', request_id=str(uuid4())))
    assert result.status_code == 422
    assert ok(admin.get(path))['version'] == 0


def test_skillhub_curated_and_source(environment, monkeypatch):
    from app.integrations import skillhub
    admin, member = environment.client('one_admin'), environment.client('one_member')
    path = ADMIN + 'skills'
    topic = section('hub', '手选', 'qa-demo-slug')
    source = section('hub', '上游', kind='source', source_key='writing')
    draft = save(admin, path, ok(admin.get(path)), custom(topic, source))
    ok(admin.post(path + '/publish', json=confirmation(admin, path, draft)))
    monkeypatch.setattr(skillhub, 'detail', lambda slug: dict(slug=slug, name='测试技能'))
    monkeypatch.setattr(skillhub, 'listing', lambda q, key, sort, page, limit:
                        dict(items=[dict(slug=key + str(page))], total=25))
    hub = PUBLIC + 'skills/hub/'
    assert ok(member.get(hub + topic['id']))['items'][0]['slug'] == 'qa-demo-slug'
    assert ok(member.get(hub + source['id'] + '?page=2'))['items'][0]['slug'] == 'writing2'
    assert environment.client('two_member').get(hub + topic['id']).status_code == 404
