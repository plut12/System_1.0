"""离线导出版本化迁移 SQL；含内置能力定义，不含账号密码与业务数据。"""
import subprocess
import os
from pathlib import Path

root = Path(__file__).resolve().parents[1]
backend = root / "backend"
python = backend / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
if not python.is_file():
    raise SystemExit("Create the virtual environment first: python -m venv backend/venv")
result = subprocess.run([str(python), "-m", "alembic", "upgrade", "head", "--sql"],
                        cwd=backend, check=True, capture_output=True,
                        env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
(root / "docs" / "database.sql").write_bytes(result.stdout)
print("Exported docs/database.sql from versioned Alembic migrations.")
