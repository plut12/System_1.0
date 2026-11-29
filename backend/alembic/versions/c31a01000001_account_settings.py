"""组织模型配置与密码变更后的会话撤销。"""
from alembic import op
import sqlalchemy as sa

revision = "c31a01000001"
down_revision = "a7bd2f030001"
branch_labels = None
depends_on = None


# 增加账号认证版本和模型配置表；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.add_column("users", sa.Column("auth_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("auth_sessions", sa.Column("user_auth_version", sa.Integer(), nullable=False, server_default="1"))
    op.create_table("model_configs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("model_type", sa.Text(), nullable=False, server_default="chat"),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("api_key_encrypted", sa.Text(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id"), sa.ForeignKeyConstraint(["org_id"], ["organizations.id"]),
        sa.UniqueConstraint("org_id", "name"),
        sa.CheckConstraint("model_type in ('chat','embedding')", name="ck_model_config_type"),
        sa.CheckConstraint("not is_default or is_enabled", name="ck_model_default_enabled"))
    op.create_index("ix_model_configs_org_created", "model_configs", ["org_id", "created_at"])
    op.create_index("uq_model_configs_default", "model_configs", ["org_id", "model_type"], unique=True,
                    postgresql_where=sa.text("is_default"))
    op.execute("ALTER TABLE model_configs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE model_configs FORCE ROW LEVEL SECURITY")
    expression = "org_id = nullif(current_setting('app.org_id', true), '')::uuid"
    op.execute(f"CREATE POLICY org_isolation ON model_configs USING ({expression}) WITH CHECK ({expression})")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON model_configs TO haigong_app")
    op.execute("INSERT INTO permissions(code, name, module) VALUES ('models:manage', '管理组织模型配置', '模型') ON CONFLICT (code) DO NOTHING")
    # 对现有组织补充内置管理员权限，并提升缓存版本；兼容 FORCE RLS 与离线 SQL 导出。
    op.execute("""
        DO $$
        DECLARE selected_org uuid;
        BEGIN
          FOR selected_org IN SELECT id FROM organizations LOOP
            PERFORM set_config('app.org_id', selected_org::text, true);
            INSERT INTO role_permissions(org_id, role_id, permission_code)
              SELECT org_id, id, 'models:manage' FROM roles
              WHERE org_id = selected_org AND code = 'admin' AND is_builtin
              ON CONFLICT DO NOTHING;
            UPDATE memberships SET authz_version = authz_version + 1
              WHERE org_id = selected_org AND id IN (
                SELECT mr.membership_id FROM membership_roles mr JOIN roles r
                  ON r.org_id = mr.org_id AND r.id = mr.role_id
                WHERE mr.org_id = selected_org AND r.code = 'admin' AND r.is_builtin);
          END LOOP;
          PERFORM set_config('app.org_id', '', true);
        END $$;
    """)


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.execute("""
        DO $$ DECLARE selected_org uuid;
        BEGIN
          FOR selected_org IN SELECT id FROM organizations LOOP
            PERFORM set_config('app.org_id', selected_org::text, true);
            DELETE FROM role_permissions WHERE org_id = selected_org AND permission_code = 'models:manage';
            UPDATE memberships SET authz_version = authz_version + 1 WHERE org_id = selected_org;
          END LOOP;
          PERFORM set_config('app.org_id', '', true);
        END $$;
    """)
    op.execute("DELETE FROM permissions WHERE code = 'models:manage'")
    op.drop_table("model_configs")
    op.drop_column("auth_sessions", "user_auth_version")
    op.drop_column("users", "auth_version")
