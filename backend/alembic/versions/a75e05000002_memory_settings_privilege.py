"""将组织记忆路由配置的更新权限授予应用账号，权限范围限定到所需列。"""
from alembic import op

revision = 'a75e05000002'
down_revision = 'a75e05000001'
branch_labels = None
depends_on = None


# 限制组织记忆配置的列级更新授权；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.execute('GRANT UPDATE (memory_summary_model_id,memory_embedding_model_id,memory_allow_shared) ON organizations TO haigong_app')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.execute('REVOKE UPDATE (memory_summary_model_id,memory_embedding_model_id,memory_allow_shared) ON organizations FROM haigong_app')
