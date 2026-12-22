"""验证回答评价的保存、切换和撤销，并检查数据库统计及成员归属。"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.entities import AuditLog, Message
from app.services.agent_runs import sync_message
from app.services.chat_runs import public_message


# 为评价测试建立本人助手回答，保留会话、回复关联和真实持久字段。
def answer(environment, owner_engine, **values):
    client = environment.client('one_member')
    conv = client.post('/api/v1/conversations', json={'title': '回答评价验收'}).json()['id']
    question = client.post(f'/api/v1/conversations/{conv}/messages', json={'content': '问题'}).json()['id']
    with Session(owner_engine) as db, db.begin():
        row = Message(org_id=environment.accounts['one_member'].org_id, conversation_id=UUID(conv),
                      role='assistant', status='complete', content='private-answer-content', reply_to_id=UUID(question),
                      # 问题时间取自应用时钟，测试夹具不能假定
                      # 容器时钟始终比应用更快。
                      created_at=db.get(Message, UUID(question)).created_at + timedelta(microseconds=1))
        for name, value in values.items():
            setattr(row, name, value)
        db.add(row); db.flush(); identifier = str(row.id)
    return client, conv, identifier, question


# 验证应用时钟领先时，夹具生成的回复仍按因果顺序排列。
def test_fixture_reply_order_is_causal_even_when_application_clock_is_ahead(environment, owner_engine, monkeypatch):
    from app.api import chat
    monkeypatch.setattr(chat, 'datetime', SimpleNamespace(now=lambda tz: datetime.now(tz) + timedelta(seconds=5)))
    client, conv, identifier, question = answer(environment, owner_engine)
    rows = client.get(f'/api/v1/conversations/{conv}/messages').json()['items']
    assert [row['id'] for row in rows] == [question, identifier]


# 验证回答评价可保存、切换和取消，重复相同请求幂等且统计与 SQL 一致。
def test_feedback_roundtrip_switch_cancel_idempotency_and_database_counts(environment, owner_engine):
    client, conv, identifier, _ = answer(environment, owner_engine)
    path = f'/api/v1/conversations/{conv}/messages/{identifier}/feedback'
    first = client.patch(path, json={'feedback': 'like'})
    assert first.status_code == 200, first.text
    saved = first.json()
    assert saved['feedback'] == 'like' and saved['feedback_updated_at']
    assert saved['feedback_by_id'] == str(environment.accounts['one_member'].member_id)
    assert client.patch(path, json={'feedback': 'like'}).json() == saved
    assert client.get(f'/api/v1/conversations/{conv}/feedback-summary').json() == {'likes': 1, 'dislikes': 0, 'rated_answers': 1}
    assert client.get(f'/api/v1/conversations/{conv}/messages').json()['items'][-1]['feedback'] == 'like'
    assert client.patch(path, json={'feedback': 'dislike'}).json()['feedback'] == 'dislike'
    assert client.get(f'/api/v1/conversations/{conv}/feedback-summary').json() == {'likes': 0, 'dislikes': 1, 'rated_answers': 1}
    cleared = client.patch(path, json={'feedback': None}).json()
    assert cleared['feedback'] is None and cleared['feedback_by_id'] and cleared['feedback_updated_at']
    assert client.patch(path, json={'feedback': None}).json() == cleared
    assert client.get(f'/api/v1/conversations/{conv}/feedback-summary').json() == {'likes': 0, 'dislikes': 0, 'rated_answers': 0}
    with Session(owner_engine) as db:
        row = db.get(Message, UUID(identifier))
        assert row.feedback is None and row.feedback_by_id == environment.accounts['one_member'].member_id
        assert public_message(row)['feedback_updated_at'] == row.feedback_updated_at.isoformat()
        logs = list(db.scalars(select(AuditLog).where(AuditLog.resource_id == identifier, AuditLog.action == 'message.feedback')))
        assert len(logs) == 3 and all('private-answer-content' not in str(item.details) for item in logs)


# 验证评价及会话评价统计只能由该私有会话所有者访问。
@pytest.mark.parametrize('account,status', [('one_admin', 404), ('two_member', 404), ('one_auditor', 403)])
def test_feedback_and_statistics_require_conversation_owner(environment, owner_engine, account, status):
    _, conv, identifier, _ = answer(environment, owner_engine)
    client = environment.client(account)
    assert client.patch(f'/api/v1/conversations/{conv}/messages/{identifier}/feedback', json={'feedback': 'like'}).status_code == status
    assert client.get(f'/api/v1/conversations/{conv}/feedback-summary').status_code == status


# 验证非法评价值、非助手消息和归档会话不能被错误评价。
def test_feedback_input_message_and_archive_validation(environment, owner_engine):
    client, conv, identifier, question = answer(environment, owner_engine)
    path = f'/api/v1/conversations/{conv}/messages/{identifier}/feedback'
    for body in ({}, {'feedback': 'up'}, {'feedback': 1}, {'feedback': 'like', 'feedback_by_id': str(uuid4())}):
        assert client.patch(path, json=body).status_code == 422
    assert client.patch(f'/api/v1/conversations/{conv}/messages/{question}/feedback', json={'feedback': 'like'}).status_code == 422
    assert client.patch(f'/api/v1/conversations/{conv}/messages/{uuid4()}/feedback', json={'feedback': 'like'}).status_code == 404
    for values, expected in [({'status': 'streaming'}, 409), ({'status': 'failed', 'content': ''}, 422)]:
        with Session(owner_engine) as db, db.begin():
            db.execute(update(Message).where(Message.id == UUID(identifier)).values(**values))
        assert client.patch(path, json={'feedback': 'dislike'}).status_code == expected
    with Session(owner_engine) as db, db.begin():
        db.execute(update(Message).where(Message.id == UUID(identifier)).values(status='cancelled', content='partial answer'))
    assert client.patch(path, json={'feedback': 'dislike'}).status_code == 200
    assert client.delete(f'/api/v1/conversations/{conv}').status_code == 200
    assert client.patch(path, json={'feedback': None}).status_code == 404


# 验证数据库强制评价角色、操作元数据完整性和同组织操作成员。
def test_database_rejects_invalid_feedback_role_metadata_and_cross_org_actor(environment, owner_engine):
    _, _, identifier, question = answer(environment, owner_engine)
    actor = environment.accounts['one_member'].member_id
    values = {'feedback': 'like', 'feedback_by_id': actor, 'feedback_updated_at': datetime.now(UTC)}
    with Session(owner_engine) as db, db.begin():
        for message_id, invalid in [(identifier, {**values, 'feedback': 'other'}),
                                    (identifier, {'feedback': 'like'}),
                                    (question, values),
                                    (identifier, {**values, 'feedback_by_id': environment.accounts['two_member'].member_id})]:
            with pytest.raises(IntegrityError), db.begin_nested():
                db.execute(update(Message).where(Message.id == UUID(message_id)).values(**invalid))


# 验证Agent 生成新版本答案时清除旧内容的评价，避免反馈错位。
def test_agent_retry_invalidates_previous_answer_feedback(environment, owner_engine):
    client, conv, identifier, _ = answer(environment, owner_engine)
    path = f'/api/v1/conversations/{conv}/messages/{identifier}/feedback'
    assert client.patch(path, json={'feedback': 'like'}).status_code == 200
    with Session(owner_engine) as db, db.begin():
        message = db.get(Message, UUID(identifier))
        sync_message(db, SimpleNamespace(id=message.id, org_id=message.org_id, conversation_id=message.conversation_id, project_id=None,
            document=None, draft=None, status='queued', permission_snapshot={}, model_snapshot={'name': '测试模型'}, agent_key='manuscript', stage='queued', last_error_code=None))
    with Session(owner_engine) as db:
        row = db.get(Message, UUID(identifier))
        assert row.status == 'streaming'
        assert row.feedback is None and row.feedback_by_id is None and row.feedback_updated_at is None
