# 加载应用的 ORM 元数据，供 Alembic 在线执行数据库迁移或离线生成 SQL。
from alembic import context
from sqlalchemy import create_engine

from app.core.config import get_settings
from app.core.db import Base
import app.models.entities  # noqa: F401
import app.models.memory  # noqa: F401
import app.models.agents  # noqa: F401
import app.models.catalog  # noqa: F401
import app.models.catalog_layout  # noqa: F401
import app.models.tasks  # noqa: F401
import app.models.knowledge  # noqa: F401
import app.models.access  # noqa: F401
import app.models.academic  # noqa: F401
import app.models.evaluations  # noqa: F401
import app.models.connectors  # noqa: F401
import app.models.integrations  # noqa: F401
import app.models.skill_market  # noqa: F401


# 加载完整 ORM 元数据并选择离线 SQL 或在线迁移路径；迁移必须使用独立维护连接。
def run():
    url = get_settings().migration_database_url
    if not url:
        raise ValueError("数据库迁移需要 MIGRATION_DATABASE_URL；不要把迁移凭据注入生产 API")
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=Base.metadata, literal_binds=True, dialect_opts={"paramstyle": "named"})
        with context.begin_transaction():
            context.run_migrations()
    else:
        engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
            with context.begin_transaction():
                context.run_migrations()
        engine.dispose()


run()
