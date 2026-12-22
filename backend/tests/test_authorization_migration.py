"""在随机命名的空测试数据库验证升降级；不回滚工作台业务数据库。"""

import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings


# 验证空库能完成授权结构的升级、降级及再次升级。
def test_authorization_upgrade_downgrade_and_reupgrade_in_empty_database(owner_engine):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    current_head = ScriptDirectory.from_config(config).get_current_head()
    name = "authz_migration_test_" + uuid4().hex
    assert re.fullmatch(r"authz_migration_test_[a-f0-9]{32}", name)
    url = make_url(get_settings().migration_database_url).set(database=name)
    environment = dict(
        os.environ, MIGRATION_DATABASE_URL=url.render_as_string(hide_password=False)
    )
    engine = create_engine(url, hide_parameters=True)
    with owner_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        db.exec_driver_sql(f'CREATE DATABASE "{name}"')

    # 在独立迁移进程中运行指定版本，并断言迁移成功退出。
    def migrate(direction, target):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", direction, target],
            cwd=Path(__file__).resolve().parents[1],
            env=environment,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    try:
        migrate("upgrade", "head")
        with engine.connect() as db:
            assert (
                db.scalar(text("select version_num from alembic_version"))
                == current_head
            )
            assert (
                db.scalar(
                    text(
                        "select polpermissive from pg_policy where polname='role_delete_custom'"
                    )
                )
                is False
            )
            assert db.scalar(
                text("select has_table_privilege('haigong_app','roles','DELETE')")
            )
            assert {"display_name", "execution_epoch"} <= {
                c["name"] for c in inspect(db).get_columns("memberships")
            }
            assert "agent_id" in {
                c["name"] for c in inspect(db).get_columns("writing_projects")
            }
            assert "project_id" in {
                c["name"] for c in inspect(db).get_columns("agent_runs")
            }
        migrate("downgrade", "g75e23000001")
        with engine.connect() as db:
            assert "revision" not in {
                c["name"] for c in inspect(db).get_columns("roles")
            }
            assert not db.scalar(
                text("select has_table_privilege('haigong_app','roles','DELETE')")
            )
        migrate("upgrade", "head")
        with engine.connect() as db:
            assert (
                db.scalar(text("select version_num from alembic_version"))
                == current_head
            )
    finally:
        engine.dispose()
        with owner_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as db:
            db.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
