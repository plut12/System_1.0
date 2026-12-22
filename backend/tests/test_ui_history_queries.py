"""在隔离内存数据库中验证历史会话的标题筛选、分页、归档和按所有者恢复。

仅复制查询涉及的两张表，不连接应用配置的数据库。PostgreSQL 行级策略由集成测试另行覆盖。
"""
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import ForeignKeyConstraint, JSON, MetaData, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.api import chat
from app.models.entities import Conversation, Message


# 建立只含会话及消息表的测试数据库，以验证历史查询。
@pytest.fixture
def history_db(monkeypatch):
    metadata = MetaData()
    for model in (Conversation, Message):
        table = model.__table__.to_metadata(metadata)
        table.foreign_keys.clear()
        for constraint in list(table.constraints):
            if isinstance(constraint, ForeignKeyConstraint):
                table.constraints.remove(constraint)
        for column in table.columns:
            column.foreign_keys.clear()
            if isinstance(column.type, JSONB):
                column.type = JSON()
                column.server_default = None
    engine = create_engine('sqlite://')
    metadata.create_all(engine)
    audits = []
    monkeypatch.setattr(chat, 'audit', lambda *args: audits.append(args[3]))
    with Session(engine) as session:
        yield session, audits
    engine.dispose()


# 构造具有聊天权限的测试成员，可指定组织和所有者。
def actor(org=None, member=None):
    return SimpleNamespace(org_id=org or uuid4(), member=SimpleNamespace(id=member or uuid4()), permissions={'chat:use'})


# 在指定成员范围内写入可检索的会话并设置归档状态。
def add_chat(db, ctx, title, archived=False, with_message=True):
    item = Conversation(id=uuid4(), org_id=ctx.org_id, owner_id=ctx.member.id, title=title,
                        knowledge_base_ids=[], archived_at=datetime.now(UTC) if archived else None)
    db.add(item)
    db.flush()
    if with_message:
        db.add(Message(org_id=ctx.org_id, conversation_id=item.id, role='user', content='material', run_details={}))
        db.flush()
    return item


# 使用给定分页、关键词与归档标志调用会话列表服务。
def listing(db, ctx, q='', archived=False, page=1, size=30):
    return chat.list_conversations(db, ctx, page, size, q, archived)


# 验证标题先筛选再分页，且按字面意义处理查询中的通配符。
def test_title_search_filters_before_pagination_and_escapes_wildcards(history_db):
    db, _ = history_db
    owner = actor()
    for title in ('Marine 100%_report', 'Marine 100Xreport', 'Marine project'):
        add_chat(db, owner, title)
    add_chat(db, owner, 'Marine draft', with_message=False)
    add_chat(db, owner, 'Marine archived', archived=True)
    add_chat(db, actor(org=owner.org_id), 'Marine colleague')
    add_chat(db, actor(member=owner.member.id), 'Marine other organization')
    result = listing(db, owner, ' marine ', page=2, size=1)
    assert result['total'] == 3
    assert len(result['items']) == 1
    assert listing(db, owner, '%_')['items'][0]['title'] == 'Marine 100%_report'
    assert listing(db, owner, '%_')['total'] == 1


# 验证归档列表及恢复操作只作用于自己的会话，重复恢复保持幂等。
def test_archived_list_and_restore_are_private_and_idempotent(history_db):
    db, audits = history_db
    owner = actor()
    item = add_chat(db, owner, 'Archived report', archived=True)
    colleague = actor(org=owner.org_id)
    assert listing(db, owner, archived=True)['total'] == 1
    assert listing(db, colleague, archived=True)['total'] == 0
    with pytest.raises(HTTPException) as denied:
        chat.restore_conversation(item.id, None, db, colleague)
    assert denied.value.status_code == 404
    assert item.archived_at is not None
    chat.restore_conversation(item.id, None, db, owner)
    chat.restore_conversation(item.id, None, db, owner)
    assert item.archived_at is None
    assert audits == ['conversation.restore']
    assert listing(db, owner, archived=True)['total'] == 0
    assert listing(db, owner)['total'] == 1


# 验证恢复归档会话仍需聊天权限。
def test_restore_requires_chat_permission(history_db):
    db, _ = history_db
    owner = actor()
    item = add_chat(db, owner, 'Archived report', archived=True)
    owner.permissions = set()
    with pytest.raises(HTTPException) as denied:
        chat.restore_conversation(item.id, None, db, owner)
    assert denied.value.status_code == 403
    assert item.archived_at is not None
