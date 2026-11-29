"""持久自规划任务、成员隔离与受限 Worker 调度权限。"""
from alembic import op

revision = 'd54b21000001'
down_revision = 'c43a20000001'
branch_labels = None
depends_on = None


# 建立四张任务表；应用只访问自己的运行，调度账号只能领取和续租 job。
def upgrade():
    op.execute("\nCREATE TABLE task_runs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tmodel_config_id UUID NOT NULL, \n\tclient_request_id UUID NOT NULL, \n\trequest_digest TEXT NOT NULL, \n\tmodel_snapshot JSONB NOT NULL, \n\trequest JSONB NOT NULL, \n\tstate JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tstage TEXT DEFAULT 'planning' NOT NULL, \n\trevision INTEGER DEFAULT '0' NOT NULL, \n\trounds INTEGER DEFAULT '0' NOT NULL, \n\tevent_sequence INTEGER DEFAULT '0' NOT NULL, \n\tlast_error_code TEXT, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, owner_id, conversation_id) REFERENCES conversations (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, model_config_id) REFERENCES model_configs (org_id, id), \n\tCONSTRAINT uq_task_run_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT uq_task_run_request UNIQUE (org_id, owner_id, client_request_id), \n\tCONSTRAINT ck_task_run_status CHECK (status in ('queued','running','waiting_input','waiting_plan','waiting_tool','completed','failed','cancelled')), \n\tCONSTRAINT ck_task_run_numbers CHECK (revision >= 0 and rounds >= 0 and event_sequence >= 0)\n)\n\n")
    op.execute('CREATE INDEX ix_task_runs_conversation ON task_runs (org_id, owner_id, conversation_id, created_at)')
    op.execute('CREATE INDEX ix_task_runs_model ON task_runs (org_id, model_config_id)')
    op.execute("CREATE UNIQUE INDEX uq_task_run_active ON task_runs (org_id, owner_id, conversation_id) WHERE status in ('queued','running','waiting_input','waiting_plan','waiting_tool')")
    op.execute('ALTER TABLE task_runs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE task_runs FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY task_owner ON task_runs TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON task_runs TO haigong_app')
    op.execute("\nCREATE TABLE task_jobs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tavailable_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\tlease_token UUID, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES task_runs (org_id, owner_id, id), \n\tCONSTRAINT uq_task_job_run UNIQUE (org_id, run_id), \n\tCONSTRAINT ck_task_job_status CHECK (status in ('queued','running','waiting','succeeded','failed','cancelled')), \n\tCONSTRAINT ck_task_job_attempts CHECK (attempts >= 0)\n)\n\n")
    op.execute("CREATE INDEX ix_task_jobs_lease ON task_jobs (lease_until) WHERE status='running'")
    op.execute('CREATE INDEX ix_task_jobs_owner ON task_jobs (org_id, owner_id, run_id)')
    op.execute("CREATE INDEX ix_task_jobs_pending ON task_jobs (available_at) WHERE status='queued'")
    op.execute('ALTER TABLE task_jobs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE task_jobs FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY task_owner ON task_jobs TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON task_jobs TO haigong_app')
    op.execute("\nCREATE TABLE task_actions (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tposition INTEGER NOT NULL, \n\tkind TEXT NOT NULL, \n\tname TEXT NOT NULL, \n\targuments JSONB NOT NULL, \n\tstatus TEXT DEFAULT 'pending' NOT NULL, \n\tresult JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES task_runs (org_id, owner_id, id), \n\tCONSTRAINT uq_task_action_position UNIQUE (org_id, run_id, position), \n\tCONSTRAINT ck_task_action_status CHECK (status in ('pending','running','completed','failed','denied'))\n)\n\n")
    op.execute('CREATE INDEX ix_task_actions_owner ON task_actions (org_id, owner_id, run_id)')
    op.execute('ALTER TABLE task_actions ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE task_actions FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY task_owner ON task_actions TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON task_actions TO haigong_app')
    op.execute('\nCREATE TABLE task_events (\n\trun_id UUID NOT NULL, \n\tsequence INTEGER NOT NULL, \n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\ttype TEXT NOT NULL, \n\tdata JSONB NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (run_id, sequence), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES task_runs (org_id, owner_id, id)\n)\n\n')
    op.execute('CREATE INDEX ix_task_events_owner ON task_events (org_id, owner_id, run_id)')
    op.execute('ALTER TABLE task_events ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE task_events FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY task_owner ON task_events TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON task_events TO haigong_app')
    op.execute('GRANT SELECT ON task_jobs TO haigong_agent_dispatcher')
    op.execute('GRANT UPDATE (status,attempts,available_at,lease_until,lease_token) ON task_jobs TO haigong_agent_dispatcher')
    op.execute('CREATE POLICY task_dispatch ON task_jobs TO haigong_agent_dispatcher USING (true) WITH CHECK (true)')


# 仅回退本次新增运行存储，不修改已有问答或文稿数据。
def downgrade():
    for name in ('task_events', 'task_actions', 'task_jobs', 'task_runs'):
        op.execute(f'DROP TABLE {name}')
