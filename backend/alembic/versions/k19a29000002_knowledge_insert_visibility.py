"""调整知识库行级策略，使创建者可以通过 INSERT RETURNING 读取刚插入的记录。"""
from alembic import op

revision = 'k19a29000002'
down_revision = 'k19a29000001'
branch_labels = None
depends_on = None


# 替换知识库读取策略，使创建者能在插入时读取自己创建的记录。
def upgrade():
    op.execute("DROP POLICY knowledge_read ON knowledge_bases")
    op.execute("""CREATE POLICY knowledge_read ON knowledge_bases FOR SELECT TO haigong_app USING (
      org_id=nullif(current_setting('app.org_id',true),'')::uuid AND (
      (owner_id=nullif(current_setting('app.member_id',true),'')::uuid AND public.kg_permission('rag:read'))
      OR public.kg_kb(id,'kb.view')))""")


# 该修订没有回退操作，降级时保留现有知识库读取策略。
def downgrade():
    pass
