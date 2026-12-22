"""单独加载后台执行器，验证它在写入任务前已注册所需 ORM 表及外键。"""

from pathlib import Path
import subprocess
import sys


# 验证独立专家工作进程启动时能解析运行记录的全部外键。
def test_standalone_agent_worker_registers_all_agent_run_foreign_keys():
    script = """
from app.workers.agent_worker import AgentRun
from app.core.db import Base
assert 'writing_projects' in Base.metadata.tables
for foreign_key in AgentRun.__table__.foreign_keys:
    assert foreign_key.column is not None
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


# 验证工作进程刷新文件和来源记录前已注册对应外键。
def test_standalone_worker_resolves_file_and_source_foreign_keys_before_flush():
    script = """
from app.workers import agent_worker
from app.core.db import Base
from app.models.entities import FileAsset
assert 'knowledge_bases' in Base.metadata.tables
assert 'knowledge_documents' in Base.metadata.tables
for table in Base.metadata.tables.values():
    for foreign_key in table.foreign_keys:
        assert foreign_key.column is not None
assert list(FileAsset.__mapper__._sorted_tables)
"""
    result = subprocess.run(
        [sys.executable, '-c', script],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
