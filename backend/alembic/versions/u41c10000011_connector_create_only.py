"""Negotiate and persist create-only device delivery."""
from alembic import op
import sqlalchemy as sa


revision = 'u41c10000011'
down_revision = 'u41c10000010'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('connector_bindings', sa.Column('create_only', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('connector_jobs', sa.Column('delivery_mode', sa.Text(), server_default='standard', nullable=False))
    op.create_check_constraint('ck_connector_delivery_mode', 'connector_jobs',
        "delivery_mode = 'standard' OR (delivery_mode = 'create_only' AND kind = 'write' AND base_sha256 IS NULL)")


def downgrade():
    op.drop_constraint('ck_connector_delivery_mode', 'connector_jobs', type_='check')
    op.drop_column('connector_jobs', 'delivery_mode')
    op.drop_column('connector_bindings', 'create_only')
