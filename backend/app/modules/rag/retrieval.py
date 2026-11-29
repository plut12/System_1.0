"""SQL 授权 -> 并行 BM25/向量召回 -> RRF -> 重排 -> SQL 复核。"""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import replace
from threading import BoundedSemaphore, Lock
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import select, func

from app.core.errors import fail
from app.core.config import get_settings
from app.integrations.models import ModelCallError, embed, rerank
from app.integrations.vector import MilvusVectorStore
from app.models.entities import FileAsset
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.modules.base import ExecutionScope
from app.modules.contracts import RetrievalHit
from app.modules.rag import catalog, model_access, ranking
from app.services.knowledge_access import doc_predicate
from app.modules.rag.contracts import Citation, RetrievalRequest, RetrievalResult

_executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix='rag-recall')
_slots = BoundedSemaphore(get_settings().rag_retrieval_concurrency)


def live_candidate_ids(scope: ExecutionScope, ids: list[UUID], candidates: list[dict]) -> set[str]:
    """只复核候选标识，无需重新读取授权范围内所有分块的正文。"""
    with catalog.scoped(scope) as db:
        from app.services.authorization import organization_lock
        organization_lock(db, scope.org_id, shared=True)
        catalog.selected(db, scope, ids)
        if not candidates:
            return set()
        query = select(KnowledgeChunk.id).join(KnowledgeDocument,
            (KnowledgeChunk.org_id == KnowledgeDocument.org_id) & (KnowledgeChunk.document_id == KnowledgeDocument.id)
            & (KnowledgeChunk.document_version == KnowledgeDocument.active_version)).join(FileAsset,
            (FileAsset.org_id == KnowledgeDocument.org_id) & (FileAsset.id == KnowledgeDocument.file_id)).where(
            KnowledgeChunk.org_id == scope.org_id, KnowledgeChunk.knowledge_base_id.in_(ids),
            KnowledgeChunk.id.in_([UUID(item['chunk_id']) for item in candidates]),
            KnowledgeDocument.status != 'deleted', KnowledgeDocument.active_version > 0,
            FileAsset.status == 'ready', doc_predicate())
        return {str(ident) for ident in db.scalars(query)}


# 按 SQL 权限、原件 ready 状态和当前发布版本取正文，并分组解析模型配置。
def live_chunks(scope: ExecutionScope, ids: list[UUID]) -> tuple:
    with catalog.scoped(scope) as db:
        from app.services.authorization import organization_lock
        organization_lock(db, scope.org_id, shared=True)
        bases = catalog.selected(db, scope, ids)
        query = select(KnowledgeChunk, KnowledgeDocument, FileAsset).join(KnowledgeDocument,
            (KnowledgeChunk.org_id == KnowledgeDocument.org_id) & (KnowledgeChunk.document_id == KnowledgeDocument.id)
            & (KnowledgeChunk.document_version == KnowledgeDocument.active_version)).join(FileAsset,
            (FileAsset.org_id == KnowledgeDocument.org_id) & (FileAsset.id == KnowledgeDocument.file_id)).where(
            KnowledgeChunk.org_id == scope.org_id, KnowledgeChunk.knowledge_base_id.in_(ids),
            KnowledgeDocument.status != 'deleted', KnowledgeDocument.active_version > 0, FileAsset.status == 'ready', doc_predicate())
        rows = db.execute(query.order_by(KnowledgeChunk.document_id, KnowledgeChunk.position).limit(20001)).all()
        if len(rows) > 20000:
            fail(422, 'RAG_SCOPE_TOO_LARGE', '当前检索范围超过两万个片段，请缩小知识库范围')
        chunks, groups = [], {}
        for chunk, doc, file in rows:
            chunks.append({'chunk_id': str(chunk.id), 'document_id': str(doc.id), 'document_version': chunk.document_version,
                'knowledge_base_id': str(doc.knowledge_base_id), 'file_id': str(file.id), 'filename': file.name,
                'text': chunk.content, 'position': chunk.position, 'chapter_path': chunk.chapter_path,
                'page': chunk.page, 'locator': chunk.locator})
            snapshot = doc.embedding_snapshot
            key = snapshot.get('profile')
            if not key:
                continue
            if key not in groups:
                try:
                    conn, error = model_access.connection(db, scope.org_id, snapshot), None
                except ModelCallError as exc:
                    conn, error = None, exc.code
                groups[key] = {'snapshot': dict(snapshot), 'connection': conn, 'error': error, 'documents': {}, 'kb_ids': set()}
            groups[key]['documents'][doc.id] = doc.active_version
            groups[key]['kb_ids'].add(doc.knowledge_base_id)
        rerank_ids = {kb.rerank_model_id for kb in bases}
        reranker, rerank_error = None, None
        if len(rerank_ids) == 1 and next(iter(rerank_ids)):
            try:
                model = catalog.configured_model(db, scope, next(iter(rerank_ids)), 'rerank')
                reranker = model_access.connection(db, scope.org_id, model_access.stamp(model), 'rerank')
            except Exception:
                rerank_error = 'RERANK_MODEL_UNAVAILABLE'
        elif any(rerank_ids):
            rerank_error = 'RERANK_MIXED_CONFIG'
        return chunks, groups, reranker, rerank_error


# 仅查询已授权知识库和文档版本，故障返回安全降级码。
def vector_search(scope: ExecutionScope, query: str, group: dict, limit: int) -> tuple[list[str], str | None]:
    if group['error']:
        return [], group['error']
    store = None
    try:
        vector = embed(group['connection'], [query])[0]
        store = MilvusVectorStore(group['snapshot']['profile'], group['snapshot']['dimension'])
        values = store.search(scope.org_id, list(group['kb_ids']), vector, limit, document_versions=group['documents'])
        return [str(row.get('entity', {}).get('chunk_id') or row['id']) for row in values], None
    except ModelCallError as exc:
        return [], exc.code
    except Exception:
        return [], 'RAG_VECTOR_UNAVAILABLE'
    finally:
        if store:
            store.close()


# 并行召回后融合、重排和补邻块，外部调用结束后再次复核 SQL 可见性。
def retrieve(scope: ExecutionScope, body: RetrievalRequest) -> RetrievalResult:
    if not _slots.acquire(blocking=False):
        fail(429, 'RAG_BUSY', '检索服务繁忙，请稍后重试')
    jobs = []
    release_lock, released = Lock(), False
    # 等待所有同步后台请求实际结束再归还并发名额，调用方超时不代表底层传输已退出。
    def release_when_finished(_=None):
        nonlocal released
        with release_lock:
            if not released and all(job.done() for job in jobs):
                released = True
                _slots.release()
    try:
        return _retrieve(scope, body, jobs)
    finally:
        # 取消 Future 无法打断已开始的同步 HTTP 请求。
        # 该请求真正退出前继续占用并发名额，避免后台工作无限堆积。
        for job in jobs:
            job.cancel()
            job.add_done_callback(release_when_finished)
        release_when_finished()


# 先取得有权读取的分块，再并发执行关键词与向量召回；合并、按需重排后重新核对候选权限和版本，才输出引用。
def _retrieve(scope: ExecutionScope, body: RetrievalRequest, jobs: list) -> RetrievalResult:
    started = monotonic()
    deadline = started + get_settings().rag_retrieval_timeout_seconds
    chunks, groups, reranker, rerank_error = live_chunks(scope, body.knowledge_base_ids)
    pool_size = min(60, max(body.limit * 4, 20))
    vector_groups, errors, lexical = [], [], []
    lexical_job = _executor.submit(ranking.keyword_search, body.query, chunks, pool_size,
            (str(scope.org_id), str(scope.member_id), tuple(sorted(map(str, body.knowledge_base_ids)))))
    jobs.append(lexical_job)
    vector_jobs = [_executor.submit(vector_search, scope, body.query, group, pool_size) for group in list(groups.values())[:8]]
    jobs.extend(vector_jobs)
    # 只调度前八个嵌入配置组，超过上限时把降级原因随结果返回。
    if len(groups) > 8:
        errors.append('RAG_EMBEDDING_GROUP_LIMIT')
    try:
        lexical = lexical_job.result(timeout=max(0, deadline - monotonic()))
    except Exception:
        errors.append('RAG_BM25_UNAVAILABLE')
    for job in vector_jobs:
        try:
            # 所有召回通道共用同一截止时间，每次等待只使用剩余预算。
            values, error = job.result(timeout=max(0, deadline - monotonic()))
            vector_groups.append(values)
            if error:
                errors.append(error)
        except FutureTimeout:
            errors.append('RAG_RECALL_TIMEOUT')
        except Exception:
            errors.append('RAG_VECTOR_UNAVAILABLE')
    # 仍有可检索分块时，如果关键词通道出错且所有向量通道都没有结果，返回服务不可用，避免将故障当成无匹配。
    if chunks and 'RAG_BM25_UNAVAILABLE' in errors and not any(vector_groups):
        fail(503, 'RAG_RETRIEVAL_FAILED', '关键词与向量检索均不可用，请稍后重试')
    ranked = ranking.fuse(body.query, chunks, vector_groups, lexical)[:pool_size]
    rerank_status = 'disabled'
    if rerank_error:
        errors.append(rerank_error)
        rerank_status = 'degraded'
    elif reranker and ranked:
        valid_before_rerank = live_candidate_ids(scope, body.knowledge_base_ids, ranked)
        ranked = [item for item in ranked if item['chunk_id'] in valid_before_rerank]
        # 有界文本保证重排请求不会随大文档无限增长。
        candidates = ranked[:20]
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ModelCallError('RAG_RECALL_TIMEOUT', '检索预算已用尽')
            scores = rerank(replace(reranker, request_timeout_seconds=min(
                remaining, reranker.request_timeout_seconds or remaining)), body.query, [item['text'][:2500] for item in candidates])
            ranked = [{**candidates[row['index']], 'score': row['relevance_score'],
                       'channels': [*candidates[row['index']]['channels'], 'rerank']} for row in scores] + ranked[20:]
            rerank_status = 'applied'
        # 重排是召回后的可选步骤。保留权限复核后的融合排序，并将重排失败码写入诊断。
        except ModelCallError as exc:
            errors.append(exc.code)
            rerank_status = 'degraded'
    # 补齐头部命中同章节的紧邻后文，继续使用独立编号和准确定位。
    by_position = {(item['document_id'], item['position']): item for item in chunks}
    expanded, seen = [], set()
    for item in ranked:
        if item['chunk_id'] not in seen:
            expanded.append(item); seen.add(item['chunk_id'])
        if len(seen) <= 3:
            neighbor = by_position.get((item['document_id'], item['position'] + 1))
            if neighbor and neighbor['chapter_path'] == item['chapter_path'] and neighbor['chunk_id'] not in seen:
                expanded.append({**neighbor, 'score': item['score'] * .95, 'channels': ['adjacent']})
                seen.add(neighbor['chunk_id'])
    ranked = expanded
    # 模型和 Milvus 调用期间权限、文件状态和发布版本可能变化，全部重新检查。
    valid = live_candidate_ids(scope, body.knowledge_base_ids, ranked)
    ranked = [item for item in ranked if item['chunk_id'] in valid][:body.limit]
    downloadable = set()
    if ranked:
        with catalog.scoped(scope) as db:
            downloadable = {str(ident) for ident in db.scalars(select(KnowledgeDocument.id).where(
                KnowledgeDocument.id.in_([UUID(item['document_id']) for item in ranked]), func.kg_doc(KnowledgeDocument.id, 'doc.download')))}
    citations = [Citation(n=index, can_download=item['document_id'] in downloadable, **{key: value for key, value in item.items() if key != 'position'})
                 for index, item in enumerate(ranked, 1)]
    return RetrievalResult(retrieval_id=uuid4(),
        hits=[RetrievalHit(**item) for item in ranked], citations=citations,
        diagnostics={'strategy': 'bm25_vector_rrf', 'chunk_count': len(chunks), 'candidate_count': len(lexical) + sum(map(len, vector_groups)),
            'hit_count': len(ranked), 'rerank': rerank_status, 'degraded': bool(errors), 'warnings': sorted(set(errors)),
            'duration_ms': round((monotonic() - started) * 1000)})
