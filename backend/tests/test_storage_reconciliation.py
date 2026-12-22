# 验证存储核对仅在确认原件缺失后才停用过期元数据。
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from minio.error import S3Error
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import AuditLog, FileAsset
from app.services import storage_reconciliation as reconcile


# 验证只有明确确认对象缺失时才清理陈旧元数据。
@pytest.mark.parametrize('status,observed,expected', [
    ('pending', 'missing', 'failed'), ('deleting', 'missing', 'deleted'),
    ('pending', 'present', 'pending'), ('deleting', 'present', 'deleting'),
    ('ready', 'missing', 'ready'), ('pending', 'bucket_missing', 'pending'),
    ('pending', 'unavailable', 'pending'), ('pending', 'size_mismatch', 'pending'),
])
def test_reconciliation_only_retires_stale_metadata_for_confirmed_missing_object(environment, owner_engine, status, observed, expected):
    account = environment.accounts['one_admin']
    ident = uuid4()
    with Session(owner_engine) as db, db.begin():
        db.add(FileAsset(id=ident, org_id=account.org_id, owner_id=account.member_id, name='reconcile.txt',
            bucket='haigong-files', object_key=f'{account.org_id}/{ident}.txt', size_bytes=10,
            content_type='text/plain', status=status, created_at=datetime.now(UTC) - timedelta(days=2)))

    # 按场景模拟对象缺失、存储桶缺失或存储故障，以区分清理条件。
    def stat(*args):
        if observed in {'missing', 'bucket_missing'}:
            raise S3Error(response=None, code='NoSuchKey' if observed == 'missing' else 'NoSuchBucket',
                          message='not found', resource=None, request_id=None, host_id=None)
        if observed == 'unavailable':
            raise OSError('connection lost')
        return SimpleNamespace(size=11 if observed == 'size_mismatch' else 10)
    storage = SimpleNamespace(stat_object=stat)
    with Session(owner_engine) as db, db.begin():
        before = db.get(FileAsset, ident).status
        report = reconcile.inspect(db, storage, account.org_id)
        assert db.get(FileAsset, ident).status == before  # 检查操作只读，不执行修复。
        assert not reconcile.repair_missing(db, storage, environment.org_ids[1], ident)
        changed = reconcile.repair_missing(db, storage, account.org_id, ident)
        assert changed == (status != expected)
    with Session(owner_engine) as db:
        assert db.get(FileAsset, ident).status == expected
        audits = list(db.scalars(select(AuditLog).where(AuditLog.org_id == account.org_id, AuditLog.action == 'file.reconciled')))
        assert len(audits) == int(changed)
