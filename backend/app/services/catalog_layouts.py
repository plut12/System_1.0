"""Read a member projection or atomically switch an organization's directory revision."""
import hashlib
import json
from uuid import UUID

from sqlalchemy import insert, select

from app.api.deps import require
from app.core.errors import fail
from app.models.catalog_layout import Block, BlockItem, LayoutHead, Revision
from app.services import catalog_layout_content as content, definition_catalog
from app.services.audit import audit
from app.services.authorization import fresh_actor
from app.services.catalog_layout_schema import Draft, Layout, Publish


def editor(db, ctx, module, *, write=False):
    actor = fresh_actor(db, ctx, 'agents:manage', shared=not write)
    definition_catalog.require_admin(db, actor, 'agents')
    definition_catalog.require_admin(db, actor, 'skills')
    require(actor, 'agents:use' if module != 'skills' else 'skills:use')
    return actor


def _head(db, ctx, module, *, write=False):
    query = select(LayoutHead).where(LayoutHead.org_id == ctx.org_id, LayoutHead.module == module)
    head = db.scalar(query.with_for_update() if write else query)
    return head or LayoutHead(org_id=ctx.org_id, module=module, draft_version=0)


def _revisions(ctx, module):
    return select(Revision).where(Revision.org_id == ctx.org_id, Revision.module == module)


def _load(db, org_id, versions):
    """Batch the blocks and their ordered references, including empty sections."""
    layouts = {rev.id: {'mode': rev.mode, 'blocks': []} for rev in versions}
    if not layouts:
        return layouts
    sections = {}
    for row in db.scalars(select(Block).where(Block.org_id == org_id, Block.revision_id.in_(layouts.keys()))
                          .order_by(Block.position)):
        block = dict(row.settings, id=str(row.block_id), surface=row.surface, kind=row.kind, items=[])
        layouts[row.revision_id]['blocks'].append(block)
        sections[row.revision_id, row.block_id] = block['items']
    for item in db.scalars(select(BlockItem).where(BlockItem.org_id == org_id,
                                                   BlockItem.revision_id.in_(layouts.keys()))
                           .order_by(BlockItem.position)):
        sections[item.revision_id, item.block_id].append(
            {'id': item.target_key, 'pinned': item.pinned, 'note': item.note})
    return layouts


def _store(db, ctx, head, layout, *, version=None, request_id=None, reason='', digest=''):
    revision = Revision(org_id=ctx.org_id, module=head.module, actor_id=ctx.member.id, mode=layout['mode'],
                        base_revision_id=head.current_revision_id, version=version,
                        reason=reason, digest=digest, request_id=request_id)
    db.add(revision)
    db.flush()
    blocks, items = [], []
    for order, block in enumerate(layout['blocks']):
        ids = dict(org_id=ctx.org_id, revision_id=revision.id, block_id=UUID(block['id']))
        settings = {k: v for k, v in block.items() if k not in ('id', 'surface', 'kind', 'items')}
        blocks.append(dict(ids, position=order, surface=block['surface'], kind=block['kind'], settings=settings))
        items.extend(dict(ids, position=i, target_key=item['id'], pinned=item['pinned'], note=item['note'])
                     for i, item in enumerate(block['items']))
    if blocks:
        db.execute(insert(Block), blocks)
    if items:
        db.execute(insert(BlockItem), items)
    head.draft_version += 1
    if version is None:
        head.draft_revision_id = revision.id
    else:
        head.current_revision_id, head.draft_revision_id = revision.id, None
    db.add(head)
    db.flush()
    return revision


def _version(db, head):
    if not head.current_revision_id:
        return 0
    return db.scalar(select(Revision.version).where(Revision.org_id == head.org_id,
                     Revision.module == head.module, Revision.id == head.current_revision_id))


def state(db, ctx, module):
    head = _head(db, ctx, module)
    ids = {head.current_revision_id, head.draft_revision_id} - {None}
    revisions = db.scalars(_revisions(ctx, module).where(Revision.id.in_(ids))).all() if ids else []
    layouts = _load(db, ctx.org_id, revisions)
    current = layouts.get(head.current_revision_id, {'mode': 'default', 'blocks': []})
    pool = content.candidates(db, ctx, module, member=False)
    draft = layouts.get(head.draft_revision_id)
    warnings = []
    if draft is None:
        draft = current if current['mode'] == 'custom' else content.seed(module, pool, warnings=warnings)
    return dict(version=next((r.version for r in revisions if r.id == head.current_revision_id), 0),
                base_revision_id=head.current_revision_id, draft_version=head.draft_version,
                draft=draft, current=current, has_draft=bool(head.draft_revision_id),
                groups=content.groups(db, ctx), candidates=pool, warnings=warnings,
                issues=content.issues(db, ctx, module, draft, pool))


def _compare(head, body):
    if head.current_revision_id != body.base_revision_id or head.draft_version != body.expected_version:
        fail(409, 'LAYOUT_CONFLICT', '目录或草稿已被其他管理员更新，请刷新后核对修改')


def save(db, ctx, request, module, body: Draft):
    head = _head(db, ctx, module, write=True)
    _compare(head, body)
    layout = body.layout.checked(module)
    rev = _store(db, ctx, head, layout)
    audit(db, ctx, request, 'catalog.layout.drafted', 'catalog_layout', rev.id,
          {'module': module, 'draft_version': head.draft_version, 'blocks': len(layout['blocks'])})
    return state(db, ctx, module)


def _projection(db, ctx, module, layout, version):
    custom = layout['mode'] == 'custom'
    blocks = []
    if custom:
        pool = content.candidates(db, ctx, module, member=True)
        blocks = content.project(db, ctx, module, layout, pool)
    return dict(custom=custom, blocks=blocks, version=version)


def reader(db, ctx, module):
    # Keep permission checks, the head and its RLS-visible revision in one locked read.
    return fresh_actor(db, ctx, 'skills:use' if module == 'skills' else 'agents:use', shared=True)


def read(db, ctx, module):
    head = _head(db, ctx, module)
    if not head.current_revision_id:
        return dict(custom=False, blocks=[], version=0)
    rev = db.scalar(_revisions(ctx, module).where(Revision.id == head.current_revision_id,
                                                   Revision.version.is_not(None)))
    if not rev:
        fail(409, 'LAYOUT_CHANGED', '目录版本发生变化，请刷新重试')
    layout = _load(db, ctx.org_id, [rev])[rev.id]
    return _projection(db, ctx, module, layout, rev.version)


def preview(db, ctx, module, layout):
    head = _head(db, ctx, module)
    pool = content.candidates(db, ctx, module, member=False)
    issues = content.issues(db, ctx, module, layout, pool)
    projected = _projection(db, ctx, module, layout, _version(db, head) + 1)
    # Bind the confirmation to both the stored data and the resolved references seen at preview.
    surfaces = {b['surface'] for b in layout['blocks'] if b['visible'] and not b['archived']}
    catalog = sorted((row for row in pool if row['surface'] in surfaces), key=lambda r: (r['surface'], r['id']))
    payload = [str(ctx.org_id), module, str(head.current_revision_id), head.draft_version, layout,
               projected, catalog, content.groups(db, ctx) if any(b['group_ids'] for b in layout['blocks']) else []]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return dict(preview=projected, issues=issues, expected_digest=digest)


def publish(db, ctx, request, module, body: Publish):
    head = _head(db, ctx, module, write=True)
    prior = db.scalar(_revisions(ctx, module).where(Revision.request_id == body.request_id))
    if prior:
        if (prior.digest, prior.actor_id, prior.reason, prior.base_revision_id) != (
                body.expected_digest, ctx.member.id, body.reason, body.base_revision_id):
            fail(409, 'LAYOUT_REPLAY', '该请求编号已用于另一项发布')
        return state(db, ctx, module)
    _compare(head, body)
    if not head.draft_revision_id:
        fail(409, 'LAYOUT_NO_DRAFT', '请先保存草稿并预览')
    draft = db.scalar(_revisions(ctx, module).where(Revision.id == head.draft_revision_id,
                                                    Revision.version.is_(None)))
    if not draft or draft.base_revision_id != head.current_revision_id:
        fail(409, 'LAYOUT_CONFLICT', '草稿的基础版本已变化，请重新核对')
    layout = Layout.model_validate(_load(db, ctx.org_id, [draft])[draft.id]).checked(module)
    check = preview(db, ctx, module, layout)
    if check['issues']:
        fail(422, 'LAYOUT_INVALID', check['issues'][0])
    if check['expected_digest'] != body.expected_digest:
        fail(409, 'LAYOUT_PREVIEW_CHANGED', '预览内容已变化，请重新预览并确认')
    rev = _store(db, ctx, head, layout, version=check['preview']['version'], request_id=body.request_id,
                 reason=body.reason, digest=body.expected_digest)
    audit(db, ctx, request, 'catalog.layout.published', 'catalog_layout', rev.id,
          {'module': module, 'mode': rev.mode, 'version': rev.version, 'blocks': len(layout['blocks'])})
    return state(db, ctx, module)


def history(db, ctx, module, page, limit):
    query = _revisions(ctx, module).where(Revision.version.is_not(None)).order_by(Revision.version.desc())
    versions = db.scalars(query.offset((page - 1) * limit).limit(limit)).all()
    layouts = _load(db, ctx.org_id, versions)
    return {'items': [dict(id=rev.id, version=rev.version, reason=rev.reason, created_at=rev.created_at,
                           layout=layouts[rev.id]) for rev in versions]}


def restore_preview(db, ctx, module, revision_id):
    rev = db.scalar(_revisions(ctx, module).where(Revision.id == revision_id, Revision.version.is_not(None)))
    if not rev:
        fail(404, 'LAYOUT_NOT_FOUND', '未找到该发布版本')
    layout = _load(db, ctx.org_id, [rev])[rev.id]
    return dict(preview(db, ctx, module, layout), layout=layout)
