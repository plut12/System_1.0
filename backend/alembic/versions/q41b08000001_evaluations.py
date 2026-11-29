"""建立私有评测数据集、试次与专用任务队列，支持异步执行和保存评测证据。"""
from alembic import op

revision = 'q41b08000001'
down_revision = 'p30a30000001'
branch_labels = None
depends_on = None

DDL = ['\nCREATE TABLE eval_datasets (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tseries_id UUID NOT NULL, \n\tversion INTEGER NOT NULL, \n\tname TEXT NOT NULL, \n\tdescription TEXT NOT NULL, \n\tmanifest_hash TEXT NOT NULL, \n\tcases JSONB NOT NULL, \n\tgrader_version TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tUNIQUE (org_id, owner_id, id), \n\tUNIQUE (org_id, owner_id, series_id, version), \n\tCHECK (version > 0)\n)\n\n', 'CREATE INDEX ix_eval_dataset_owner ON eval_datasets (org_id, owner_id, created_at)', "\nCREATE TABLE eval_runs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tclient_request_id UUID NOT NULL, \n\trequest_digest TEXT NOT NULL, \n\tdataset_id UUID NOT NULL, \n\tbaseline_id UUID, \n\tagent_id UUID NOT NULL, \n\tmodel_id UUID NOT NULL, \n\texecution_epoch INTEGER NOT NULL, \n\ttitle TEXT NOT NULL, \n\tsnapshot JSONB NOT NULL, \n\tconfig JSONB NOT NULL, \n\tstatus TEXT NOT NULL, \n\tverdict TEXT NOT NULL, \n\tmetrics JSONB NOT NULL, \n\tis_baseline BOOLEAN NOT NULL, \n\tstarted_at TIMESTAMP WITH TIME ZONE, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tUNIQUE (org_id, owner_id, id), \n\tUNIQUE (org_id, owner_id, client_request_id), \n\tFOREIGN KEY(org_id, owner_id, dataset_id) REFERENCES eval_datasets (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, baseline_id) REFERENCES eval_runs (org_id, owner_id, id), \n\tCHECK (status IN ('queued','running','completed','failed','cancelled')), \n\tCHECK (verdict IN ('pending','pending_review','pass','fail','incomplete'))\n)\n\n", 'CREATE INDEX ix_eval_runs_owner ON eval_runs (org_id, owner_id, created_at)', 'CREATE UNIQUE INDEX uq_eval_baseline ON eval_runs (org_id, owner_id, dataset_id) WHERE is_baseline', "\nCREATE TABLE eval_trials (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\tcase_id TEXT NOT NULL, \n\ttrial_index INTEGER NOT NULL, \n\tstatus TEXT NOT NULL, \n\toutcome TEXT, \n\toutput TEXT NOT NULL, \n\tartifacts JSONB NOT NULL, \n\tgrades JSONB NOT NULL, \n\tusage JSONB NOT NULL, \n\terror_code TEXT, \n\tevent_sequence INTEGER NOT NULL, \n\treview_revision INTEGER NOT NULL, \n\tstarted_at TIMESTAMP WITH TIME ZONE, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES eval_runs (org_id, owner_id, id), \n\tUNIQUE (org_id, owner_id, id), \n\tUNIQUE (run_id, case_id, trial_index), \n\tCHECK (status IN ('queued','running','completed','failed','cancelled'))\n)\n\n", 'CREATE INDEX ix_eval_trials_run ON eval_trials (org_id, owner_id, run_id)', "\nCREATE TABLE eval_jobs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\ttrial_id UUID NOT NULL, \n\tstatus TEXT NOT NULL, \n\tattempts INTEGER NOT NULL, \n\tavailable_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\tlease_token UUID, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES eval_runs (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, trial_id) REFERENCES eval_trials (org_id, owner_id, id), \n\tUNIQUE (trial_id), \n\tCHECK (status IN ('queued','running','succeeded','failed','cancelled'))\n)\n\n", "CREATE INDEX ix_eval_jobs_lease ON eval_jobs (lease_until) WHERE status='running'", "CREATE INDEX ix_eval_jobs_pending ON eval_jobs (available_at) WHERE status='queued'", '\nCREATE TABLE eval_events (\n\ttrial_id UUID NOT NULL, \n\tsequence INTEGER NOT NULL, \n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\ttype TEXT NOT NULL, \n\tdata JSONB NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (trial_id, sequence), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES eval_runs (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, trial_id) REFERENCES eval_trials (org_id, owner_id, id)\n)\n\n', '\nCREATE TABLE eval_reviews (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\trun_id UUID NOT NULL, \n\ttrial_id UUID NOT NULL, \n\trevision INTEGER NOT NULL, \n\tdecision TEXT NOT NULL, \n\tscores JSONB NOT NULL, \n\tcomment TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, run_id) REFERENCES eval_runs (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, trial_id) REFERENCES eval_trials (org_id, owner_id, id), \n\tUNIQUE (trial_id, revision)\n)\n\n']

# 建立评测数据集、执行与评审数据结构，配置行级访问策略。
def upgrade():
    for statement in DDL:
        op.execute(statement)
    op.execute("ALTER TABLE eval_datasets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eval_datasets FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eval_owner ON eval_datasets TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute("GRANT SELECT,INSERT ON eval_datasets TO haigong_app")
    op.execute("ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eval_runs FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eval_owner ON eval_runs TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute("GRANT SELECT,INSERT,UPDATE ON eval_runs TO haigong_app")
    op.execute("ALTER TABLE eval_trials ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eval_trials FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eval_owner ON eval_trials TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute("GRANT SELECT,INSERT,UPDATE ON eval_trials TO haigong_app")
    op.execute("ALTER TABLE eval_jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eval_jobs FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eval_owner ON eval_jobs TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute("GRANT SELECT,INSERT,UPDATE ON eval_jobs TO haigong_app")
    op.execute("ALTER TABLE eval_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eval_events FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eval_owner ON eval_events TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute("GRANT SELECT,INSERT ON eval_events TO haigong_app")
    op.execute("ALTER TABLE eval_reviews ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE eval_reviews FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY eval_owner ON eval_reviews TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute("GRANT SELECT,INSERT ON eval_reviews TO haigong_app")
    op.execute("GRANT SELECT ON eval_jobs TO haigong_agent_dispatcher")
    op.execute("GRANT UPDATE(status,attempts,available_at,lease_until,lease_token) ON eval_jobs TO haigong_agent_dispatcher")
    op.execute("CREATE POLICY eval_dispatch ON eval_jobs TO haigong_agent_dispatcher USING (true) WITH CHECK (true)")
    op.execute("INSERT INTO permissions(code,name,module) VALUES('evaluations:read','查看自己的专家评测与证据','专家评测') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'evaluations:read' FROM roles WHERE code='admin' AND is_builtin ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO permissions(code,name,module) VALUES('evaluations:run','执行和取消自己的专家评测','专家评测') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'evaluations:run' FROM roles WHERE code='admin' AND is_builtin ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO permissions(code,name,module) VALUES('evaluations:manage_datasets','发布自己的评测题库版本','专家评测') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'evaluations:manage_datasets' FROM roles WHERE code='admin' AND is_builtin ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO permissions(code,name,module) VALUES('evaluations:review','复核自己的评测试次','专家评测') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'evaluations:review' FROM roles WHERE code='admin' AND is_builtin ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO permissions(code,name,module) VALUES('evaluations:manage_baselines','批准自己的评测基线','专家评测') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'evaluations:manage_baselines' FROM roles WHERE code='admin' AND is_builtin ON CONFLICT DO NOTHING")
    op.execute("UPDATE memberships SET authz_version=authz_version+1")

# 按依赖顺序删除评审、事件、运行及数据集相关表。
def downgrade():
    op.execute("DROP TABLE eval_reviews")
    op.execute("DROP TABLE eval_events")
    op.execute("DROP TABLE eval_jobs")
    op.execute("DROP TABLE eval_trials")
    op.execute("DROP TABLE eval_runs")
    op.execute("DROP TABLE eval_datasets")
    op.execute("DELETE FROM role_permissions WHERE permission_code LIKE 'evaluations:%'")
    op.execute("DELETE FROM permissions WHERE code LIKE 'evaluations:%'")
    op.execute("UPDATE memberships SET authz_version=authz_version+1")
