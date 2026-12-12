"""Add draft configuration for guided and stage skill releases."""
from alembic import op
from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB

revision = 'u41c10000005'
down_revision = 'u41c10000004'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('skills', Column('runtime_config', JSONB(none_as_null=True)))
    op.create_check_constraint('ck_skill_runtime_config', 'skills',
                               "runtime_config IS NULL OR jsonb_typeof(runtime_config) = 'object'")


def downgrade():
    op.drop_constraint('ck_skill_runtime_config', 'skills', type_='check')
    op.drop_column('skills', 'runtime_config')
