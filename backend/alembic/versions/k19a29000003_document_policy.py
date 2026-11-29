"""调整文档行级策略，对正文读取和协作者编辑应用文档自身的权限上限。"""
from alembic import op

revision = 'k19a29000003'
down_revision = 'k19a29000002'
branch_labels = None
depends_on = None


# 替换文档访问策略，将组织范围与文档可见性判断应用于读取。
def upgrade():
    org = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    op.execute('DROP POLICY knowledge_read ON knowledge_documents')
    op.execute(f"""CREATE POLICY knowledge_read ON knowledge_documents FOR SELECT TO haigong_app USING ({org} AND (
      public.kg_doc(id,'doc.retrieve') OR public.kg_doc(id,'doc.update') OR public.kg_kb(knowledge_base_id,'acl.manage')
      OR (acl_mode='inherit' AND public.kg_kb(knowledge_base_id,'doc.create'))))""")
    for command,action in [('UPDATE','doc.update'),('DELETE','doc.remove')]:
        op.execute(f'DROP POLICY knowledge_{command.lower()} ON knowledge_documents')
        predicate=f"({org} AND (public.kg_doc(id,'{action}') OR public.kg_kb(knowledge_base_id,'acl.manage')))"
        check=f'WITH CHECK {predicate}' if command=='UPDATE' else ''
        op.execute(f'CREATE POLICY knowledge_{command.lower()} ON knowledge_documents FOR {command} TO haigong_app USING {predicate} {check}')


# 该修订没有回退操作，降级时保留当前文档策略。
def downgrade():
    # 保留较严格的策略，直到基础 ACL 迁移在回滚时恢复旧策略。
    pass
