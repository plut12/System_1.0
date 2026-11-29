"""建立会话摘要、个人记忆和后台任务的存储结构，并为模型配置补充上下文容量。"""
from alembic import op

revision = 'a75e05000001'
down_revision = 'f64d04000001'
branch_labels = None
depends_on = None


# 增加个人记忆、摘要、任务和成员隔离规则；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.execute('ALTER TABLE model_configs ADD COLUMN context_window_tokens INTEGER NOT NULL DEFAULT 32768')
    op.execute('ALTER TABLE model_configs ADD CONSTRAINT ck_model_context_window CHECK (context_window_tokens >= 1024 AND context_window_tokens <= 1048576)')
    op.execute('ALTER TABLE conversations ADD CONSTRAINT uq_conversation_owner UNIQUE (org_id, owner_id, id)')
    op.execute('ALTER TABLE messages ADD CONSTRAINT uq_message_conversation UNIQUE (org_id, conversation_id, id)')
    op.execute('ALTER TABLE organizations ADD COLUMN memory_summary_model_id UUID, ADD COLUMN memory_embedding_model_id UUID, ADD COLUMN memory_allow_shared BOOLEAN NOT NULL DEFAULT false')
    op.execute('ALTER TABLE organizations ADD CONSTRAINT fk_org_memory_summary FOREIGN KEY (id,memory_summary_model_id) REFERENCES model_configs(org_id,id), ADD CONSTRAINT fk_org_memory_embedding FOREIGN KEY (id,memory_embedding_model_id) REFERENCES model_configs(org_id,id)')
    op.execute('CREATE INDEX ix_org_memory_summary ON organizations(memory_summary_model_id)')
    op.execute('CREATE INDEX ix_org_memory_embedding ON organizations(memory_embedding_model_id)')
    op.execute("\nCREATE TABLE memory_preferences (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tread_enabled BOOLEAN DEFAULT 'false' NOT NULL, \n\tcollect_enabled BOOLEAN DEFAULT 'false' NOT NULL, \n\tmemory_epoch BIGINT DEFAULT '0' NOT NULL, \n\trevision BIGINT DEFAULT '0' NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (org_id, owner_id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tCONSTRAINT ck_memory_preferences_version CHECK (memory_epoch >= 0 and revision >= 0)\n)\n\n")
    op.execute('ALTER TABLE memory_preferences ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE memory_preferences FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY memory_owner ON memory_preferences USING (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON memory_preferences TO haigong_app')
    op.execute("\nCREATE TABLE conversation_memory_states (\n\torg_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tsummary_text TEXT DEFAULT '' NOT NULL, \n\tcovered_until_message_id UUID, \n\tcovered_until_created_at TIMESTAMP WITH TIME ZONE, \n\tsource_digest TEXT, \n\tversion BIGINT DEFAULT '0' NOT NULL, \n\tepoch BIGINT DEFAULT '0' NOT NULL, \n\treset_at TIMESTAMP WITH TIME ZONE, \n\tlong_term_enabled BOOLEAN DEFAULT 'true' NOT NULL, \n\tstatus TEXT DEFAULT 'empty' NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (org_id, conversation_id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, owner_id, conversation_id) REFERENCES conversations (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, conversation_id, covered_until_message_id) REFERENCES messages (org_id, conversation_id, id), \n\tCONSTRAINT ck_summary_status CHECK (status in ('empty','ready','pending','stale','failed')), \n\tCONSTRAINT ck_summary_version CHECK (version >= 0 and epoch >= 0)\n)\n\n")
    op.execute('CREATE INDEX ix_summary_message ON conversation_memory_states (org_id, conversation_id, covered_until_message_id)')
    op.execute('CREATE INDEX ix_summary_owner ON conversation_memory_states (org_id, owner_id)')
    op.execute('ALTER TABLE conversation_memory_states ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE conversation_memory_states FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY memory_owner ON conversation_memory_states USING (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON conversation_memory_states TO haigong_app')
    op.execute("\nCREATE TABLE memory_items (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tcategory TEXT NOT NULL, \n\tcontent TEXT NOT NULL, \n\tmemory_key TEXT, \n\tentity_key TEXT, \n\tstatus TEXT DEFAULT 'active' NOT NULL, \n\tcontent_version BIGINT DEFAULT '1' NOT NULL, \n\tmemory_epoch BIGINT DEFAULT '0' NOT NULL, \n\tsource_kind TEXT DEFAULT 'manual' NOT NULL, \n\tfingerprint TEXT NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tCONSTRAINT uq_memory_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT ck_memory_category CHECK (category in ('preference','fact','constraint','decision')), \n\tCONSTRAINT ck_memory_status CHECK (status in ('pending','active','superseded','forgotten')), \n\tCONSTRAINT ck_memory_source_kind CHECK (source_kind in ('manual','message','extracted')), \n\tCONSTRAINT ck_memory_item_version CHECK (content_version >= 1 and memory_epoch >= 0), \n\tCONSTRAINT ck_memory_content_size CHECK (length(content) <= 2000)\n)\n\n")
    op.execute('CREATE INDEX ix_memory_owner_status ON memory_items (org_id, owner_id, status, updated_at)')
    op.execute("CREATE UNIQUE INDEX uq_memory_active_key ON memory_items (org_id, owner_id, memory_key) WHERE status = 'active' and memory_key is not null")
    op.execute("CREATE UNIQUE INDEX uq_memory_fingerprint ON memory_items (org_id, owner_id, memory_epoch, fingerprint) WHERE status in ('active','pending')")
    op.execute('ALTER TABLE memory_items ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE memory_items FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY memory_owner ON memory_items USING (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON memory_items TO haigong_app')
    op.execute('\nCREATE TABLE memory_sources (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tmemory_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tmessage_id UUID NOT NULL, \n\tsource_digest TEXT NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, memory_id) REFERENCES memory_items (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, owner_id, conversation_id) REFERENCES conversations (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, conversation_id, message_id) REFERENCES messages (org_id, conversation_id, id), \n\tCONSTRAINT uq_memory_source UNIQUE (org_id, memory_id, message_id)\n)\n\n')
    op.execute('CREATE INDEX ix_memory_source_conversation ON memory_sources (org_id, owner_id, conversation_id)')
    op.execute('CREATE INDEX ix_memory_source_message ON memory_sources (org_id, conversation_id, message_id)')
    op.execute('CREATE INDEX ix_memory_source_owner ON memory_sources (org_id, owner_id, memory_id)')
    op.execute('ALTER TABLE memory_sources ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE memory_sources FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY memory_owner ON memory_sources USING (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON memory_sources TO haigong_app')
    op.execute("\nCREATE TABLE memory_jobs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tkind TEXT NOT NULL, \n\ttarget_id UUID NOT NULL, \n\ttarget_version BIGINT DEFAULT '0' NOT NULL, \n\tmemory_epoch BIGINT DEFAULT '0' NOT NULL, \n\tidempotency_key TEXT NOT NULL, \n\tpayload JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tavailable_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\tlease_token UUID, \n\tlast_error_code TEXT, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tCONSTRAINT uq_memory_job_key UNIQUE (org_id, idempotency_key), \n\tCONSTRAINT ck_memory_job_kind CHECK (kind in ('summarize','extract','index','delete')), \n\tCONSTRAINT ck_memory_job_status CHECK (status in ('queued','running','succeeded','failed','cancelled')), \n\tCONSTRAINT ck_memory_job_numbers CHECK (attempts >= 0 and target_version >= 0 and memory_epoch >= 0)\n)\n\n")
    op.execute("CREATE INDEX ix_memory_job_lease ON memory_jobs (lease_until) WHERE status = 'running'")
    op.execute('CREATE INDEX ix_memory_job_owner ON memory_jobs (org_id, owner_id, target_id)')
    op.execute("CREATE INDEX ix_memory_job_pending ON memory_jobs (available_at) WHERE status = 'queued'")
    op.execute('ALTER TABLE memory_jobs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE memory_jobs FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY memory_owner ON memory_jobs USING (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id = nullif(current_setting('app.org_id',true),'')::uuid AND owner_id = nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON memory_jobs TO haigong_app')
    op.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='haigong_memory_dispatcher') THEN CREATE ROLE haigong_memory_dispatcher LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS; END IF; END $$")
    op.execute('GRANT USAGE ON SCHEMA public TO haigong_memory_dispatcher')
    op.execute('GRANT SELECT ON memory_jobs TO haigong_memory_dispatcher')
    op.execute('GRANT UPDATE (status,attempts,lease_until,lease_token,available_at,last_error_code) ON memory_jobs TO haigong_memory_dispatcher')
    op.execute('CREATE POLICY memory_dispatch ON memory_jobs TO haigong_memory_dispatcher USING (true) WITH CHECK (true)')
    op.execute("INSERT INTO permissions(code,name,module) VALUES ('memory:use','使用自己的长期记忆','记忆'),('memory:manage_self','管理自己的记忆','记忆') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT r.org_id,r.id,p.code FROM roles r CROSS JOIN permissions p WHERE r.is_builtin AND r.code IN ('admin','member') AND p.code IN ('memory:use','memory:manage_self') ON CONFLICT DO NOTHING")
    op.execute('UPDATE memberships SET authz_version=authz_version+1')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.execute("DELETE FROM role_permissions WHERE permission_code IN ('memory:use','memory:manage_self')")
    op.execute("DELETE FROM permissions WHERE code IN ('memory:use','memory:manage_self')")
    for table in ('memory_sources','memory_items','memory_jobs','conversation_memory_states','memory_preferences'):
        op.drop_table(table)
    op.drop_index('ix_org_memory_summary',table_name='organizations')
    op.drop_index('ix_org_memory_embedding',table_name='organizations')
    op.drop_constraint('fk_org_memory_summary','organizations',type_='foreignkey')
    op.drop_constraint('fk_org_memory_embedding','organizations',type_='foreignkey')
    for column in ('memory_summary_model_id','memory_embedding_model_id','memory_allow_shared'):
        op.drop_column('organizations',column)
    op.drop_constraint('uq_message_conversation','messages',type_='unique')
    op.drop_constraint('uq_conversation_owner','conversations',type_='unique')
    op.drop_constraint('ck_model_context_window','model_configs',type_='check')
    op.drop_column('model_configs','context_window_tokens')
