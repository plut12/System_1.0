"""为旧版写作导出补记知识文档依赖，清理来源无法追踪的会话摘要和个人记忆。"""
from alembic import op

revision = 'k19a29000004'
down_revision = 'k19a29000003'
branch_labels = None
depends_on = None


# 回填历史文件的知识来源依赖，并清理无法继续安全使用的旧摘要。
def upgrade():
    op.execute("""UPDATE files f SET knowledge_dependencies=coalesce((
      SELECT jsonb_agg(jsonb_build_object('document_id',s.knowledge_document_id::text,
        'document_version',s.document_version,'usage','doc.preview'))
      FROM writing_project_sources s WHERE s.org_id=f.org_id AND s.project_id=e.project_id AND s.knowledge_document_id IS NOT NULL),'[]'::jsonb)
      FROM writing_exports e WHERE e.org_id=f.org_id AND e.file_id=f.id""")
    op.execute("""UPDATE conversation_memory_states st SET summary_text='',status='stale',version=version+1,
      covered_until_message_id=NULL,covered_until_created_at=NULL,epoch=epoch+1
      WHERE EXISTS(SELECT 1 FROM messages m WHERE m.org_id=st.org_id AND m.conversation_id=st.conversation_id
       AND (m.run_details ? 'rag' OR m.run_details ? 'academic_project_id'))""")
    op.execute("""UPDATE memory_items mi SET status='forgotten',content_version=content_version+1
      WHERE EXISTS(SELECT 1 FROM memory_sources ms JOIN messages m ON m.org_id=ms.org_id
       AND (m.reply_to_id=ms.message_id OR m.id=ms.message_id)
       WHERE ms.org_id=mi.org_id AND ms.memory_id=mi.id AND (m.run_details ? 'rag' OR m.run_details ? 'academic_project_id'))""")


# 此次回填不保存旧字段值，降级时保留处理后的数据。
def downgrade():
    # 本次仅清理数据；回滚时已清除的摘要和已遗忘的记忆维持原状态。
    pass
