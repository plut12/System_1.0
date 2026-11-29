"""授权管理版本、组织别名、持久执行撤销代次与角色删除保护。"""
from alembic import op
import sqlalchemy as sa

revision = 'h86f24000001'
down_revision = 'g75e23000001'
branch_labels = None
depends_on = None


# 为角色增加修订号，并设置角色变更所需的约束、授权和行级策略。
def upgrade():
    op.add_column('roles', sa.Column('revision', sa.Integer(), nullable=False, server_default='1'))
    op.create_check_constraint('ck_role_revision', 'roles', 'revision >= 1')
    op.add_column('memberships', sa.Column('display_name', sa.Text(), nullable=True))
    op.create_check_constraint('ck_member_display_name', 'memberships',
        'display_name IS NULL OR (display_name = btrim(display_name) AND char_length(display_name) BETWEEN 1 AND 64)')
    for table, constraint in [('memberships', 'ck_membership_execution_epoch'),
                              ('agent_runs', 'ck_agent_execution_epoch'), ('task_runs', 'ck_task_execution_epoch')]:
        op.add_column(table, sa.Column('execution_epoch', sa.BigInteger(), nullable=False, server_default='0'))
        op.create_check_constraint(constraint, table, 'execution_epoch >= 0')
    # 与现有 permissive 组织策略 AND 合并，不能让新增策略通过 OR 放宽范围。
    op.execute('GRANT DELETE ON roles TO haigong_app')
    op.execute('CREATE POLICY role_delete_custom ON roles AS RESTRICTIVE FOR DELETE TO haigong_app USING (NOT is_builtin)')


# 撤销该版本新增的角色删除权限、策略与版本约束。
def downgrade():
    op.execute('REVOKE DELETE ON roles FROM haigong_app')
    op.execute('DROP POLICY role_delete_custom ON roles')
    for table, constraint in [('task_runs', 'ck_task_execution_epoch'), ('agent_runs', 'ck_agent_execution_epoch'),
                              ('memberships', 'ck_membership_execution_epoch')]:
        op.drop_constraint(constraint, table)
        op.drop_column(table, 'execution_epoch')
    op.drop_constraint('ck_member_display_name', 'memberships')
    op.drop_column('memberships', 'display_name')
    op.drop_constraint('ck_role_revision', 'roles')
    op.drop_column('roles', 'revision')
