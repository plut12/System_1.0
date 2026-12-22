"""Opt-in task code execution, encrypted script versions and isolated dispatch."""

from alembic import op
import sqlalchemy as sa

revision = 'u41c10000013'
down_revision = 'u41c10000012'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('task_jobs', sa.Column('execution_class', sa.Text(), server_default='standard', nullable=False))
    op.create_check_constraint('ck_task_job_class', 'task_jobs', "execution_class in ('standard','code_v3')")
    op.execute('GRANT SELECT(execution_class) ON public.task_jobs TO haigong_agent_dispatcher')
    # Pre-v3 binaries cannot claim a code lease or route its receipts to v2.
    v3 = "current_setting('app.code_protocol', true) = '3'"
    op.execute(f"""ALTER POLICY task_dispatch ON task_jobs
        USING (execution_class = 'standard' OR {v3})
        WITH CHECK (execution_class = 'standard' OR {v3})""")
    op.execute(f"""ALTER POLICY sandbox_work_dispatch ON task_sandbox_work
        USING (kind <> 'done' AND due_at <= now()
            AND (coalesce(manifest->>'protocol','2') <> '3' OR {v3}))""")
    op.create_table(
        'task_code_policies',
        sa.Column('org_id', sa.UUID(), primary_key=True),
        sa.Column('model_config_id', sa.UUID(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('revision', sa.BigInteger(), nullable=False, server_default='1'),
        sa.ForeignKeyConstraint(['org_id', 'model_config_id'], ['model_configs.org_id', 'model_configs.id']),
    )
    op.create_table(
        'task_code_scripts',
        *(
            sa.Column(name, sa.UUID(), primary_key=name == 'id', nullable=False)
            for name in ('id', 'org_id', 'owner_id', 'run_id')
        ),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('ciphertext', sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ['org_id', 'owner_id', 'run_id'],
            ['task_runs.org_id', 'task_runs.owner_id', 'task_runs.id'],
            ondelete='CASCADE',
        ),
        sa.UniqueConstraint('org_id', 'run_id', 'version', name='uq_code_script_version'),
    )
    org = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    member = "owner_id=nullif(current_setting('app.member_id',true),'')::uuid"
    for table in ('task_code_policies', 'task_code_scripts'):
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, haigong_app, haigong_agent_dispatcher')
    op.execute(f'CREATE POLICY code_policy_read ON task_code_policies FOR SELECT TO haigong_app USING ({org})')
    op.execute('GRANT SELECT ON task_code_policies TO haigong_app')
    op.execute(f"""CREATE POLICY code_script_owner ON task_code_scripts TO haigong_app
                    USING ({org} AND {member}) WITH CHECK ({org} AND {member})""")
    op.execute('GRANT SELECT, INSERT ON task_code_scripts TO haigong_app')
    op.execute("""CREATE FUNCTION public.hg_code_policy_change() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(hashtext('code-policy:' || OLD.org_id::text));
            IF TG_OP='UPDATE' THEN
                NEW.revision := OLD.revision + 1;
                IF OLD.org_id <> NEW.org_id THEN RAISE EXCEPTION 'immutable code organization'; END IF;
            END IF;
            UPDATE public.task_sandbox_work SET kind='stop', due_at=clock_timestamp()
                WHERE org_id=OLD.org_id AND manifest->>'protocol'='3' AND kind='watch';
            IF TG_OP='DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END $$""")
    op.execute('REVOKE ALL ON FUNCTION public.hg_code_policy_change() FROM PUBLIC')
    op.execute("""CREATE TRIGGER hg_code_policy_change BEFORE UPDATE OR DELETE ON task_code_policies
                  FOR EACH ROW EXECUTE FUNCTION public.hg_code_policy_change()""")
    op.execute("""INSERT INTO permissions(code,name,module)
                  VALUES ('execution:sandbox_code','在已授权任务内执行隔离 Python','智能体')
                  ON CONFLICT (code) DO NOTHING""")


def downgrade():
    # Never discard live code approvals, encrypted scripts, or outstanding receipts.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM task_code_scripts) OR EXISTS (SELECT FROM task_code_policies)
           OR EXISTS (SELECT FROM task_jobs WHERE execution_class='code_v3')
           OR EXISTS (SELECT FROM task_sandbox_work WHERE manifest->>'protocol'='3' AND kind <> 'done')
        THEN RAISE EXCEPTION 'Code jobs and records must be retired before downgrade'; END IF;
    END $$""")
    op.drop_table('task_code_policies')
    op.execute('DROP FUNCTION public.hg_code_policy_change()')
    op.drop_table('task_code_scripts')
    op.execute('ALTER POLICY task_dispatch ON task_jobs USING (true) WITH CHECK (true)')
    op.execute("""ALTER POLICY sandbox_work_dispatch ON task_sandbox_work
                  USING (kind <> 'done' AND due_at <= now())""")
    op.drop_constraint('ck_task_job_class', 'task_jobs', type_='check')
    op.drop_column('task_jobs', 'execution_class')
