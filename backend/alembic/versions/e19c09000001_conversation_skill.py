"""为个人会话关联所选 Skill，使后续问答可以复用同一技能。

会话继续沿用已有行级安全策略。
"""
from alembic import op

revision = 'e19c09000001'
down_revision = 'd08b08000001'
branch_labels = None
depends_on = None


# 增加普通会话 Skill 选择及与 Agent 的互斥约束；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.execute('ALTER TABLE conversations ADD COLUMN skill_id UUID')
    op.execute('ALTER TABLE conversations ADD CONSTRAINT fk_conversation_skill FOREIGN KEY (org_id,skill_id) REFERENCES skills (org_id,id)')
    op.execute('ALTER TABLE conversations ADD CONSTRAINT ck_conversation_execution_mode CHECK (agent_key IS NULL OR skill_id IS NULL)')
    op.execute('CREATE INDEX ix_conversations_skill ON conversations (org_id,skill_id) WHERE skill_id IS NOT NULL')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_index('ix_conversations_skill', table_name='conversations')
    op.drop_constraint('ck_conversation_execution_mode', 'conversations', type_='check')
    op.drop_constraint('fk_conversation_skill', 'conversations', type_='foreignkey')
    op.drop_column('conversations', 'skill_id')
