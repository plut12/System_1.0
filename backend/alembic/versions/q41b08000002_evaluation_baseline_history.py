"""调整评测基线约束，使批准新基线后仍保留早期已批准的记录。"""
from alembic import op
from sqlalchemy import text

revision = 'q41b08000002'
down_revision = 'q41b08000001'
branch_labels = None
depends_on = None


# 用普通部分索引替换唯一索引，允许同一数据集保留多个基线记录。
def upgrade():
    op.drop_index('uq_eval_baseline', table_name='eval_runs')
    op.create_index('ix_eval_baselines', 'eval_runs', ['org_id', 'owner_id', 'dataset_id'],
                    postgresql_where=text('is_baseline'))


# 重建唯一基线索引；若数据仍有多条基线，数据库会拒绝恢复约束。
def downgrade():
    # 存在多份已批准基线时拒绝回滚，以保留完整审批历史。
    op.create_index('uq_eval_baseline', 'eval_runs', ['org_id', 'owner_id', 'dataset_id'],
                    unique=True, postgresql_where=text('is_baseline'))
    op.drop_index('ix_eval_baselines', table_name='eval_runs')
