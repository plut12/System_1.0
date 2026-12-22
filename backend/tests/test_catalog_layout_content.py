"""Catalog projection tests use synthetic sources only. No organization account or network is needed."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.services import catalog_layout_content as content
from app.services.catalog_layout_schema import Layout


@pytest.fixture
def ctx(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('unexpected upstream request')

    monkeypatch.setattr(content.skillhub, '_data', unexpected)
    monkeypatch.setattr(content.work_apps, 'services', unexpected)
    content._hub_detail.cache_clear()
    yield SimpleNamespace(org_id=uuid4(), member=SimpleNamespace(id=uuid4()),
                          permissions={'agents:use', 'skills:use', 'chat:use'})
    content._hub_detail.cache_clear()


def _card(name, kind='agent', category='科研'):
    return dict(name=name, id=uuid4(), category=category, expert_type=kind, tags=['方法'])


def test_seed_uses_display_categories_and_live_types(ctx, monkeypatch):
    rows = [_card('专家'), _card('专家团', 'team', '旧分类'), _card('另一位', category='全部')]
    rows[1].update(presentation={'category_label': '科研', 'description': '对外说明'}, instructions='internal')
    monkeypatch.setattr(content.definition_catalog, 'catalog', lambda *args: rows)
    candidates = content.candidates(None, ctx, 'agents')
    assert candidates[1]['description'] == '对外说明' and 'instructions' not in candidates[1]
    layout = content.seed('agents', candidates)
    mixed, other = layout['blocks']
    assert mixed['scope'] == 'both' and mixed['title'] == '科研'
    assert other['title'] != '全部' and other['scope'] == 'agent'
    assert not content.issues(None, ctx, 'agents', layout, candidates)
    mixed['scope'] = 'agent'
    mixed['items'][1]['note'] = '不可见的团队推荐语'
    assert content.issues(None, ctx, 'agents', layout, candidates)
    public = content.project(None, ctx, 'agents', layout, candidates)
    assert public[0]['items'] == mixed['items'][:1]
    assert '不可见' not in str(public) and str(rows[1]['id']) not in str(public)
    mixed['archived'] = True
    assert not content.issues(None, ctx, 'agents', layout, candidates)
    ctx.permissions.clear()
    assert content.project(None, ctx, 'agents', layout, candidates) == []
    assert all(not content.candidates(None, ctx, module) for module in ('agents', 'skills', 'tools'))


def test_rules_pins_and_exclusions_are_applied_to_authorized_rows_only(ctx, monkeypatch):
    rows = [_card(str(i)) for i in range(6)]
    rows[4]['tags'] = []
    rows[5]['category'] = '不同分类'
    monkeypatch.setattr(content.definition_catalog, 'catalog', lambda *args: rows)
    pool = content.candidates(None, ctx, 'agents')
    layout = content.seed('agents', pool)
    block, hidden = layout['blocks']
    hidden['visible'] = False
    block['items'] = block['items'][:2]
    block['items'][1].update(pinned=True, note='置顶')
    block['rule'].update(category='科研', tag='方法')
    block['excluded_ids'] = [pool[3]['id']]
    original = deepcopy(layout)
    result, = content.project(None, ctx, 'agents', layout, pool)
    assert [entry['id'] for entry in result['items']] == [pool[i]['id'] for i in (1, 0, 2)]
    assert result['items'][0]['note'] == '置顶'
    assert not set(result).intersection({'group_ids', 'rule', 'excluded_ids', 'starts_at', 'visible'})
    assert layout == original
    assert not content.project(None, ctx, 'agents', layout, pool[3:])
    assert not content.project(None, ctx, 'agents', layout | {'mode': 'default'}, pool)
    assert content.issues(None, ctx, 'agents', layout, pool[3:])


def test_seed_respects_schema_limits_and_warns_before_falling_back_to_blank():
    rows = [content._candidate('experts', 'agent', _card(str(i), category='超长标题' * 12))
            for i in range(501)]
    layout = Layout.model_validate(content.seed('agents', rows)).checked('agents')
    assert [len(block['items']) for block in layout['blocks']] == [500, 1]
    for index, row in enumerate(rows):
        row['category'] = str(index)
    warnings = []
    assert content.seed('agents', rows, warnings=warnings) == {'mode': 'custom', 'blocks': []}
    assert warnings and '150' in warnings[0]


def test_group_query_checks_organization_status_membership_and_expiration(ctx):
    engine = create_engine('sqlite://')
    content.AccessGroup.__table__.create(engine)
    content.AccessGroupMember.__table__.create(engine)
    now = datetime.now(UTC)
    with Session(engine) as db:
        keys = [uuid4() for _ in range(5)]
        for i, key in enumerate(keys):
            org = uuid4() if i == 4 else ctx.org_id
            db.add(content.AccessGroup(id=key, org_id=org, name=str(i), status='disabled' if i == 3 else 'active'))
            db.add(content.AccessGroupMember(org_id=org, group_id=key,
                                            membership_id=uuid4() if i == 2 else ctx.member.id,
                                            expires_at=now - timedelta(hours=1) if i == 1 else None))
        assert [group['name'] for group in content.groups(db, ctx)] == ['0', '1', '2']
        pool = [content._candidate('experts', 'agent', _card('受众限定'))]
        layout = content.seed('agents', pool)
        block = layout['blocks'][0]
        block['group_ids'] = [str(key) for key in keys[1:]]
        assert content.issues(db, ctx, 'agents', layout, pool)
        assert not content.project(db, ctx, 'agents', layout, pool)
        block.update(group_ids=[str(keys[0])], starts_at=(now + timedelta(days=1)).isoformat())
        assert not content.project(db, ctx, 'agents', layout, pool)
        block.update(starts_at=None, ends_at=(now - timedelta(days=1)).isoformat())
        assert not content.project(db, ctx, 'agents', layout, pool)
        block['ends_at'] = None
        assert len(content.project(db, ctx, 'agents', layout, pool)) == 1


def test_private_service_ref_never_attaches_to_pending_template(ctx, monkeypatch):
    key = 'remote-mcp'
    service = dict(id=key, kind='openapi', revision='rev', name='限定系统', description='不对其他成员开放')
    policy = SimpleNamespace(service=key, enabled=True, manifest='rev', members=[str(uuid4())])
    db = SimpleNamespace(scalars=lambda sql: [policy])
    monkeypatch.setattr(content.work_apps, 'services', lambda: {key: service})
    monkeypatch.setattr(content.execution_policy, 'org_policy', lambda *args: (None,
        SimpleNamespace(allow_sandbox_compute=False, deny_effects=[])))
    monkeypatch.setattr(content.tool_service, 'catalog', lambda *args, **kwargs: [
        SimpleNamespace(key='web_search', direct_supported=True, direct_available=True),
        SimpleNamespace(key='read_file', direct_supported=True, direct_available=False)])
    admin = content.candidates(db, ctx, 'tools', member=False)
    assert [c['id'] for c in admin if c['surface'] == 'tools'] == ['search']
    private, = [c for c in admin if c['id'] == 'service:openapi:rev:remote-mcp']
    layout = content.seed('tools', [private])
    layout['blocks'][0]['items'][0]['note'] = '限定推荐语'
    member = content.candidates(db, ctx, 'tools')
    assert 'template:remote-mcp' in {c['id'] for c in member} and '限定系统' not in str(member)
    assert not content.project(db, ctx, 'tools', layout, member)
    policy.members = [str(ctx.member.id)]
    result, = content.project(db, ctx, 'tools', layout, content.candidates(db, ctx, 'tools'))
    assert result['items'] == [{'id': key, 'note': '限定推荐语', 'pinned': False}]
    service['kind'] = 'mcp'
    assert not content.project(db, ctx, 'tools', layout, content.candidates(db, ctx, 'tools'))
    service.update(kind='openapi', revision='replacement')
    policy.manifest = 'replacement'
    replacement = content.candidates(db, ctx, 'tools')
    assert 'service:openapi:replacement:remote-mcp' in {row['id'] for row in replacement}
    assert content.issues(db, ctx, 'tools', layout, replacement)
    assert not content.project(db, ctx, 'tools', layout, replacement)
    policy.manifest = 'obsolete'
    assert not any(row['id'].startswith('service:') for row in content.candidates(db, ctx, 'tools', member=False))


def test_skills_and_suites_do_not_overlap_or_query_hub(ctx, monkeypatch):
    row = _card('提纲', category='提纲规划') | {'stage': 'planning', 'featured': True}
    suite = dict(id='builtin-manuscript', name='文稿工作套件', source='系统预设')
    monkeypatch.setattr(content.skill_market, 'recommended', lambda *args: {'items': [row]})
    monkeypatch.setattr(content.skill_market, 'suites', lambda *args: [suite])
    pool = content.candidates(None, ctx, 'skills')
    layout = content.seed('skills', pool)
    assert [b['kind'] for b in layout['blocks']] == ['feature', 'category']
    layout['blocks'][1]['items'] = [content._item(suite['id'])]
    assert content.issues(None, ctx, 'skills', layout, pool)
    assert len(content.project(None, ctx, 'skills', layout, pool)) == 1
    layout['blocks'][1]['surface'] = 'suites'
    assert not content.issues(None, ctx, 'skills', layout, pool)


def test_hub_resolves_curated_ids_before_pagination_and_never_caches_member_state(ctx, monkeypatch):
    fetched = []
    monkeypatch.setattr(content, 'monotonic', lambda: 1000)

    def detail(slug):
        fetched.append(slug)
        if slug == 'removed':
            raise HTTPException(404)
        if slug == 'down':
            raise HTTPException(503)
        return {'slug': slug, 'stars': len(slug), 'name': '科研 ' + slug}

    monkeypatch.setattr(content.skillhub, 'detail', detail)
    monkeypatch.setattr(content.skill_market, 'hub_states', lambda db, actor, keys: {
        key: str(actor.member.id) for key in keys})
    block = dict(surface='hub', kind='category', items=[content._item(key) for key in ('a', 'removed', 'xyz')])
    first = content.hub_items(None, ctx, block, '', 2, 1, 'score')
    assert first['total'] == 2 and first['unavailable'] == ['removed']
    assert first['items'][0]['slug'] == 'xyz'
    ctx.member.id = uuid4()
    second = content.hub_items(None, ctx, block, '科研', 1, 1, 'stars')
    assert second['items'][0]['slug'] == 'xyz' and first['items'][0]['local'] != second['items'][0]['local']
    assert sorted(fetched) == ['a', 'removed', 'xyz']
    for key, code in (('down', 503), ('../invalid', 422)):
        with pytest.raises(HTTPException) as exc:
            content.hub_items(None, ctx, block | {'items': [content._item(key)]}, '', 1, 1, 'score')
        assert exc.value.status_code == code
    monkeypatch.setattr(content.skillhub, 'listing', lambda q, key, sort, page, limit: {
        'items': [{'slug': f'{key}-{page}'}], 'total': 72})
    source = dict(surface='hub', kind='source', source_key='native')
    result = content.hub_items(None, ctx, source, '', 3, 24, 'score')
    assert result['total'] == 72 and result['items'][0]['slug'] == 'native-3'


def test_hub_rechecks_before_private_state_and_uses_refreshed_actor(ctx, monkeypatch):
    calls, fresh = [], SimpleNamespace(permissions={'skills:use'})

    def lookup(*args):
        calls.append('public')
        return {'items': [{'slug': 'example'}], 'total': 1}

    def refresh():
        calls.append('recheck')
        return fresh

    def local(db, actor, slugs):
        assert actor is fresh and slugs == ['example']
        calls.append('local')
        return {}

    def revoked():
        raise HTTPException(403)

    monkeypatch.setattr(content.skillhub, 'listing', lookup)
    monkeypatch.setattr(content.skill_market, 'hub_states', local)
    source = dict(surface='hub', kind='source', source_key='native')
    content.hub_items(None, ctx, source, '', 1, 24, 'score', before_local=refresh)
    assert calls == ['public', 'recheck', 'local']
    with pytest.raises(HTTPException) as exc:
        content.hub_items(None, ctx, source, '', 1, 24, 'score', before_local=revoked)
    assert exc.value.status_code == 403 and calls[-1] == 'public'
