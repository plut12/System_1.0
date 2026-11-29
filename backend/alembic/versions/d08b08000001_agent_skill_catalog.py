"""建立组织内可编辑的 Agent、Skill 定义和关联表，通过行级策略约束管理操作。"""
from alembic import op

revision = 'd08b08000001'
down_revision = 'c97a07000001'
branch_labels = None
depends_on = None


# 增加 Agent/Skill 定义、关联及管理隔离策略；由 Alembic 版本链执行，注释不改变已有迁移语义。
def upgrade():
    op.execute("\nCREATE TABLE agents (\n\texecutor_key TEXT DEFAULT 'manuscript' NOT NULL, \n\texecutor_version INTEGER DEFAULT '1' NOT NULL, \n\tsubtitle TEXT DEFAULT '' NOT NULL, \n\tcategory TEXT DEFAULT '内容创作' NOT NULL, \n\ticon TEXT DEFAULT 'file-pen' NOT NULL, \n\ttags JSONB DEFAULT '[]'::jsonb NOT NULL, \n\tabilities JSONB DEFAULT '[]'::jsonb NOT NULL, \n\texamples JSONB DEFAULT '[]'::jsonb NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\torg_id UUID NOT NULL, \n\tkey TEXT NOT NULL, \n\tname TEXT NOT NULL, \n\tdescription TEXT DEFAULT '' NOT NULL, \n\tinstructions TEXT DEFAULT '' NOT NULL, \n\tversion INTEGER DEFAULT '1' NOT NULL, \n\tis_visible BOOLEAN DEFAULT 'true' NOT NULL, \n\tis_enabled BOOLEAN DEFAULT 'false' NOT NULL, \n\tis_builtin BOOLEAN DEFAULT 'false' NOT NULL, \n\tcreated_by UUID, \n\tupdated_by UUID, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tdeleted_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_agents_org_id UNIQUE (org_id, id), \n\tCONSTRAINT uq_agents_key UNIQUE (org_id, key), \n\tFOREIGN KEY(org_id, created_by) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, updated_by) REFERENCES memberships (org_id, id), \n\tCONSTRAINT ck_agents_key CHECK (key ~ '^[a-z][a-z0-9_-]{1,63}$'), \n\tCONSTRAINT ck_agents_version CHECK (version >= 1), \n\tCONSTRAINT ck_agents_name CHECK (length(name) between 1 and 64), \n\tCONSTRAINT ck_agents_executor_version CHECK (executor_version >= 1), \n\tCONSTRAINT ck_agents_metadata CHECK (jsonb_typeof(tags)='array' AND jsonb_typeof(abilities)='array' AND jsonb_typeof(examples)='array'), \n\tFOREIGN KEY(org_id) REFERENCES organizations (id)\n)\n\n")
    op.execute('CREATE INDEX ix_agents_catalog ON agents (org_id, is_visible, is_enabled) WHERE deleted_at is null')
    op.execute('CREATE INDEX ix_agents_created_by ON agents (org_id, created_by)')
    op.execute('CREATE INDEX ix_agents_updated_by ON agents (org_id, updated_by)')
    op.execute("\nCREATE TABLE skills (\n\tstage TEXT DEFAULT 'custom' NOT NULL, \n\tinput_schema JSONB DEFAULT '{}'::jsonb NOT NULL, \n\toutput_schema JSONB DEFAULT '{}'::jsonb NOT NULL, \n\ttool_names JSONB DEFAULT '[]'::jsonb NOT NULL, \n\trequired_permissions JSONB DEFAULT '[]'::jsonb NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\torg_id UUID NOT NULL, \n\tkey TEXT NOT NULL, \n\tname TEXT NOT NULL, \n\tdescription TEXT DEFAULT '' NOT NULL, \n\tinstructions TEXT DEFAULT '' NOT NULL, \n\tversion INTEGER DEFAULT '1' NOT NULL, \n\tis_visible BOOLEAN DEFAULT 'true' NOT NULL, \n\tis_enabled BOOLEAN DEFAULT 'false' NOT NULL, \n\tis_builtin BOOLEAN DEFAULT 'false' NOT NULL, \n\tcreated_by UUID, \n\tupdated_by UUID, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tdeleted_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_skills_org_id UNIQUE (org_id, id), \n\tCONSTRAINT uq_skills_key UNIQUE (org_id, key), \n\tFOREIGN KEY(org_id, created_by) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, updated_by) REFERENCES memberships (org_id, id), \n\tCONSTRAINT ck_skills_key CHECK (key ~ '^[a-z][a-z0-9_-]{1,63}$'), \n\tCONSTRAINT ck_skills_version CHECK (version >= 1), \n\tCONSTRAINT ck_skills_name CHECK (length(name) between 1 and 64), \n\tCONSTRAINT ck_skills_stage CHECK (stage in ('planning','drafting','reviewing','custom')), \n\tCONSTRAINT ck_skills_schema CHECK (jsonb_typeof(input_schema)='object' AND jsonb_typeof(output_schema)='object' AND jsonb_typeof(tool_names)='array' AND jsonb_typeof(required_permissions)='array'), \n\tFOREIGN KEY(org_id) REFERENCES organizations (id)\n)\n\n")
    op.execute('CREATE INDEX ix_skills_catalog ON skills (org_id, is_visible, is_enabled) WHERE deleted_at is null')
    op.execute('CREATE INDEX ix_skills_created_by ON skills (org_id, created_by)')
    op.execute('CREATE INDEX ix_skills_updated_by ON skills (org_id, updated_by)')
    op.execute('\nCREATE TABLE agent_skills (\n\torg_id UUID NOT NULL, \n\tagent_id UUID NOT NULL, \n\tskill_id UUID NOT NULL, \n\tposition INTEGER NOT NULL, \n\tPRIMARY KEY (org_id, agent_id, skill_id), \n\tFOREIGN KEY(org_id, agent_id) REFERENCES agents (org_id, id), \n\tFOREIGN KEY(org_id, skill_id) REFERENCES skills (org_id, id), \n\tCONSTRAINT uq_agent_skill_position UNIQUE (org_id, agent_id, position), \n\tCONSTRAINT ck_agent_skill_position CHECK (position >= 0 and position < 20)\n)\n\n')
    op.execute('CREATE INDEX ix_agent_skills_skill ON agent_skills (org_id, skill_id)')
    op.execute("INSERT INTO skills (id,org_id,key,name,stage,description,instructions,is_enabled,is_visible,is_builtin) SELECT gen_random_uuid(),o.id,'manuscript-plan','文稿提纲规划','planning','整理写作目标、读者和证据，规划文稿章节。','围绕写作目的、读者和参考事实组织提纲，确保各章节职责清晰，避免重复。',true,true,true FROM organizations o")
    op.execute("INSERT INTO skills (id,org_id,key,name,stage,description,instructions,is_enabled,is_visible,is_builtin) SELECT gen_random_uuid(),o.id,'manuscript-draft','文稿正文起草','drafting','按提纲起草段落、列表和普通表格。','按提纲组织完整内容，优先使用参考材料中的事实，缺少依据的内容明确写待核实。',true,true,true FROM organizations o")
    op.execute("INSERT INTO skills (id,org_id,key,name,stage,description,instructions,is_enabled,is_visible,is_builtin) SELECT gen_random_uuid(),o.id,'manuscript-review','文稿审校修订','reviewing','检查逻辑、措辞、重复和待核实内容。','核对事实来源、逻辑与表达，删除重复和空话，保留必要的待核实提示。',true,true,true FROM organizations o")
    op.execute('INSERT INTO agents (id,org_id,key,name,subtitle,category,icon,description,tags,abilities,examples,is_builtin,is_enabled,instructions) SELECT gen_random_uuid(),o.id,\'manuscript\',\'文稿生成\',\'从写作要求到完整文稿\',\'内容创作\',\'file-pen\',\'梳理提纲、起草正文并审校修订，生成可编辑 DOCX 和 PDF。支持在会话中继续提出修改要求。\',\'["报告与方案", "总结与发言稿", "DOCX / PDF"]\'::jsonb,\'["围绕目的、读者和参考材料规划提纲", "起草段落、列表与普通表格，检查逻辑和待核实内容", "接续上一轮终稿修订，并导出 DOCX 与 PDF"]\'::jsonb,\'["帮我写一份海工项目阶段工作总结，重点说明已完成事项、问题和下一阶段安排。", "根据我提供的事实材料，起草一份面向项目负责人的实施方案。", "帮我准备一篇简洁的项目汇报发言稿，缺少数据的地方标记待核实。"]\'::jsonb,true,true,\'忠实于已提供材料，保持正式、清晰的中文表达。\' FROM organizations o')
    op.execute("INSERT INTO agent_skills (org_id,agent_id,skill_id,position) SELECT a.org_id,a.id,s.id,0 FROM agents a JOIN skills s ON s.org_id=a.org_id WHERE a.key='manuscript' AND s.key='manuscript-plan'")
    op.execute("INSERT INTO agent_skills (org_id,agent_id,skill_id,position) SELECT a.org_id,a.id,s.id,1 FROM agents a JOIN skills s ON s.org_id=a.org_id WHERE a.key='manuscript' AND s.key='manuscript-draft'")
    op.execute("INSERT INTO agent_skills (org_id,agent_id,skill_id,position) SELECT a.org_id,a.id,s.id,2 FROM agents a JOIN skills s ON s.org_id=a.org_id WHERE a.key='manuscript' AND s.key='manuscript-review'")
    op.execute('ALTER TABLE conversations DROP CONSTRAINT ck_conversation_agent')
    op.execute('ALTER TABLE conversations ADD CONSTRAINT fk_conversation_agent FOREIGN KEY (org_id,agent_key) REFERENCES agents (org_id,key)')
    op.execute('CREATE INDEX ix_conversations_agent ON conversations (org_id,agent_key)')
    op.execute('ALTER TABLE agent_runs ADD COLUMN agent_id UUID')
    op.execute("ALTER TABLE agent_runs ADD COLUMN definition_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb")
    op.execute('UPDATE agent_runs r SET agent_id=a.id FROM agents a WHERE a.org_id=r.org_id AND a.key=r.agent_key')
    op.execute('ALTER TABLE agent_runs ADD CONSTRAINT fk_agent_run_definition FOREIGN KEY (org_id,agent_id) REFERENCES agents (org_id,id)')
    op.execute('CREATE INDEX ix_agent_runs_definition ON agent_runs (org_id,agent_id)')
    op.execute("INSERT INTO permissions (code,name,module) VALUES ('agents:manage','管理智能体定义与显示开关','智能体'),('skills:manage','管理 Skill 定义与显示开关','智能体'),('skills:use','查看和使用组织 Skill','智能体') ON CONFLICT (code) DO NOTHING")
    op.execute("INSERT INTO role_permissions (org_id,role_id,permission_code) SELECT r.org_id,r.id,p.code FROM roles r CROSS JOIN permissions p WHERE r.is_builtin AND ((r.code='admin' AND p.code IN ('agents:manage','skills:manage','skills:use')) OR (r.code='member' AND p.code='skills:use')) ON CONFLICT DO NOTHING")
    op.execute('UPDATE memberships SET authz_version=authz_version+1')
    op.execute('ALTER TABLE agents ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agents FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY definition_read ON agents FOR SELECT USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid)")
    op.execute("CREATE POLICY definition_manage ON agents FOR ALL USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM membership_roles mr JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id JOIN users u ON u.id=m.user_id WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM membership_roles mr JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id JOIN users u ON u.id=m.user_id WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active))")
    op.execute('GRANT SELECT,INSERT,UPDATE ON agents TO haigong_app')
    op.execute('ALTER TABLE skills ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE skills FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY definition_read ON skills FOR SELECT USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid)")
    op.execute("CREATE POLICY definition_manage ON skills FOR ALL USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM membership_roles mr JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id JOIN users u ON u.id=m.user_id WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM membership_roles mr JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id JOIN users u ON u.id=m.user_id WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active))")
    op.execute('GRANT SELECT,INSERT,UPDATE ON skills TO haigong_app')
    op.execute('ALTER TABLE agent_skills ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE agent_skills FORCE ROW LEVEL SECURITY')
    op.execute("CREATE POLICY definition_read ON agent_skills FOR SELECT USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid)")
    op.execute("CREATE POLICY definition_manage ON agent_skills FOR ALL USING (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM membership_roles mr JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id JOIN users u ON u.id=m.user_id WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active)) WITH CHECK (org_id=nullif(current_setting('app.org_id',true),'')::uuid AND EXISTS (SELECT 1 FROM membership_roles mr JOIN roles r ON r.org_id=mr.org_id AND r.id=mr.role_id JOIN memberships m ON m.org_id=mr.org_id AND m.id=mr.membership_id JOIN users u ON u.id=m.user_id WHERE mr.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND mr.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND r.code='admin' AND r.is_builtin AND m.status='active' AND u.is_active))")
    op.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON agent_skills TO haigong_app')


# 按依赖顺序撤销本版本新增的结构或授权；回退可能丢失该版本持久化的数据。
def downgrade():
    # 存在自定义 Agent 会话时阻止降级，保留历史会话对定义的引用。
    op.execute("ALTER TABLE conversations ADD CONSTRAINT ck_conversation_agent CHECK (agent_key IS NULL OR agent_key='manuscript')")
    op.execute('DROP INDEX ix_agent_runs_definition')
    op.execute('ALTER TABLE agent_runs DROP CONSTRAINT fk_agent_run_definition')
    op.execute('ALTER TABLE agent_runs DROP COLUMN definition_snapshot')
    op.execute('ALTER TABLE agent_runs DROP COLUMN agent_id')
    op.execute('DROP INDEX ix_conversations_agent')
    op.execute('ALTER TABLE conversations DROP CONSTRAINT fk_conversation_agent')
    op.execute('DROP TABLE agent_skills')
    op.execute('DROP TABLE skills')
    op.execute('DROP TABLE agents')
    op.execute("DELETE FROM role_permissions WHERE permission_code IN ('agents:manage','skills:manage','skills:use')")
    op.execute("DELETE FROM permissions WHERE code IN ('agents:manage','skills:manage','skills:use')")
    op.execute('UPDATE memberships SET authz_version=authz_version+1')
