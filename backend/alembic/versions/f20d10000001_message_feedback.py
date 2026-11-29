"""在回答记录上保存用户反馈、操作人和更新时间，供会话回显和统计使用。"""
from alembic import op
import sqlalchemy as sa

revision = 'f20d10000001'
down_revision = 'e19c09000001'
branch_labels = None
depends_on = None


# 增加助手消息评价、操作元数据与统计索引；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.add_column('messages', sa.Column('feedback', sa.String(7), nullable=True))
    op.add_column('messages', sa.Column('feedback_by_id', sa.Uuid(), nullable=True))
    op.add_column('messages', sa.Column('feedback_updated_at', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('ck_message_feedback', 'messages', "feedback IS NULL OR feedback IN ('like','dislike')")
    op.create_check_constraint('ck_message_feedback_metadata', 'messages',
        "(feedback IS NULL AND feedback_by_id IS NULL AND feedback_updated_at IS NULL) OR "
        "(role = 'assistant' AND feedback_by_id IS NOT NULL AND feedback_updated_at IS NOT NULL)")
    op.create_foreign_key('fk_message_feedback_member', 'messages', 'memberships', ['org_id', 'feedback_by_id'], ['org_id', 'id'])
    op.create_index('ix_messages_feedback_member', 'messages', ['org_id', 'feedback_by_id'], postgresql_where=sa.text('feedback_by_id IS NOT NULL'))
    op.create_index('ix_messages_feedback_summary', 'messages', ['org_id', 'conversation_id', 'feedback'], postgresql_where=sa.text('feedback IS NOT NULL'))


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_index('ix_messages_feedback_summary', table_name='messages')
    op.drop_index('ix_messages_feedback_member', table_name='messages')
    op.drop_constraint('fk_message_feedback_member', 'messages', type_='foreignkey')
    op.drop_constraint('ck_message_feedback_metadata', 'messages', type_='check')
    op.drop_constraint('ck_message_feedback', 'messages', type_='check')
    for name in ('feedback_updated_at', 'feedback_by_id', 'feedback'):
        op.drop_column('messages', name)
