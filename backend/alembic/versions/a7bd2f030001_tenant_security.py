"""组织行级隔离和应用最小数据库权限。"""
from alembic import op

revision = "a7bd2f030001"
down_revision = "d4bdc6deaad1"
branch_labels = None
depends_on = None

SCOPED = ("memberships", "roles", "role_permissions", "membership_roles", "files", "conversations", "messages", "audit_logs")


# 建立组织 RLS、组合外键和应用账号最小授权；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    for table in SCOPED:
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        expression = "org_id = nullif(current_setting('app.org_id', true), '')::uuid"
        op.execute(f'CREATE POLICY org_isolation ON {table} USING ({expression}) WITH CHECK ({expression})')
    op.execute("GRANT USAGE ON SCHEMA public TO haigong_app")
    op.execute("GRANT SELECT ON organizations, permissions TO haigong_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON users, memberships, roles, auth_sessions, refresh_tokens, files, conversations, messages TO haigong_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON role_permissions, membership_roles TO haigong_app")
    op.execute("GRANT SELECT, INSERT ON audit_logs, login_logs, request_logs TO haigong_app")


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    for table in SCOPED:
        op.execute(f'DROP POLICY org_isolation ON {table}')
        op.execute(f'ALTER TABLE {table} DISABLE ROW LEVEL SECURITY')
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM haigong_app")
