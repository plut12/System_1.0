"""建立项目组、知识库授权和文档权限规则，按操作类型实施数据库行级访问控制。"""
from alembic import op

revision = 'k19a29000001'
down_revision = 'j08a28000001'
branch_labels = None
depends_on = None

TABLES = ["\nCREATE TABLE access_groups (\n\torg_id UUID NOT NULL, \n\tname TEXT NOT NULL, \n\tdescription TEXT DEFAULT '' NOT NULL, \n\tstatus TEXT DEFAULT 'active' NOT NULL, \n\tversion BIGINT DEFAULT '1' NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (org_id, id), \n\tUNIQUE (org_id, name), \n\tCHECK (status in ('active','disabled'))\n)\n\n", '\nCREATE TABLE access_group_members (\n\torg_id UUID NOT NULL, \n\tgroup_id UUID NOT NULL, \n\tmembership_id UUID NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (org_id, group_id, membership_id), \n\tFOREIGN KEY(org_id, group_id) REFERENCES access_groups (org_id, id), \n\tFOREIGN KEY(org_id, membership_id) REFERENCES memberships (org_id, id)\n)\n\n', 'CREATE INDEX ix_access_member_groups ON access_group_members (org_id, membership_id, group_id)', "\nCREATE TABLE knowledge_base_grants (\n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\torg_id UUID NOT NULL, \n\tkb_id UUID NOT NULL, \n\tmember_id UUID, \n\tgroup_id UUID, \n\tis_org BOOLEAN DEFAULT 'false' NOT NULL, \n\tprofile TEXT NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, kb_id) REFERENCES knowledge_bases (org_id, id), \n\tFOREIGN KEY(org_id, member_id) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, group_id) REFERENCES access_groups (org_id, id), \n\tCHECK (profile in ('retriever_v1','reader_v1','editor_v1','manager_v1')), \n\tCHECK ((member_id IS NOT NULL)::int + (group_id IS NOT NULL)::int + is_org::int = 1)\n)\n\n", 'CREATE INDEX ix_kb_grant_scope ON knowledge_base_grants (org_id, kb_id)', 'CREATE UNIQUE INDEX uq_kb_grant_group ON knowledge_base_grants (org_id, kb_id, group_id) WHERE group_id IS NOT NULL', 'CREATE UNIQUE INDEX uq_kb_grant_member ON knowledge_base_grants (org_id, kb_id, member_id) WHERE member_id IS NOT NULL', 'CREATE UNIQUE INDEX uq_kb_grant_org ON knowledge_base_grants (org_id, kb_id) WHERE is_org', "\nCREATE TABLE knowledge_document_caps (\n\tdocument_id UUID NOT NULL, \n\tid UUID NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\torg_id UUID NOT NULL, \n\tkb_id UUID NOT NULL, \n\tmember_id UUID, \n\tgroup_id UUID, \n\tis_org BOOLEAN DEFAULT 'false' NOT NULL, \n\tprofile TEXT NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(org_id, kb_id) REFERENCES knowledge_bases (org_id, id), \n\tFOREIGN KEY(org_id, member_id) REFERENCES memberships (org_id, id), \n\tFOREIGN KEY(org_id, group_id) REFERENCES access_groups (org_id, id), \n\tCHECK (profile in ('retriever_v1','reader_v1','editor_v1','manager_v1')), \n\tCHECK ((member_id IS NOT NULL)::int + (group_id IS NOT NULL)::int + is_org::int = 1), \n\tFOREIGN KEY(org_id, kb_id, document_id) REFERENCES knowledge_documents (org_id, knowledge_base_id, id), \n\tCHECK (not is_org and profile != 'manager_v1')\n)\n\n", 'CREATE INDEX ix_doc_cap_scope ON knowledge_document_caps (org_id, document_id)', 'CREATE UNIQUE INDEX uq_doc_cap_group ON knowledge_document_caps (org_id, document_id, group_id) WHERE group_id IS NOT NULL', 'CREATE UNIQUE INDEX uq_doc_cap_member ON knowledge_document_caps (org_id, document_id, member_id) WHERE member_id IS NOT NULL']

# 为文档建立组织内唯一键，并创建知识访问控制所需的数据结构。
def upgrade():
    op.execute('ALTER TABLE knowledge_documents ADD CONSTRAINT uq_knowledge_document_org UNIQUE(org_id,id)')
    for statement in TABLES:
        op.execute(statement)
    op.execute(SQL)


# 撤销本版本的访问策略并按依赖顺序拆除知识授权数据结构。
def downgrade():
    # 已使用新版安全规则时，由最新迁移拒绝降级。
    op.execute('DROP POLICY protocol_guard ON knowledge_jobs; DROP POLICY protected_file ON files')
    for table in ('knowledge_bases','knowledge_documents','knowledge_chunks'):
        for name in ('knowledge_read','knowledge_insert','knowledge_update','knowledge_delete'):
            op.execute(f'DROP POLICY {name} ON {table}')
    for table in ('knowledge_bases','knowledge_documents','files','memberships','membership_roles','role_permissions'):
        op.execute(f'DROP POLICY knowledge_lookup ON {table}')
    for table in ('knowledge_document_caps','knowledge_base_grants','access_group_members','access_groups'):
        op.execute(f'DROP TABLE {table}')
    for signature in ('kg_file(uuid,text)','kg_dependencies(jsonb,text)','kg_doc(uuid,text)','kg_kb(uuid,text)','kg_subject(uuid,uuid,boolean)','kg_permission(text)','kg_profile(text,text)'):
        op.execute(f'DROP FUNCTION public.{signature}')
    op.execute("""ALTER TABLE knowledge_jobs DROP CONSTRAINT knowledge_jobs_org_id_document_id_fkey;
      ALTER TABLE knowledge_jobs DROP CONSTRAINT knowledge_jobs_org_id_owner_id_fkey;
      ALTER TABLE knowledge_jobs ADD FOREIGN KEY(org_id,owner_id,document_id) REFERENCES knowledge_documents(org_id,owner_id,id);
      ALTER TABLE knowledge_jobs DROP COLUMN access_protocol;
      ALTER TABLE knowledge_documents DROP CONSTRAINT uq_knowledge_document_org;
      ALTER TABLE knowledge_documents DROP COLUMN acl_mode,DROP COLUMN acl_version,DROP COLUMN created_by;
      ALTER TABLE knowledge_bases DROP COLUMN acl_version;
      ALTER TABLE knowledge_bases DROP CONSTRAINT ck_kb_visibility;
      ALTER TABLE knowledge_bases ADD CONSTRAINT ck_kb_visibility CHECK(visibility IN ('private','organization'));
      ALTER TABLE files DROP COLUMN custodian_kb_id,DROP COLUMN knowledge_dependencies;
      DELETE FROM role_permissions WHERE permission_code IN ('rag:share','groups:manage','rag:govern');
      DELETE FROM permissions WHERE code IN ('rag:share','groups:manage','rag:govern');
      UPDATE memberships SET authz_version=authz_version+1;
    """)
    org="org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    member="nullif(current_setting('app.member_id',true),'')::uuid"
    op.execute(f"CREATE POLICY knowledge_scope ON knowledge_bases TO haigong_app USING ({org} AND (owner_id={member} OR visibility='organization')) WITH CHECK ({org} AND owner_id={member})")
    for table in ('knowledge_documents','knowledge_chunks'):
        op.execute(f"CREATE POLICY knowledge_scope ON {table} TO haigong_app USING ({org} AND EXISTS(SELECT 1 FROM knowledge_bases kb WHERE kb.org_id={table}.org_id AND kb.id={table}.knowledge_base_id AND (kb.owner_id={member} OR kb.visibility='organization'))) WITH CHECK ({org} AND EXISTS(SELECT 1 FROM knowledge_bases kb WHERE kb.org_id={table}.org_id AND kb.id={table}.knowledge_base_id AND kb.owner_id={member}))")

SQL = r'''
ALTER TABLE knowledge_bases DROP CONSTRAINT ck_kb_visibility;
ALTER TABLE knowledge_bases ADD CONSTRAINT ck_kb_visibility CHECK (visibility IN ('private','restricted','organization'));
ALTER TABLE knowledge_bases ADD COLUMN acl_version integer NOT NULL DEFAULT 1;
ALTER TABLE knowledge_documents ADD COLUMN acl_mode text NOT NULL DEFAULT 'inherit' CHECK (acl_mode IN ('inherit','restricted'));
ALTER TABLE knowledge_documents ADD COLUMN acl_version integer NOT NULL DEFAULT 1;
ALTER TABLE knowledge_documents ADD COLUMN created_by uuid;
UPDATE knowledge_documents SET created_by=owner_id;
ALTER TABLE knowledge_jobs DROP CONSTRAINT knowledge_jobs_org_id_owner_id_document_id_fkey;
ALTER TABLE knowledge_jobs ADD FOREIGN KEY(org_id,document_id) REFERENCES knowledge_documents(org_id,id);
ALTER TABLE knowledge_jobs ADD FOREIGN KEY(org_id,owner_id) REFERENCES memberships(org_id,id);
ALTER TABLE knowledge_jobs ADD COLUMN access_protocol integer NOT NULL DEFAULT 2;
ALTER TABLE files ADD COLUMN custodian_kb_id uuid;
ALTER TABLE files ADD COLUMN knowledge_dependencies jsonb NOT NULL DEFAULT '[]';
INSERT INTO knowledge_base_grants(id,org_id,kb_id,is_org,profile)
 SELECT gen_random_uuid(),org_id,id,true,'reader_v1' FROM knowledge_bases WHERE visibility='organization';
INSERT INTO permissions(code,name,module) VALUES
 ('rag:share','管理获授权知识库共享','知识库'),('groups:manage','管理项目组与成员','知识库'),('rag:govern','知识资产治理','知识库');
INSERT INTO role_permissions(org_id,role_id,permission_code)
 SELECT r.org_id,r.id,p.code FROM roles r CROSS JOIN permissions p
 WHERE r.is_builtin AND ((r.code='admin' AND p.code IN ('rag:share','groups:manage','rag:govern')) OR (r.code='member' AND p.code='rag:share'));
UPDATE memberships SET authz_version=authz_version+1;
DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='haigong_knowledge_guard') THEN CREATE ROLE haigong_knowledge_guard NOLOGIN; END IF; END $$;
GRANT USAGE ON SCHEMA public TO haigong_knowledge_guard;
GRANT SELECT ON access_groups,access_group_members,knowledge_base_grants,knowledge_document_caps TO haigong_knowledge_guard;
GRANT SELECT(id,org_id,owner_id,visibility,deleted_at) ON knowledge_bases TO haigong_knowledge_guard;
GRANT SELECT(id,org_id,knowledge_base_id,file_id,owner_id,acl_mode,status,active_version) ON knowledge_documents TO haigong_knowledge_guard;
GRANT SELECT(id,org_id,custodian_kb_id,owner_id,knowledge_dependencies,status) ON files TO haigong_knowledge_guard;
GRANT SELECT(id,org_id,user_id,status) ON memberships TO haigong_knowledge_guard;
GRANT SELECT(id,is_active) ON users TO haigong_knowledge_guard;
GRANT SELECT ON membership_roles,role_permissions TO haigong_knowledge_guard;

CREATE FUNCTION public.kg_permission(p text) RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path='' AS $$
 SELECT EXISTS(SELECT 1 FROM public.memberships m JOIN public.users u ON u.id=m.user_id
 JOIN public.membership_roles mr ON mr.org_id=m.org_id AND mr.membership_id=m.id
 JOIN public.role_permissions rp ON rp.org_id=mr.org_id AND rp.role_id=mr.role_id
 WHERE m.org_id=nullif(current_setting('app.org_id',true),'')::uuid
 AND m.id=nullif(current_setting('app.member_id',true),'')::uuid AND m.status='active' AND u.is_active AND rp.permission_code=p)
$$;
CREATE FUNCTION public.kg_profile(p text,a text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
 SELECT CASE p
 WHEN 'retriever_v1' THEN a=ANY(ARRAY['kb.view','doc.retrieve'])
 WHEN 'reader_v1' THEN a=ANY(ARRAY['kb.view','doc.retrieve','doc.preview','doc.download','doc.export'])
 WHEN 'editor_v1' THEN a=ANY(ARRAY['kb.view','doc.retrieve','doc.preview','doc.download','doc.export','doc.create','doc.update','doc.remove'])
 WHEN 'manager_v1' THEN a=ANY(ARRAY['kb.view','doc.retrieve','doc.preview','doc.download','doc.export','doc.create','doc.update','doc.remove','kb.update','acl.manage'])
 ELSE false END
$$;
CREATE FUNCTION public.kg_subject(m uuid,g uuid,o boolean) RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path='' AS $$
 SELECT o OR m=nullif(current_setting('app.member_id',true),'')::uuid OR EXISTS(
 SELECT 1 FROM public.access_group_members gm JOIN public.access_groups ag ON ag.org_id=gm.org_id AND ag.id=gm.group_id
 WHERE gm.org_id=nullif(current_setting('app.org_id',true),'')::uuid AND gm.group_id=g
 AND gm.membership_id=nullif(current_setting('app.member_id',true),'')::uuid AND ag.status='active'
 AND (gm.expires_at IS NULL OR gm.expires_at>clock_timestamp()))
$$;
CREATE FUNCTION public.kg_kb(k uuid,a text) RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path='' AS $$
 SELECT public.kg_permission('rag:read') AND
 (a NOT IN ('doc.create','doc.update','doc.remove','kb.update') OR public.kg_permission('rag:write')) AND
 (a!='acl.manage' OR public.kg_permission('rag:share')) AND EXISTS(
 SELECT 1 FROM public.knowledge_bases kb WHERE kb.id=k AND kb.org_id=nullif(current_setting('app.org_id',true),'')::uuid
 AND (kb.deleted_at IS NULL OR a IN ('doc.update','doc.remove')) AND (
 kb.owner_id=nullif(current_setting('app.member_id',true),'')::uuid OR
 (kb.visibility!='private' AND EXISTS(SELECT 1 FROM public.knowledge_base_grants gr
 WHERE gr.org_id=kb.org_id AND gr.kb_id=k AND (NOT gr.is_org OR kb.visibility='organization')
 AND (gr.expires_at IS NULL OR gr.expires_at>clock_timestamp())
 AND public.kg_subject(gr.member_id,gr.group_id,gr.is_org) AND public.kg_profile(gr.profile,a)))))
$$;
CREATE FUNCTION public.kg_doc(d uuid,a text) RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path='' AS $$
 SELECT EXISTS(SELECT 1 FROM public.knowledge_documents doc JOIN public.knowledge_bases kb ON kb.org_id=doc.org_id AND kb.id=doc.knowledge_base_id
 WHERE doc.id=d AND doc.org_id=nullif(current_setting('app.org_id',true),'')::uuid
 AND (doc.status!='deleted' OR a IN ('doc.update','doc.remove')) AND public.kg_kb(kb.id,a)
 AND (kb.owner_id=nullif(current_setting('app.member_id',true),'')::uuid OR doc.acl_mode='inherit' OR
 EXISTS(SELECT 1 FROM public.knowledge_document_caps cap WHERE cap.org_id=doc.org_id AND cap.document_id=d
 AND (cap.expires_at IS NULL OR cap.expires_at>clock_timestamp())
 AND public.kg_subject(cap.member_id,cap.group_id,false) AND public.kg_profile(cap.profile,a))))
$$;
CREATE FUNCTION public.kg_dependencies(deps jsonb,a text DEFAULT NULL) RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path='' AS $$
DECLARE dep jsonb; BEGIN
 IF jsonb_typeof(deps)!='array' THEN RETURN false; END IF;
 FOR dep IN SELECT * FROM jsonb_array_elements(deps) LOOP
  IF dep ? 'unknown' OR NOT public.kg_doc((dep->>'document_id')::uuid,coalesce(a,dep->>'usage','doc.retrieve')) THEN RETURN false; END IF;
  IF NOT EXISTS(SELECT 1 FROM public.knowledge_documents d WHERE d.id=(dep->>'document_id')::uuid AND d.org_id=nullif(current_setting('app.org_id',true),'')::uuid
    AND d.status!='deleted' AND d.active_version=(dep->>'document_version')::int) THEN RETURN false; END IF;
 END LOOP;
 RETURN true;
 EXCEPTION WHEN invalid_text_representation THEN RETURN false;
END $$;
CREATE FUNCTION public.kg_file(f uuid,a text) RETURNS boolean LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path='' AS $$
 SELECT EXISTS(SELECT 1 FROM public.files file WHERE file.id=f AND file.org_id=nullif(current_setting('app.org_id',true),'')::uuid
 AND file.status NOT IN ('deleted','deleting') AND public.kg_dependencies(file.knowledge_dependencies)
 AND (jsonb_array_length(file.knowledge_dependencies)=0 OR public.kg_dependencies(file.knowledge_dependencies,'doc.export'))
 AND ((file.custodian_kb_id IS NULL AND (file.owner_id=nullif(current_setting('app.member_id',true),'')::uuid OR public.kg_permission('files:read_all')))
 OR (file.custodian_kb_id IS NOT NULL AND EXISTS(SELECT 1 FROM public.knowledge_documents doc
 WHERE doc.org_id=file.org_id AND doc.file_id=file.id AND doc.knowledge_base_id=file.custodian_kb_id AND public.kg_doc(doc.id,a)))))
$$;
'''

# 分开创建策略，避免查询元数据时递归触发正文的访问策略。
def _policies():
    org = "org_id=nullif(current_setting('app.org_id',true),'')::uuid"
    for table in ('access_groups','access_group_members','knowledge_base_grants','knowledge_document_caps'):
        op.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE {table} FORCE ROW LEVEL SECURITY')
        op.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO haigong_app')
        op.execute(f'CREATE POLICY lookup_scope ON {table} TO haigong_knowledge_guard USING ({org})')
        manage = "public.kg_permission('groups:manage')" if table.startswith('access_') else "public.kg_kb(kb_id,'acl.manage')"
        op.execute(f'CREATE POLICY acl_read ON {table} FOR SELECT TO haigong_app USING ({org})')
        for command in ('INSERT','UPDATE','DELETE'):
            using = '' if command=='INSERT' else f'USING ({org} AND {manage})'
            check = '' if command=='DELETE' else f'WITH CHECK ({org} AND {manage})'
            op.execute(f'CREATE POLICY acl_{command.lower()} ON {table} FOR {command} TO haigong_app {using} {check}')
    for table in ('knowledge_bases','knowledge_documents','files','memberships','membership_roles','role_permissions'):
        op.execute(f'CREATE POLICY knowledge_lookup ON {table} TO haigong_knowledge_guard USING ({org})')
    for signature in ('kg_permission(text)','kg_subject(uuid,uuid,boolean)','kg_kb(uuid,text)','kg_doc(uuid,text)','kg_dependencies(jsonb,text)','kg_file(uuid,text)'):
        op.execute(f'ALTER FUNCTION public.{signature} OWNER TO haigong_knowledge_guard')
        op.execute(f'REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC')
        op.execute(f'GRANT EXECUTE ON FUNCTION public.{signature} TO haigong_app')
    for table in ('knowledge_bases','knowledge_documents','knowledge_chunks'):
        op.execute(f'DROP POLICY knowledge_scope ON {table}')
        read = "public.kg_kb(id,'kb.view')" if table=='knowledge_bases' else "public.kg_doc("+('id' if table=='knowledge_documents' else 'document_id')+",'doc.retrieve')"
        write = "public.kg_kb(id,'kb.update')" if table=='knowledge_bases' else "public.kg_kb(knowledge_base_id,'doc.create')" if table=='knowledge_documents' else "public.kg_doc(document_id,'doc.update')"
        op.execute(f'CREATE POLICY knowledge_read ON {table} FOR SELECT TO haigong_app USING ({org} AND ({read} OR {write}))')
        for command in ('INSERT','UPDATE','DELETE'):
            expr = f'({org} AND {write})'
            if table=='knowledge_bases' and command=='INSERT':
                expr=f"({org} AND owner_id=nullif(current_setting('app.member_id',true),'')::uuid AND public.kg_permission('rag:write'))"
            using='' if command=='INSERT' else f'USING {expr}'
            check='' if command=='DELETE' else f'WITH CHECK {expr}'
            op.execute(f'CREATE POLICY knowledge_{command.lower()} ON {table} FOR {command} TO haigong_app {using} {check}')
    op.execute("CREATE POLICY protected_file ON files AS RESTRICTIVE FOR SELECT TO haigong_app USING (public.kg_dependencies(knowledge_dependencies) AND (custodian_kb_id IS NULL OR public.kg_kb(custodian_kb_id,'doc.retrieve') OR public.kg_kb(custodian_kb_id,'doc.create')))")
    op.execute("CREATE POLICY protocol_guard ON knowledge_jobs AS RESTRICTIVE TO haigong_agent_dispatcher USING (current_setting('app.knowledge_protocol',true)='2') WITH CHECK (current_setting('app.knowledge_protocol',true)='2')")

_original_upgrade = upgrade
# 先运行上方保留的结构迁移，再安装依赖新表的访问策略。
def upgrade():
    _original_upgrade()
    _policies()
