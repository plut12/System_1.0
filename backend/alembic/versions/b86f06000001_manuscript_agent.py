"""建立文稿 Agent 的运行、检查点和产物表，支持恢复执行和查询个人历史。"""
from alembic import op

revision = "b86f06000001"
down_revision = "a75e05000002"
branch_labels = None
depends_on = None


# 增加持久 Agent 运行、调度、阶段、事件和产物表；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.execute('ALTER TABLE files ADD CONSTRAINT uq_file_owner UNIQUE (org_id,owner_id,id)')
    op.execute("\nCREATE TABLE agent_runs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tagent_key TEXT DEFAULT 'manuscript' NOT NULL, \n\tagent_version INTEGER DEFAULT '1' NOT NULL, \n\tclient_request_id UUID NOT NULL, \n\trequest_digest TEXT NOT NULL, \n\tmodel_config_id UUID NOT NULL, \n\tmodel_snapshot JSONB NOT NULL, \n\tbrief JSONB NOT NULL, \n\ttitle TEXT NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tstage TEXT DEFAULT 'queued' NOT NULL, \n\toutline JSONB, \n\tdraft JSONB, \n\tdocument JSONB, \n\treview JSONB, \n\tcancel_requested BOOLEAN DEFAULT 'false' NOT NULL, \n\tevent_sequence INTEGER DEFAULT '0' NOT NULL, \n\tlast_error_code TEXT, \n\tstarted_at TIMESTAMP WITH TIME ZONE, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tCONSTRAINT uq_agent_run_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT uq_agent_run_request UNIQUE (org_id, owner_id, client_request_id), \n\tFOREIGN KEY(org_id, model_config_id) REFERENCES model_configs (org_id, id), \n\tCONSTRAINT ck_agent_run_status CHECK (status in ('queued','running','completed','failed','cancelled')), \n\tCONSTRAINT ck_agent_run_numbers CHECK (agent_version >= 1 and event_sequence >= 0)\n)\n\n")
    op.execute('CREATE INDEX ix_agent_runs_model ON agent_runs (org_id, model_config_id)')
    op.execute('CREATE INDEX ix_agent_runs_owner_created ON agent_runs (org_id, owner_id, created_at)')
    op.execute("CREATE UNIQUE INDEX uq_agent_run_active ON agent_runs (org_id, owner_id) WHERE status in ('queued','running')")
    op.execute('ALTER TABLE agent_runs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agent_runs FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY agent_owner ON agent_runs USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON agent_runs TO haigong_app')
    op.execute("\nCREATE TABLE agent_jobs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tavailable_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\tlease_token UUID, \n\tlast_error_code TEXT, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES agent_runs (org_id, owner_id, id), \n\tCONSTRAINT uq_agent_job_run UNIQUE (org_id, run_id), \n\tCONSTRAINT ck_agent_job_status CHECK (status in ('queued','running','succeeded','failed','cancelled')), \n\tCONSTRAINT ck_agent_job_attempts CHECK (attempts >= 0)\n)\n\n")
    op.execute("CREATE INDEX ix_agent_jobs_lease ON agent_jobs (lease_until) WHERE status = 'running'")
    op.execute('CREATE INDEX ix_agent_jobs_owner ON agent_jobs (org_id, owner_id, run_id)')
    op.execute("CREATE INDEX ix_agent_jobs_pending ON agent_jobs (available_at) WHERE status = 'queued'")
    op.execute('ALTER TABLE agent_jobs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agent_jobs FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY agent_owner ON agent_jobs USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON agent_jobs TO haigong_app')
    op.execute("\nCREATE TABLE agent_steps (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tname TEXT NOT NULL, \n\tposition INTEGER NOT NULL, \n\tstatus TEXT DEFAULT 'pending' NOT NULL, \n\tdetails JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tstarted_at TIMESTAMP WITH TIME ZONE, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES agent_runs (org_id, owner_id, id), \n\tCONSTRAINT uq_agent_step UNIQUE (org_id, run_id, name), \n\tCONSTRAINT ck_agent_step_status CHECK (status in ('pending','running','completed','failed','cancelled'))\n)\n\n")
    op.execute('CREATE INDEX ix_agent_steps_owner ON agent_steps (org_id, owner_id, run_id)')
    op.execute('ALTER TABLE agent_steps ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agent_steps FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY agent_owner ON agent_steps USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON agent_steps TO haigong_app')
    op.execute('\nCREATE TABLE agent_events (\n\trun_id UUID NOT NULL, \n\tsequence INTEGER NOT NULL, \n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\ttype TEXT NOT NULL, \n\tdata JSONB NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (run_id, sequence), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES agent_runs (org_id, owner_id, id)\n)\n\n')
    op.execute('CREATE INDEX ix_agent_events_owner ON agent_events (org_id, owner_id, run_id)')
    op.execute('ALTER TABLE agent_events ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agent_events FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY agent_owner ON agent_events USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON agent_events TO haigong_app')
    op.execute("\nCREATE TABLE agent_artifacts (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tfile_id UUID NOT NULL, \n\tformat TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES agent_runs (org_id, owner_id, id), \n\tCONSTRAINT uq_agent_artifact_format UNIQUE (org_id, run_id, format), \n\tFOREIGN KEY(org_id, owner_id, file_id) REFERENCES files (org_id, owner_id, id), \n\tCONSTRAINT ck_agent_artifact_format CHECK (format in ('docx','pdf'))\n)\n\n")
    op.execute('CREATE INDEX ix_agent_artifacts_file ON agent_artifacts (org_id, owner_id, file_id)')
    op.execute('CREATE INDEX ix_agent_artifacts_run ON agent_artifacts (org_id, owner_id, run_id)')
    op.execute('ALTER TABLE agent_artifacts ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agent_artifacts FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY agent_owner ON agent_artifacts USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON agent_artifacts TO haigong_app')
    op.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='haigong_agent_dispatcher') THEN CREATE ROLE haigong_agent_dispatcher LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS; END IF; END $$")
    op.execute('GRANT USAGE ON SCHEMA public TO haigong_agent_dispatcher')
    op.execute('GRANT SELECT ON agent_jobs TO haigong_agent_dispatcher')
    op.execute('GRANT UPDATE (status,attempts,available_at,lease_until,lease_token,last_error_code) ON agent_jobs TO haigong_agent_dispatcher')
    op.execute('CREATE POLICY agent_dispatch ON agent_jobs TO haigong_agent_dispatcher USING (true) WITH CHECK (true)')
    op.execute("INSERT INTO permissions(code,name,module) VALUES ('agents:use','使用自己的智能体任务','智能体') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'agents:use' FROM roles WHERE is_builtin AND code IN ('admin','member') ON CONFLICT DO NOTHING")
    op.execute('UPDATE memberships SET authz_version=authz_version+1')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.execute("DELETE FROM role_permissions WHERE permission_code='agents:use'")
    op.execute("DELETE FROM permissions WHERE code='agents:use'")
    op.drop_table('agent_artifacts')
    op.drop_table('agent_events')
    op.drop_table('agent_steps')
    op.drop_table('agent_jobs')
    op.drop_table('agent_runs')
    op.drop_constraint('uq_file_owner','files',type_='unique')
