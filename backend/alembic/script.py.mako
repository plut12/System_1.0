## 生成 Alembic 迁移脚本的版本标识、前置版本以及升级和回滚函数。
"""${message}"""
from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


# 按本版本生成的操作将数据库升级到当前修订。
def upgrade():
    ${upgrades if upgrades else "pass"}


# 执行本版本定义的回退操作，目标为 down_revision 指向的修订。
def downgrade():
    ${downgrades if downgrades else "pass"}
