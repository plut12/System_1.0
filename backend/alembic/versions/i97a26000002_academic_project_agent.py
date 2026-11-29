"""将写作项目绑定到选定的专家，使内置和自定义学术专家都能关联项目。"""
from alembic import op
import sqlalchemy as sa

revision = 'i97a26000002'
down_revision = 'i97a26000001'
branch_labels = None
depends_on = None


# 给写作项目增加可选专家，并通过组织与专家的组合外键限制关联范围。
def upgrade():
    op.add_column('writing_projects', sa.Column('agent_id', sa.UUID(), nullable=True))
    op.create_foreign_key('fk_writing_project_agent', 'writing_projects', 'agents', ['org_id', 'agent_id'], ['org_id', 'id'])
    op.create_index('ix_writing_projects_agent', 'writing_projects', ['org_id', 'agent_id'])
    op.execute("UPDATE writing_projects p SET agent_id=a.id FROM agents a WHERE a.org_id=p.org_id AND a.key='academic-' || p.task")


# 依次移除项目专家索引、外键和关联列。
def downgrade():
    op.drop_index('ix_writing_projects_agent', table_name='writing_projects')
    op.drop_constraint('fk_writing_project_agent', 'writing_projects', type_='foreignkey')
    op.drop_column('writing_projects', 'agent_id')
