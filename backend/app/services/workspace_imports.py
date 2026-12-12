"""分项导入保留客户端相对路径，上传重试使用同一份持久化清单和预留文件 ID。"""
import hashlib
import json
import logging
import mimetypes
from pathlib import PurePosixPath

from fastapi import HTTPException
from sqlalchemy import select

from app.api.files import ALLOWED
from app.core.config import get_settings
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.integrations.storage import object_storage
from app.models.entities import FileAsset
from app.models.workspaces import WorkspaceImportBatch, WorkspaceImportItem
from app.services import project_workspaces as ws

logger = logging.getLogger(__name__)


def path_parts(path):
    if len(path) > 2048 or '\\' in path or len(path.split('/')) > 64:
        fail(422, 'WORKSPACE_PATH', '导入路径格式无效')
    return [ws.segment(p) for p in path.split('/')]


def walk_parent(db, space, parts, *, create):
    parent = None
    for part in parts:
        row = ws.child(db, space, parent, part)
        if row is None:
            if not create:
                return None, True
            row = ws.add_entry(db, space, parent, part, source_kind='import')
        if row.kind != 'folder':
            fail(409, 'WORKSPACE_ENTRY_EXISTS', '目录路径与现有文件同名')
        parent = row
    return parent, False


def preflight(db, space, path, size):
    parts = path_parts(path)
    if PurePosixPath(parts[-1]).suffix.lower() not in ALLOWED:
        return 'skipped', 'FILE_TYPE'
    if size > get_settings().max_upload_bytes:
        return 'skipped', 'FILE_TOO_LARGE'
    if not size:
        return 'skipped', 'EMPTY_FILE'
    try:
        parent, missing = walk_parent(db, space, parts[:-1], create=False)
    except HTTPException as error:
        if error.status_code == 409:
            return 'conflict', 'WORKSPACE_ENTRY_EXISTS'
        raise
    if not missing and ws.child(db, space, parent, parts[-1]):
        return 'conflict', 'WORKSPACE_ENTRY_EXISTS'
    return 'pending', None


def get_batch(db, space, ident):
    batch = db.scalar(select(WorkspaceImportBatch).where(WorkspaceImportBatch.id == ident,
        WorkspaceImportBatch.project_workspace_id == space.id, WorkspaceImportBatch.org_id == space.org_id,
        WorkspaceImportBatch.owner_id == space.owner_id))
    if not batch:
        fail(404, 'WORKSPACE_BATCH_NOT_FOUND', '导入批次不存在')
    return batch


def report(db, batch):
    rows = db.scalars(select(WorkspaceImportItem).where(WorkspaceImportItem.batch_id == batch.id)
        .order_by(WorkspaceImportItem.relative_path, WorkspaceImportItem.item_id))
    items = [{**{k: getattr(row, k) for k in ('item_id', 'relative_path', 'size_bytes', 'sha256', 'entry_id',
        'status', 'error_code')}, 'file_id': row.reserved_file_id if row.status == 'completed' else None} for row in rows]
    pending = any(i['status'] in ('pending', 'failed') for i in items)
    status = 'pending' if pending else ('completed' if all(i['status'] == 'completed' for i in items) else 'partial')
    return {'id': batch.id, 'project_workspace_id': batch.project_workspace_id, 'status': status, 'items': items}


def ensure_reference(db, space, item):
    """用户再次选中同一版本时，重用原件并保证其目录条目仍可引用。调用方已锁定空间。"""
    if item.status != 'completed':
        return
    asset = db.scalar(select(FileAsset).where(FileAsset.id == item.reserved_file_id,
        FileAsset.org_id == space.org_id, FileAsset.owner_id == space.owner_id, ws.visible_file()))
    if not asset:
        fail(404, 'WORKSPACE_FILE_UNAVAILABLE', '已保存的文件版本不存在或不可用')
    parts = path_parts(item.relative_path)
    parent, _ = walk_parent(db, space, parts[:-1], create=True)
    entry = ws.child(db, space, parent, parts[-1])
    if entry and entry.file_id != asset.id:
        fail(409, 'WORKSPACE_ENTRY_EXISTS', '项目路径已有其他条目')
    if not entry:
        entry = ws.add_entry(db, space, parent, parts[-1], asset=asset, source_kind='import')
    item.entry_id = entry.id


def create_batch(db, space, body, *, reference=False):
    if reference and len(body.items) != 1:
        fail(422, 'WORKSPACE_REFERENCE_COUNT', '请单独选择要引用的文件')
    if len({item.item_id for item in body.items}) != len(body.items):
        fail(422, 'WORKSPACE_DUPLICATE_ITEM', '导入项标识重复')
    manifest = sorted((str(item.item_id), item.relative_path, item.size_bytes, item.sha256) for item in body.items)
    digest = hashlib.sha256(json.dumps(manifest, ensure_ascii=False).encode()).hexdigest()
    existing = db.scalar(select(WorkspaceImportBatch).where(WorkspaceImportBatch.project_workspace_id == space.id,
        WorkspaceImportBatch.client_request_id == body.client_request_id))
    if existing:
        if existing.request_digest != digest:
            fail(409, 'REQUEST_CHANGED', '导入请求已用于另一份清单')
        if reference:
            ensure_reference(db, space, db.get(WorkspaceImportItem, (existing.id, body.items[0].item_id)))
        return report(db, existing)
    batch = WorkspaceImportBatch(org_id=space.org_id, owner_id=space.owner_id, project_workspace_id=space.id,
        client_request_id=body.client_request_id, request_digest=digest)
    db.add(batch)
    db.flush()
    seen_files, seen_dirs = set(), set()
    for item in body.items:
        parts = path_parts(item.relative_path)
        path = '/'.join(parts)
        canonical = ws.key(path)
        ancestors = {ws.key('/'.join(parts[:i])) for i in range(1, len(parts))}
        status, error = preflight(db, space, path, item.size_bytes)
        if status == 'pending':
            if canonical in (seen_files | seen_dirs) or ancestors & seen_files:
                status, error = 'conflict', 'WORKSPACE_ENTRY_EXISTS'
            else:
                seen_dirs.update(ancestors)
                seen_files.add(canonical)
        db.add(WorkspaceImportItem(batch_id=batch.id, item_id=item.item_id, org_id=space.org_id,
            owner_id=space.owner_id, project_workspace_id=space.id, relative_path=path,
            size_bytes=item.size_bytes, sha256=item.sha256, status=status, error_code=error))
    db.flush()
    return report(db, batch)


def verify_upload(file, item):
    size, checksum = 0, hashlib.sha256()
    while chunk := file.file.read(1024 * 1024):
        size += len(chunk)
        if size > get_settings().max_upload_bytes:
            fail(413, 'FILE_TOO_LARGE', '文件超过上传大小限制')
        checksum.update(chunk)
    if size != item.size_bytes or checksum.hexdigest() != item.sha256:
        fail(409, 'WORKSPACE_CONTENT_CHANGED', '文件内容与导入清单不同，请重新选择原文件')
    file.file.seek(0)


def put_item(db, ctx, workspace_id, batch_id, item_id, file):
    # 在读取网络上传字节之后才占用空间锁。失败重试复用批次中的预留 ID。
    space = ws.get_space(db, ctx.org_id, ctx.member.id, workspace_id)
    batch = get_batch(db, space, batch_id)
    item = db.get(WorkspaceImportItem, (batch.id, item_id))
    if not item:
        fail(404, 'WORKSPACE_IMPORT_ITEM_NOT_FOUND', '导入项不存在')
    verify_upload(file, item)
    space = ws.lock_space(db, ctx.org_id, ctx.member.id, workspace_id)
    db.refresh(item)
    if item.status == 'completed':
        return report(db, batch)
    if space.archived_at:
        fail(409, 'WORKSPACE_ARCHIVED', '请先恢复工作空间再继续导入')
    if item.status == 'skipped':
        fail(422, item.error_code, '该文件不满足导入条件')
    if item.status == 'conflict':
        fail(409, item.error_code, '清单中的路径冲突，请改名后重新导入')
    parts = path_parts(item.relative_path)
    try:
        parent, _ = walk_parent(db, space, parts[:-1], create=True)
        if ws.child(db, space, parent, parts[-1]):
            fail(409, 'WORKSPACE_ENTRY_EXISTS', '同一目录已有同名条目')
    except HTTPException as error:
        if error.status_code == 409:
            item.status, item.error_code = 'conflict', 'WORKSPACE_ENTRY_EXISTS'
            db.commit()
        raise
    asset_id = item.reserved_file_id
    ext = PurePosixPath(parts[-1]).suffix.lower()
    bucket = get_settings().minio_bucket
    object_key = f'{space.org_id}/{asset_id}/workspace-import{ext}'
    content_type = mimetypes.guess_type(parts[-1])[0] or 'application/octet-stream'
    try:
        object_storage().put_object(bucket, object_key, file.file, item.size_bytes, content_type=content_type)
    except Exception:
        item.status, item.error_code = 'failed', 'STORAGE_UNAVAILABLE'
        db.commit()
        fail(503, 'STORAGE_UNAVAILABLE', '文件存储暂不可用，可重试该项')
    org_id, owner_id = space.org_id, space.owner_id
    try:
        asset = FileAsset(id=asset_id, org_id=org_id, owner_id=owner_id, bucket=bucket, object_key=object_key,
            name=parts[-1], size_bytes=item.size_bytes, content_type=content_type, sha256=item.sha256,
            status='ready', in_file_space=True)
        db.add(asset)
        db.flush()
        entry = ws.add_entry(db, space, parent, parts[-1], asset=asset, source_kind='import')
        item.status, item.error_code, item.entry_id = 'completed', None, entry.id
        db.flush()
        result = report(db, batch)
        db.commit()
        return result
    except Exception:
        # 先锁定空间并重新读取最终提交结果，处理 COMMIT 成功但确认丢失的情况。
        db.rollback()
        set_memory_scope(db, org_id, owner_id)
        ws.lock_space(db, org_id, owner_id, workspace_id)
        current = db.get(WorkspaceImportItem, (batch_id, item_id), populate_existing=True)
        if current and current.status == 'completed':
            return report(db, get_batch(db, space, batch_id))
        try:
            object_storage().remove_object(bucket, object_key)
        except Exception:
            logger.warning('Workspace import cleanup deferred to stable-key retry: %s', asset_id)
        if current:
            current.status, current.error_code = 'failed', 'WORKSPACE_IMPORT_FAILED'
            db.commit()
        raise
