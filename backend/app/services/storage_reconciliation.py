"""核对文件元数据与对象存储，仅在确认对象缺失时修复对应的元数据。

核对流程不删除对象，也不重新发布文件。
"""
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from minio.error import S3Error
from sqlalchemy import select

from app.models.entities import AuditLog, FileAsset


# 区分原件存在、大小不符、明确缺失和存储不可用，避免把服务错误当成文件删除。
def object_state(storage, file: FileAsset) -> str:
    try:
        value = storage.stat_object(file.bucket, file.object_key)
        return 'present' if value.size == file.size_bytes else 'size_mismatch'
    except S3Error as exc:
        # 存储桶缺失或凭据被拒绝时，无法断定单个对象不存在，
        # 因此不得据此修改文件元数据。
        return 'missing' if exc.code in {'NoSuchKey', 'NoSuchObject'} else 'unavailable'
    except Exception:
        return 'unavailable'


# 按组织、状态、年龄和数量限制列出待核对文件，只读比对对象存储并返回检查结果。
def inspect(db, storage, org_id: UUID, *, age_hours: int = 24, limit: int = 100) -> list[dict]:
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, age_hours))
    rows = db.scalars(select(FileAsset).where(FileAsset.org_id == org_id,
        FileAsset.status.in_(['pending', 'deleting']), FileAsset.created_at < cutoff)
        .order_by(FileAsset.created_at, FileAsset.id).limit(min(1000, max(1, limit))))
    result = []
    for file in rows:
        observed = object_state(storage, file)
        proposal = ('failed' if file.status == 'pending' else 'deleted') if observed == 'missing' else None
        result.append({'id': str(file.id), 'status': file.status, 'object_state': observed,
                       'proposed_status': proposal, 'requires_review': proposal is None})
    return result


def repair_missing(db, storage, org_id: UUID, file_id: UUID, *, age_hours: int = 24) -> bool:
    """持有行锁时再次检查，仅停用已确认缺失对象的元数据。现存对象、发布状态不确定的对象和可用文件维持原状；调用方须明确选定组织和文件并提交事务。"""
    cutoff = datetime.now(UTC) - timedelta(hours=max(1, age_hours))
    file = db.scalar(select(FileAsset).where(FileAsset.org_id == org_id, FileAsset.id == file_id,
        FileAsset.status.in_(['pending', 'deleting']), FileAsset.created_at < cutoff).with_for_update(skip_locked=True))
    if file is None or object_state(storage, file) != 'missing':
        return False
    previous = file.status
    file.status = 'failed' if previous == 'pending' else 'deleted'
    db.add(AuditLog(org_id=org_id, actor_id=None, action='file.reconciled', resource_type='file',
        resource_id=str(file.id), request_id=str(uuid4()), details={'from': previous, 'to': file.status, 'object_state': 'missing'}))
    return True
