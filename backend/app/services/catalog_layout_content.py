"""Resolve layout references against the existing catalogs, never against drafts or account data."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import lru_cache
from time import monotonic
from unicodedata import normalize
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import load_only

from app.core.errors import fail
from app.integrations import registry, skillhub, work_apps
from app.models.access import AccessGroup, AccessGroupMember
from app.models.integrations import IntegrationPolicy
from app.modules.tools import service as tool_service
from app.services import definition_catalog, execution_policy, integration_access, skill_market
from app.services.catalog_layout_schema import SURFACES


# Same groups as frontend/src/lib/toolShortcuts.ts. Never expose a planner-only action.
_SHORTCUTS = (
    ('search', '查公开资料', '论文、百科与开源项目', ('web_search',)),
    ('read', '读文件', '选取文件或浏览目录', ('read_file', 'list_files')),
    ('csv', '统计 CSV', '行数、缺失值与数值范围', ('csv_statistics',)),
    ('export', '导出文档', 'Word、PDF 与 Markdown', ('export-docx', 'export-pdf', 'save_markdown')),
)
_PUBLIC_BLOCK = ('id', 'surface', 'kind', 'scope', 'title', 'description', 'cover', 'limit', 'source_key')


def _candidate(surface, kind, item, *, ref=None, tags=(), stage=''):
    display = item.get('presentation') or {}
    return {
        'id': ref or str(item['id']), 'surface': surface, 'type': kind, 'name': item['name'],
        'description': display.get('description') or item.get('description') or '',
        'category': display.get('category_label') or item.get('category') or '',
        'tags': list(tags), 'stage': stage,
    }


def _apps(db, ctx, *, member):
    # Reproduce the directory's policy check without reading any account, device or model.
    services = {}
    if 'chat:use' in ctx.permissions:
        policies = {p.service: p for p in db.scalars(select(IntegrationPolicy).options(load_only(
            IntegrationPolicy.service, IntegrationPolicy.enabled, IntegrationPolicy.manifest, IntegrationPolicy.members
        )).where(IntegrationPolicy.org_id == ctx.org_id, IntegrationPolicy.enabled))}
        for key, service in work_apps.services().items():
            policy = policies.get(key)
            if not policy or not policy.enabled or policy.manifest != service['revision']:
                continue
            if member and not integration_access.visible(policy, service, ctx.member.id):
                continue
            services[key] = {k: service[k] for k in ('id', 'name', 'description', 'kind', 'revision')} | {'actions': []}
    templates = {template.id for template in registry.public_templates()}
    for card in registry.catalog_templates(list(services.values())):
        key = card['id']
        service = services.get(key)
        if key in templates and (not service or service['kind'] == key):
            ref = f'template:{key}'
        else:
            # A reapproved adapter with the same key can point at a different service.
            ref = f"service:{service['kind']}:{service['revision']}:{key}"
        yield _candidate('apps', 'app', card, ref=ref)


def _shortcuts(db, ctx):
    _, policy = execution_policy.org_policy(db, ctx.org_id)
    sandbox = policy.allow_sandbox_compute and not {'read', 'personal_artifact', 'sandbox_compute'}.intersection(
        policy.deny_effects)
    tools = tool_service.catalog(ctx.permissions, sandbox_enabled=sandbox)
    direct = {tool.key for tool in tools if tool.direct_supported and tool.direct_available}
    for key, name, description, actions in _SHORTCUTS:
        if direct.intersection(actions):
            yield _candidate('tools', 'tool', {'id': key, 'name': name, 'description': description,
                                               'category': name})


def _permitted(ctx, module):
    return ('skills:use' if module == 'skills' else 'agents:use') in ctx.permissions


def candidates(db, ctx, module, *, member=True):
    """Only administrative choices can include services scoped to other members of this organization."""
    if not _permitted(ctx, module):
        return []
    if module == 'agents':
        return [_candidate('experts', 'team' if row.get('expert_type') == 'team' else 'agent',
                           row, tags=row.get('tags') or ()) for row in definition_catalog.catalog(db, ctx)]
    if module == 'skills':
        rows = [_candidate('recommended', 'skill', row, stage=row['stage'],
                           tags=['系统精选'] if row.get('featured') else [])
                for row in skill_market.recommended(db, ctx)['items']]
        rows.extend(_candidate('suites', 'suite', row, tags=[row['source']]) for row in skill_market.suites(db, ctx))
        return rows
    if module == 'tools':
        return [*_apps(db, ctx, member=member), *_shortcuts(db, ctx)]
    return []


def groups(db, ctx):
    return [{'id': str(key), 'name': name} for key, name in db.execute(
        select(AccessGroup.id, AccessGroup.name).where(AccessGroup.org_id == ctx.org_id,
                                                       AccessGroup.status == 'active')
        .order_by(AccessGroup.name, AccessGroup.id))]


def _memberships(db, ctx, now):
    return {str(key) for key in db.scalars(select(AccessGroup.id).join(
        AccessGroupMember, (AccessGroupMember.org_id == AccessGroup.org_id)
        & (AccessGroupMember.group_id == AccessGroup.id)
    ).where(AccessGroup.org_id == ctx.org_id, AccessGroup.status == 'active',
            AccessGroupMember.membership_id == ctx.member.id,
            or_(AccessGroupMember.expires_at.is_(None), AccessGroupMember.expires_at > now)))}


def _norm(value):
    return normalize('NFKC', value).strip().casefold()


def _item(key):
    return {'id': key, 'pinned': False, 'note': ''}


def seed(module, candidates, *, warnings=None):
    """Build an editable snapshot. Newly added resources remain in the original 'all' catalog."""
    buckets = {}
    for row in candidates:
        surface = row['surface']
        if surface not in SURFACES[module]:
            continue
        if surface == 'recommended' and '系统精选' in row['tags']:
            buckets.setdefault((surface, 'feature', '系统精选'), []).append(row)
        if row['category'].strip():
            buckets.setdefault((surface, 'category', _norm(row['category'])), []).append(row)

    blocks, used = [], set()
    for (surface, kind, _), rows in buckets.items():
        title = '系统精选' if kind == 'feature' else ' '.join(rows[0]['category'].split())
        title = re.sub(r'[\x00-\x1f]', '', title).strip() or '未命名分类'
        if _norm(title[:24]) == '全部':
            title = '全部分类'
        for start in range(0, len(rows), 500):
            if len(blocks) >= 150:
                message = '初始分类超过 150 个板块，未自动生成。请从空白草稿开始编排，原有资源仍在“全部”中。'
                if warnings is None:
                    fail(422, 'CATALOG_LAYOUT_TOO_LARGE', message)
                warnings.append(message)
                return {'mode': 'custom', 'blocks': []}
            name, number = title[:24].strip(), 1
            while (surface, kind, _norm(name)) in used:
                number += 1
                suffix = f' ({number})'
                name = title[:24 - len(suffix)].rstrip() + suffix
            used.add((surface, kind, _norm(name)))
            batch = rows[start:start + 500]
            scope = 'both'
            if surface == 'experts' and len({entry['type'] for entry in batch}) == 1:
                scope = batch[0]['type']
            blocks.append({
                'id': str(uuid4()), 'surface': surface, 'kind': kind, 'scope': scope,
                'title': name, 'description': '', 'cover': 'navy', 'limit': 2 if kind == 'feature' else 3,
                'source_key': '', 'items': [_item(row['id']) for row in batch], 'visible': True,
                'archived': False, 'starts_at': None, 'ends_at': None, 'group_ids': [],
                'rule': {'category': '', 'tag': '', 'stage': ''}, 'excluded_ids': [],
            })
    return {'mode': 'custom', 'blocks': blocks}


def _active(layout):
    if layout['mode'] != 'custom':
        return []
    return [b for b in layout['blocks'] if b['visible'] and not b['archived']]


def _pool(block, candidates):
    return {row['id']: row for row in candidates if row['surface'] == block['surface']
            and block['scope'] in ('both', row['type'])}


def _matches(rule, row):
    # Editor filters are selections from concrete candidate values, not text searches.
    return ((not rule['category'] or rule['category'] == row['category'])
            and (not rule['tag'] or rule['tag'] in row['tags'])
            and (not rule['stage'] or rule['stage'] == row['stage']))


def _valid(block, key, pool):
    if block['surface'] == 'hub':
        return bool(re.fullmatch(skillhub.SLUG, key))
    return key in pool


def _resolve(block, pool):
    """Manual order wins over rule order. Exclusions always win over both."""
    selected = {}
    excluded = set(block['excluded_ids'])
    for item in block['items']:
        key = item['id']
        if key not in excluded and _valid(block, key, pool):
            selected.setdefault(key, {k: item[k] for k in ('id', 'pinned', 'note')})
    if any(block['rule'].values()):
        for key, row in pool.items():
            if key not in excluded and key not in selected and _matches(block['rule'], row):
                selected[key] = _item(key)
    items = sorted(selected.values(), key=lambda item: not item['pinned'])
    if block['surface'] == 'apps':
        # Template/service identity has already been verified. Member cards use the bare catalog ID.
        for item in items:
            item['id'] = item['id'].rsplit(':', 1)[-1]
    return items


def issues(db, ctx, module, layout, candidates):
    """Check publishable references, including scheduled and group-specific content, without network I/O."""
    errors = []
    blocks = _active(layout)
    known_groups = {g['id'] for g in groups(db, ctx)} if any(b['group_ids'] for b in blocks) else set()
    for block in blocks:
        label = f"「{block['title']}」"
        if block['surface'] not in SURFACES[module]:
            errors.append(label + '与当前模块不匹配')
            continue
        if not known_groups.issuperset(block['group_ids']):
            errors.append(label + '包含无效或停用的成员组')
        if block['kind'] == 'source':
            if block['surface'] != 'hub' or not block['source_key'].strip():
                errors.append(label + '缺少有效的 SkillHub 来源分类')
            continue
        pool = _pool(block, candidates)
        targets = [entry['id'] for entry in block['items']] + block['excluded_ids']
        invalid = sum(not _valid(block, key, pool) for key in targets)
        if invalid:
            errors.append(label + f'有 {invalid} 项不可用或不符合当前范围，请移出、替换或隐藏板块')
        elif not _resolve(block, pool):
            errors.append(label + '没有可展示的内容，请添加内容或隐藏板块')
    return errors


def project(db, ctx, module, layout, candidates):
    """Project using the requesting member's freshly resolved candidates; never pass an editor's list here."""
    if not _permitted(ctx, module):
        return []
    now = datetime.now(UTC)
    memberships = None
    result = []
    for block in _active(layout):
        if block['surface'] not in SURFACES[module]:
            continue
        if block['starts_at'] and datetime.fromisoformat(block['starts_at']) > now:
            continue
        if block['ends_at'] and datetime.fromisoformat(block['ends_at']) <= now:
            continue
        if block['group_ids']:
            if memberships is None:
                memberships = _memberships(db, ctx, now)
            if memberships.isdisjoint(block['group_ids']):
                continue
        items = _resolve(block, _pool(block, candidates))
        if items or (block['kind'] == 'source' and block['surface'] == 'hub' and block['source_key']):
            result.append({key: block[key] for key in _PUBLIC_BLOCK} | {'items': items})
    return result


# Cache only public metadata. Keep the pool process-wide to bound concurrent upstream calls.
_hub_workers = ThreadPoolExecutor(max_workers=8, thread_name_prefix='catalog-hub')


@lru_cache(maxsize=512)
def _hub_detail(slug, window):
    try:
        return skillhub.detail(slug)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        return None


def hub_items(db, ctx, block, q, page, limit, sort, *, before_local=None):
    """Resolve a selected public source or a bounded curated topic, never a slice of upstream page one."""
    if 'skills:use' not in ctx.permissions:
        fail(403, 'FORBIDDEN', '当前成员无权查看技能')
    if block['surface'] != 'hub' or block['kind'] not in {'category', 'source'}:
        fail(404, 'CATALOG_BLOCK_UNAVAILABLE', '该专题当前不可用')
    unavailable = []
    if block['kind'] == 'source':
        data = skillhub.listing(q.strip(), block['source_key'], sort, page, limit)
        rows, total = data['items'], data['total']
    else:
        slugs = [item['id'] for item in block['items']]
        if len(slugs) > 24 or any(not re.fullmatch(skillhub.SLUG, slug) for slug in slugs):
            fail(422, 'CATALOG_HUB_INVALID', '专题引用无效，请联系管理员检查配置')
        window = int(monotonic() // 120)
        futures = [(slug, _hub_workers.submit(_hub_detail, slug, window)) for slug in slugs]
        rows, needle = [], _norm(q)
        for slug, future in futures:
            row = future.result()
            if not row or row['slug'] != slug:
                unavailable.append(slug)
            elif not needle or needle in _norm(' '.join(row.get(k, '') for k in (
                    'name', 'slug', 'description', 'author', 'category'))):
                rows.append(row)
        if sort in ('downloads', 'stars', 'updated_at'):
            rows.sort(key=lambda row: row[sort], reverse=True)
        total = len(rows)
        rows = rows[(page - 1) * limit:page * limit]
    if before_local is not None:
        ctx = before_local() or ctx
    states = skill_market.hub_states(db, ctx, [row['slug'] for row in rows])
    return {'items': [row | {'local': states.get(row['slug'])} for row in rows],
            'total': total, 'unavailable': unavailable}
