"""Register the sandbox permission for upgrades that do not rerun bootstrap."""
from alembic import op

revision = 'u41c10000012'
down_revision = 'u41c10000011'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        INSERT INTO public.permissions(code, name, module)
        VALUES ('execution:sandbox_run', '执行组织已启用的隔离计算', '智能体')
        ON CONFLICT (code) DO NOTHING
    """)


def downgrade():
    # The catalog entry may predate this revision and have live role references.
    # Retaining it confers no authorization and avoids removing operator-owned grants.
    pass
