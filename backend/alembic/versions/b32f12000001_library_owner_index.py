"""为成员的个人能力库建立索引，加快按所有者列出全部收藏的查询。

个人完整列表使用独立索引，按目标能力查找时仍使用已有索引。
"""
from alembic import op

revision = 'b32f12000001'
down_revision = 'a21e11000001'
branch_labels = None
depends_on = None


# 为个人能力列表补充组织、成员和添加时间索引；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.create_index('ix_capability_library_owner', 'capability_library', ['org_id', 'owner_id', 'created_at'])


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_index('ix_capability_library_owner', table_name='capability_library')
