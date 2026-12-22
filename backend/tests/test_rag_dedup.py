"""真实数据库与文件存储验证内容去重，解析/向量调用沿用受控模型。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument, KnowledgeJob
from app.modules.rag import ingestion
from app.workers import rag_worker
from tests.test_rag_pipeline import setup_rag as setup_rag, submit


def copy_file(client, file, name=None, content=None):
    """经真实上传取得新文件 ID；默认复制原件字节，可改名或修改正文。"""
    data = content if content is not None else client.get(f"/api/v1/files/{file['id']}/download").content
    response = client.post('/api/v1/files', files={'file': (name or file['name'], data, 'text/plain')})
    assert response.status_code == 201, response.text
    return response.json()


# 验证改名上传的相同内容复用已排队文档。
def test_same_content_renamed_upload_reuses_queued_document(setup_rag, owner_engine):
    env, _, member, kb, file, _ = setup_rag
    first = submit(member, kb, file)
    duplicate = copy_file(member, file, '改名规范.txt')
    second = submit(member, kb, duplicate)
    assert second['document_ids'] == first['document_ids']
    assert second['job_ids'] == first['job_ids']
    assert second['queued_count'] == 0 and second['reused_count'] == 1
    with Session(owner_engine) as db:
        assert db.scalar(select(func.count()).select_from(KnowledgeDocument).where(
            KnowledgeDocument.knowledge_base_id == UUID(kb['id']))) == 1
        assert db.scalar(select(func.count()).select_from(KnowledgeJob).where(
            KnowledgeJob.org_id == env.accounts['one_member'].org_id)) == 1


# 验证重复提交已就绪文档不会重新解析或嵌入，原有分块保留。
def test_ready_duplicate_skips_parser_embedding_and_preserves_chunks(setup_rag, owner_engine, monkeypatch):
    env, _, member, kb, file, engine = setup_rag
    first = submit(member, kb, file)
    assert asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    with Session(owner_engine) as db:
        before = set(db.scalars(select(KnowledgeChunk.id).where(KnowledgeChunk.document_id == UUID(first['document_ids'][0]))))
    # 若重复加入触发解析或嵌入，立即使测试失败。
    def unexpected(*args, **kwargs):
        raise AssertionError('重复加入不应重新解析或嵌入')
    monkeypatch.setattr(ingestion, 'parse_document', unexpected)
    monkeypatch.setattr(ingestion, 'embed', unexpected)
    for original in (file, copy_file(member, file, '规范副本.txt')):
        result = submit(member, kb, original)
        assert result['job_id'] == first['job_id']
        assert result['status'] == 'succeeded'
        assert result['queued_count'] == 0 and result['reused_count'] == 1
    assert not asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    with Session(owner_engine) as db:
        doc = db.get(KnowledgeDocument, UUID(first['document_ids'][0]))
        assert doc.version == doc.active_version == 1
        assert set(db.scalars(select(KnowledgeChunk.id).where(KnowledgeChunk.document_id == doc.id))) == before


# 验证批量内容去重及请求重放都返回完整的逐项结果。
def test_batch_content_dedup_and_request_replay_return_complete_result(setup_rag):
    _, _, member, kb, file, _ = setup_rag
    duplicate = copy_file(member, file)
    changed = copy_file(member, file, content='同名但内容不同的船舶检验要求。'.encode())
    body = {'knowledge_base_id': kb['id'], 'file_ids': [file['id'], duplicate['id'], changed['id']], 'client_request_id': str(uuid4())}
    first = member.post('/api/v1/rag/index-jobs', json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert len(result['document_ids']) == len(result['job_ids']) == 2
    assert result['queued_count'] == 2 and result['reused_count'] == 1
    assert member.post('/api/v1/rag/index-jobs', json=body).json() == result
    repeated = member.post('/api/v1/rag/index-jobs', json={**body, 'client_request_id': str(uuid4())}).json()
    assert repeated['document_ids'] == result['document_ids']
    assert repeated['queued_count'] == 0 and repeated['reused_count'] == 3
    assert member.get(f"/api/v1/rag/knowledge-bases/{kb['id']}/documents").json()['total'] == 2


# 验证去重机制仍允许显式重建与失败重试。
def test_explicit_rebuild_and_failed_retry_remain_available(setup_rag, monkeypatch):
    env, _, member, kb, file, engine = setup_rag
    first = submit(member, kb, file)
    asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    path = f"/api/v1/rag/documents/{first['document_ids'][0]}/retry"
    rebuild = member.post(path).json()
    assert rebuild['job_id'] != first['job_id'] and rebuild['queued_count'] == 1
    assert member.post(path).json()['job_id'] == rebuild['job_id']
    original_embed = ingestion.embed
    # 在受控模型调用中模拟超时，使文档进入可重试的失败状态。
    def failed(*args, **kwargs):
        raise ModelCallError('MODEL_TIMEOUT', 'timeout')
    monkeypatch.setattr(ingestion, 'embed', failed)
    asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    duplicate = submit(member, kb, copy_file(member, file))
    assert duplicate['job_id'] == rebuild['job_id'] and duplicate['queued_count'] == 0
    row = member.get(f"/api/v1/rag/knowledge-bases/{kb['id']}/documents").json()['items'][0]
    assert row['status'] == 'failed' and row['active_version'] == 1 and row['version'] == 2
    monkeypatch.setattr(ingestion, 'embed', original_embed)
    assert member.post(path).json()['queued_count'] == 1
    asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    row = member.get(f"/api/v1/rag/knowledge-bases/{kb['id']}/documents").json()['items'][0]
    assert row['version'] == row['active_version'] == 3 and row['status'] == 'ready'


# 验证并发提交相同内容只创建一个作业。
def test_concurrent_identical_content_creates_one_job(setup_rag):
    env, _, member, kb, file, _ = setup_rag
    duplicate = copy_file(member, file)
    clients = [env.client('one_member'), env.client('one_member')]
    barrier = Barrier(2)
    # 等待双方就绪后并发提交各自的文件，复现相同内容的竞争。
    def enqueue(index):
        barrier.wait(timeout=10)
        return submit(clients[index], kb, [file, duplicate][index])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(enqueue, range(2)))
    assert results[0]['job_id'] == results[1]['job_id']
    assert sum(row['queued_count'] for row in results) == 1
    assert sum(row['reused_count'] for row in results) == 1


# 验证队列满时可复用已有文档，新内容仍受准入限制。
def test_full_queue_allows_duplicates_but_rejects_new_content(setup_rag, monkeypatch):
    _, _, member, kb, file, _ = setup_rag
    monkeypatch.setattr(get_settings(), 'rag_queue_capacity', 1)
    first = submit(member, kb, file)
    assert submit(member, kb, copy_file(member, file))['job_id'] == first['job_id']
    changed = copy_file(member, file, content=b'different content')
    response = member.post('/api/v1/rag/index-jobs', json={'knowledge_base_id': kb['id'], 'file_ids': [changed['id']], 'client_request_id': str(uuid4())})
    assert response.status_code == 429, response.text


# 验证内容可复用时仍检查请求冲突和文件访问权限。
def test_duplicate_reuse_keeps_request_conflict_and_file_authorization(setup_rag):
    env, _, member, kb, file, _ = setup_rag
    submit(member, kb, file)
    duplicate = copy_file(member, file)
    request = str(uuid4())
    reused = submit(member, kb, duplicate, request)
    assert reused['queued_count'] == 0
    changed = copy_file(member, file, content=b'different content')
    response = member.post('/api/v1/rag/index-jobs', json={'knowledge_base_id': kb['id'], 'file_ids': [changed['id']], 'client_request_id': request})
    assert response.status_code == 409, response.text
    foreign = copy_file(env.client('two_member'), file, content=b'different content')
    response = member.post('/api/v1/rag/index-jobs', json={'knowledge_base_id': kb['id'], 'file_ids': [foreign['id']], 'client_request_id': str(uuid4())})
    assert response.status_code == 404


# 验证只在同一知识库内去重，且已删除的来源不能复用。
def test_dedup_scope_is_one_knowledge_base_and_deleted_source_is_not_reused(setup_rag):
    env, _, member, kb, file, engine = setup_rag
    first = submit(member, kb, file)
    asyncio.run(rag_worker.process_one(engine, env.accounts['one_member'].org_id))
    other_kb = member.post('/api/v1/rag/knowledge-bases', json={'name': '另一资料库', 'embedding_model_id': kb['embedding_model_id']}).json()
    assert submit(member, other_kb, file)['document_ids'] != first['document_ids']
    duplicate = copy_file(member, file)
    assert member.delete('/api/v1/files/' + file['id']).status_code == 200
    assert submit(member, kb, duplicate)['document_ids'] != first['document_ids']


# 验证已移除文档可重新添加，缺少内容哈希时按文件标识判断。
def test_removed_document_can_be_readded_and_missing_hash_uses_file_id(setup_rag, owner_engine):
    _, _, member, kb, file, _ = setup_rag
    first = submit(member, kb, file)
    assert member.delete(f"/api/v1/rag/documents/{first['document_ids'][0]}").status_code == 200
    restored = submit(member, kb, file)
    assert restored['queued_count'] == 1 and restored['document_ids'] == first['document_ids']
    duplicate = copy_file(member, file)
    with Session(owner_engine) as db, db.begin():
        db.execute(update(FileAsset).where(FileAsset.id.in_([UUID(file['id']), UUID(duplicate['id'])])).values(sha256=None))
    assert submit(member, kb, duplicate)['document_ids'] != restored['document_ids']
    assert submit(member, kb, file)['job_id'] == restored['job_id']
