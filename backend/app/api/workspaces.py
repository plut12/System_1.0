"""个人项目工作空间、目录与文件夹导入。"""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.deps import CTX, DB, require
from app.api.files import ALLOWED
from app.core.config import get_settings
from app.core.errors import fail
from app.core.validation import DatabaseText
from app.services import project_workspaces as spaces, workspace_imports as imports
from app.services import local_desktop
from app.services.audit import audit

router = APIRouter(prefix='/workspaces', tags=['项目工作空间'])


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid')


class SpaceCreate(Payload):
    name: DatabaseText = Field(min_length=1, max_length=255)
    client_request_id: UUID
    directory_source: Literal['managed', 'browser'] = 'managed'


class PickFolder(Payload):
    client_request_id: UUID


class OpenFolder(Payload):
    action: Literal['choose', 'create'] | None = None
    browser_folder: DatabaseText | None = Field(default=None, min_length=1, max_length=255)

    @model_validator(mode='after')
    def validate_folder_name(self):
        if self.browser_folder:
            spaces.segment(self.browser_folder)
        return self


class SpaceUpdate(Payload):
    expected_revision: int = Field(ge=1)
    name: DatabaseText | None = Field(default=None, min_length=1, max_length=255)
    archived: bool | None = None


class EntryCreate(Payload):
    name: DatabaseText | None = Field(default=None, min_length=1, max_length=255)
    kind: Literal['folder', 'file']
    file_id: UUID | None = None
    parent_id: UUID | None = None

    @model_validator(mode='after')
    def validate_source(self):
        if self.kind == 'folder' and (self.file_id or not self.name):
            raise ValueError('创建目录需要目录名')
        if self.kind == 'file' and not self.file_id:
            raise ValueError('请选择已有文件')
        return self


class ImportItem(Payload):
    item_id: UUID
    relative_path: DatabaseText = Field(min_length=1, max_length=2048)
    size_bytes: int = Field(ge=0, le=2**63-1)
    sha256: str = Field(pattern='^[a-f0-9]{64}$')


class ImportCreate(Payload):
    client_request_id: UUID
    items: list[ImportItem] = Field(min_length=1, max_length=5000)


def files_access(ctx, *, write=False):
    require(ctx, 'chat:use')
    require(ctx, 'files:read')
    if write:
        require(ctx, 'files:write')


@router.get('')
def index(db: DB, ctx: CTX, q: str = Query('', max_length=200), archived: bool = False,
          page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100),
          offset: Annotated[int | None, Query(ge=0, le=2**63-1, description='首条记录的偏移量，指定时优先于 page')] = None):
    require(ctx, 'chat:use')
    return spaces.list_spaces(db, ctx, q, archived, page, page_size, offset)


@router.post('', status_code=201)
def create(body: SpaceCreate, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    row = spaces.create_space(db, ctx, body.name, body.client_request_id)
    audit(db, ctx, request, 'workspace.create', 'project_workspace', row.id)
    if local_desktop.available(request) and 'files:read' in ctx.permissions:
        local_desktop.register_created(row, body.directory_source)
    return spaces.space_data(row)


@router.get('/import-options')
def import_options(ctx: CTX):
    files_access(ctx, write=True)
    return {'formats': sorted(ALLOWED), 'max_upload_bytes': get_settings().max_upload_bytes}


@router.get('/local-desktop')
def local_desktop_status(request: Request, ctx: CTX):
    files_access(ctx)
    if local_desktop.available(request):
        return {'available': True, 'base_path': str(local_desktop.managed_base())}
    return {'available': False}


@router.post('/pick-local-folder')
def pick_local_folder(body: PickFolder, request: Request, db: DB, ctx: CTX):
    files_access(ctx, write=True)
    if not local_desktop.available(request):
        fail(403, 'LOCAL_DESKTOP_UNAVAILABLE', '请在本机桌面工作台选择目录')
    space = local_desktop.pick_folder(db, ctx, request, body.client_request_id)
    if space is None:
        return {'status': 'cancelled'}
    audit(db, ctx, request, 'workspace.pick_folder', 'project_workspace', space.id)
    return {'status': 'selected', 'space': spaces.space_data(space)}


@router.get('/{workspace_id}/local-folder')
def local_folder_status(workspace_id: UUID, request: Request, db: DB, ctx: CTX):
    files_access(ctx)
    space = spaces.get_space(db, ctx.org_id, ctx.member.id, workspace_id)
    if not local_desktop.available(request):
        return {'status': 'unavailable'}
    return local_desktop.folder_status(db, space, request)


@router.post('/{workspace_id}/open-local-folder')
def open_local_folder(workspace_id: UUID, request: Request, db: DB, ctx: CTX, body: OpenFolder):
    files_access(ctx)
    if not local_desktop.available(request):
        fail(403, 'LOCAL_DESKTOP_UNAVAILABLE', '请在本机桌面工作台打开目录')
    space = spaces.lock_space(db, ctx.org_id, ctx.member.id, workspace_id, active=True)
    return local_desktop.open_folder(db, ctx, space, request, body)


@router.get('/{workspace_id}')
def info(workspace_id: UUID, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    return spaces.space_data(spaces.get_space(db, ctx.org_id, ctx.member.id, workspace_id))


@router.patch('/{workspace_id}')
def edit(workspace_id: UUID, body: SpaceUpdate, request: Request, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    row = spaces.edit_space(db, ctx, workspace_id, body)
    audit(db, ctx, request, 'workspace.update', 'project_workspace', row.id, {'revision': row.revision})
    return spaces.space_data(row)


@router.get('/{workspace_id}/reference-files')
def reference_files(workspace_id: UUID, db: DB, ctx: CTX, q: str = Query('', max_length=200),
                    page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100)):
    files_access(ctx)
    space = spaces.get_space(db, ctx.org_id, ctx.member.id, workspace_id, active=True)
    return spaces.reference_files(db, space, q, page, page_size)


@router.get('/{workspace_id}/entries')
def entries(workspace_id: UUID, db: DB, ctx: CTX, parent_id: UUID | None = None, q: str = Query('', max_length=200),
            artifacts: bool = False, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=100)):
    files_access(ctx)
    space = spaces.get_space(db, ctx.org_id, ctx.member.id, workspace_id)
    return spaces.list_entries(db, space, parent_id, q, artifacts, page, page_size)


@router.post('/{workspace_id}/entries', status_code=201)
def add_entry(workspace_id: UUID, body: EntryCreate, request: Request, db: DB, ctx: CTX):
    files_access(ctx, write=True)
    space = spaces.lock_space(db, ctx.org_id, ctx.member.id, workspace_id, active=True)
    result = spaces.add_manual_entry(db, space, body)
    audit(db, ctx, request, 'workspace.entry.add', 'workspace_entry', result['id'])
    return result


@router.delete('/{workspace_id}/entries/{entry_id}')
def remove_entry(workspace_id: UUID, entry_id: UUID, request: Request, db: DB, ctx: CTX):
    files_access(ctx, write=True)
    space = spaces.lock_space(db, ctx.org_id, ctx.member.id, workspace_id, active=True)
    spaces.remove_entry(db, space, entry_id)
    audit(db, ctx, request, 'workspace.entry.remove', 'workspace_entry', entry_id)
    return {'ok': True}


@router.post('/{workspace_id}/imports', status_code=201)
def create_import(workspace_id: UUID, body: ImportCreate, request: Request, db: DB, ctx: CTX, reference: bool = False):
    files_access(ctx, write=True)
    space = spaces.lock_space(db, ctx.org_id, ctx.member.id, workspace_id, active=True)
    result = imports.create_batch(db, space, body, reference=reference)
    audit(db, ctx, request, 'workspace.import', 'workspace_import_batch', result['id'], {'count': len(body.items)})
    return result


@router.get('/{workspace_id}/imports/{batch_id}')
def get_import(workspace_id: UUID, batch_id: UUID, db: DB, ctx: CTX):
    files_access(ctx)
    space = spaces.get_space(db, ctx.org_id, ctx.member.id, workspace_id)
    return imports.report(db, imports.get_batch(db, space, batch_id))


@router.put('/{workspace_id}/imports/{batch_id}/items/{item_id}')
def put_item(workspace_id: UUID, batch_id: UUID, item_id: UUID, file: UploadFile, db: DB, ctx: CTX):
    files_access(ctx, write=True)
    return imports.put_item(db, ctx, workspace_id, batch_id, item_id, file)
