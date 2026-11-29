# 创建 SQLAlchemy 引擎和会话，设置数据库事务的组织及记忆访问范围。
from collections.abc import Generator
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


engine = create_engine(get_settings().database_url, pool_pre_ping=True, pool_size=5, max_overflow=5, hide_parameters=True,
                       connect_args={"connect_timeout": 5})
SessionFactory = sessionmaker(engine, expire_on_commit=False)


# 为一次请求提供事务 Session；成功提交、异常回滚，结束时关闭连接；长耗时路径需自行划分事务边界。
def get_db() -> Generator[Session, None, None]:
    with SessionFactory() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


# 以事务局部参数设置组织 RLS 上下文，避免连接池复用时留下跨请求状态。
def set_org(session: Session, org_id: UUID) -> None:
    session.execute(text("select set_config('app.org_id', :org, true)"), {"org": str(org_id)})


# 同时设置组织和成员 RLS 作用域，用于个人记忆、Agent 及个人能力库访问。
def set_memory_scope(session: Session, org_id: UUID, member_id: UUID) -> None:
    set_org(session, org_id)
    session.execute(text("select set_config('app.member_id', :member, true)"), {'member': str(member_id)})
