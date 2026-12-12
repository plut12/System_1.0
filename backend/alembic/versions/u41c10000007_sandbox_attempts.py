"""Persist action-scoped sandbox attempts and their publication receipts."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = 'u41c10000007'
down_revision = 'u41c10000006'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('task_sandbox_attempts',
        sa.Column('id', sa.UUID(), primary_key=True), sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        *(sa.Column(name, sa.UUID(), nullable=False) for name in ['org_id', 'owner_id', 'run_id', 'action_id', 'lease_token']),
        sa.Column('generation', sa.Integer(), nullable=False), sa.Column('phase', sa.Text(), nullable=False),
        sa.Column('manifest', JSONB(), nullable=False), sa.Column('result', JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('deadline', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id', 'owner_id', 'run_id', 'action_id'],
            ['task_actions.org_id', 'task_actions.owner_id', 'task_actions.run_id', 'task_actions.id'], ondelete='CASCADE'),
        sa.UniqueConstraint('org_id', 'action_id', 'generation', name='uq_task_sandbox_generation'),
        sa.CheckConstraint("phase in ('created','running','sealed','published','stopped','failed','unknown')", name='ck_task_sandbox_phase'))
    op.create_index('uq_task_sandbox_active', 'task_sandbox_attempts', ['org_id', 'action_id'], unique=True,
                    postgresql_where=sa.text("phase in ('created','running','sealed','unknown')"))
    scope = "org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid"
    op.execute('ALTER TABLE task_sandbox_attempts ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE task_sandbox_attempts FORCE ROW LEVEL SECURITY')
    op.execute(f'CREATE POLICY task_sandbox_owner ON task_sandbox_attempts USING ({scope}) WITH CHECK ({scope})')
    op.execute('GRANT SELECT, INSERT, UPDATE ON task_sandbox_attempts TO haigong_app')


def downgrade():
    op.drop_table('task_sandbox_attempts')
