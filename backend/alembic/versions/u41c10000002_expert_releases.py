"""为组织内通用专家保存不可变发布版本及会话、任务绑定。"""
from alembic import op
import sqlalchemy as sa

revision = 'u41c10000002'
down_revision = 'u41c10000001'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE expert_releases (
          id uuid PRIMARY KEY,
          created_at timestamptz NOT NULL DEFAULT now(),
          org_id uuid NOT NULL,
          agent_id uuid NOT NULL,
          release_no integer NOT NULL,
          definition_revision integer NOT NULL,
          snapshot jsonb NOT NULL,
          content_sha256 text NOT NULL,
          request_id uuid NOT NULL,
          created_by uuid NOT NULL,
          revoked_at timestamptz,
          revoked_by uuid,
          revoke_reason text,
          FOREIGN KEY (org_id, agent_id) REFERENCES agents (org_id, id),
          FOREIGN KEY (org_id, created_by) REFERENCES memberships (org_id, id),
          FOREIGN KEY (org_id, revoked_by) REFERENCES memberships (org_id, id),
          CONSTRAINT uq_expert_release_org_id UNIQUE (org_id, id),
          CONSTRAINT uq_expert_release_agent_id UNIQUE (org_id, agent_id, id),
          CONSTRAINT uq_expert_release_number UNIQUE (org_id, agent_id, release_no),
          CONSTRAINT uq_expert_release_request UNIQUE (org_id, agent_id, request_id),
          CONSTRAINT ck_expert_release_version CHECK (release_no >= 1 AND definition_revision >= 1),
          CONSTRAINT ck_expert_release_snapshot CHECK (jsonb_typeof(snapshot) = 'object'),
          CONSTRAINT ck_expert_release_digest CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
          CONSTRAINT ck_expert_release_revoke CHECK (num_nonnulls(revoked_at, revoked_by, revoke_reason) IN (0, 3))
        )
    """)
    op.add_column('agents', sa.Column('published_release_id', sa.UUID()))
    op.create_foreign_key('fk_agent_published_release', 'agents', 'expert_releases',
        ['org_id', 'id', 'published_release_id'], ['org_id', 'agent_id', 'id'])
    for table, name in [('conversations', 'conversation'), ('task_runs', 'task_run')]:
        op.add_column(table, sa.Column('expert_release_id', sa.UUID()))
        op.create_foreign_key(f'fk_{name}_expert_release', table, 'expert_releases', ['org_id', 'expert_release_id'], ['org_id', 'id'])
    op.create_check_constraint('ck_conversation_expert_release', 'conversations', 'expert_release_id is null or agent_key is not null')
    op.execute('ALTER TABLE expert_releases ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE expert_releases FORCE ROW LEVEL SECURITY')
    scope = "org_id = nullif(current_setting('app.org_id', true), '')::uuid"
    admin = """EXISTS (SELECT 1 FROM membership_roles mr
        JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id
        JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id
        JOIN users u ON u.id=m.user_id
        WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid
          AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid
          AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)"""
    op.execute(f'CREATE POLICY expert_release_read ON expert_releases FOR SELECT USING ({scope})')
    op.execute(f'CREATE POLICY expert_release_publish ON expert_releases FOR INSERT WITH CHECK ({scope} AND {admin})')
    op.execute(f'CREATE POLICY expert_release_revoke ON expert_releases FOR UPDATE USING ({scope} AND {admin} AND revoked_at IS NULL) WITH CHECK ({scope} AND {admin} AND revoked_at IS NOT NULL)')
    op.execute('GRANT SELECT, INSERT ON expert_releases TO haigong_app')
    op.execute('GRANT UPDATE (revoked_at, revoked_by, revoke_reason) ON expert_releases TO haigong_app')


def downgrade():
    op.drop_constraint('ck_conversation_expert_release', 'conversations', type_='check')
    for table, name in [('conversations', 'conversation'), ('task_runs', 'task_run')]:
        op.drop_constraint(f'fk_{name}_expert_release', table, type_='foreignkey')
        op.drop_column(table, 'expert_release_id')
    op.drop_constraint('fk_agent_published_release', 'agents', type_='foreignkey')
    op.drop_column('agents', 'published_release_id')
    op.drop_table('expert_releases')
