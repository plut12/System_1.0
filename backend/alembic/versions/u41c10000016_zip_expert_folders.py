"""Store organization-scoped ZIP editor baselines and recoverable writes."""
from alembic import op

revision = 'u41c10000016'
down_revision = 'u41c10000015'
branch_labels = depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE imported_expert_folders (
            id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            org_id uuid NOT NULL, agent_id uuid NOT NULL, folder_key text NOT NULL,
            original_package_id uuid NOT NULL, base_package_id uuid NOT NULL,
            job_id uuid NOT NULL, state text NOT NULL, error text NOT NULL,
            tree_digest text NOT NULL, initial_definition jsonb NOT NULL, baseline jsonb NOT NULL,
            last_publish jsonb,
            UNIQUE (org_id, agent_id), UNIQUE (org_id, folder_key),
            FOREIGN KEY (org_id, agent_id) REFERENCES agents(org_id, id) ON DELETE CASCADE,
            FOREIGN KEY (org_id, original_package_id) REFERENCES capability_packages(org_id, id),
            FOREIGN KEY (org_id, base_package_id) REFERENCES capability_packages(org_id, id),
            CHECK (folder_key ~ '^[a-z][a-z0-9_-]{1,63}$'),
            CHECK (state IN ('queued','ready','failed','conflict'))
        )
    """)
    op.execute('CREATE INDEX ix_imported_folder_queue ON imported_expert_folders (org_id,state,created_at)')
    op.execute('ALTER TABLE imported_expert_folders ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE imported_expert_folders FORCE ROW LEVEL SECURITY')
    scope = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    op.execute(f'CREATE POLICY zip_folder_scope ON imported_expert_folders USING ({scope}) WITH CHECK ({scope})')
    op.execute('GRANT SELECT, INSERT, UPDATE ON imported_expert_folders TO haigong_app')


def downgrade():
    op.drop_table('imported_expert_folders')
