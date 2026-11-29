"""为知识访问撤权维护独立的版本计数，减少对普通聊天执行的影响。"""
from alembic import op

revision = 'k19a29000005'
down_revision = 'k19a29000004'
branch_labels = None
depends_on = None


# 建立组织级知识策略版本与变更触发器，用于识别授权状态的变化。
def upgrade():
    op.execute("""CREATE TABLE knowledge_policy_states(org_id uuid PRIMARY KEY REFERENCES organizations(id) ON DELETE CASCADE,
      version bigint NOT NULL DEFAULT 0,epoch bigint NOT NULL DEFAULT 0);
      ALTER TABLE knowledge_policy_states ENABLE ROW LEVEL SECURITY;
      ALTER TABLE knowledge_policy_states FORCE ROW LEVEL SECURITY;
      GRANT SELECT,INSERT,UPDATE ON knowledge_policy_states TO haigong_app;
      CREATE POLICY state_read ON knowledge_policy_states FOR SELECT TO haigong_app
      USING(org_id=nullif(current_setting('app.org_id',true),'')::uuid);
      CREATE POLICY state_insert ON knowledge_policy_states FOR INSERT TO haigong_app
      WITH CHECK(org_id=nullif(current_setting('app.org_id',true),'')::uuid AND (public.kg_permission('rag:share') OR public.kg_permission('groups:manage')));
      CREATE POLICY state_update ON knowledge_policy_states FOR UPDATE TO haigong_app
      USING(org_id=nullif(current_setting('app.org_id',true),'')::uuid AND (public.kg_permission('rag:share') OR public.kg_permission('groups:manage')))
      WITH CHECK(org_id=nullif(current_setting('app.org_id',true),'')::uuid);
      CREATE INDEX ix_files_custodian ON files(org_id,custodian_kb_id);
      ALTER TABLE files ADD CONSTRAINT fk_files_custodian FOREIGN KEY(org_id,custodian_kb_id) REFERENCES knowledge_bases(org_id,id);
    """)


# 先检查是否存在依赖新权限模型的数据，确认可回退后再移除版本机制。
def downgrade():
    from sqlalchemy import text
    unsafe = op.get_bind().scalar(text("""SELECT
      EXISTS(SELECT 1 FROM knowledge_bases WHERE visibility='restricted') OR
      EXISTS(SELECT 1 FROM access_groups) OR EXISTS(SELECT 1 FROM knowledge_document_caps) OR
      EXISTS(SELECT 1 FROM knowledge_base_grants WHERE NOT is_org OR profile!='reader_v1' OR expires_at IS NOT NULL) OR
      EXISTS(SELECT 1 FROM files WHERE custodian_kb_id IS NOT NULL OR knowledge_dependencies!='[]'::jsonb) OR
      EXISTS(SELECT 1 FROM knowledge_policy_states WHERE epoch>0) OR
      EXISTS(SELECT 1 FROM knowledge_jobs j JOIN knowledge_documents d ON d.id=j.document_id WHERE j.owner_id!=d.owner_id)
    """))
    if unsafe:
        raise RuntimeError('Protected ACL/custody/execution data requires a compatible forward repair; downgrade refused')
    op.execute('ALTER TABLE files DROP CONSTRAINT fk_files_custodian; DROP INDEX ix_files_custodian; DROP TABLE knowledge_policy_states')
