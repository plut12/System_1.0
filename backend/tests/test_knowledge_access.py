"""验证项目组授权、文档权限上限和跨组织隔离能约束真实数据库查询及来源接口。"""
import asyncio
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import SessionFactory, set_memory_scope
from app.models.knowledge import KnowledgeDocument
from app.workers import rag_worker
from tests.test_rag_pipeline import setup_rag as _rag_fixture, submit

setup_rag = _rag_fixture

ROOT = '/api/v1/rag/access'


# 读取当前访问版本后更新共享规则，模拟授权范围变化。
def share(client, kb, grants, mode='restricted'):
    route = f"{ROOT}/knowledge-bases/{kb['id']}/acl"
    current = client.get(route)
    assert current.status_code == 200, current.text
    response = client.put(route, json={'expected_acl_version': current.json()['acl_version'], 'access_mode': mode, 'grants': grants})
    assert response.status_code == 200, response.text
    return response.json()


# 验证用户组权限取并集、文档限制作为上限且各操作入口一致。
def test_group_union_document_ceiling_and_action_routes(setup_rag, owner_engine):
    env, admin, owner, kb, original, engine = setup_rag
    upload = owner.post('/api/v1/files?custodian_kb_id='+kb['id'], files={'file': ('受控.txt', '救生艇项目组机密资料'.encode(), 'text/plain')})
    assert upload.status_code == 201, upload.text
    job = submit(owner, kb, upload.json())
    asyncio.run(rag_worker.process_one(engine, env.org_ids[0]))
    doc = job['document_ids'][0]
    group = admin.post(ROOT+'/groups', json={'name':'结构项目组','members':[{'membership_id':str(env.accounts['one_admin'].member_id)}]})
    assert group.status_code == 201, group.text
    grant = {'subject_type':'group','subject_id':group.json()['id'],'profile':'retriever_v1'}
    share(owner,kb,[grant])
    query={'query':'救生艇','knowledge_base_ids':[kb['id']]}
    result=admin.post('/api/v1/rag/query',json=query)
    assert result.status_code==200 and result.json()['hits'], result.text
    assert admin.get(f'/api/v1/rag/documents/{doc}/chunks').status_code==403
    assert admin.get(f'/api/v1/rag/documents/{doc}/download').status_code==403
    assert admin.get('/api/v1/files/'+upload.json()['id']+'/download').status_code==404
    from app.modules.agents import loop_tools
    from app.integrations.models import ModelCallError
    import pytest
    snapshot={'org_id':env.org_ids[0],'owner_id':env.accounts['one_member'].member_id}
    with pytest.raises(ModelCallError):
        loop_tools.read_file(snapshot,{'file_id':upload.json()['id']})
    grant['profile']='reader_v1'
    share(owner,kb,[grant])
    assert admin.get(f'/api/v1/rag/documents/{doc}/download').status_code==200
    restriction=f'{ROOT}/documents/{doc}/restriction'
    assert owner.put(restriction,json={'expected_acl_version':1,'acl_mode':'restricted','grants':[]}).status_code==200
    assert admin.post('/api/v1/rag/query',json=query).json()['hits']==[]
    assert admin.get('/api/v1/rag/knowledge-bases').json()['items'][0]['document_count']==0
    assert owner.get(f'/api/v1/rag/documents/{doc}/chunks').status_code==200
    # 即使服务漏用文档过滤条件，数据库行级策略仍会排除受限来源。
    with SessionFactory.begin() as db:
        set_memory_scope(db,env.org_ids[0],env.accounts['one_admin'].member_id)
        assert db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.id==UUID(doc))) is None


# 验证访问规则的并发版本、跨组织限制、过期和编辑者入库权限。
def test_acl_cas_cross_org_expiry_and_editor_ingestion(setup_rag, owner_engine):
    env, admin, owner, kb, original, engine = setup_rag
    member={'subject_type':'member','subject_id':str(env.accounts['one_admin'].member_id),'profile':'editor_v1'}
    config=share(owner,kb,[member])
    route=f"{ROOT}/knowledge-bases/{kb['id']}/acl"
    assert owner.put(route,json={'expected_acl_version':1,'access_mode':'private','grants':[]}).status_code==409
    foreign={**member,'subject_id':str(env.accounts['two_admin'].member_id)}
    assert owner.put(route,json={'expected_acl_version':config['acl_version'],'access_mode':'restricted','grants':[foreign]}).status_code==404
    upload=admin.post('/api/v1/files?custodian_kb_id='+kb['id'],files={'file':('协作.txt','协作者救生艇维护资料'.encode(),'text/plain')})
    assert upload.status_code==201,upload.text
    job=submit(admin,kb,upload.json())
    assert asyncio.run(rag_worker.process_one(engine,env.org_ids[0]))
    assert admin.get('/api/v1/rag/index-jobs/'+job['job_id']).json()['status']=='succeeded'
    with Session(owner_engine) as db:
        doc=db.get(KnowledgeDocument,UUID(job['document_ids'][0]))
        assert doc.owner_id==env.accounts['one_member'].member_id
        assert doc.created_by==env.accounts['one_admin'].member_id
    assert admin.delete('/api/v1/rag/knowledge-bases/'+kb['id']).status_code in (403,404)
    with Session(owner_engine) as db,db.begin():
        db.execute(text("UPDATE knowledge_base_grants SET expires_at=clock_timestamp()-interval '1 second' WHERE kb_id=:kb"),{'kb':kb['id']})
    assert admin.get('/api/v1/rag/knowledge-bases').json()['total']==0
    assert admin.get('/api/v1/files/'+upload.json()['id']+'/download').status_code==404


# 验证知识访问范围与用户组管理权限分别生效。
def test_scope_and_group_management_permissions(setup_rag):
    env, admin, owner, kb, original, engine = setup_rag
    assert owner.post(ROOT+'/groups',json={'name':'不能越权'}).status_code==403
    other=env.client('two_admin')
    assert other.get(f"{ROOT}/knowledge-bases/{kb['id']}/acl").status_code==404
    with SessionFactory.begin() as db:
        assert not db.scalar(select(text("public.kg_kb(:kb,'kb.view')")).params(kb=kb['id']))


# 验证降低范围后不能借生成结果或导入来源重新获得访问。
def test_reduction_generation_and_source_import_cannot_launder_access(setup_rag):
    from app.integrations.models import ModelCallError
    from app.services.knowledge_access import check_run_sources, state
    import pytest
    env, admin, owner, kb, original, engine = setup_rag
    upload=owner.post('/api/v1/files?custodian_kb_id='+kb['id'],files={'file':('隔离.txt','不可导出项目资料'.encode(),'text/plain')})
    job=submit(owner,kb,upload.json())
    asyncio.run(rag_worker.process_one(engine,env.org_ids[0]))
    grant={'subject_type':'member','subject_id':str(env.accounts['one_admin'].member_id),'profile':'reader_v1'}
    share(owner,kb,[grant])
    with SessionFactory.begin() as db:
        set_memory_scope(db,env.org_ids[0],env.accounts['one_admin'].member_id)
        initial=state(db,env.org_ids[0])['epoch']
    # 仅新增授权时，不使正在进行的知识执行失效。
    group=admin.post(ROOT+'/groups',json={'name':'仅新增的组','members':[]})
    assert group.status_code==201
    with SessionFactory.begin() as db:
        set_memory_scope(db,env.org_ids[0],env.accounts['one_admin'].member_id)
        assert state(db,env.org_ids[0])['epoch']==initial
    dependencies=[{'document_id':job['document_ids'][0],'document_version':1,'usage':'doc.retrieve'}]
    check_run_sources(env.org_ids[0],env.accounts['one_admin'].member_id,dependencies,initial)
    grant['profile']='retriever_v1'
    share(owner,kb,[grant])
    target=admin.post('/api/v1/rag/knowledge-bases',json={'name':'导入目标','embedding_model_id':kb['embedding_model_id']}).json()
    denied=admin.post('/api/v1/rag/index-jobs',json={'knowledge_base_id':target['id'],'file_ids':[upload.json()['id']],'client_request_id':str(uuid4())})
    assert denied.status_code==404,denied.text
    grant['profile']='reader_v1'
    share(owner,kb,[grant])
    with pytest.raises(ModelCallError,match='KNOWLEDGE_ACCESS_REVOKED|资料来源'):
        check_run_sources(env.org_ids[0],env.accounts['one_admin'].member_id,dependencies,initial)
    # 权限解释只返回元数据，即使目标成员没有资源访问权也可解释原因。
    explain=owner.get(f"{ROOT}/knowledge-bases/{kb['id']}/acl/explain",params={'membership_id':str(env.accounts['one_auditor'].member_id)})
    assert explain.status_code==200 and explain.json()['effective_actions']==[]


# 验证数据库阻止没有有效租约的发布与旧协议调度。
def test_database_blocks_unleased_publication_and_legacy_dispatch(setup_rag):
    import pytest
    from sqlalchemy.exc import DBAPIError
    env, admin, owner, kb, original, dispatcher = setup_rag
    job=submit(owner,kb,original)
    with dispatcher.begin() as db:
        assert db.scalar(text('SELECT count(*) FROM knowledge_jobs WHERE id=:id'),{'id':job['job_id']})==0
    with pytest.raises(DBAPIError):
        with SessionFactory.begin() as db:
            set_memory_scope(db,env.org_ids[0],env.accounts['one_member'].member_id)
            db.execute(text('UPDATE knowledge_documents SET active_version=1 WHERE id=:id'),{'id':job['document_ids'][0]})


# 验证初始文档限制在首次发布前已生效。
def test_initial_restriction_precedes_first_publication(setup_rag):
    env, admin, owner, kb, original, dispatcher=setup_rag
    share(owner,kb,[{'subject_type':'member','subject_id':str(env.accounts['one_admin'].member_id),'profile':'reader_v1'}])
    uploaded=owner.post('/api/v1/files?custodian_kb_id='+kb['id'],files={'file':('首次即受限.txt','首次发布即需要隔离'.encode(),'text/plain')})
    job=owner.post('/api/v1/rag/index-jobs',json={'knowledge_base_id':kb['id'],'file_ids':[uploaded.json()['id']], 'client_request_id':str(uuid4()),'initial_restricted':True})
    assert job.status_code==200,job.text
    assert asyncio.run(rag_worker.process_one(dispatcher,env.org_ids[0]))
    assert owner.get('/api/v1/rag/index-jobs/'+job.json()['job_id']).json()['status']=='succeeded'
    assert admin.get('/api/v1/rag/knowledge-bases/'+kb['id']+'/documents').json()['total']==0
    assert admin.get('/api/v1/files/'+uploaded.json()['id']+'/download').status_code==404


# 验证所有者停用后索引会退出，清理时无需读取私有正文。
def test_disabled_owner_index_retires_and_purge_needs_no_private_body(setup_rag, owner_engine):
    from app.models.entities import Membership
    env, admin, owner, kb, original, dispatcher=setup_rag
    job=submit(owner,kb,original)
    with Session(owner_engine) as db,db.begin():
        db.get(Membership,env.accounts['one_member'].member_id).status='disabled'
    assert asyncio.run(rag_worker.process_one(dispatcher,env.org_ids[0]))
    with Session(owner_engine) as db,db.begin():
        from app.models.knowledge import KnowledgeJob
        assert db.get(KnowledgeJob,UUID(job['job_id'])).status=='failed'
        db.get(Membership,env.accounts['one_member'].member_id).status='active'
    submitted=owner.post('/api/v1/rag/documents/'+job['document_ids'][0]+'/retry')
    assert submitted.status_code==200,submitted.text
    assert asyncio.run(rag_worker.process_one(dispatcher,env.org_ids[0]))
    assert owner.delete('/api/v1/rag/knowledge-bases/'+kb['id']).status_code==200
    with Session(owner_engine) as db,db.begin():
        db.get(Membership,env.accounts['one_member'].member_id).status='disabled'
    assert asyncio.run(rag_worker.process_one(dispatcher,env.org_ids[0]))
    with Session(owner_engine) as db:
        purges=list(db.scalars(select(KnowledgeJob).where(KnowledgeJob.org_id==env.org_ids[0],KnowledgeJob.kind=='purge',KnowledgeJob.status=='succeeded')))
        assert purges
