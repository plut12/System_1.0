"""允许后台调度器查找应补偿的连接器作业，不授予文件、设备凭据或路径访问权。"""
from alembic import op

revision = 't41c03000002'
down_revision = 't41c03000001'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('ALTER TABLE connector_jobs ADD COLUMN object_cleaned_at timestamptz')
    op.execute("""CREATE INDEX ix_connector_object_cleanup ON connector_jobs (updated_at,id)
                  WHERE kind='read' AND file_id IS NULL""")
    op.execute("""GRANT SELECT(id,org_id,owner_id,project_workspace_id,kind,status,file_id,
                  updated_at,object_cleaned_at) ON connector_jobs TO haigong_agent_dispatcher""")
    op.execute("""CREATE POLICY connector_cleanup ON connector_jobs FOR SELECT TO haigong_agent_dispatcher
                  USING (kind='read' AND file_id IS NULL AND
                  ((status IN ('failed','cancelled') AND object_cleaned_at IS NULL)
                    OR (status='pending' AND greatest(updated_at,object_cleaned_at) < now() - interval '15 minutes')))""")


def downgrade():
    op.execute('DROP POLICY connector_cleanup ON connector_jobs')
    op.execute("""REVOKE SELECT(id,org_id,owner_id,project_workspace_id,kind,status,file_id,
                  updated_at,object_cleaned_at) ON connector_jobs FROM haigong_agent_dispatcher""")
    op.execute('DROP INDEX ix_connector_object_cleanup')
    op.execute('ALTER TABLE connector_jobs DROP COLUMN object_cleaned_at')
