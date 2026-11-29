"""为会话保存问答或规划模式，并将已有会话默认归入问答模式。"""
from alembic import op
import sqlalchemy as sa

revision = 'c43a20000001'
down_revision = 'b32f12000001'
branch_labels = None
depends_on = None


# 增加会话 Ask/Plan 字段、默认值和 Agent 互斥约束；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.add_column('conversations', sa.Column('chat_mode', sa.Text(), nullable=False, server_default='ask'))
    op.create_check_constraint('ck_conversation_chat_mode', 'conversations', "chat_mode in ('ask', 'plan')")
    op.create_check_constraint('ck_conversation_agent_chat_mode', 'conversations', "agent_key is null or chat_mode = 'ask'")


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_constraint('ck_conversation_agent_chat_mode', 'conversations', type_='check')
    op.drop_constraint('ck_conversation_chat_mode', 'conversations', type_='check')
    op.drop_column('conversations', 'chat_mode')
