"""设备作业只投递到当前绑定；校验字节与回执后才推进同步状态。"""
import hashlib
import logging
import mimetypes
import re
from datetime import timedelta
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.integrations.storage import object_storage
from app.models.connectors import ConnectorBinding, ConnectorJob, ConnectorNode
from app.models.agents import AgentRun
from app.models.entities import FileAsset
from app.models.tasks import TaskAction, TaskRun
from app.models.workspaces import ProjectWorkspace, WorkspaceEntry
from app.services import project_workspaces as ws, workspace_connectors as connector
from app.services.workspace_imports import verify_upload


logger = logging.getLogger(__name__)


def output_target(db, binding, entry, asset):
    inputs = []
    if entry.source_message_id:
        # Run IDs of task/agent assistant messages are stable. Do not borrow an input
        # revision read by another conversation while this producer was running.
        task = db.get(TaskRun, entry.source_message_id)
        if task and task.conversation_id == entry.source_conversation_id:
            inputs = [*(task.state or {}).get('_workspace_reads', []), *(task.request or {}).get('attachments', [])]
        else:
            agent = db.get(AgentRun, entry.source_message_id)
            if agent and agent.conversation_id == entry.source_conversation_id:
                inputs = (agent.workspace_snapshot or {}).get('sources', [])
    versions = {(UUID(str(row.get('file_id') or row['id'])), row['sha256']) for row in inputs
                if (row.get('file_id') or row.get('id')) and row.get('sha256')}
    candidates = set()
    if versions:
        for path, file_id, sha in db.execute(select(ConnectorJob.relative_path, ConnectorJob.file_id, ConnectorJob.sha256)
                .where(ConnectorJob.binding_id == binding.id, ConnectorJob.kind == 'read', ConnectorJob.status == 'synced',
                       ConnectorJob.file_id.in_({fid for fid, _ in versions}))):
            if (file_id, sha) in versions and PurePosixPath(path).name == asset.name:
                candidates.add((path, sha))
    if len(candidates) == 1:
        return candidates.pop()
    # An unrelated local original is never an overwrite baseline. A prior confirmed
    # write to the same destination establishes a known version of our own output.
    baseline = db.scalar(select(ConnectorJob.sha256).where(ConnectorJob.binding_id == binding.id,
        ConnectorJob.kind == 'write', ConnectorJob.status == 'synced',
        ConnectorJob.actual_path == entry.relative_path).order_by(ConnectorJob.updated_at.desc(), ConnectorJob.id).limit(1))
    return entry.relative_path, baseline


def sandbox_target(db, workspace_id):
    if not workspace_id:
        return None
    binding = db.scalar(select(ConnectorBinding).where(ConnectorBinding.project_workspace_id == workspace_id,
        ConnectorBinding.status == 'connected').execution_options(populate_existing=True))
    return {'id': str(binding.id), 'name': binding.device_name, 'create_only': binding.create_only} if binding else None


def queue_artifact(db, space, entry, asset, *, sandbox_delivery=None):
    mode = sandbox_delivery['mode'] if sandbox_delivery is not None else 'standard'
    if mode == 'server_only':
        return
    b = connector.binding_for(db, space)
    if sandbox_delivery is not None and (mode != 'create_only' or not b or b.status != 'connected'
                                         or str(b.id) != sandbox_delivery['binding_id']):
        fail(409, 'SANDBOX_DELIVERY_CHANGED', '已批准的设备绑定已变化')
    if not b or b.status != 'connected':
        return
    key = f'write:{entry.id}'
    if db.scalar(select(ConnectorJob.id).where(ConnectorJob.binding_id == b.id, ConnectorJob.operation_key == key)):
        return
    target, baseline = (entry.relative_path, None) if mode == 'create_only' else output_target(db, b, entry, asset)
    checksum = asset.sha256
    if not checksum:
        from app.modules.agents.task_files import read_verified_object
        _, checksum = read_verified_object(asset.bucket, asset.object_key, asset.size_bytes, None)
        asset.sha256 = checksum
    job = ConnectorJob(**connector.ownership(b), kind='write', operation_key=key, entry_id=entry.id, file_id=asset.id,
                      relative_path=target, sha256=checksum, size_bytes=asset.size_bytes, base_sha256=baseline,
                      delivery_mode=mode, error_code='CONNECTOR_UPGRADE_REQUIRED' if mode == 'create_only' and not b.create_only else None)
    db.add(job)


def writable_file(db, b, job):
    file = db.scalar(select(FileAsset).join(WorkspaceEntry, WorkspaceEntry.file_id == FileAsset.id).where(
        FileAsset.id == job.file_id, FileAsset.org_id == b.org_id, FileAsset.owner_id == b.owner_id,
        WorkspaceEntry.id == job.entry_id, WorkspaceEntry.project_workspace_id == b.project_workspace_id,
        WorkspaceEntry.removed_at.is_(None), ws.visible_file()))
    if file and file.sha256 == job.sha256 and file.size_bytes == job.size_bytes:
        return file
    return None


def poll(db, b, *, create_only=False):
    b.last_seen_at = connector.now()
    if b.create_only != create_only:
        b.create_only = create_only
        pending = update(ConnectorJob).where(ConnectorJob.binding_id == b.id, ConnectorJob.kind == 'write',
            ConnectorJob.delivery_mode == 'create_only', ConnectorJob.status == 'pending')
        if create_only:
            db.execute(pending.where(ConnectorJob.error_code == 'CONNECTOR_UPGRADE_REQUIRED').values(error_code=None))
        else:
            db.execute(pending.values(error_code='CONNECTOR_UPGRADE_REQUIRED'))
    visible = connector.write_jobs(b).with_only_columns(ConnectorJob.id)
    reads = select(ConnectorJob.id).join(ConnectorNode, ConnectorNode.id == ConnectorJob.node_id).where(
        ConnectorJob.binding_id == b.id, ConnectorJob.kind == 'read', ConnectorNode.present,
        ConnectorNode.sha256 == ConnectorJob.sha256)
    query = select(ConnectorJob).where(ConnectorJob.binding_id == b.id, ConnectorJob.status == 'pending',
        ConnectorJob.id.in_(visible.union_all(reads)))
    if not create_only:
        query = query.where(ConnectorJob.delivery_mode == 'standard')
    jobs = db.scalars(query.order_by(ConnectorJob.updated_at, ConnectorJob.created_at, ConnectorJob.id).limit(24))
    return {'jobs': [{k: getattr(j, k) for k in ('id','kind','relative_path','size_bytes','sha256','base_sha256','delivery_mode')} for j in jobs],
            **connector.options()}


def get_job(db, b, ident, kind=None, *, create_only=False):
    job = db.scalar(select(ConnectorJob).where(ConnectorJob.id == ident, ConnectorJob.binding_id == b.id,
        ConnectorJob.org_id == b.org_id, ConnectorJob.owner_id == b.owner_id))
    if not job or (kind and job.kind != kind):
        fail(404, 'CONNECTOR_JOB_MISSING', '同步任务不存在')
    if job.delivery_mode == 'create_only' and not (create_only and b.create_only):
        fail(409, 'CONNECTOR_UPGRADE_REQUIRED', '设备未同步，请升级连接器')
    return job


def source_folder(db, space, parent, name):
    item = ws.child(db, space, parent, name)
    if item and item.kind != 'folder':
        fail(409, 'CONNECTOR_ENTRY_EXISTS', '项目中已有同名文件，请调整后重试')
    return item or ws.add_entry(db, space, parent, name, source_kind='local')


def object_key(job):
    return f'{job.org_id}/{job.id}/local-source{PurePosixPath(job.relative_path).suffix.lower()}'


def accept_bytes(db, b, job, file):
    if job.status == 'synced':
        verify_upload(file, job)
        return connector.read_result(db, job)
    if job.status != 'pending':
        fail(409, 'CONNECTOR_JOB_CLOSED', '同步任务已结束，请重新选择当前版本')
    node = db.get(ConnectorNode, job.node_id)
    if not node or not node.present or node.sha256 != job.sha256:
        fail(409, 'CONNECTOR_SOURCE_CHANGED', '本地文件已改变，请重新选择')
    verify_upload(file, job)
    space = db.get(ProjectWorkspace, b.project_workspace_id)
    parts = job.relative_path.split('/')
    folder = source_folder(db, space, None, '本地目录 · ' + b.root_name[:170] + ' (' + str(b.id)[:8] + ')')
    for name in parts[:-1]:
        folder = source_folder(db, space, folder, name)
    if ws.child(db, space, folder, parts[-1]):
        fail(409, 'CONNECTOR_ENTRY_EXISTS', '项目目录中已有同名条目，请调整后重试')
    bucket = get_settings().minio_bucket
    key = object_key(job)
    content_type = mimetypes.guess_type(parts[-1])[0] or 'application/octet-stream'
    scope, wid, ident, token_digest = (b.org_id, b.owner_id), space.id, job.id, b.token_digest
    try:
        object_storage().put_object(bucket, key, file.file, job.size_bytes, content_type=content_type)
        asset = FileAsset(id=job.id, org_id=b.org_id, owner_id=b.owner_id, bucket=bucket, object_key=key,
            name=parts[-1], size_bytes=job.size_bytes, content_type=content_type, sha256=job.sha256,
            status='ready', in_file_space=True)
        db.add(asset)
        db.flush()
        entry = ws.add_entry(db, space, folder, parts[-1], asset=asset, source_kind='local')
        job.file_id, job.entry_id, job.status, job.error_code = asset.id, entry.id, 'synced', None
        b.last_seen_at = b.last_sync_at = connector.now()
        result = connector.read_result(db, job)
        db.commit()
        return result
    except Exception:
        db.rollback()
        set_memory_scope(db, *scope)
        space = ws.lock_space(db, *scope, wid)
        record = db.get(ConnectorJob, ident, populate_existing=True)
        if record and record.status == 'synced':
            binding = connector.binding_for(db, space)
            if not binding or binding.token_digest != token_digest:
                fail(401, 'CONNECTOR_CREDENTIAL', '设备已解除绑定')
            return connector.read_result(db, record)
        if not db.get(FileAsset, ident):
            try:
                object_storage().remove_object(bucket, key)
            except Exception:
                logger.warning('目录读取作业待后台补偿 %s', ident)
        fail(503, 'CONNECTOR_UPLOAD_INTERRUPTED', '文件同步中断，设备可以重传当前版本')


def clean_objects(engine, *, org_id=None):
    """定量回收进程中断留下的未提交对象。调度连接只有作业坐标读取权限。"""
    cutoff = connector.now() - timedelta(minutes=15)
    query = select(ConnectorJob.org_id, ConnectorJob.owner_id, ConnectorJob.project_workspace_id, ConnectorJob.id).where(
        ConnectorJob.kind == 'read', ConnectorJob.file_id.is_(None),
        or_((ConnectorJob.status.in_(['failed', 'cancelled'])) & ConnectorJob.object_cleaned_at.is_(None),
            (ConnectorJob.status == 'pending') & (func.greatest(ConnectorJob.updated_at, ConnectorJob.object_cleaned_at) < cutoff)))
    if org_id:
        query = query.where(ConnectorJob.org_id == org_id)
    with Session(engine) as dispatch:
        candidates = dispatch.execute(query.order_by(ConnectorJob.updated_at, ConnectorJob.id).limit(16)).all()
    for org, owner, space, job_id in candidates:
        with SessionFactory.begin() as db:
            set_memory_scope(db, org, owner)
            ws.lock_space(db, org, owner, space)
            job = db.get(ConnectorJob, job_id)
            if not job or job.file_id or db.get(FileAsset, job_id):
                continue
            if job.status == 'pending' and max(job.updated_at, job.object_cleaned_at or job.updated_at) >= cutoff:
                continue
            try:
                object_storage().remove_object(get_settings().minio_bucket, object_key(job))
            except Exception:
                logger.warning('稍后重试清理目录作业 %s', job_id)
                job.updated_at = connector.now()
                continue
            job.object_cleaned_at = connector.now()
    return len(candidates)


def read_output(db, b, job):
    if job.status != 'pending':
        fail(409, 'CONNECTOR_JOB_CLOSED', '回写任务已结束')
    asset = writable_file(db, b, job)
    if not asset:
        fail(404, 'CONNECTOR_ARTIFACT_UNAVAILABLE', '产物或所需权限已失效')
    # Consume a bounded object while the binding and the member's access are still locked.
    # Reading size+1 detects mismatched storage metadata before releasing any bytes to disk.
    stream = None
    try:
        stream = object_storage().get_object(asset.bucket, asset.object_key)
        value = stream.read(asset.size_bytes + 1)
    except Exception:
        fail(503, 'STORAGE_UNAVAILABLE', '产物暂时无法读取')
    finally:
        if stream:
            stream.close()
            stream.release_conn()
    if len(value) != job.size_bytes or hashlib.sha256(value).hexdigest() != job.sha256:
        fail(409, 'CONNECTOR_DIGEST_CHANGED', '产物版本与回写任务不同')
    return value


def write_data(job):
    return {k: getattr(job, k) for k in ('id','entry_id','file_id','relative_path','actual_path','status','error_code',
                                         'updated_at','delivery_mode','size_bytes','sha256')}


def list_writes(db, space, page, page_size):
    b = connector.binding_for(db, space)
    rows, total = [], 0
    if b and b.status == 'connected':
        query = connector.write_jobs(b)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = list(db.scalars(query.order_by(ConnectorJob.created_at.desc(), ConnectorJob.id.desc())
                              .offset((page-1)*page_size).limit(page_size)))
    return {'items': [write_data(j) for j in rows], 'total':total, 'page':page, 'page_size':page_size}


def can_retry_delivery(db, delivery):
    if (not delivery or delivery.kind != 'write' or delivery.delivery_mode != 'create_only'
            or delivery.status != 'failed' or delivery.error_code != 'DELIVERY_PREPARE_FAILED'
            or delivery.actual_path is not None or delivery.base_sha256 is not None):
        return False
    if not {'chat:use', 'files:read', 'files:write'}.issubset(
            connector.effective_permissions(db, delivery.org_id, delivery.owner_id)):
        return False
    action = db.get(TaskAction, delivery.file_id)
    if (not action or action.name != 'csv_statistics' or action.status != 'completed'
            or action.arguments.get('delivery_mode') != 'create_only'
            or action.arguments.get('_device_binding') != str(delivery.binding_id)
            or action.result.get('file', {}).get('sha256') != delivery.sha256):
        return False
    binding = db.scalar(select(ConnectorBinding).join(ProjectWorkspace,
        ProjectWorkspace.id == ConnectorBinding.project_workspace_id).where(
        ConnectorBinding.id == delivery.binding_id, ConnectorBinding.project_workspace_id == delivery.project_workspace_id,
        ConnectorBinding.org_id == delivery.org_id, ConnectorBinding.owner_id == delivery.owner_id,
        ConnectorBinding.status == 'connected', ConnectorBinding.create_only, ProjectWorkspace.archived_at.is_(None)))
    return binding is not None and writable_file(db, binding, delivery) is not None


def retry_delivery(db, run, job_id, expected_sha256):
    workspace_id = (run.request.get('workspace') or {}).get('project_workspace_id')
    if run.status != 'completed' or not workspace_id or run.request.get('_selection', {}).get('action') != 'csv_statistics':
        fail(409, 'CONNECTOR_RETRY_UNAVAILABLE', '只能重试已发布统计文件的设备交付')
    space = ws.lock_space(db, run.org_id, run.owner_id, UUID(str(workspace_id)), active=True)
    delivery = db.scalar(select(ConnectorJob).join(WorkspaceEntry, WorkspaceEntry.id == ConnectorJob.entry_id)
        .join(TaskAction, TaskAction.id == ConnectorJob.file_id).where(
        ConnectorJob.id == job_id, ConnectorJob.project_workspace_id == space.id, ConnectorJob.org_id == run.org_id,
        ConnectorJob.owner_id == run.owner_id, WorkspaceEntry.source_message_id == run.id,
        WorkspaceEntry.source_conversation_id == run.conversation_id, TaskAction.run_id == run.id,
        TaskAction.name == 'csv_statistics', TaskAction.status == 'completed',
        WorkspaceEntry.file_id == ConnectorJob.file_id).with_for_update(of=ConnectorJob))
    if not delivery or str(delivery.file_id) not in run.state.get('final_file_ids', []):
        fail(404, 'CONNECTOR_JOB_MISSING', '此任务没有相应的正式设备交付')
    # Serialize a concurrent deletion or version change with the last visibility check.
    db.scalar(select(FileAsset).where(FileAsset.id == delivery.file_id).with_for_update(read=True)
              .execution_options(populate_existing=True))
    if expected_sha256 != delivery.sha256 or not can_retry_delivery(db, delivery):
        fail(409, 'CONNECTOR_RETRY_UNAVAILABLE', '当前设备、文件版本或写入状态不允许重试')
    delivery.status, delivery.error_code, delivery.updated_at = 'pending', None, connector.now()
    db.flush()


def confirm_write(db, b, job, body):
    if job.delivery_mode == 'create_only' and (body.job_id != job.id or body.size_bytes != job.size_bytes):
        fail(409, 'CONNECTOR_RECEIPT_CHANGED', '设备回执未匹配原作业及字节数')
    actual_key = connector.canonical_path(body.relative_path)
    intended = PurePosixPath(job.relative_path)
    if job.delivery_mode == 'create_only' and body.status == 'conflict':
        actual = PurePosixPath(body.relative_path)
        tag = re.search(r'（海工冲突 ' + str(job.id)[:8] + r'(?:-(?:[2-9]|[1-9][0-9]{1,2}))?）$', actual.stem)
        if (not tag or actual.suffix != intended.suffix
                or actual.stem[:tag.start()] != intended.stem[:max(1, 240 - len(intended.suffix) - len(tag[0]))]):
            fail(409, 'CONNECTOR_RECEIPT_CHANGED', '独立副本路径未匹配当前作业')
    same_name = actual_key == ws.key(job.relative_path)
    if (body.sha256 != job.sha256 or PurePosixPath(body.relative_path).parent != intended.parent
            or same_name != (body.status == 'synced')):
        fail(409, 'CONNECTOR_RECEIPT_CHANGED', '设备回执与任务内容不符')
    if not writable_file(db, b, job):
        fail(404, 'CONNECTOR_ARTIFACT_UNAVAILABLE', '产物或所需权限已失效')
    if job.status != 'pending':
        if job.status == body.status and job.actual_path == body.relative_path:
            return write_data(job)
        fail(409, 'CONNECTOR_JOB_CLOSED', '回写状态已改变')
    job.status, job.actual_path, job.error_code = body.status, body.relative_path, None
    b.last_seen_at = b.last_sync_at = connector.now()
    db.flush()
    return write_data(job)


def failed(db, b, job, code):
    if code in {'DELIVERY_UNCERTAIN', 'DELIVERY_PREPARE_FAILED'} and job.delivery_mode != 'create_only':
        fail(409, 'CONNECTOR_DELIVERY_MODE', '该失败回执不适用于当前作业')
    if job.status == 'pending':
        job.error_code = code
        if code != 'LOCAL_IO':
            job.status = 'failed'
            job.object_cleaned_at = None
        if job.kind == 'read' and code in ('SOURCE_CHANGED', 'SOURCE_MISSING', 'UNSAFE_PATH'):
            node = db.get(ConnectorNode, job.node_id)
            if node and node.sha256 == job.sha256:
                node.present = False
            job.operation_key = 'superseded:' + str(job.id)
        job.updated_at = b.last_seen_at = connector.now()
    return {'status': job.status}
