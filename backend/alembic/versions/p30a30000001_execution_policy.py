"""持久化带版本的会话执行权限偏好，并兼容迁移前创建的运行。"""
from alembic import op

revision = 'p30a30000001'
down_revision = 'k19a29000006'
branch_labels = None
depends_on = None


# 持久化会话执行权限模式、组织策略及其修订号，并登记完整访问权限。
def upgrade():
    op.execute("ALTER TABLE conversations ADD COLUMN permission_mode text NOT NULL DEFAULT 'default', ADD COLUMN permission_revision bigint NOT NULL DEFAULT 0, ADD CONSTRAINT ck_conversation_permission CHECK(permission_mode IN ('default','full_access') AND permission_revision>=0)")
    op.execute("ALTER TABLE organizations ADD COLUMN execution_policy jsonb NOT NULL DEFAULT '{}', ADD COLUMN execution_policy_revision bigint NOT NULL DEFAULT 1, ADD CONSTRAINT ck_org_execution_policy CHECK(jsonb_typeof(execution_policy)='object' AND execution_policy_revision>=1)")
    op.execute('GRANT UPDATE(execution_policy,execution_policy_revision) ON organizations TO haigong_app')
    for table in ('task_runs', 'agent_runs'):
        op.execute(f"ALTER TABLE {table} ADD COLUMN permission_snapshot jsonb NOT NULL DEFAULT '{{}}', ADD CONSTRAINT ck_{table}_permission_snapshot CHECK(jsonb_typeof(permission_snapshot)='object')")
    op.execute("ALTER TABLE task_actions ADD COLUMN approval_decision jsonb NOT NULL DEFAULT '{}', ADD CONSTRAINT ck_task_action_authorization CHECK(jsonb_typeof(approval_decision)='object')")
    op.execute("INSERT INTO permissions(code,name,module) VALUES('execution:full_access','选择授权范围内完全访问','智能体') ON CONFLICT DO NOTHING")
    # 仅为内置管理员授予模式选择权限。
    # 现有文件与知识授权、撤权代次和运行权限均保持原值。
    op.execute("INSERT INTO role_permissions(org_id,role_id,permission_code) SELECT org_id,id,'execution:full_access' FROM roles WHERE code='admin' AND is_builtin ON CONFLICT DO NOTHING")


# 撤销组织执行策略的更新授权，移除对应权限项和新增字段。
def downgrade():
    op.execute('REVOKE UPDATE(execution_policy,execution_policy_revision) ON organizations FROM haigong_app')
    op.execute("DELETE FROM role_permissions WHERE permission_code='execution:full_access'")
    op.execute("DELETE FROM permissions WHERE code='execution:full_access'")
    op.execute('ALTER TABLE task_actions DROP COLUMN approval_decision')
    for table in ('task_runs', 'agent_runs'):
        op.execute(f'ALTER TABLE {table} DROP COLUMN permission_snapshot')
    op.execute('ALTER TABLE conversations DROP COLUMN permission_mode, DROP COLUMN permission_revision')
    op.execute('ALTER TABLE organizations DROP COLUMN execution_policy, DROP COLUMN execution_policy_revision')
