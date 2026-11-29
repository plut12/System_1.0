"""租约保护的入库流水线。解析和模型调用均在数据库事务之外执行。"""
from datetime import timedelta
from uuid import uuid5

from sqlalchemy.orm import Session
from sqlalchemy import delete, func, select, text
from fastapi import HTTPException

from app.core.config import get_settings
from app.integrations.models import ModelCallError, embed
from app.integrations.storage import object_storage
from app.integrations.vector import MilvusVectorStore
from app.models.entities import FileAsset, Membership
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument, KnowledgeJob
from app.modules.base import ExecutionScope
from app.modules.rag import catalog, model_access
from app.modules.rag.parsing import parse_document
from app.modules.rag.splitting import split_blocks


class LeaseLost(Exception):
    pass


# 后台任务从所属成员读取当前权限，不要求原登录会话一直在线。
def scope_for(job: dict) -> ExecutionScope:
    # 实际权限在每次短事务内重查；不依赖提交任务时的登录会话是否仍在线。
    from app.api.deps import permissions_for
    from app.core.db import SessionFactory, set_memory_scope
    with SessionFactory.begin() as db:
        set_memory_scope(db, job['org_id'], job['owner_id'])
        member = db.get(Membership, job['owner_id'])
        if not member:
            raise LeaseLost()
        return ExecutionScope(job['org_id'], job['owner_id'], member.user_id, '', frozenset(permissions_for(db, member)))


# 锁住任务和文档并校验运行令牌；索引阶段另外复核权限、原件和目标版本。
def locked(db: Session, job: dict, *, validate: bool = True) -> tuple[KnowledgeJob, KnowledgeDocument | None]:
    from app.services.authorization import organization_lock
    organization_lock(db, job['org_id'], shared=True)
    current = db.scalar(select(KnowledgeJob).where(KnowledgeJob.id == job['id'], KnowledgeJob.org_id == job['org_id']).with_for_update())
    if not current or current.status != 'running' or current.lease_token != job['lease_token']:
        raise LeaseLost()
    if current.access_protocol != 2:
        raise LeaseLost()
    db.execute(text("select set_config('app.knowledge_protocol','2',true), set_config('app.knowledge_lease',:lease,true)"), {'lease':str(current.lease_token)})
    doc = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.id == current.document_id,
        KnowledgeDocument.org_id == current.org_id).with_for_update())
    if not doc and validate and current.kind == 'index':
        raise ModelCallError('RAG_ACCESS_REVOKED', '任务资料已不可访问')
    if validate and current.kind == 'index':
        scope = scope_for(job)
        try:
            catalog.document(db, scope, doc.id, action='doc.update')
            member = db.get(Membership, scope.member_id)
            if current.options.get('execution_epoch', member.execution_epoch) != member.execution_epoch:
                raise ModelCallError('RAG_ACCESS_REVOKED', '任务授权已失效，请新建任务')
            from app.services.knowledge_access import state
            if current.options.get('knowledge_epoch', 0) != state(db, scope.org_id)['epoch']:
                raise ModelCallError('RAG_ACCESS_REVOKED', '知识授权代次已失效，请新建任务')
            catalog.check_scope(db, scope, 'files:read')
        except HTTPException:
            raise ModelCallError('RAG_ACCESS_REVOKED', '入库权限已失效') from None
        file = db.get(FileAsset, doc.file_id)
        if doc.status == 'deleted' or doc.version != current.document_version or not file or file.status != 'ready' or (
                file.custodian_kb_id is None and file.owner_id != scope.member_id and 'files:read_all' not in scope.permissions):
            raise ModelCallError('RAG_ACCESS_REVOKED', '原件或文档已失效')
    return current, doc


# 持久更新真实阶段和进度，并按本次令牌延长租约。
def progress(job: dict, stage: str, completed: int = 0, total: int = 0) -> None:
    with catalog.scoped(scope_for(job)) as db:
        current, doc = locked(db, job)
        current.stage, current.completed, current.total = stage, completed, total
        current.lease_until = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=60)
        if current.kind == 'index':
            doc.status, doc.stage = 'running', stage
            doc.updated_at = db.scalar(select(func.clock_timestamp()))


# 只续期租约，保留处理线程刚写入的阶段和进度。
def renew(job: dict) -> None:
    with catalog.scoped(scope_for(job)) as db:
        current, _ = locked(db, job)
        current.lease_until = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=60)


# 短事务取得授权原件定位及模型连接；退出事务后才开始耗时调用。
def snapshot(job: dict) -> dict:
    with catalog.scoped(scope_for(job)) as db:
        current, doc = locked(db, job)
        if current.kind == 'purge':
            return {'options': dict(current.options), 'kb_id': current.options['kb_id']}
        file = db.get(FileAsset, doc.file_id)
        return {'name': file.name, 'bucket': file.bucket, 'key': file.object_key, 'size': file.size_bytes,
            'kb_id': doc.knowledge_base_id, 'model': dict(doc.pending_snapshot), 'options': dict(current.options),
            'connection': model_access.connection(db, doc.org_id, doc.pending_snapshot)}


# 令牌匹配才标记失败，保留旧发布版本，过期进程不能覆盖接管者状态。
def finish_error(job: dict, code: str) -> None:
    with catalog.scoped(scope_for(job)) as db:
        try:
            current, doc = locked(db, job, validate=False)
        except LeaseLost:
            return
        current.status, current.stage, current.error_code = 'failed', 'failed', code
        current.lease_token, current.lease_until = None, None
        current.finished_at = db.scalar(select(func.clock_timestamp()))
        if current.kind == 'index' and doc and doc.version == current.document_version and doc.status != 'deleted':
            doc.status, doc.stage, doc.error_code = 'failed', 'failed', code


# 在事务外解析、嵌入和验证向量，最终短事务原子发布切片版本。
def execute(job: dict) -> None:
    value = snapshot(job)
    if job['kind'] == 'purge':
        store = MilvusVectorStore(value['options']['profile'], value['options']['dimension'])
        try:
            store.delete_document(job['org_id'], value['kb_id'], job['document_id'], job['document_version'])
        finally:
            store.close()
        with catalog.scoped(scope_for(job)) as db:
            current, _ = locked(db, job, validate=False)
            current.status, current.stage, current.lease_token, current.lease_until = 'succeeded', 'succeeded', None, None
            current.finished_at = db.scalar(select(func.clock_timestamp()))
        return
    progress(job, 'downloading')
    response = object_storage().get_object(value['bucket'], value['key'])
    try:
        data = response.read(get_settings().max_upload_bytes + 1)
    finally:
        response.close(); response.release_conn()
    if len(data) != value['size'] or len(data) > get_settings().max_upload_bytes:
        raise ModelCallError('RAG_DOCUMENT_LIMIT', '原件大小异常')
    progress(job, 'parsing')
    blocks = parse_document(value['name'], data, lambda n, total: progress(job, 'parsing', n, total))
    progress(job, 'splitting')
    chunks = split_blocks(blocks, value['options']['chunk_size'], value['options']['chunk_overlap'])
    if not chunks:
        raise ModelCallError('RAG_EMPTY_DOCUMENT', '没有可索引的内容')
    if len(chunks) > get_settings().rag_max_chunks:
        raise ModelCallError('RAG_DOCUMENT_LIMIT', '分块数量超过上限')
    store, dimension = None, None
    records = []
    try:
        start = 0
        while start < len(chunks):
            progress(job, 'embedding', start, len(chunks))
            # 首片探测维度；高维模型缩小批次，避免撞上模型响应体积上限。
            batch_size = min(32, max(1, 64000 // dimension)) if dimension else 1
            batch = chunks[start:start + batch_size]
            vectors = embed(value['connection'], [item['content'] for item in batch])
            if store is None:
                dimension = len(vectors[0])
                store = MilvusVectorStore(value['model']['profile'], dimension)
                store.ensure_collection()
                with catalog.scoped(scope_for(job)) as db:
                    _, doc = locked(db, job)
                    doc.pending_snapshot = {**doc.pending_snapshot, 'dimension': dimension}
            rows = []
            for offset, (chunk, vector) in enumerate(zip(batch, vectors, strict=True)):
                # 每次租约使用不同主键，过期处理进程不能覆盖接管进程的向量。
                ident = uuid5(job['lease_token'], str(start + offset))
                records.append({'id': ident, 'position': start + offset, **chunk})
                rows.append({'chunk_id': ident, 'document_id': job['document_id'],
                    'document_version': job['document_version'], 'embedding': vector})
            progress(job, 'indexing', start, len(chunks))
            store.upsert(job['org_id'], value['kb_id'], rows)
            store.verify(job['org_id'], value['kb_id'], [row['chunk_id'] for row in rows])
            start += len(batch)
        progress(job, 'publishing', len(chunks), len(chunks))
        with catalog.scoped(scope_for(job)) as db:
            current, doc = locked(db, job)
            # 单次 SQL 提交发布版本；失败的重建不会撤销旧的可用版本。
            db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.org_id == doc.org_id, KnowledgeChunk.document_id == doc.id))
            for row in records:
                db.add(KnowledgeChunk(org_id=doc.org_id, knowledge_base_id=doc.knowledge_base_id,
                    document_id=doc.id, document_version=current.document_version, **row))
            doc.active_version, doc.embedding_snapshot = current.document_version, {**value['model'], 'dimension': dimension}
            doc.status, doc.stage, doc.error_code = 'ready', 'ready', None
            doc.chunk_count, doc.page_count = len(records), max((block.page or 0 for block in blocks), default=0)
            doc.updated_at = db.scalar(select(func.clock_timestamp()))
            current.status, current.stage, current.completed, current.total = 'succeeded', 'succeeded', len(chunks), len(chunks)
            current.finished_at, current.lease_token, current.lease_until = doc.updated_at, None, None
        # 向量旧版本是不可见垃圾，清理故障不回滚已成功发布的版本。
        if job['document_version'] > 1:
            try:
                store.delete_document(job['org_id'], value['kb_id'], job['document_id'], job['document_version'] - 1)
            except Exception:
                pass
    except (LeaseLost, ModelCallError):
        raise
    except Exception:
        raise ModelCallError('RAG_VECTOR_FAILED', '向量索引写入或验证失败') from None
    finally:
        if store:
            store.close()
