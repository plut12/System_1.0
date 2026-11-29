"""在数据库发布结果时校验执行版本和租约，拦截过期执行者的写入。"""
from alembic import op

revision = 'k19a29000006'
down_revision = 'k19a29000005'
branch_labels = None
depends_on = None


# 为文档发布安装数据库触发器，使状态变更受发布条件约束。
def upgrade():
    op.execute("""CREATE FUNCTION public.kg_publication_guard() RETURNS trigger LANGUAGE plpgsql SET search_path='' AS $$
    BEGIN
      IF current_user!='haigong_app' OR NEW.active_version<=0 OR NEW.active_version=OLD.active_version THEN RETURN NEW; END IF;
      IF current_setting('app.knowledge_protocol',true) IS DISTINCT FROM '2' OR NOT public.kg_doc(NEW.id,'doc.update') OR NOT EXISTS(
        SELECT 1 FROM public.knowledge_jobs j WHERE j.org_id=NEW.org_id AND j.document_id=NEW.id
        AND j.owner_id=nullif(current_setting('app.member_id',true),'')::uuid
        AND j.document_version=NEW.active_version AND j.status='running' AND j.access_protocol=2
        AND j.lease_token::text=current_setting('app.knowledge_lease',true) AND j.lease_until>clock_timestamp()
        AND coalesce((j.options->>'knowledge_epoch')::bigint,0)=coalesce((SELECT epoch FROM public.knowledge_policy_states WHERE org_id=NEW.org_id),0)
      ) THEN RAISE EXCEPTION 'Knowledge publication authorization expired' USING ERRCODE='42501'; END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER knowledge_publication_guard BEFORE UPDATE OF active_version ON knowledge_documents
      FOR EACH ROW EXECUTE FUNCTION public.kg_publication_guard();""")


# 移除文档发布触发器及其数据库函数。
def downgrade():
    op.execute('DROP TRIGGER knowledge_publication_guard ON knowledge_documents; DROP FUNCTION public.kg_publication_guard()')
