"""Member opt-in and immutable skill discovery configuration."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = 'u41c10000006'
down_revision = 'u41c10000005'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('skills', sa.Column('discovery_config', JSONB(none_as_null=True)))
    op.create_check_constraint('ck_skill_discovery_config', 'skills',
                               "discovery_config IS NULL OR jsonb_typeof(discovery_config) = 'object'")
    op.create_table('member_skill_preferences',
        sa.Column('org_id', sa.UUID(), primary_key=True), sa.Column('member_id', sa.UUID(), primary_key=True),
        sa.Column('skill_id', sa.UUID(), primary_key=True),
        sa.ForeignKeyConstraint(['org_id', 'member_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id', 'skill_id'], ['skills.org_id', 'skills.id'], ondelete='CASCADE'))
    scope = "org_id=nullif(current_setting('app.org_id',true),'')::uuid AND member_id=nullif(current_setting('app.member_id',true),'')::uuid"
    op.execute('ALTER TABLE member_skill_preferences ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE member_skill_preferences FORCE ROW LEVEL SECURITY')
    op.execute(f'CREATE POLICY member_skill_preferences_owner ON member_skill_preferences USING ({scope}) WITH CHECK ({scope})')
    op.execute('GRANT SELECT, INSERT, DELETE ON member_skill_preferences TO haigong_app')


def downgrade():
    op.drop_table('member_skill_preferences')
    op.drop_constraint('ck_skill_discovery_config', 'skills', type_='check')
    op.drop_column('skills', 'discovery_config')
