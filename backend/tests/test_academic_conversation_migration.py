"""在临时数据库迁移旧学术项目和运行记录，验证生成私有会话历史及升降级往返。"""

import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from sqlalchemy import MetaData, Table, create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings


# 验证旧项目与运行迁移后只出现在所属成员的私有会话中。
def test_legacy_projects_and_runs_become_private_conversation_history(owner_engine):
    name = "academic_migration_test_" + uuid4().hex
    assert re.fullmatch(r"academic_migration_test_[a-f0-9]{32}", name)
    url = make_url(get_settings().migration_database_url).set(database=name)
    env = dict(
        os.environ, MIGRATION_DATABASE_URL=url.render_as_string(hide_password=False)
    )
    engine = create_engine(url, hide_parameters=True)
    with owner_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        db.exec_driver_sql(f'CREATE DATABASE "{name}"')

    # 在测试数据库执行指定方向和版本的 Alembic 迁移，并核对退出状态。
    def migrate(direction, target):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", direction, target],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    try:
        migrate("upgrade", "i97a26000002")
        # 按历史版本的结构构造数据，避免当前 ORM 默认值或初始化函数
        # 引入源版本中尚不存在的字段。
        metadata = MetaData()
        with engine.begin() as db:
            # 反射目标表并插入带独立标识的旧版数据，以便升级后逐条核对。
            def insert(table_name, **values):
                table = Table(table_name, metadata, autoload_with=db)
                ident = uuid4()
                db.execute(table.insert().values(id=ident, **values))
                return ident

            org_id = insert('organizations', slug='legacy-academic', name='迁移验收组织')
            user_id = insert('users', username='legacy-academic', display_name='迁移验收', password_hash='unused')
            owner_id = insert('memberships', org_id=org_id, user_id=user_id)
            agent_id = insert('agents', org_id=org_id, key='academic-proposal', name='学术开题',
                              executor_key='academic', is_builtin=True, is_enabled=True)
            legacy_ids = [agent_id]
            for key in ('manuscript', 'academic-review', 'academic-paper', 'academic-grant', 'academic-revision'):
                legacy_ids.append(insert('agents', org_id=org_id, key=key, name=key, is_builtin=True, is_enabled=True))
            custom_org = insert('organizations', slug='custom-academic', name='保留自定义专家')
            custom_id = insert('agents', org_id=custom_org, key='academic-proposal', name='自定义开题专家', is_enabled=True)
            template_id = insert('academic_templates', org_id=org_id, key='legacy-proposal', name='旧开题模板', task='proposal')
            version_id = insert('academic_template_versions', org_id=org_id, template_id=template_id,
                                version=1, definition={}, sha256='0' * 64)
            project_id = insert('writing_projects', org_id=org_id, owner_id=owner_id,
                                template_version_id=version_id, agent_id=agent_id, title='旧开题报告', task='proposal')
            model_id = insert('model_configs', org_id=org_id, name='迁移模型', base_url='http://model.test', model_name='fixture')
            run_id = insert('agent_runs', org_id=org_id, owner_id=owner_id, project_id=project_id,
                            agent_id=agent_id, agent_key='academic-proposal', client_request_id=uuid4(),
                            request_digest='fixture', model_config_id=model_id, model_snapshot={'name': '迁移模型'},
                            brief={'command': 'prepare'}, title='旧开题报告', status='completed')

        migrate("upgrade", "head")
        with engine.connect() as db:
            archived = db.execute(text('SELECT id FROM agents WHERE org_id=:org AND deleted_at IS NOT NULL'),
                                  {'org': org_id}).scalars()
            assert set(archived) == set(legacy_ids)
            assert db.scalar(text('SELECT deleted_at IS NULL FROM agents WHERE id=:id'), {'id': custom_id})
            conversation = (
                db.execute(
                    text("""SELECT c.* FROM writing_projects p JOIN conversations c
                ON c.id=p.conversation_id WHERE p.id=:id"""),
                    {"id": project_id},
                )
                .mappings()
                .one()
            )
            assert (
                conversation["org_id"] == org_id
                and conversation["owner_id"] == owner_id
            )
            assert conversation["agent_key"] == "academic-proposal"
            conversation_id = conversation["id"]
            assert (
                db.scalar(
                    text("SELECT conversation_id FROM agent_runs WHERE id=:id"),
                    {"id": run_id},
                )
                == conversation_id
            )
            history = db.execute(
                text(
                    "SELECT role,status FROM messages WHERE conversation_id=:id ORDER BY created_at"
                ),
                {"id": conversation_id},
            ).all()
            assert history == [("user", "complete"), ("assistant", "complete")]
        migrate("downgrade", "i97a26000002")
        with engine.connect() as db:
            assert db.scalar(text('SELECT count(*) FROM agents WHERE org_id=:org AND deleted_at IS NOT NULL'),
                             {'org': org_id}) == 0
        migrate("upgrade", "head")
        with engine.connect() as db:
            assert (
                db.scalar(
                    text("SELECT conversation_id FROM writing_projects WHERE id=:id"),
                    {"id": project_id},
                )
                == conversation_id
            )
            assert (
                db.scalar(
                    text("SELECT count(*) FROM messages WHERE conversation_id=:id"),
                    {"id": conversation_id},
                )
                == 2
            )
    finally:
        engine.dispose()
        with owner_engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as db:
            db.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
