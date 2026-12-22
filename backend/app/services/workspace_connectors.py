"""配对与目录发现。服务端保存相对目录清单，读取某一版才接收其字节。"""
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text, update

from app.api.files import ALLOWED, file_dict
from app.core.config import get_settings
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.models.connectors import ConnectorBinding, ConnectorJob, ConnectorNode
from app.models.entities import FileAsset, Membership, User
from app.models.workspaces import WorkspaceEntry
from app.services import project_workspaces as ws
from app.services.authorization import effective_permissions, organization_lock
from app.services.workspace_imports import path_parts


def now():
    return datetime.now(UTC)


def options():
    return {'formats': sorted(ALLOWED), 'max_upload_bytes': get_settings().max_upload_bytes}


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def ownership(binding):
    return {'org_id': binding.org_id, 'owner_id': binding.owner_id,
            'project_workspace_id': binding.project_workspace_id, 'binding_id': binding.id}


def binding_for(db, space):
    return db.scalar(select(ConnectorBinding).where(ConnectorBinding.project_workspace_id == space.id,
        ConnectorBinding.org_id == space.org_id, ConnectorBinding.owner_id == space.owner_id,
        ConnectorBinding.status != 'revoked').execution_options(populate_existing=True))


def write_jobs(binding):
    # A removed entry or a revoked knowledge dependency also hides the path and outcome.
    return select(ConnectorJob).join(WorkspaceEntry, WorkspaceEntry.id == ConnectorJob.entry_id).join(
        FileAsset, FileAsset.id == ConnectorJob.file_id).where(ConnectorJob.binding_id == binding.id,
        ConnectorJob.kind == 'write', WorkspaceEntry.removed_at.is_(None), ws.visible_file())


def status(db, space, writable):
    binding = binding_for(db, space)
    data = None
    if binding and (binding.status == 'connected' or binding.expires_at > now()):
        jobs = write_jobs(binding).subquery()
        counts = dict(db.execute(select(jobs.c.status, func.count()).group_by(jobs.c.status)).all())
        data = {k: getattr(binding, k) for k in ('id', 'status', 'device_name', 'root_name', 'last_seen_at', 'last_sync_at', 'create_only')}
        data.update(online=bool(binding.last_seen_at and binding.last_seen_at >= now() - timedelta(seconds=60)),
                    pending_writes=counts.get('pending', 0), conflicts=counts.get('conflict', 0))
    return {'binding': data, 'writable': writable and not space.archived_at}


def start_pairing(db, space):
    binding = binding_for(db, space)
    if binding and binding.status == 'connected':
        fail(409, 'CONNECTOR_ALREADY_PAIRED', '请先解除已有设备绑定')
    if not binding:
        binding = ConnectorBinding(org_id=space.org_id, owner_id=space.owner_id, project_workspace_id=space.id, status='pairing')
        db.add(binding)
    code = secrets.token_urlsafe(18)
    binding.pair_digest, binding.expires_at = digest(code), now() + timedelta(minutes=10)
    db.flush()
    return {'binding_id': binding.id, 'pairing_code': code, 'expires_at': binding.expires_at}


def disconnect(db, space, expected_id):
    binding = binding_for(db, space)
    if binding and expected_id and binding.id != expected_id:
        fail(409, 'CONNECTOR_CHANGED', '设备绑定已改变，请刷新')
    if binding:
        binding.status, binding.pair_digest, binding.token_digest = 'revoked', None, None
        db.execute(update(ConnectorJob).where(ConnectorJob.binding_id == binding.id, ConnectorJob.status == 'pending')
                   .values(status='cancelled', error_code='CONNECTOR_UNBOUND', object_cleaned_at=None))
    return {'ok': True}


def authenticated_binding(db, token, *, pairing=False):
    if not token or len(token) > 256:
        fail(401, 'CONNECTOR_CREDENTIAL', '连接凭据无效或已解除绑定')
    proof = digest(token)
    column = ConnectorBinding.pair_digest if pairing else ConnectorBinding.token_digest
    db.execute(text("select set_config('app.connector_proof', :proof, true)"), {'proof': proof})
    scope = db.execute(select(ConnectorBinding.org_id, ConnectorBinding.owner_id, ConnectorBinding.project_workspace_id)
                       .where(column == proof)).first()
    if scope is None:
        fail(401, 'CONNECTOR_CREDENTIAL', '连接凭据无效或已解除绑定')
    org, owner, workspace_id = scope
    db.execute(text("select set_config('app.connector_proof', '', true)"))
    set_memory_scope(db, org, owner)
    organization_lock(db, org, shared=True)
    member = db.get(Membership, owner)
    if not member or member.org_id != org or member.status != 'active' or not db.get(User, member.user_id).is_active:
        fail(401, 'CONNECTOR_DISABLED', '设备所有者身份已失效')
    if not {'chat:use', 'files:read', 'files:write'}.issubset(effective_permissions(db, org, owner)):
        fail(403, 'CONNECTOR_FORBIDDEN', '设备所有者已失去项目文件权限')
    space = ws.lock_space(db, org, owner, workspace_id)
    binding = binding_for(db, space)
    if not binding or getattr(binding, column.key) != proof or (pairing and binding.expires_at <= now()):
        fail(401, 'CONNECTOR_CREDENTIAL', '连接凭据无效或已解除绑定')
    if space.archived_at:
        fail(409, 'WORKSPACE_ARCHIVED', '项目归档，设备同步已暂停')
    return binding


def pair(db, body, *, create_only=False):
    b = authenticated_binding(db, body.pairing_code, pairing=True)
    token = secrets.token_urlsafe(40)
    b.status, b.token_digest, b.pair_digest = 'connected', digest(token), None
    b.device_id, b.root_id = body.device_id, body.root_id
    b.create_only = create_only
    b.device_name, b.root_name = ws.segment(body.device_name), ws.segment(body.root_name)
    b.last_seen_at = now()
    return {'binding_id': b.id, 'token': token, **options()}


def canonical_path(raw):
    parts = path_parts(raw)
    if '/'.join(parts) != raw:
        fail(422, 'CONNECTOR_PATH', '相对路径包含不规范的名称')
    # Reject Windows device aliases in addition to separators, drive prefixes and traversal.
    reserved = {'con','prn','aux','nul','conin$','conout$'} | {f'{p}{i}' for p in ('com','lpt') for i in range(1,10)}
    if any(p.split('.')[0].casefold() in reserved for p in parts):
        fail(422, 'CONNECTOR_PATH', '相对路径包含保留设备名')
    return ws.key(raw)


def read_key(node):
    return f'read:{node.id}:{node.sha256}'


def apply_manifest(db, binding, items):
    previous = {r.path_key: r for r in db.scalars(select(ConnectorNode).where(ConnectorNode.binding_id == binding.id))}
    # A locally edited plain report is a new input version. Knowledge-derived deliveries
    # retain their source policy even across a reconnect or a rename of the original bytes.
    known = db.execute(select(ConnectorBinding.device_id, ConnectorBinding.root_id,
        ConnectorJob.actual_path, ConnectorJob.relative_path, ConnectorJob.sha256,
        (FileAsset.knowledge_dependencies != []).label('restricted')).join(
            ConnectorBinding, ConnectorBinding.id == ConnectorJob.binding_id).join(FileAsset, FileAsset.id == ConnectorJob.file_id)
        .where(ConnectorJob.org_id == binding.org_id, ConnectorJob.owner_id == binding.owner_id,
               ConnectorJob.kind == 'write', ConnectorJob.status.in_(['pending','synced','conflict']),
               or_(ConnectorJob.delivery_mode != 'create_only', ConnectorJob.actual_path.is_not(None)),
               or_(ConnectorJob.binding_id == binding.id, FileAsset.knowledge_dependencies != [])))
    delivered, protected_paths, protected_digests = set(), set(), set()
    for device, root, actual, intended, sha, restricted in known:
        same_root = device == binding.device_id and root == binding.root_id
        if same_root:
            delivered.add((ws.key(actual or intended), sha))
        if restricted:
            protected_digests.add(sha)
            if same_root and actual:
                protected_paths.add(ws.key(actual))
    manifest = {}
    for item in items:
        key = canonical_path(item.relative_path)
        if key in manifest:
            fail(422, 'CONNECTOR_DUPLICATE_PATH', '本地清单存在重复路径')
        if key in protected_paths or item.sha256 in protected_digests or (key, item.sha256) in delivered:
            continue
        if PurePosixPath(key).suffix not in ALLOWED or not 0 < item.size_bytes <= get_settings().max_upload_bytes:
            fail(422, 'CONNECTOR_FILE_TYPE', '清单包含不支持的文件类型或大小')
        manifest[key] = item
    obsolete = {}
    for key, node in previous.items():
        item = manifest.get(key)
        if node.present and (item is None or node.sha256 != item.sha256 or node.relative_path != item.relative_path):
            obsolete[read_key(node)] = item is not None
        node.present = item is not None
    if obsolete:
        for job in db.scalars(select(ConnectorJob).where(ConnectorJob.binding_id == binding.id, ConnectorJob.operation_key.in_(obsolete.keys()))):
            replaced = obsolete[job.operation_key]
            job.operation_key = 'superseded:' + str(job.id)
            if job.status == 'pending':
                job.status, job.error_code, job.object_cleaned_at = 'failed', 'SOURCE_CHANGED', None
            if job.entry_id and (entry := db.get(WorkspaceEntry, job.entry_id)) and not entry.removed_at:
                if replaced:
                    entry.source_kind = 'local_history'
                entry.removed_at = now()
    for key, item in manifest.items():
        node = previous.get(key)
        if node is None:
            node = ConnectorNode(**ownership(binding), path_key=key)
            db.add(node)
        node.relative_path, node.size_bytes, node.sha256 = item.relative_path, item.size_bytes, item.sha256
    binding.last_seen_at = binding.last_sync_at = now()
    return {'count': len(manifest)}


def present_nodes(db, space):
    return select(ConnectorNode).join(ConnectorBinding, ConnectorBinding.id == ConnectorNode.binding_id).where(
        ConnectorBinding.status == 'connected', ConnectorNode.project_workspace_id == space.id,
        ConnectorNode.org_id == space.org_id, ConnectorNode.owner_id == space.owner_id, ConnectorNode.present)


def node_info(db, nodes):
    result = {}
    if nodes:
        result = {job.operation_key: job for job in db.scalars(select(ConnectorJob).join(WorkspaceEntry,
            WorkspaceEntry.id == ConnectorJob.entry_id).join(FileAsset, FileAsset.id == ConnectorJob.file_id)
            .where(ConnectorJob.operation_key.in_([read_key(n) for n in nodes]), ConnectorJob.status == 'synced',
                   WorkspaceEntry.removed_at.is_(None), ws.visible_file()))}
    return [{'id': n.id, 'relative_path': n.relative_path, 'size_bytes': n.size_bytes, 'sha256': n.sha256,
             'file_id': job.file_id if (job := result.get(read_key(n))) else None,
             'entry_id': job.entry_id if job else None} for n in nodes]


def local_files(db, space, q='', page=1, page_size=50):
    query = present_nodes(db, space)
    if q.strip():
        query = query.where(ConnectorNode.relative_path.icontains(q.strip(), autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    nodes = list(db.scalars(query.order_by(ConnectorNode.path_key, ConnectorNode.id).offset((page-1)*page_size).limit(page_size)))
    return {'items': node_info(db, nodes), 'total': total, 'page': page, 'page_size': page_size}


def lookup_node(db, space, node_id):
    node = db.scalar(present_nodes(db, space).where(ConnectorNode.id == node_id))
    return node_info(db, [node])[0] if node else None


def read_result(db, job):
    file = db.scalar(select(FileAsset).join(WorkspaceEntry, WorkspaceEntry.file_id == FileAsset.id).where(
        WorkspaceEntry.id == job.entry_id, WorkspaceEntry.removed_at.is_(None), ws.visible_file())) if job.status == 'synced' else None
    if job.status == 'synced' and not file:
        fail(404, 'CONNECTOR_FILE_UNAVAILABLE', '项目文件或其引用已失效')
    return {'status': job.status, 'file_id': file.id if file else None, 'entry_id': job.entry_id if file else None,
            'file': file_dict(file) if file else None, 'job_id': job.id, 'error_code': job.error_code}


def request_read(db, space, node_id, sha256):
    node = db.scalar(present_nodes(db, space).where(ConnectorNode.id == node_id))
    if node is None:
        fail(404, 'CONNECTOR_NODE_MISSING', '本地文件不存在或已解除绑定')
    if node.sha256 != sha256:
        fail(409, 'CONNECTOR_SOURCE_CHANGED', '本地文件版本已改变，请重新选择')
    job = db.scalar(select(ConnectorJob).where(ConnectorJob.binding_id == node.binding_id, ConnectorJob.operation_key == read_key(node)))
    if job and job.status == 'synced':
        previous = db.get(FileAsset, job.file_id)
        entry = db.get(WorkspaceEntry, job.entry_id)
        if entry and not entry.removed_at and previous and previous.status == 'ready':
            return read_result(db, job)
        if previous and (previous.custodian_kb_id or previous.knowledge_dependencies):
            fail(404, 'CONNECTOR_FILE_UNAVAILABLE', '原文件受来源权限控制')
        # A new explicit read may attach the still-bound local original again. Retries
        # of the old device job keep its old identity and never revive its removed entry.
        job.operation_key = 'superseded:' + str(job.id)
        db.flush()
        job = None
    if space.archived_at:
        fail(409, 'WORKSPACE_ARCHIVED', '项目归档，设备同步已暂停')
    if not {'chat:use','files:read','files:write'}.issubset(effective_permissions(db, space.org_id, space.owner_id)):
        fail(403, 'CONNECTOR_FORBIDDEN', '读取新的本地版本需要项目文件读写权限')
    if not job:
        job = ConnectorJob(**ownership(db.get(ConnectorBinding, node.binding_id)), operation_key=read_key(node), kind='read',
            node_id=node.id, relative_path=node.relative_path, sha256=node.sha256, size_bytes=node.size_bytes)
        db.add(job)
        db.flush()
    return read_result(db, job)
