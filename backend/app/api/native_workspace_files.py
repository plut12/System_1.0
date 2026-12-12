"""On-demand file references from this desktop's registered workspace directory."""
from hashlib import sha256
from itertools import islice
import os
from pathlib import Path
import stat
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CTX, DB
from app.api.files import ALLOWED
from app.api.workspaces import files_access
from app.core.config import get_settings
from app.core.errors import fail
from app.services import local_desktop, project_workspaces, workspace_connectors

router = APIRouter(prefix='/workspaces', tags=['项目工作空间'])
SCAN_LIMIT = 50_000


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    relative_path: str = Field(min_length=1, max_length=2048)
    version: str = Field(pattern='^[0-9a-f]{64}$')


def root_for_reference(request, db, ctx, workspace_id):
    files_access(ctx, write=True)  # Selection imports a version as a space entry.
    space = project_workspaces.get_space(db, ctx.org_id, ctx.member.id, workspace_id, active=True)
    if not local_desktop.available(request):
        return None
    connector = workspace_connectors.binding_for(db, space)
    if connector and connector.status == 'connected':
        return None
    root = local_desktop.registered_root(space)
    if root is None:
        return None
    # Keep the registered directory identity for the traversal and each file open.
    with local_desktop.pinned_directory(root) as info:
        identity = [info.st_dev, info.st_ino]
        if local_desktop.registered_root(space) != root:
            fail(409, 'LOCAL_FOLDER_CHANGED', '空间目录已变更，请重新打开文件列表')
    return root, identity


def version(info):
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return sha256(repr(stamp).encode('ascii')).hexdigest()


def candidates(root, identity, query, size_limit):
    disk = local_desktop.directory_files()
    directories = ['']
    remaining = SCAN_LIMIT
    while directories:
        prefix = directories.pop()
        # Pin the actual parent the same way as for a read, including on POSIX.
        with disk.protected_parent(root, identity, prefix + 'file') as anchor:
            with os.scandir(anchor.parent) as entries:
                names = sorted(islice((e.name for e in entries), remaining + 1))
            remaining -= len(names)
            if remaining < 0:
                fail(413, 'LOCAL_FOLDER_LIMIT', '本机目录条目过多，请缩小空间目录范围')
            children = []
            for name in names:
                relative = prefix + name
                try:
                    disk.parts(relative)
                    info = (anchor.parent / name).lstat()
                except (disk.UnsafePath, FileNotFoundError):
                    continue
                if disk._redirected(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if relative.count('/') < 63 and len(relative) < 2043:
                        children.append(relative + '/')
                elif (disk._regular(info) and 0 < info.st_size <= size_limit and Path(name).suffix.lower() in ALLOWED
                      and query in relative.casefold()):
                    yield {'relative_path': relative, 'version': version(info)}
            directories.extend(reversed(children))


@router.get('/{workspace_id}/native-files')
def list_files(workspace_id: UUID, request: Request, db: DB, ctx: CTX, q: str = Query('', max_length=200),
               page: int = Query(1, ge=1, le=SCAN_LIMIT), page_size: int = Query(20, ge=1, le=100)):
    binding = root_for_reference(request, db, ctx, workspace_id)
    if binding is None:
        return {'items': [], 'has_more': False}
    start = (page - 1) * page_size
    try:
        rows = list(islice(candidates(*binding, q.strip().casefold(), get_settings().max_upload_bytes),
                           start, start + page_size + 1))
    except (ValueError, OSError):
        fail(409, 'LOCAL_FOLDER_CHANGED', '空间目录无法读取，请重新打开文件列表')
    return {'items': rows[:page_size], 'has_more': len(rows) > page_size}


@router.post('/{workspace_id}/native-files/read')
def read_file(workspace_id: UUID, body: Selection, request: Request, db: DB, ctx: CTX):
    binding = root_for_reference(request, db, ctx, workspace_id)
    if binding is None:
        fail(404, 'LOCAL_FILE_NOT_FOUND', '本机空间文件不可用')
    if Path(body.relative_path).suffix.lower() not in ALLOWED:
        fail(422, 'FILE_TYPE', '此文件格式暂不支持引用')
    disk = local_desktop.directory_files()
    maximum = get_settings().max_upload_bytes
    try:
        with disk.protected_parent(*binding, body.relative_path) as path, disk.regular_reader(path) as (stream, info):
            # Windows can expose different ctime values for path and handle stats.
            # Compare the selected path to the listing, and the open handle to itself.
            if not 0 < info.st_size <= maximum or version(path.lstat()) != body.version:
                raise disk.SourceChanged()
            contents = stream.read(info.st_size + 1)
            if (len(contents) != info.st_size or version(os.fstat(stream.fileno())) != version(info)
                    or version(path.lstat()) != body.version):
                raise disk.SourceChanged()
    except (ValueError, OSError):
        fail(409, 'LOCAL_FILE_CHANGED', '所选文件已变更或无法读取，请刷新后重选')
    return Response(contents, media_type='application/octet-stream',
                    headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
