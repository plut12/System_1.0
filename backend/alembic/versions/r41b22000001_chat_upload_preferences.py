"""保存个人会话附件偏好，已有文件继续在文件空间展示。"""
from alembic import op
import sqlalchemy as sa

revision = 'r41b22000001'
down_revision = 'q41b08000002'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('memberships', sa.Column('chat_upload_to_space', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('memberships', sa.Column('chat_read_attachments', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('files', sa.Column('in_file_space', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.execute("""CREATE POLICY conversation_attachment_owner ON files AS RESTRICTIVE FOR SELECT TO haigong_app
        USING (in_file_space OR owner_id = nullif(current_setting('app.member_id', true), '')::uuid
            OR nullif(current_setting('app.member_id', true), '') IS NULL)""")


def downgrade():
    op.execute('DROP POLICY conversation_attachment_owner ON files')
    op.drop_column('files', 'in_file_space')
    op.drop_column('memberships', 'chat_read_attachments')
    op.drop_column('memberships', 'chat_upload_to_space')
