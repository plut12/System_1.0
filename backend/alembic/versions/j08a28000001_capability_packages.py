"""保存导入的 WorkBuddy 能力包，并在 Agent、Skill 定义中记录来源。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'j08a28000001'
down_revision = 'i97a26000003'
branch_labels = None
depends_on = None


# 保存能力包的来源、内容与导入信息，并将专家和技能关联到包内定义。
def upgrade():
    op.create_table('capability_packages',
        sa.Column('id', sa.UUID(), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('org_id', sa.UUID(), sa.ForeignKey('organizations.id'), nullable=False),
        sa.Column('namespace', sa.Text(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('version', sa.Text(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('filename', sa.Text(), nullable=False),
        sa.Column('manifest', postgresql.JSONB(), nullable=False),
        sa.Column('files', postgresql.JSONB(), nullable=False),
        sa.Column('warnings', postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('blockers', postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('archive_data', sa.LargeBinary(), nullable=False),
        sa.Column('created_by', sa.UUID(), nullable=False),
        sa.UniqueConstraint('org_id', 'id', name='uq_capability_package_org_id'),
        sa.UniqueConstraint('org_id', 'namespace', name='uq_capability_package_namespace'),
        sa.ForeignKeyConstraint(['org_id', 'created_by'], ['memberships.org_id', 'memberships.id']),
        sa.CheckConstraint("namespace ~ '^[a-z][a-z0-9-]{1,23}$'", name='ck_capability_package_namespace'),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name='ck_capability_package_sha256'),
        sa.CheckConstraint("kind in ('agent','team','skill')", name='ck_capability_package_kind'),
        sa.CheckConstraint('length(name) between 1 and 128 and length(version) between 1 and 64', name='ck_capability_package_labels'),
        sa.CheckConstraint("jsonb_typeof(manifest)='object' and jsonb_typeof(files)='object' and jsonb_typeof(warnings)='array' and jsonb_typeof(blockers)='array'", name='ck_capability_package_json'),
        sa.CheckConstraint('octet_length(archive_data) <= 16777216', name='ck_capability_package_size'))
    op.create_index('ix_capability_packages_created_by', 'capability_packages', ['org_id', 'created_by'])
    op.create_index('ix_capability_packages_created', 'capability_packages', ['org_id', 'created_at'])
    for table in ('agents', 'skills'):
        op.add_column(table, sa.Column('package_id', sa.UUID(), nullable=True))
        op.add_column(table, sa.Column('source_name', sa.Text(), nullable=True))
        op.create_foreign_key(f'fk_{table}_package', table, 'capability_packages', ['org_id', 'package_id'], ['org_id', 'id'])
        op.create_check_constraint(f'ck_{table}_package_source', table, '(package_id IS NULL) = (source_name IS NULL)')
        op.create_index(f'ix_{table}_package', table, ['org_id', 'package_id'])
    op.execute('ALTER TABLE capability_packages ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE capability_packages FORCE ROW LEVEL SECURITY')
    scope = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    admin = """EXISTS (SELECT 1 FROM membership_roles mr
        JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id
        JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id
        JOIN users u ON u.id=m.user_id
        WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid
          AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid
          AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)"""
    op.execute(f'CREATE POLICY capability_package_read ON capability_packages FOR SELECT USING ({scope})')
    op.execute(f'CREATE POLICY capability_package_manage ON capability_packages FOR ALL USING ({scope} AND {admin}) WITH CHECK ({scope} AND {admin})')
    op.execute('GRANT SELECT,INSERT,UPDATE ON capability_packages TO haigong_app')


# 先解除专家和技能对包的引用，再删除能力包表。
def downgrade():
    for table in ('agents', 'skills'):
        op.drop_index(f'ix_{table}_package', table_name=table)
        op.drop_constraint(f'ck_{table}_package_source', table, type_='check')
        op.drop_constraint(f'fk_{table}_package', table, type_='foreignkey')
        op.drop_column(table, 'source_name')
        op.drop_column(table, 'package_id')
    op.drop_table('capability_packages')
