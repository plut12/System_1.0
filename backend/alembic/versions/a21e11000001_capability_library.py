"""建立个人能力库及成员隔离策略，使用户可以收藏 Agent 和 Skill。"""
from alembic import op
import sqlalchemy as sa

revision = 'a21e11000001'
down_revision = 'f20d10000001'
branch_labels = None
depends_on = None


# 增加成员个人能力引用和互斥目标、去重及私有策略；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.create_table('capability_library',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('org_id', sa.Uuid(), sa.ForeignKey('organizations.id'), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('agent_id', sa.Uuid()), sa.Column('skill_id', sa.Uuid()),
        sa.Column('added_version', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id', 'agent_id'], ['agents.org_id', 'agents.id']),
        sa.ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id']),
        sa.CheckConstraint('num_nonnulls(agent_id, skill_id) = 1', name='ck_capability_library_target'),
        sa.CheckConstraint('added_version >= 1', name='ck_capability_library_version'))
    for kind in ('agent', 'skill'):
        op.create_index(f'uq_capability_library_{kind}', 'capability_library', ['org_id', 'owner_id', f'{kind}_id'],
                        unique=True, postgresql_where=sa.text(f'{kind}_id IS NOT NULL'))
        op.create_index(f'ix_capability_library_{kind}', 'capability_library', ['org_id', f'{kind}_id'])
    op.execute('ALTER TABLE capability_library ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE capability_library FORCE ROW LEVEL SECURITY')
    predicate = "org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid"
    op.execute(f'CREATE POLICY library_owner ON capability_library FOR ALL USING ({predicate}) WITH CHECK ({predicate})')
    op.execute('GRANT SELECT,INSERT,DELETE ON capability_library TO haigong_app')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_table('capability_library')
