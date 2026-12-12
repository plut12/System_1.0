"""Add organization skill metrics and member suite installations."""
import sqlalchemy as sa
from alembic import op

revision = 'u41c10000009'
down_revision = 'u41c10000008'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('skill_market_metrics',
        sa.Column('org_id', sa.UUID(), primary_key=True),
        sa.Column('skill_id', sa.UUID(), primary_key=True),
        sa.Column('uses', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('additions', sa.BigInteger(), server_default='0', nullable=False),
        sa.CheckConstraint('uses >= 0 AND additions >= 0', name='ck_skill_market_counts'),
        sa.ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id'], ondelete='CASCADE'))
    op.create_table('member_skill_suites',
        sa.Column('org_id', sa.UUID(), primary_key=True),
        sa.Column('member_id', sa.UUID(), primary_key=True),
        sa.Column('suite_id', sa.Text(), primary_key=True),
        sa.Column('enabled', sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint('length(suite_id) between 1 and 64', name='ck_member_skill_suite_id'),
        sa.ForeignKeyConstraint(['org_id', 'member_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'))
    org = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    member = "member_id=nullif(current_setting('app.member_id',true),'')::uuid"
    for table, scope in [('skill_market_metrics', org), ('member_skill_suites', f'{org} AND {member}')]:
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'CREATE POLICY {table}_scope ON {table} USING ({scope}) WITH CHECK ({scope})')
    op.execute('GRANT SELECT, INSERT, UPDATE ON skill_market_metrics TO haigong_app')
    op.execute('GRANT SELECT, INSERT, UPDATE, DELETE ON member_skill_suites TO haigong_app')


def downgrade():
    op.drop_table('member_skill_suites')
    op.drop_table('skill_market_metrics')
