"""记录同一团队动作中每个成员的持久检查点。"""
from alembic import op

revision = 'u41c10000003'
down_revision = 'u41c10000002'
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint('uq_task_action_member_parent', 'task_actions', ['org_id', 'owner_id', 'run_id', 'id'])
    op.execute("""
        CREATE TABLE task_member_runs (
          id uuid PRIMARY KEY,
          created_at timestamptz NOT NULL DEFAULT now(),
          org_id uuid NOT NULL,
          owner_id uuid NOT NULL,
          run_id uuid NOT NULL,
          action_id uuid NOT NULL,
          member_release_id uuid,
          step_key text NOT NULL,
          member_key text NOT NULL,
          member_name text NOT NULL,
          dependencies jsonb NOT NULL,
          required boolean NOT NULL,
          status text NOT NULL DEFAULT 'queued',
          attempts integer NOT NULL DEFAULT 0,
          output text,
          error_code text,
          started_at timestamptz,
          finished_at timestamptz,
          CONSTRAINT fk_task_member_action FOREIGN KEY (org_id,owner_id,run_id,action_id)
            REFERENCES task_actions (org_id,owner_id,run_id,id) ON DELETE CASCADE,
          CONSTRAINT fk_task_member_release FOREIGN KEY (org_id,member_release_id) REFERENCES expert_releases (org_id,id),
          CONSTRAINT uq_task_member_step UNIQUE (org_id,action_id,step_key),
          CONSTRAINT ck_task_member_status CHECK (status IN ('queued','running','completed','failed','blocked','cancelled')),
          CONSTRAINT ck_task_member_attempts CHECK (attempts BETWEEN 0 AND 2)
        )
    """)
    op.create_index('ix_task_members_run', 'task_member_runs', ['org_id', 'owner_id', 'run_id'])
    op.execute('ALTER TABLE task_member_runs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE task_member_runs FORCE ROW LEVEL SECURITY')
    scope = ("org_id=nullif(current_setting('app.org_id',true),'')::uuid "
             "AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid")
    op.execute(f'CREATE POLICY task_member_owner ON task_member_runs TO haigong_app USING ({scope}) WITH CHECK ({scope})')
    op.execute('GRANT SELECT,INSERT,UPDATE ON task_member_runs TO haigong_app')


def downgrade():
    op.drop_table('task_member_runs')
    op.drop_constraint('uq_task_action_member_parent', 'task_actions', type_='unique')
