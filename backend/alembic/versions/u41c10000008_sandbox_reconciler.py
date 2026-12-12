"""Give the dispatcher only due attempt coordinates for reconciliation."""
from alembic import op

revision = 'u41c10000008'
down_revision = 'u41c10000007'
branch_labels = None
depends_on = None


def upgrade():
    op.create_index('ix_task_sandbox_due', 'task_sandbox_attempts', ['deadline', 'id'])
    op.execute('GRANT SELECT(id, org_id, owner_id, run_id, phase, deadline) ON task_sandbox_attempts TO haigong_agent_dispatcher')
    op.execute("""CREATE POLICY task_sandbox_dispatch_due ON task_sandbox_attempts FOR SELECT TO haigong_agent_dispatcher
        USING (deadline <= now() AND (phase IN ('created','running','sealed','unknown') OR
          (phase='published' AND NOT (result ? '_acknowledged'))))""")


def downgrade():
    op.execute('DROP POLICY task_sandbox_dispatch_due ON task_sandbox_attempts')
    op.execute('REVOKE SELECT(id, org_id, owner_id, run_id, phase, deadline) ON task_sandbox_attempts FROM haigong_agent_dispatcher')
    op.drop_index('ix_task_sandbox_due', table_name='task_sandbox_attempts')
