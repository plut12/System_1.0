"""Organization directory editing and permission-filtered member views."""
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.deps import CTX, DB
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.integrations import skillhub
from app.services import catalog_layout_content as content, catalog_layouts as layouts
from app.services.catalog_layout_schema import Draft, Module, Preview, Publish, Surface


def private(response: Response):
    response.headers['Cache-Control'] = 'private, no-store'


router = APIRouter(tags=['分类与板块'], dependencies=[Depends(private)])
ADMIN = '/admin/catalog-layouts/{module}'


@router.get(ADMIN)
def state(module: Module, db: DB, ctx: CTX):
    return layouts.state(db, layouts.editor(db, ctx, module), module)


@router.get(ADMIN + '/candidates')
def candidates(module: Module, db: DB, ctx: CTX, surface: Surface | None = None,
               q: str = Query('', max_length=100), page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=200)):
    actor = layouts.editor(db, ctx, module)
    pool = content.candidates(db, actor, module, member=False)
    query = q.strip().casefold()
    rows = [row for row in pool if (not surface or row['surface'] == surface)
            and query in ' '.join([row['name'], row['category'], row['description'], *row['tags']]).casefold()]
    return {'items': rows[(page - 1) * limit: page * limit], 'total': len(rows)}


@router.put(ADMIN + '/draft')
def save(module: Module, body: Draft, request: Request, db: DB, ctx: CTX):
    return layouts.save(db, layouts.editor(db, ctx, module, write=True), request, module, body)


@router.post(ADMIN + '/preview')
def preview(module: Module, body: Preview, db: DB, ctx: CTX):
    return layouts.preview(db, layouts.editor(db, ctx, module), module, body.layout.checked(module))


@router.post(ADMIN + '/publish')
def publish(module: Module, body: Publish, request: Request, db: DB, ctx: CTX):
    return layouts.publish(db, layouts.editor(db, ctx, module, write=True), request, module, body)


@router.get(ADMIN + '/revisions')
def revisions(module: Module, db: DB, ctx: CTX, page: int = Query(1, ge=1), limit: int = Query(20, ge=1, le=50)):
    return layouts.history(db, layouts.editor(db, ctx, module), module, page, limit)


@router.post(ADMIN + '/revisions/{revision_id}/restore-preview')
def restore(module: Module, revision_id: UUID, db: DB, ctx: CTX):
    return layouts.restore_preview(db, layouts.editor(db, ctx, module), module, revision_id)


@router.get('/catalog-layouts/{module}')
def member(module: Module, db: DB, ctx: CTX):
    return layouts.read(db, layouts.reader(db, ctx, module), module)


@router.get('/catalog-layouts/skills/hub/{block_id}')
def hub(block_id: UUID, db: DB, ctx: CTX, q: str = Query('', max_length=100),
        page: int = Query(1, ge=1), limit: int = Query(24, ge=1, le=100), sort: skillhub.Sort = 'score'):
    actor = layouts.reader(db, ctx, 'skills')
    layout = layouts.read(db, actor, 'skills')
    block = next((b for b in layout['blocks'] if b['surface'] == 'hub' and b['id'] == str(block_id)), None)
    if not block:
        fail(404, 'LAYOUT_NOT_FOUND', '该专题不可用')
    # End the read transaction and release the organization lock before any upstream request.
    org_id, member_id = actor.org_id, actor.member.id
    db.commit()

    def recheck():
        set_memory_scope(db, org_id, member_id)
        current = layouts.reader(db, actor, 'skills')
        if block not in layouts.read(db, current, 'skills')['blocks']:
            fail(409, 'LAYOUT_CHANGED', '专题已变化，请刷新重试')
        return current

    return content.hub_items(db, actor, block, q, page, limit, sort, before_local=recheck)
