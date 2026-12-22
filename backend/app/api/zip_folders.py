"""Admin-only management of a single organization's ZIP editor bindings."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CTX, DB
from app.services import zip_folders as folders, capability_packages
from app.services.audit import audit
from app.services.authorization import fresh_actor

router = APIRouter(prefix='/admin/imported-expert-folders', tags=['ZIP 专家本地目录'])


class Prepare(BaseModel):
    model_config = ConfigDict(extra='forbid')
    agent_ids: list[UUID] = Field(min_length=1, max_length=100)
    expected_digest: str | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    new_copy: bool = False


class Publish(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    expected_digest: str = Field(pattern='^[a-f0-9]{64}$')
    restore: bool = False
    resolve: dict[str, Literal['local', 'current']] = Field(default_factory=dict, max_length=12)


def manager(db, ctx):
    ctx = fresh_actor(db, ctx, 'agents:manage', shared=True)
    capability_packages.require_management(db, ctx)
    return ctx


@router.get('')
def listing(response: Response, db: DB, ctx: CTX, agent_id: UUID | None = None,
            page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=100)):
    capability_packages.require_management(db, ctx)
    response.headers['Cache-Control'] = 'no-store'
    return folders.listing(db, ctx.org_id, agent_id, page, limit)


@router.post('/prepare')
def prepare(body: Prepare, request: Request, db: DB, ctx: CTX):
    ctx = manager(db, ctx)
    result = folders.prepare(db, ctx.org_id, body.agent_ids, body.expected_digest, copy=body.new_copy)
    if body.expected_digest:
        for row in result['items']:
            if row['action'] != 'skip':
                audit(db, ctx, request, 'zip.folder.prepare', 'agent', row['agent_id'],
                      {'key': row['key'], 'package': row['package_id'], 'action': row['action']})
    return result


@router.get('/{ident}/preview')
def preview(ident: UUID, response: Response, db: DB, ctx: CTX, restore: bool = False):
    capability_packages.require_management(db, ctx)
    response.headers['Cache-Control'] = 'no-store'
    return folders.preview(db, ctx.org_id, ident, restore)


@router.post('/{ident}/publish')
def publish(ident: UUID, body: Publish, request: Request, db: DB, ctx: CTX):
    return folders.publish(db, manager(db, ctx), request, ident, body)


@router.post('/{ident}/retry')
def retry(ident: UUID, request: Request, db: DB, ctx: CTX):
    ctx = manager(db, ctx)
    agent, package, folder = folders.get(db, ctx.org_id, ident, lock=True)
    folders.root(ctx.org_id)
    if not folder:
        folders.changed()
    db.refresh(folder, with_for_update=True)
    if folder.state != 'failed' or folder.error == 'unsupported' or folder.base_package_id != package.id:
        folders.changed('当前状态不能重试，请核对本地副本')
    folder.state, folder.error = 'queued', ''
    audit(db, ctx, request, 'zip.folder.retry', 'agent', ident, {'job': str(folder.job_id)})
    return folders.describe(ctx.org_id, agent, package, folder)
