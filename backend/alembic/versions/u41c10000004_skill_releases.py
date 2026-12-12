"""Persist independent Skill releases and exact conversation defaults."""
from alembic import op
import sqlalchemy as sa

revision = 'u41c10000004'
down_revision = 'u41c10000003'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE skill_releases (
          id uuid PRIMARY KEY,
          created_at timestamptz NOT NULL DEFAULT now(),
          org_id uuid NOT NULL,
          skill_id uuid NOT NULL,
          release_no integer NOT NULL,
          definition_revision integer NOT NULL,
          package_id uuid,
          snapshot jsonb NOT NULL,
          content_sha256 text NOT NULL,
          request_id uuid NOT NULL,
          created_by uuid NOT NULL,
          revoked_at timestamptz,
          revoked_by uuid,
          revoke_reason text,
          FOREIGN KEY (org_id, skill_id) REFERENCES skills (org_id, id),
          FOREIGN KEY (org_id, package_id) REFERENCES capability_packages (org_id, id),
          FOREIGN KEY (org_id, created_by) REFERENCES memberships (org_id, id),
          FOREIGN KEY (org_id, revoked_by) REFERENCES memberships (org_id, id),
          CONSTRAINT uq_skill_release_skill_id UNIQUE (org_id, skill_id, id),
          CONSTRAINT uq_skill_release_number UNIQUE (org_id, skill_id, release_no),
          CONSTRAINT uq_skill_release_request UNIQUE (org_id, skill_id, request_id),
          CONSTRAINT ck_skill_release_version CHECK (release_no >= 1 AND definition_revision >= 1),
          CONSTRAINT ck_skill_release_snapshot CHECK (jsonb_typeof(snapshot) = 'object'),
          CONSTRAINT ck_skill_release_digest CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
          CONSTRAINT ck_skill_release_revoke CHECK (num_nonnulls(revoked_at, revoked_by, revoke_reason) IN (0, 3))
        )
    """)
    op.add_column('skills', sa.Column('active_release_id', sa.UUID()))
    op.add_column('skills', sa.Column('uses_releases', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_foreign_key('fk_skill_active_release', 'skills', 'skill_releases',
        ['org_id', 'id', 'active_release_id'], ['org_id', 'skill_id', 'id'])
    op.create_check_constraint('ck_skill_release_mode', 'skills', 'active_release_id IS NULL OR uses_releases')
    op.add_column('conversations', sa.Column('skill_release_id', sa.UUID()))
    op.create_foreign_key('fk_conversation_skill_release', 'conversations', 'skill_releases',
        ['org_id', 'skill_id', 'skill_release_id'], ['org_id', 'skill_id', 'id'])
    op.create_check_constraint('ck_conversation_skill_release', 'conversations', 'skill_release_id IS NULL OR skill_id IS NOT NULL')

    op.execute('ALTER TABLE skill_releases ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE skill_releases FORCE ROW LEVEL SECURITY')
    scope = "org_id = nullif(current_setting('app.org_id', true), '')::uuid"
    admin = """EXISTS (SELECT 1 FROM membership_roles mr
        JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id
        JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id
        JOIN users u ON u.id=m.user_id
        WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid
          AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid
          AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)"""
    op.execute(f'CREATE POLICY skill_release_read ON skill_releases FOR SELECT USING ({scope})')
    op.execute(f'CREATE POLICY skill_release_publish ON skill_releases FOR INSERT WITH CHECK ({scope} AND {admin})')
    op.execute(f'''CREATE POLICY skill_release_revoke ON skill_releases FOR UPDATE
        USING ({scope} AND {admin} AND revoked_at IS NULL)
        WITH CHECK ({scope} AND {admin} AND revoked_at IS NOT NULL)''')
    op.execute('GRANT SELECT, INSERT ON skill_releases TO haigong_app')
    op.execute('GRANT UPDATE (revoked_at, revoked_by, revoke_reason) ON skill_releases TO haigong_app')


def downgrade():
    op.drop_constraint('ck_conversation_skill_release', 'conversations', type_='check')
    op.drop_constraint('fk_conversation_skill_release', 'conversations', type_='foreignkey')
    op.drop_column('conversations', 'skill_release_id')
    op.drop_constraint('ck_skill_release_mode', 'skills', type_='check')
    op.drop_constraint('fk_skill_active_release', 'skills', type_='foreignkey')
    op.drop_column('skills', 'uses_releases')
    op.drop_column('skills', 'active_release_id')
    op.drop_table('skill_releases')
