"""按组织核对对象存储或清理过期请求日志，默认预演并允许显式提交有限变更。

所有操作默认预演，只有显式提交才会落库。
"""
import argparse
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


# 按组织预演或执行存储核对与请求日志维护，检查操作范围和数量限制。
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['storage', 'request-logs'])
    parser.add_argument('--org-id', type=UUID, required=True)
    parser.add_argument('--file-id', type=UUID)
    parser.add_argument('--age-hours', type=int, default=24)
    parser.add_argument('--retain-days', type=int, default=90)
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--apply', action='store_true', help='Explicitly commit the bounded change')
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000 or args.age_hours < 1 or args.retain_days < 7:
        parser.error('limit must be 1..1000, age-hours >= 1, retain-days >= 7')
    if args.command == 'storage' and args.apply and not args.file_id:
        parser.error('storage --apply requires an explicit --file-id')
    from sqlalchemy import create_engine, delete, func, select, text
    from sqlalchemy.orm import Session
    from app.core.config import get_settings
    from app.models.entities import AuditLog, RequestLog
    from app.models import access, academic, agents, capability_packages, catalog, evaluations, knowledge, memory, tasks  # noqa: F401
    from uuid import uuid4
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True,
                           connect_args={'connect_timeout': 3, 'options': '-c statement_timeout=10000 -c lock_timeout=2000'})
    try:
        with Session(engine) as db, db.begin():
            if not args.apply:
                db.execute(text('SET TRANSACTION READ ONLY'))
            if args.command == 'storage':
                from app.integrations.storage import object_storage
                from app.services import storage_reconciliation as reconcile
                if args.apply:
                    result = {'changed': reconcile.repair_missing(db, object_storage(), args.org_id, args.file_id, age_hours=args.age_hours)}
                else:
                    result = {'items': reconcile.inspect(db, object_storage(), args.org_id, age_hours=args.age_hours, limit=args.limit)}
            else:
                cutoff = datetime.now(UTC) - timedelta(days=args.retain_days)
                criteria = (RequestLog.org_id == args.org_id, RequestLog.created_at < cutoff)
                if args.apply:
                    ids = list(db.scalars(select(RequestLog.id).where(*criteria).order_by(RequestLog.created_at, RequestLog.id)
                                          .limit(args.limit).with_for_update(skip_locked=True)))
                    if ids:
                        db.execute(delete(RequestLog).where(RequestLog.org_id == args.org_id, RequestLog.id.in_(ids)))
                    db.add(AuditLog(org_id=args.org_id, actor_id=None, action='request_logs.retained', resource_type='request_log',
                        resource_id=str(args.org_id), request_id=str(uuid4()), details={'deleted': len(ids), 'before': cutoff.isoformat()}))
                    result = {'deleted': len(ids)}
                else:
                    result = {'eligible': db.scalar(select(func.count()).select_from(RequestLog).where(*criteria)),
                              'batch_limit': args.limit, 'before': cutoff.isoformat()}
            print(json.dumps({'dry_run': not args.apply, **result}, ensure_ascii=False))
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
