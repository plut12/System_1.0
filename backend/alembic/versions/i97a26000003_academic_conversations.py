"""为已有学术项目及其运行补建私有会话关联，使历史写作记录可从会话进入。"""

from alembic import op
import sqlalchemy as sa

revision = "i97a26000003"
down_revision = "i97a26000002"
branch_labels = None
depends_on = None


# 关联项目与会话并迁移已有记录，使历史运行可通过对应的私有会话访问。
def upgrade():
    op.add_column(
        "writing_projects", sa.Column("conversation_id", sa.UUID(), nullable=True)
    )
    op.create_foreign_key(
        "fk_writing_project_conversation",
        "writing_projects",
        "conversations",
        ["org_id", "owner_id", "conversation_id"],
        ["org_id", "owner_id", "id"],
    )
    op.create_unique_constraint(
        "uq_writing_project_conversation",
        "writing_projects",
        ["org_id", "owner_id", "conversation_id"],
    )
    op.execute("""
        WITH seeds AS MATERIALIZED (
            SELECT p.id AS project_id,
                   coalesce((SELECT c.id FROM conversations c
                             WHERE c.org_id=p.org_id AND c.owner_id=p.owner_id AND c.agent_key=a.key
                             AND EXISTS (SELECT 1 FROM messages m WHERE m.org_id=p.org_id
                                         AND m.conversation_id=c.id
                                         AND m.run_details->>'academic_project_id'=p.id::text)
                             ORDER BY c.created_at,c.id LIMIT 1),gen_random_uuid()) AS conversation_id,
                   p.org_id, p.owner_id,
                   p.title, p.created_at, p.updated_at, a.key AS agent_key
            FROM writing_projects p JOIN agents a ON a.id=p.agent_id AND a.org_id=p.org_id
            WHERE p.conversation_id IS NULL
        ), inserted AS (
            INSERT INTO conversations (id,org_id,owner_id,title,agent_key,created_at,updated_at)
            SELECT conversation_id,org_id,owner_id,left(title,120),agent_key,created_at,updated_at FROM seeds
            ON CONFLICT (id) DO UPDATE SET title=conversations.title
            RETURNING id
        )
        UPDATE writing_projects p SET conversation_id=s.conversation_id
        FROM seeds s JOIN inserted i ON i.id=s.conversation_id WHERE p.id=s.project_id
    """)
    op.execute("""
        INSERT INTO messages (id,org_id,conversation_id,role,content,status,created_at,run_details)
        SELECT gen_random_uuid(),p.org_id,p.conversation_id,'user',
               '继续已有写作：' || p.title,'complete',p.created_at,
               jsonb_build_object('academic_project_id',p.id,'imported_project',true)
        FROM writing_projects p WHERE p.conversation_id IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.org_id=p.org_id AND m.conversation_id=p.conversation_id
                        AND m.role='user' AND m.run_details->>'academic_project_id'=p.id::text)
    """)
    op.execute("""
        UPDATE agent_runs r SET conversation_id=p.conversation_id FROM writing_projects p
        WHERE r.project_id=p.id AND r.org_id=p.org_id AND r.owner_id=p.owner_id AND r.conversation_id IS NULL
    """)
    op.execute("""
        INSERT INTO messages (id,org_id,conversation_id,role,content,status,created_at,run_details)
        SELECT r.id,r.org_id,r.conversation_id,'assistant',
               '已有写作步骤：' || coalesce(r.brief->>'command','写作') || '。正文与文件已保存在本会话的写作记录中。',
               CASE WHEN r.status IN ('queued','running') THEN 'streaming'
                    WHEN r.status='completed' THEN 'complete' ELSE r.status END,
               r.created_at + interval '1 microsecond',
               jsonb_build_object('agent_key',r.agent_key,'agent_run_id',r.id,'academic_project_id',r.project_id,
                                  'academic_command',r.brief->>'command','imported_project',true)
        FROM agent_runs r WHERE r.project_id IS NOT NULL AND r.conversation_id IS NOT NULL
        ON CONFLICT (org_id,id) DO NOTHING
    """)


# 先解除项目与会话的唯一约束及外键，再移除本次迁移建立的关联。
def downgrade():
    # 移除项目绑定时保留会话与消息，以便用户继续查询历史。
    op.drop_constraint(
        "uq_writing_project_conversation", "writing_projects", type_="unique"
    )
    op.drop_constraint(
        "fk_writing_project_conversation", "writing_projects", type_="foreignkey"
    )
    op.drop_column("writing_projects", "conversation_id")
