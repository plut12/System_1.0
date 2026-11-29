"""模型提供方式、生成参数与重排序分类。"""
from alembic import op
import sqlalchemy as sa

revision = "d42b02000001"
down_revision = "c31a01000001"
branch_labels = None
depends_on = None


# 增加 Ollama/API 协议及模型生成参数；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    # 历史配置按原有 API 行为保留，不根据地址猜测提供方。
    op.add_column("model_configs", sa.Column("provider", sa.Text(), nullable=False, server_default="api"))
    op.add_column("model_configs", sa.Column("temperature", sa.Float(), nullable=False, server_default="0.3"))
    op.add_column("model_configs", sa.Column("max_tokens", sa.Integer(), nullable=False, server_default="4096"))
    op.drop_constraint("ck_model_config_type", "model_configs", type_="check")
    op.create_check_constraint("ck_model_config_type", "model_configs", "model_type in ('chat','embedding','rerank')")
    op.create_check_constraint("ck_model_config_provider", "model_configs", "provider in ('ollama','api')")
    op.create_check_constraint("ck_model_temperature", "model_configs", "temperature >= 0 and temperature <= 2")
    op.create_check_constraint("ck_model_max_tokens", "model_configs", "max_tokens >= 1 and max_tokens <= 131072")


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    # 存在重排序配置时由旧约束拒绝回退，防止静默删除用户配置。
    op.drop_constraint("ck_model_config_type", "model_configs", type_="check")
    op.create_check_constraint("ck_model_config_type", "model_configs", "model_type in ('chat','embedding')")
    for constraint in ("ck_model_config_provider", "ck_model_temperature", "ck_model_max_tokens"):
        op.drop_constraint(constraint, "model_configs", type_="check")
    for column in ("max_tokens", "temperature", "provider"):
        op.drop_column("model_configs", column)
