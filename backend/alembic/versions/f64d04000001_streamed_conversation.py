"""持久化会话流状态、请求幂等标识和回答关系。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'f64d04000001'
down_revision = 'e53c03000001'
branch_labels = None
depends_on = None


# 增加消息运行状态、回复关联与请求幂等字段；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.add_column('messages', sa.Column('status', sa.Text(), nullable=False, server_default='complete'))
    op.add_column('messages', sa.Column('reply_to_id', sa.Uuid(), nullable=True))
    op.add_column('messages', sa.Column('client_request_id', sa.Uuid(), nullable=True))
    op.add_column('messages', sa.Column('run_details', postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.create_check_constraint('ck_message_status', 'messages', "status in ('complete','streaming','cancelled','failed')")
    op.create_foreign_key('fk_message_reply', 'messages', 'messages', ['org_id', 'reply_to_id'], ['org_id', 'id'])
    op.create_index('ix_messages_reply', 'messages', ['org_id', 'reply_to_id'])
    op.create_index('uq_messages_client_request', 'messages', ['org_id', 'conversation_id', 'client_request_id'], unique=True,
                    postgresql_where=sa.text('client_request_id is not null'))


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_index('uq_messages_client_request', table_name='messages')
    op.drop_index('ix_messages_reply', table_name='messages')
    op.drop_constraint('fk_message_reply', 'messages', type_='foreignkey')
    op.drop_constraint('ck_message_status', 'messages', type_='check')
    for name in ('run_details', 'client_request_id', 'reply_to_id', 'status'):
        op.drop_column('messages', name)
