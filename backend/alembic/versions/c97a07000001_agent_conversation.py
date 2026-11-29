"""将持久化的 Agent 运行关联到个人会话，以便从会话历史恢复执行记录。"""
from alembic import op

revision = 'c97a07000001'
down_revision = 'b86f06000001'
branch_labels = None
depends_on = None


# 关联 Agent 运行与个人会话并建立所有者外键；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.execute('ALTER TABLE conversations ADD COLUMN agent_key TEXT')
    op.execute("ALTER TABLE conversations ADD CONSTRAINT ck_conversation_agent CHECK (agent_key IS NULL OR agent_key='manuscript')")
    op.execute('ALTER TABLE agent_runs ADD COLUMN conversation_id UUID')
    op.execute('ALTER TABLE agent_runs ADD CONSTRAINT fk_agent_run_conversation FOREIGN KEY (org_id,owner_id,conversation_id) REFERENCES conversations (org_id,owner_id,id)')
    op.execute('CREATE INDEX ix_agent_runs_conversation ON agent_runs (org_id,owner_id,conversation_id,created_at)')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.execute('DROP INDEX ix_agent_runs_conversation')
    op.execute('ALTER TABLE agent_runs DROP CONSTRAINT fk_agent_run_conversation')
    op.execute('ALTER TABLE agent_runs DROP COLUMN conversation_id')
    op.execute('ALTER TABLE conversations DROP CONSTRAINT ck_conversation_agent')
    op.execute('ALTER TABLE conversations DROP COLUMN agent_key')
