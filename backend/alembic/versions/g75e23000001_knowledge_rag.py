"""知识库、版本化分块、持久入库任务与成员授权。"""
from alembic import op

revision = "g75e23000001"
down_revision = "d54b21000001"
branch_labels = None
depends_on = None


# 创建知识库、文档、分块及入库作业表，并为会话保存选中的知识库。
def upgrade():
    op.execute("\nCREATE TABLE knowledge_bases (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tname TEXT NOT NULL, \n\tdescription TEXT DEFAULT '' NOT NULL, \n\tvisibility TEXT DEFAULT 'private' NOT NULL, \n\tembedding_model_id UUID, \n\trerank_model_id UUID, \n\tchunk_size INTEGER DEFAULT '900' NOT NULL, \n\tchunk_overlap INTEGER DEFAULT '120' NOT NULL, \n\trevision INTEGER DEFAULT '1' NOT NULL, \n\tdeleted_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, embedding_model_id) REFERENCES model_configs (org_id, id), \n\tFOREIGN KEY(org_id, rerank_model_id) REFERENCES model_configs (org_id, id), \n\tCONSTRAINT uq_kb_org UNIQUE (org_id, id), \n\tCONSTRAINT uq_kb_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT ck_kb_visibility CHECK (visibility in ('private','organization')), \n\tCONSTRAINT ck_kb_chunking CHECK (chunk_size between 256 and 3000 and chunk_overlap >= 0 and chunk_overlap < chunk_size / 2)\n)\n\n")
    op.execute('CREATE INDEX ix_kb_embedding ON knowledge_bases (org_id, embedding_model_id)')
    op.execute('CREATE INDEX ix_kb_owner ON knowledge_bases (org_id, owner_id, created_at)')
    op.execute('CREATE INDEX ix_kb_rerank ON knowledge_bases (org_id, rerank_model_id)')
    op.execute("\nCREATE TABLE knowledge_documents (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tknowledge_base_id UUID NOT NULL, \n\tfile_id UUID NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tstage TEXT DEFAULT 'queued' NOT NULL, \n\tversion INTEGER DEFAULT '1' NOT NULL, \n\tactive_version INTEGER DEFAULT '0' NOT NULL, \n\tembedding_snapshot JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tpending_snapshot JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tpage_count INTEGER DEFAULT '0' NOT NULL, \n\tchunk_count INTEGER DEFAULT '0' NOT NULL, \n\terror_code TEXT, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, knowledge_base_id) REFERENCES knowledge_bases (org_id, owner_id, id), \n\tFOREIGN KEY(org_id, file_id) REFERENCES files (org_id, id), \n\tCONSTRAINT uq_knowledge_document_file UNIQUE (org_id, knowledge_base_id, file_id), \n\tCONSTRAINT uq_knowledge_document_owner UNIQUE (org_id, owner_id, id), \n\tCONSTRAINT uq_knowledge_document_kb UNIQUE (org_id, knowledge_base_id, id), \n\tCONSTRAINT ck_knowledge_document_status CHECK (status in ('queued','running','ready','failed','deleted')), \n\tCONSTRAINT ck_knowledge_document_version CHECK (version >= 1 and active_version >= 0 and active_version <= version)\n)\n\n")
    op.execute('CREATE INDEX ix_knowledge_documents_file ON knowledge_documents (org_id, file_id)')
    op.execute('CREATE INDEX ix_knowledge_documents_kb ON knowledge_documents (org_id, knowledge_base_id, created_at)')
    op.execute("\nCREATE TABLE knowledge_chunks (\n\torg_id UUID NOT NULL, \n\tknowledge_base_id UUID NOT NULL, \n\tdocument_id UUID NOT NULL, \n\tdocument_version INTEGER NOT NULL, \n\tposition INTEGER NOT NULL, \n\tcontent TEXT NOT NULL, \n\tchapter_path TEXT DEFAULT '' NOT NULL, \n\tpage INTEGER, \n\tlocator TEXT DEFAULT '' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, knowledge_base_id, document_id) REFERENCES knowledge_documents (org_id, knowledge_base_id, id), \n\tCONSTRAINT uq_knowledge_chunk_position UNIQUE (org_id, document_id, document_version, position)\n)\n\n")
    op.execute('CREATE INDEX ix_knowledge_chunks_scope ON knowledge_chunks (org_id, knowledge_base_id, document_id, document_version)')
    op.execute("\nCREATE TABLE knowledge_jobs (\n\torg_id UUID NOT NULL, \n\towner_id UUID NOT NULL, \n\tdocument_id UUID NOT NULL, \n\tdocument_version INTEGER NOT NULL, \n\trequest_id UUID NOT NULL, \n\trequest_digest TEXT NOT NULL, \n\tkind TEXT DEFAULT 'index' NOT NULL, \n\toptions JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tstatus TEXT DEFAULT 'queued' NOT NULL, \n\tstage TEXT DEFAULT 'queued' NOT NULL, \n\tcompleted INTEGER DEFAULT '0' NOT NULL, \n\ttotal INTEGER DEFAULT '0' NOT NULL, \n\tattempts INTEGER DEFAULT '0' NOT NULL, \n\tavailable_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tlease_until TIMESTAMP WITH TIME ZONE, \n\tlease_token UUID, \n\terror_code TEXT, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, owner_id, document_id) REFERENCES knowledge_documents (org_id, owner_id, id), \n\tCONSTRAINT uq_knowledge_job_request UNIQUE (org_id, owner_id, request_id, document_id), \n\tCONSTRAINT ck_knowledge_job_status CHECK (status in ('queued','running','succeeded','failed','cancelled')), \n\tCONSTRAINT ck_knowledge_job_kind CHECK (kind in ('index','purge'))\n)\n\n")
    op.execute('CREATE INDEX ix_knowledge_jobs_document ON knowledge_jobs (org_id, owner_id, document_id)')
    op.execute("CREATE INDEX ix_knowledge_jobs_lease ON knowledge_jobs (lease_until) WHERE status='running'")
    op.execute("CREATE INDEX ix_knowledge_jobs_pending ON knowledge_jobs (available_at) WHERE status='queued'")
    op.execute("CREATE UNIQUE INDEX uq_knowledge_job_active ON knowledge_jobs (org_id, document_id) WHERE status in ('queued','running') and kind='index'")
    op.execute('ALTER TABLE knowledge_bases ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE knowledge_bases FORCE ROW LEVEL SECURITY')
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON knowledge_bases TO haigong_app')
    op.execute("CREATE POLICY knowledge_scope ON knowledge_bases TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND (owner_id=nullif(current_setting('app.member_id',true),'')::uuid OR visibility='organization')) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('ALTER TABLE knowledge_documents ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE knowledge_documents FORCE ROW LEVEL SECURITY')
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON knowledge_documents TO haigong_app')
    op.execute("CREATE POLICY knowledge_scope ON knowledge_documents TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM knowledge_bases kb WHERE kb.org_id=knowledge_documents.org_id AND kb.id=knowledge_documents.knowledge_base_id AND (kb.owner_id=nullif(current_setting('app.member_id',true),'')::uuid OR kb.visibility='organization'))) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM knowledge_bases kb WHERE kb.org_id=knowledge_documents.org_id AND kb.id=knowledge_documents.knowledge_base_id AND kb.owner_id=nullif(current_setting('app.member_id',true),'')::uuid))")
    op.execute('ALTER TABLE knowledge_chunks ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE knowledge_chunks FORCE ROW LEVEL SECURITY')
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON knowledge_chunks TO haigong_app')
    op.execute("CREATE POLICY knowledge_scope ON knowledge_chunks TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM knowledge_bases kb WHERE kb.org_id=knowledge_chunks.org_id AND kb.id=knowledge_chunks.knowledge_base_id AND (kb.owner_id=nullif(current_setting('app.member_id',true),'')::uuid OR kb.visibility='organization'))) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM knowledge_bases kb WHERE kb.org_id=knowledge_chunks.org_id AND kb.id=knowledge_chunks.knowledge_base_id AND kb.owner_id=nullif(current_setting('app.member_id',true),'')::uuid))")
    op.execute('ALTER TABLE knowledge_jobs ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE knowledge_jobs FORCE ROW LEVEL SECURITY')
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON knowledge_jobs TO haigong_app')
    op.execute("CREATE POLICY knowledge_scope ON knowledge_jobs TO haigong_app USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid)")
    op.execute('GRANT SELECT ON knowledge_jobs TO haigong_agent_dispatcher')
    op.execute('GRANT UPDATE (status,attempts,available_at,lease_until,lease_token) ON knowledge_jobs TO haigong_agent_dispatcher')
    op.execute('CREATE POLICY knowledge_dispatch ON knowledge_jobs TO haigong_agent_dispatcher USING (true) WITH CHECK (true)')
    op.execute("ALTER TABLE conversations ADD COLUMN knowledge_base_ids JSONB NOT NULL DEFAULT '[]'::jsonb")
    op.execute("INSERT INTO permissions (code,name,module) VALUES ('rag:read','使用授权知识库','知识库'),('rag:write','管理自己的知识库','知识库') ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO role_permissions (org_id,role_id,permission_code) SELECT r.org_id,r.id,p.code FROM roles r CROSS JOIN permissions p WHERE r.is_builtin AND r.code IN ('admin','member') AND p.code IN ('rag:read','rag:write') ON CONFLICT DO NOTHING")
    op.execute('UPDATE memberships SET authz_version=authz_version+1')


# 先解除会话对知识库的关联，再按依赖顺序移除检索数据表。
def downgrade():
    op.execute('ALTER TABLE conversations DROP COLUMN knowledge_base_ids')
    for name in ('knowledge_jobs', 'knowledge_chunks', 'knowledge_documents', 'knowledge_bases'):
        op.execute(f'DROP TABLE {name}')
    op.execute("DELETE FROM role_permissions WHERE permission_code IN ('rag:read','rag:write')")
    op.execute("DELETE FROM permissions WHERE code IN ('rag:read','rag:write')")
    op.execute('UPDATE memberships SET authz_version=authz_version+1')
