"""Organization-scoped catalog drafts and immutable published layouts."""
from alembic import op

revision = 'u41c10000015'
down_revision = 'u41c10000014'
branch_labels = depends_on = None
TABLES = ('catalog_revisions', 'catalog_layouts', 'catalog_blocks', 'catalog_block_items')


def upgrade():
    op.execute("""
        CREATE TABLE catalog_revisions (
            id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
            org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            module text NOT NULL, base_revision_id uuid, version integer, mode text NOT NULL,
            actor_id uuid NOT NULL, request_id uuid, reason text NOT NULL, digest text NOT NULL,
            UNIQUE (org_id,module,id), UNIQUE (org_id,id), UNIQUE (org_id,module,version),
            UNIQUE (org_id,module,request_id),
            FOREIGN KEY (org_id,module,base_revision_id) REFERENCES catalog_revisions(org_id,module,id),
            CHECK (module IN ('agents','skills','tools') AND mode IN ('default','custom')),
            CHECK ((version IS NULL) = (request_id IS NULL) AND version > 0)
        )
    """)
    op.execute("""
        CREATE TABLE catalog_layouts (
            org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
            module text NOT NULL, current_revision_id uuid, draft_revision_id uuid, draft_version integer NOT NULL,
            PRIMARY KEY (org_id,module),
            FOREIGN KEY (org_id,module,current_revision_id) REFERENCES catalog_revisions(org_id,module,id),
            FOREIGN KEY (org_id,module,draft_revision_id) REFERENCES catalog_revisions(org_id,module,id)
        )
    """)
    op.execute("""
        CREATE TABLE catalog_blocks (
            org_id uuid NOT NULL, revision_id uuid NOT NULL, block_id uuid NOT NULL,
            position integer NOT NULL, surface text NOT NULL, kind text NOT NULL, settings jsonb NOT NULL,
            PRIMARY KEY (org_id,revision_id,block_id), UNIQUE (org_id,revision_id,position),
            FOREIGN KEY (org_id,revision_id) REFERENCES catalog_revisions(org_id,id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE catalog_block_items (
            org_id uuid NOT NULL, revision_id uuid NOT NULL, block_id uuid NOT NULL, target_key text NOT NULL,
            position integer NOT NULL, pinned boolean NOT NULL, note text NOT NULL,
            PRIMARY KEY (org_id,revision_id,block_id,target_key), UNIQUE (org_id,revision_id,block_id,position),
            FOREIGN KEY (org_id,revision_id,block_id) REFERENCES catalog_blocks(org_id,revision_id,block_id)
                ON DELETE CASCADE
        )
    """)
    org = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    for table in TABLES:
        admin = f"""{org} AND EXISTS (SELECT FROM membership_roles mr
            JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id
            JOIN memberships m ON m.id=mr.membership_id AND m.org_id=mr.org_id
            JOIN users u ON u.id=m.user_id
            WHERE mr.org_id={table}.org_id AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid
            AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)"""
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, haigong_app, haigong_agent_dispatcher')
        op.execute(f'GRANT SELECT, INSERT ON {table} TO haigong_app')
        op.execute(f'CREATE POLICY layout_insert ON {table} FOR INSERT TO haigong_app WITH CHECK ({admin})')
        if table == 'catalog_layouts':
            op.execute(f'GRANT UPDATE ON {table} TO haigong_app')
            op.execute(f'CREATE POLICY layout_edit ON {table} FOR UPDATE TO haigong_app USING ({admin}) WITH CHECK ({admin})')
            read = org
        else:
            key = 'id' if table == 'catalog_revisions' else 'revision_id'
            live = f"{key} IN (SELECT current_revision_id FROM catalog_layouts WHERE {org})"
            read = f'({admin}) OR ({org} AND {live})'
        op.execute(f'CREATE POLICY layout_read ON {table} FOR SELECT TO haigong_app USING ({read})')


def downgrade():
    for table in reversed(TABLES):
        op.drop_table(table)
