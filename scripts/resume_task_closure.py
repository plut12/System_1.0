"""维护工具：核查指定任务；--resume 显式恢复一次有限收尾，不代替用户确认计划或工具。"""
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.models import agents, catalog, memory  # noqa: F401 注册关联元数据
from app.models.tasks import TaskRun
from app.models.entities import AuditLog
from app.services import task_runs as runs


# 维护侧只读取指定任务的归属，恢复操作使用业务账号和实时成员权限，审计明确记录维护行为。
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_id', type=UUID)
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    engine = create_engine(get_settings().migration_database_url, hide_parameters=True)
    try:
        with Session(engine) as db:
            row = db.get(TaskRun, args.run_id)
            if not row:
                parser.error('指定任务不存在')
            org, owner = row.org_id, row.owner_id
        with SessionFactory.begin() as db:
            set_memory_scope(db, org, owner)
            row = runs.own(db, org, owner, args.run_id, True)
            recovery = runs.recovery_options(row)
            if args.resume:
                if recovery['retry_mode'] != 'finish':
                    parser.error('任务不满足有限收尾条件；不会自动批准计划、工具或重复扩大预算')
                row = runs.retry(db, SimpleNamespace(org_id=org, member=SimpleNamespace(id=owner)), row.id)
                db.add(AuditLog(org_id=org, actor_id=None, action='task.repair_resume', resource_type='task_run',
                    resource_id=str(row.id), request_id='maintenance-' + str(uuid4()),
                    details={'reason': '用户请求修复执行循环后恢复已批准任务的有限收尾', 'owner_id': str(owner),
                             'rounds': row.rounds, 'round_limit': runs.round_limit(row.state)}))
            print(json.dumps({'run_id': str(row.id), 'status': row.status, 'rounds': row.rounds,
                'round_limit': runs.round_limit(row.state), 'recovery': recovery,
                'resumed': args.resume}, ensure_ascii=False))
    finally:
        engine.dispose()


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
