"""个人工作空间、目录文件引用、批次导入及会话范围。"""
from alembic import op

revision = 's41c03000001'
down_revision = 'r41b22000001'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE project_workspaces (
	org_id UUID NOT NULL, 
	owner_id UUID NOT NULL, 
	name TEXT NOT NULL, 
	name_key TEXT NOT NULL, 
	creation_name TEXT NOT NULL, 
	client_request_id UUID NOT NULL, 
	revision BIGINT DEFAULT '1' NOT NULL, 
	last_used_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	archived_at TIMESTAMP WITH TIME ZONE, 
	id UUID NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(org_id, owner_id) REFERENCES memberships (org_id, id), 
	UNIQUE (org_id, owner_id, id), 
	UNIQUE (org_id, owner_id, client_request_id)
)""")
    op.execute("CREATE INDEX ix_workspace_recent ON project_workspaces (org_id, owner_id, last_used_at, id)")
    op.execute("CREATE UNIQUE INDEX uq_project_workspace_name ON project_workspaces (org_id, owner_id, name_key) WHERE archived_at is null")
    op.execute("""CREATE TABLE workspace_entries (
	org_id UUID NOT NULL, 
	owner_id UUID NOT NULL, 
	project_workspace_id UUID NOT NULL, 
	parent_id UUID, 
	kind TEXT NOT NULL, 
	name TEXT NOT NULL, 
	name_key TEXT NOT NULL, 
	relative_path TEXT NOT NULL, 
	file_id UUID, 
	source_kind TEXT NOT NULL, 
	source_conversation_id UUID, 
	source_message_id UUID, 
	publication_key TEXT, 
	removed_at TIMESTAMP WITH TIME ZONE, 
	id UUID NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(org_id, owner_id, project_workspace_id) REFERENCES project_workspaces (org_id, owner_id, id), 
	FOREIGN KEY(org_id, owner_id, file_id) REFERENCES files (org_id, owner_id, id), 
	FOREIGN KEY(org_id, owner_id, source_conversation_id) REFERENCES conversations (org_id, owner_id, id), 
	FOREIGN KEY(org_id, source_conversation_id, source_message_id) REFERENCES messages (org_id, conversation_id, id), 
	UNIQUE (project_workspace_id, id), 
	FOREIGN KEY(project_workspace_id, parent_id) REFERENCES workspace_entries (project_workspace_id, id), 
	CHECK ((kind = 'folder' AND file_id IS NULL) OR (kind = 'file' AND file_id IS NOT NULL)), 
	CHECK (source_message_id IS NULL OR source_conversation_id IS NOT NULL), 
	UNIQUE (project_workspace_id, publication_key)
)""")
    op.execute("CREATE INDEX ix_workspace_entry_file ON workspace_entries (project_workspace_id, file_id) WHERE removed_at is null")
    op.execute("CREATE UNIQUE INDEX uq_workspace_entry_name ON workspace_entries (project_workspace_id, parent_id, name_key) NULLS NOT DISTINCT WHERE removed_at is null")
    op.execute("""CREATE TABLE workspace_import_batches (
	org_id UUID NOT NULL, 
	owner_id UUID NOT NULL, 
	project_workspace_id UUID NOT NULL, 
	client_request_id UUID NOT NULL, 
	request_digest TEXT NOT NULL, 
	id UUID NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(org_id, owner_id, project_workspace_id) REFERENCES project_workspaces (org_id, owner_id, id), 
	UNIQUE (project_workspace_id, client_request_id), 
	UNIQUE (org_id, owner_id, project_workspace_id, id)
)""")
    op.execute("""CREATE TABLE workspace_import_items (
	batch_id UUID NOT NULL, 
	item_id UUID NOT NULL, 
	org_id UUID NOT NULL, 
	owner_id UUID NOT NULL, 
	project_workspace_id UUID NOT NULL, 
	relative_path TEXT NOT NULL, 
	size_bytes BIGINT NOT NULL, 
	sha256 TEXT NOT NULL, 
	reserved_file_id UUID NOT NULL, 
	entry_id UUID, 
	status TEXT DEFAULT 'pending' NOT NULL, 
	error_code TEXT, 
	PRIMARY KEY (batch_id, item_id), 
	FOREIGN KEY(org_id, owner_id, project_workspace_id, batch_id) REFERENCES workspace_import_batches (org_id, owner_id, project_workspace_id, id), 
	FOREIGN KEY(project_workspace_id, entry_id) REFERENCES workspace_entries (project_workspace_id, id), 
	CHECK (status IN ('pending','completed','failed','conflict','skipped'))
)""")
    op.execute("""ALTER TABLE conversations
        ADD COLUMN project_workspace_id uuid,
        ADD COLUMN workspace_revision bigint NOT NULL DEFAULT 0,
        ADD COLUMN create_request_id uuid,
        ADD COLUMN create_request_digest text,
        ADD CONSTRAINT fk_conversation_project_workspace FOREIGN KEY (org_id,owner_id,project_workspace_id)
            REFERENCES project_workspaces(org_id,owner_id,id),
        ADD CONSTRAINT uq_conversation_create_request UNIQUE (org_id, owner_id, create_request_id)""")
    op.execute('CREATE INDEX ix_conversation_project_workspace ON conversations (org_id,owner_id,project_workspace_id,updated_at,id)')
    op.execute('ALTER TABLE agent_runs ADD COLUMN workspace_snapshot jsonb')
    for table in ('project_workspaces', 'workspace_entries', 'workspace_import_batches', 'workspace_import_items'):
        within = "org_id = nullif(current_setting('app.org_id', true), '')::uuid AND owner_id = nullif(current_setting('app.member_id', true), '')::uuid"
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'CREATE POLICY workspace_owner ON {table} TO haigong_app USING ({within}) WITH CHECK ({within})')
        op.execute(f'GRANT SELECT, INSERT, UPDATE ON {table} TO haigong_app')


def downgrade():
    op.execute('ALTER TABLE agent_runs DROP COLUMN workspace_snapshot')
    op.execute("""ALTER TABLE conversations DROP COLUMN project_workspace_id, DROP COLUMN workspace_revision,
        DROP COLUMN create_request_id, DROP COLUMN create_request_digest""")
    for table in ('workspace_import_items', 'workspace_import_batches', 'workspace_entries', 'project_workspaces'):
        op.drop_table(table)
