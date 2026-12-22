"""Keep close, ACK and cleanup receipts independently of the task cascade."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = 'u41c10000010'
down_revision = 'u41c10000009'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('task_sandbox_work',
        *(sa.Column(name, sa.UUID(), primary_key=name == 'id', nullable=False)
          for name in ('id', 'org_id', 'owner_id', 'run_id', 'action_id')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('manifest', JSONB, nullable=False),
        sa.Column('kind', sa.Text(), nullable=False, server_default='watch'),
        sa.Column('seq', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('upload', sa.Text(), nullable=False, server_default='none'),
        sa.Column('receipt', JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('closure', JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('due_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('retries', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_error', sa.Text()),
        sa.CheckConstraint("kind in ('watch','stop','ack','sweep','done')", name='ck_sandbox_work_kind'),
        sa.CheckConstraint("upload in ('none','uploading','verified','uncertain','published','cleaned')",
                           name='ck_sandbox_upload'))
    op.create_index('ix_sandbox_work_due', 'task_sandbox_work', ['due_at', 'id'],
                    postgresql_where=sa.text("kind <> 'done'"))
    op.create_index('ix_sandbox_work_run', 'task_sandbox_work', ['org_id', 'owner_id', 'run_id'])
    # An upgraded worker may finish cleanup of a v1 attempt, never start it.
    op.execute("""INSERT INTO task_sandbox_work
        (id, org_id, owner_id, run_id, action_id, manifest, kind, receipt, upload, due_at)
        SELECT id, org_id, owner_id, run_id, action_id, manifest,
            CASE WHEN phase='published' THEN 'ack' ELSE 'watch' END, result,
            CASE WHEN phase='published' THEN 'published' ELSE 'uncertain' END, deadline
        FROM task_sandbox_attempts WHERE phase IN ('created','running','sealed','unknown','failed','stopped')
          OR (phase='published' AND NOT (result ? '_acknowledged'))""")
    op.execute("ALTER TABLE task_sandbox_work ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE task_sandbox_work FORCE ROW LEVEL SECURITY")
    scope = "org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid"
    op.execute(f"CREATE POLICY sandbox_work_owner ON task_sandbox_work TO haigong_app USING ({scope}) WITH CHECK ({scope})")
    op.execute("GRANT SELECT, INSERT, UPDATE ON task_sandbox_work TO haigong_app")
    op.execute("GRANT SELECT(id, org_id, owner_id, due_at, kind) ON task_sandbox_work TO haigong_agent_dispatcher")
    op.execute("""CREATE POLICY sandbox_work_dispatch ON task_sandbox_work FOR SELECT TO haigong_agent_dispatcher
        USING (kind <> 'done' AND due_at <= now())""")
    # A trigger can only move a live intent toward closure. No caller-supplied SQL,
    # role changes, task payloads, cross-tenant queries or service credentials.
    op.execute("""CREATE FUNCTION public.hg_sandbox_revoke() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            IF TG_TABLE_NAME = 'organizations' THEN
                UPDATE public.task_sandbox_work SET kind='stop', due_at=clock_timestamp()
                WHERE org_id=NEW.id AND kind='watch';
            ELSIF TG_TABLE_NAME = 'memberships' THEN
                UPDATE public.task_sandbox_work SET kind='stop', due_at=clock_timestamp()
                WHERE org_id=NEW.org_id AND owner_id=NEW.id AND kind='watch';
            ELSE
                UPDATE public.task_sandbox_work SET kind='stop', due_at=clock_timestamp()
                WHERE org_id=NEW.org_id AND owner_id=NEW.owner_id AND run_id=NEW.run_id AND kind='watch';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute('REVOKE ALL ON FUNCTION public.hg_sandbox_revoke() FROM PUBLIC')
    # FORCE RLS also applies to a non-superuser migration owner.
    op.execute("""CREATE POLICY sandbox_work_trigger ON task_sandbox_work TO CURRENT_USER
                  USING (pg_trigger_depth() > 0) WITH CHECK (pg_trigger_depth() > 0 AND kind='stop')""")
    for table, condition in (
            ('organizations', 'OLD.execution_policy_revision <> NEW.execution_policy_revision'),
            ('memberships', "OLD.execution_epoch <> NEW.execution_epoch OR OLD.status <> NEW.status"),
            ('task_jobs', "OLD.status='running' AND OLD.lease_token IS DISTINCT FROM NEW.lease_token")):
        op.execute(f"""CREATE TRIGGER hg_sandbox_revoke AFTER UPDATE ON {table}
                       FOR EACH ROW WHEN ({condition}) EXECUTE FUNCTION public.hg_sandbox_revoke()""")


def downgrade():
    for table in ('task_jobs', 'memberships', 'organizations'):
        op.execute(f'DROP TRIGGER hg_sandbox_revoke ON {table}')
    op.execute('DROP FUNCTION public.hg_sandbox_revoke()')
    op.drop_table('task_sandbox_work')
