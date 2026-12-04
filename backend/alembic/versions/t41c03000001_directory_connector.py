"""项目工作空间的设备绑定、目录元数据与可重放的后台同步任务。"""
from alembic import op

revision = 't41c03000001'
down_revision = 's41c03000001'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE connector_bindings (
	org_id UUID NOT NULL,
	owner_id UUID NOT NULL,
	project_workspace_id UUID NOT NULL,
	status TEXT NOT NULL,
	pair_digest TEXT,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	token_digest TEXT,
	device_id UUID,
	root_id UUID,
	device_name TEXT,
	root_name TEXT,
	last_seen_at TIMESTAMP WITH TIME ZONE,
	last_sync_at TIMESTAMP WITH TIME ZONE,
	id UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(org_id, owner_id, project_workspace_id) REFERENCES project_workspaces (org_id, owner_id, id),
	UNIQUE (org_id, owner_id, project_workspace_id, id),
	UNIQUE (pair_digest),
	UNIQUE (token_digest),
	CHECK (status in ('pairing','connected','revoked'))
)""")
    op.execute("CREATE UNIQUE INDEX uq_connector_bound_workspace ON connector_bindings (project_workspace_id) WHERE status <> 'revoked'")
    op.execute("""CREATE TABLE connector_nodes (
	org_id UUID NOT NULL,
	owner_id UUID NOT NULL,
	project_workspace_id UUID NOT NULL,
	binding_id UUID NOT NULL,
	relative_path TEXT NOT NULL,
	path_key TEXT NOT NULL,
	size_bytes BIGINT NOT NULL,
	sha256 TEXT NOT NULL,
	present BOOLEAN DEFAULT 'true' NOT NULL,
	id UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(org_id, owner_id, project_workspace_id, binding_id) REFERENCES connector_bindings (org_id, owner_id, project_workspace_id, id),
	UNIQUE (binding_id, path_key),
	UNIQUE (binding_id, id)
)""")
    op.execute("""CREATE TABLE connector_jobs (
	org_id UUID NOT NULL,
	owner_id UUID NOT NULL,
	project_workspace_id UUID NOT NULL,
	binding_id UUID NOT NULL,
	node_id UUID,
	entry_id UUID,
	file_id UUID,
	operation_key TEXT NOT NULL,
	kind TEXT NOT NULL,
	status TEXT DEFAULT 'pending' NOT NULL,
	relative_path TEXT NOT NULL,
	actual_path TEXT,
	sha256 TEXT NOT NULL,
	size_bytes BIGINT NOT NULL,
	base_sha256 TEXT,
	error_code TEXT,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	id UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(org_id, owner_id, project_workspace_id, binding_id) REFERENCES connector_bindings (org_id, owner_id, project_workspace_id, id),
	FOREIGN KEY(binding_id, node_id) REFERENCES connector_nodes (binding_id, id),
	FOREIGN KEY(org_id, owner_id, file_id) REFERENCES files (org_id, owner_id, id),
	FOREIGN KEY(project_workspace_id, entry_id) REFERENCES workspace_entries (project_workspace_id, id),
	UNIQUE (binding_id, operation_key),
	CHECK (kind in ('read','write')),
	CHECK (status in ('pending','synced','conflict','failed','cancelled'))
)""")
    op.execute('CREATE INDEX ix_connector_jobs_queue ON connector_jobs (binding_id, status, created_at, id)')

    tables = ('connector_bindings', 'connector_nodes', 'connector_jobs')
    scope = "org_id = nullif(current_setting('app.org_id', true), '')::uuid AND owner_id = nullif(current_setting('app.member_id', true), '')::uuid"
    for table in tables:
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'CREATE POLICY connector_owner ON {table} TO haigong_app USING ({scope}) WITH CHECK ({scope})')
        op.execute(f'GRANT SELECT, INSERT, UPDATE ON {table} TO haigong_app')
    # An unscoped device must prove possession before it can discover the associated member scope.
    op.execute("""CREATE POLICY connector_credentials ON connector_bindings FOR SELECT TO haigong_app
        USING (NULLIF(current_setting('app.connector_proof', true), '') IN (pair_digest, token_digest))""")


def downgrade():
    for table in ('connector_jobs', 'connector_nodes', 'connector_bindings'):
        op.drop_table(table)
