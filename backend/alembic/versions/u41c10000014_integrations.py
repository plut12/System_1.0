"""Approved work apps, isolated member accounts and receipts."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = 'u41c10000014'
down_revision = 'u41c10000013'
branch_labels = depends_on = None


def shared():
    return [
        sa.Column('id', sa.UUID, primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('org_id', sa.UUID, nullable=False),
        sa.Column('service', sa.Text, nullable=False),
    ]


def personal():
    return [
        *shared(),
        sa.Column('owner_id', sa.UUID, nullable=False),
        sa.Column('revision', sa.Text, nullable=False),
        sa.Column('ciphertext', sa.Text),
        sa.ForeignKeyConstraint(
            ['org_id', 'owner_id'], ['memberships.org_id', 'memberships.id'], ondelete='CASCADE'
        ),
    ]


def upgrade():
    op.create_table(
        'integration_policies',
        *shared(),
        sa.Column('manifest', sa.Text, nullable=False),
        sa.Column('version', sa.UUID, nullable=False),
        sa.Column('enabled', sa.Boolean, nullable=False),
        *(sa.Column(k, JSONB, nullable=False) for k in ('actions', 'members', 'models')),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.UniqueConstraint('org_id', 'service'),
    )
    op.create_table(
        'integration_accounts',
        *personal(),
        sa.Column('binding', sa.UUID, nullable=False),
        sa.Column('label', sa.Text, nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True)),
        sa.Column('last_used_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('org_id', 'owner_id', 'service'),
    )
    op.create_table(
        'integration_operations',
        *personal(),
        sa.Column('binding', sa.UUID),
        sa.Column('run_id', sa.UUID),
        *(sa.Column(k, sa.Text, nullable=False) for k in ('nonce', 'kind', 'status', 'action', 'digest')),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('receipt', sa.Text),
        sa.UniqueConstraint('org_id', 'owner_id', 'nonce'),
    )
    org = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    member = "nullif(current_setting('app.member_id',true),'')::uuid"
    admin = f"""{org} AND EXISTS (SELECT FROM membership_roles mr
        JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id
        JOIN memberships m ON m.id=mr.membership_id AND m.org_id=mr.org_id
        JOIN users u ON u.id=m.user_id
        WHERE mr.org_id=integration_policies.org_id AND mr.membership_id={member}
        AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)"""
    for table in ('integration_policies', 'integration_accounts', 'integration_operations'):
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, haigong_app, haigong_agent_dispatcher')
        op.execute(f'GRANT SELECT, INSERT, UPDATE ON {table} TO haigong_app')
        if table == 'integration_policies':
            op.execute(f'CREATE POLICY policy_read ON {table} FOR SELECT TO haigong_app USING ({org})')
            op.execute(
                f'CREATE POLICY policy_admin ON {table} TO haigong_app USING ({admin}) WITH CHECK ({admin})'
            )
        else:
            owner = f'{org} AND owner_id={member}'
            op.execute(
                f'CREATE POLICY private_data ON {table} TO haigong_app USING ({owner}) WITH CHECK ({owner})'
            )


def downgrade():
    for name in ('integration_operations', 'integration_accounts', 'integration_policies'):
        op.execute(f"""DO $$ BEGIN IF EXISTS (SELECT FROM {name}) THEN
            RAISE EXCEPTION 'Preserve integration data before downgrade'; END IF; END $$""")
        op.drop_table(name)
