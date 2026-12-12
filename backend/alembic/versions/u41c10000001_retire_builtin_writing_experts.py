"""归档六个旧版内置写作专家，保留历史记录引用。"""
from alembic import op

revision = 'u41c10000001'
down_revision = 't41c03000002'
branch_labels = None
depends_on = None

LEGACY_BUILTINS = """is_builtin AND key IN (
    'manuscript', 'academic-proposal', 'academic-review', 'academic-paper',
    'academic-grant', 'academic-revision'
)"""


def upgrade():
    op.execute(f'UPDATE agents SET deleted_at = CURRENT_TIMESTAMP WHERE {LEGACY_BUILTINS} AND deleted_at IS NULL')


def downgrade():
    # 系统管理接口禁止归档内置定义，原有显示和启用状态可直接恢复。
    op.execute(f'UPDATE agents SET deleted_at = NULL WHERE {LEGACY_BUILTINS}')
