"""会话模型选择与消息附件；组织外键、索引和 RLS。"""
from alembic import op
import sqlalchemy as sa

revision = "e53c03000001"
down_revision = "d42b02000001"
branch_labels = None
depends_on = None


# 增加会话模型选择和消息附件关联；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.create_unique_constraint("uq_model_configs_org_id_id", "model_configs", ["org_id", "id"])
    op.create_unique_constraint("uq_messages_org_id_id", "messages", ["org_id", "id"])
    op.add_column("conversations", sa.Column("model_config_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_conversations_model", "conversations", "model_configs",
                          ["org_id", "model_config_id"], ["org_id", "id"])
    op.create_index("ix_conversations_model", "conversations", ["org_id", "model_config_id"])
    op.create_table("message_attachments",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("org_id", "message_id", "file_id"),
        sa.ForeignKeyConstraint(["org_id", "message_id"], ["messages.org_id", "messages.id"]),
        sa.ForeignKeyConstraint(["org_id", "file_id"], ["files.org_id", "files.id"]),
        sa.CheckConstraint("position >= 0 and position < 10", name="ck_message_attachment_position"))
    op.create_index("ix_message_attachments_file", "message_attachments", ["org_id", "file_id"])
    op.execute("ALTER TABLE message_attachments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE message_attachments FORCE ROW LEVEL SECURITY")
    expression = "org_id = nullif(current_setting('app.org_id', true), '')::uuid"
    op.execute(f"CREATE POLICY org_isolation ON message_attachments USING ({expression}) WITH CHECK ({expression})")
    op.execute("GRANT SELECT, INSERT ON message_attachments TO haigong_app")


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    op.drop_table("message_attachments")
    op.drop_index("ix_conversations_model", table_name="conversations")
    op.drop_constraint("fk_conversations_model", "conversations", type_="foreignkey")
    op.drop_column("conversations", "model_config_id")
    op.drop_constraint("uq_messages_org_id_id", "messages", type_="unique")
    op.drop_constraint("uq_model_configs_org_id_id", "model_configs", type_="unique")
