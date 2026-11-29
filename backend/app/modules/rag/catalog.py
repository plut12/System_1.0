"""知识库与原件关联、权限和任务提交；不执行网络/模型调用。"""
import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.orm import Session
from sqlalchemy import delete, func, or_, select

from app.core.config import get_settings
from app.core.db import SessionFactory, set_memory_scope
from app.core.errors import fail
from app.models.entities import AuditLog, FileAsset, Membership, ModelConfig, User
from app.models.knowledge import KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeJob
from app.modules.base import ExecutionScope
from app.modules.rag import model_access
from app.modules.rag.contracts import IndexJobRef, IndexRequest, KnowledgeBaseIn
from app.modules.rag.parsing import SUPPORTED
from app.services import knowledge_access as access

ACTIVE_JOBS = ('queued', 'running')
ERRORS = {
    'RAG_PARSE_FAILED': '文档解析失败，请检查格式、密码或重新导出。',
    'RAG_PARSE_ENCRYPTED': '文档有密码保护，请解密后重新上传。',
    'RAG_PARSE_ENCODING': '文本编码无法识别，请转换为 UTF-8。',
    'RAG_EMPTY_DOCUMENT': '未提取到可用文本，请检查扫描质量或空白页。',
    'RAG_PARSER_UNAVAILABLE': '文档解析或 OCR 依赖未就绪，请更新后端依赖。',
    'RAG_DOCUMENT_LIMIT': '文档超出页数、文本或分块上限，请拆分后上传。',
    'RAG_MODEL_CHANGED': '嵌入模型配置已变更，请重建索引。',
    'RAG_MODEL_UNAVAILABLE': '嵌入模型已停用或删除，请重新选择模型。',
    'RAG_ACCESS_REVOKED': '原件、知识库或执行权限已失效。',
    'RAG_WORKER_LOST': '处理进程多次中断，请重试。',
    'RAG_TIMEOUT': '处理超过时间上限，旧版本保留，可重试。',
    'MODEL_TIMEOUT': '模型请求超时，可稍后重试。',
    'MODEL_CONNECTION_FAILED': '无法连接模型服务，请检查模型配置。',
    'RAG_VECTOR_FAILED': '向量索引写入或验证失败，请检查 Milvus 后重试。',
}


# 把内部入库错误码转换为用户可读的提示；未知错误采用统一提示。
def error_message(code: str | None) -> str | None:
    return ERRORS.get(code, '入库未完成，请检查模型与存储服务后重试。') if code else None


# 把知识库变更追加到同一事务的安全审计，不记录正文和连接密钥。
def record(db: Session, scope: ExecutionScope, action: str, ident, details: dict | None = None) -> None:
    db.add(AuditLog(org_id=scope.org_id, actor_id=scope.user_id, action=action,
        resource_type='knowledge', resource_id=str(ident), details=details or {}, request_id=scope.request_id))


# 在短事务内设置组织和成员的数据库访问范围，供知识库目录操作共用。
@contextmanager
# 创建带组织和成员 RLS 的短事务，网络调用不能放在此上下文内。
def scoped(scope: ExecutionScope):
    with SessionFactory.begin() as db:
        set_memory_scope(db, scope.org_id, scope.member_id)
        yield db


# 重查账号、成员状态和当前授权版本，不能只相信提交时的权限快照。
def check_scope(db, scope: ExecutionScope, permission='rag:read') -> None:
    from app.api.deps import permissions_for
    member = db.get(Membership, scope.member_id)
    user = db.get(User, scope.user_id)
    if scope.session_id:
        from app.models.entities import AuthSession
        session = db.get(AuthSession, scope.session_id)
        if not session or not user or session.org_id != scope.org_id or session.user_id != scope.user_id or session.revoked_at or session.expires_at <= datetime.now(UTC) or session.user_auth_version != user.auth_version:
            fail(401, 'SESSION_REVOKED', '登录会话已失效')
    if not member or member.org_id != scope.org_id or member.user_id != scope.user_id or member.status != 'active' or not user or not user.is_active:
        fail(403, 'FORBIDDEN', '成员身份已失效')
    if permission not in scope.permissions or permission not in permissions_for(db, member):
        fail(403, 'FORBIDDEN', '没有知识库操作权限')


# SQL 读取范围限于本人或本组织共享且未删除的知识库。
def readable(scope: ExecutionScope):
    return (KnowledgeBase.org_id == scope.org_id) & KnowledgeBase.deleted_at.is_(None) & access.kb_predicate()


# 读取授权知识库；写操作仅限所有者，可选锁住设置防止并发索引提交。
def base(db: Session, scope: ExecutionScope, ident: UUID, write: bool = False, lock: bool = False, *, action=None) -> KnowledgeBase:
    check_scope(db, scope, 'rag:write' if write else 'rag:read')
    query = select(KnowledgeBase).where(KnowledgeBase.id == ident, readable(scope))
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        fail(404, 'KNOWLEDGE_NOT_FOUND', '知识库不存在或无权访问')
    access.require_kb(db, scope, ident, action or ('kb.update' if write else 'kb.view'))
    return row


# 完整校验请求范围，任何一个失效 ID 都不能被静默忽略。
def selected(db: Session, scope: ExecutionScope, ids: list[UUID | str]) -> list[KnowledgeBase]:
    check_scope(db, scope)
    ids = [UUID(str(ident)) for ident in ids]
    rows = list(db.scalars(select(KnowledgeBase).where(readable(scope), KnowledgeBase.id.in_(ids))))
    if len(rows) != len(set(ids)):
        fail(404, 'KNOWLEDGE_NOT_FOUND', '部分知识库已删除或没有访问权限，请重新选择')
    return rows


# 验证模型属于当前组织且用途匹配、已启用。
def configured_model(db: Session, scope: ExecutionScope, ident: UUID | None, kind: str) -> ModelConfig:
    row = db.get(ModelConfig, ident) if ident else None
    if not row or row.org_id != scope.org_id or row.model_type != kind or not row.is_enabled:
        fail(422, 'KNOWLEDGE_MODEL_INVALID', f'请选择当前组织已启用的{ "嵌入" if kind == "embedding" else "重排" }模型')
    return row


# 用 SQL 聚合当前可用原件的文档数量，返回不含秘密的知识库设置。
def base_dict(db: Session, scope: ExecutionScope, row: KnowledgeBase) -> dict:
    docs = select(KnowledgeDocument, FileAsset.size_bytes.label('source_bytes')).join(FileAsset, (FileAsset.org_id == KnowledgeDocument.org_id) &
        (FileAsset.id == KnowledgeDocument.file_id)).where(KnowledgeDocument.org_id == scope.org_id,
        KnowledgeDocument.knowledge_base_id == row.id, KnowledgeDocument.status != 'deleted', FileAsset.status == 'ready', access.doc_predicate())
    relation = docs.subquery()
    # 重建期间沿用已发布版本的计数，排除尚未发布的尝试。
    # 统计查询和列表采用相同的文档权限与原件可用性条件。
    count, ready, processing, failed, chunks, source_bytes = db.execute(select(
        func.count(), func.count().filter(relation.c.active_version > 0),
        func.count().filter(relation.c.status.in_(ACTIVE_JOBS)),
        func.count().filter(relation.c.status == 'failed'),
        func.coalesce(func.sum(relation.c.chunk_count).filter(relation.c.active_version > 0), 0),
        func.coalesce(func.sum(relation.c.source_bytes), 0),
    ).select_from(relation)).one()
    return {'id': row.id, 'name': row.name, 'description': row.description, 'visibility': row.visibility,
        'owner_id': row.owner_id, 'can_manage': bool(db.scalar(select(func.kg_kb(row.id, 'doc.create')))),
        'effective_actions': access.actions(db, row.id), 'acl_version': row.acl_version,
        'access_version': access.state(db, scope.org_id)['version'],
        'is_owner': row.owner_id == scope.member_id,
        'embedding_model_id': row.embedding_model_id, 'rerank_model_id': row.rerank_model_id,
        'chunk_size': row.chunk_size, 'chunk_overlap': row.chunk_overlap, 'revision': row.revision,
        'document_count': count, 'ready_count': ready,
        'processing_count': processing, 'failed_count': failed, 'chunk_count': chunks,
        'total_size_bytes': source_bytes, 'created_at': row.created_at}


# 返回启用模型、格式、OCR 安装和 Worker 心跳，不暴露地址或密钥。
def options(scope: ExecutionScope) -> dict:
    from importlib.util import find_spec
    from app.integrations.cache import cache
    with scoped(scope) as db:
        check_scope(db, scope)
        models = list(db.scalars(select(ModelConfig).where(ModelConfig.org_id == scope.org_id,
            ModelConfig.is_enabled, ModelConfig.model_type.in_(['embedding', 'rerank'])).order_by(ModelConfig.is_default.desc(), ModelConfig.created_at)))
        safe = lambda row: {'id': row.id, 'name': row.name, 'provider': row.provider, 'model_name': row.model_name, 'is_default': row.is_default}
        result = {'embedding_models': [safe(row) for row in models if row.model_type == 'embedding'],
                  'rerank_models': [safe(row) for row in models if row.model_type == 'rerank']}
    try:
        online = bool(cache.get('hg:v1:rag-worker:heartbeat'))
    except Exception:
        online = False
    return {**result, 'worker_online': online, 'formats': sorted(SUPPORTED),
            'ocr_available': find_spec('rapidocr_onnxruntime') is not None,
            'max_upload_bytes': get_settings().max_upload_bytes}


# 在成员 ACL 内分页列出可用知识库及其真实文档计数。
def list_bases(scope: ExecutionScope, page: int = 1, page_size: int = 20, q: str = '') -> dict:
    with scoped(scope) as db:
        check_scope(db, scope)
        query = select(KnowledgeBase).where(readable(scope))
        if q.strip():
            query = query.where(KnowledgeBase.name.icontains(q.strip(), autoescape=True))
        count = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.scalars(query.order_by(KnowledgeBase.created_at.desc(), KnowledgeBase.id).offset((page - 1) * page_size).limit(page_size))
        return {'items': [base_dict(db, scope, row) for row in rows], 'total': count, 'page': page, 'page_size': page_size}


def get_base(scope: ExecutionScope, ident: UUID) -> dict:
    """深链接独立读取目标库，仍执行组织、成员与知识库 ACL 校验。"""
    with scoped(scope) as db:
        return base_dict(db, scope, base(db, scope, ident))


# 创建或按 revision 更新本人知识库，模型设置只影响之后的索引任务。
def save_base(scope: ExecutionScope, body: KnowledgeBaseIn, ident: UUID | None = None) -> dict:
    with scoped(scope) as db:
        from app.services.authorization import organization_lock
        organization_lock(db, scope.org_id)
        check_scope(db, scope, 'rag:write')
        configured_model(db, scope, body.embedding_model_id, 'embedding')
        if body.rerank_model_id:
            configured_model(db, scope, body.rerank_model_id, 'rerank')
        if ident:
            row = base(db, scope, ident, True, True)
            if row.revision != body.expected_revision:
                fail(409, 'KNOWLEDGE_CHANGED', '知识库设置已更新，请刷新后重试')
            row.revision += 1
        else:
            row = KnowledgeBase(org_id=scope.org_id, owner_id=scope.member_id)
        old_visibility = row.visibility if ident else 'private'
        if body.visibility != old_visibility:
            check_scope(db, scope, 'rag:share')
            if ident:
                access.require_kb(db, scope, ident, 'acl.manage')
        for key, value in body.model_dump(exclude={'expected_revision'}).items():
            setattr(row, key, value)
        # 上面的权限查询会触发 autoflush，新库填完必填字段后再加入会话。
        db.add(row)
        db.flush()
        if body.visibility != old_visibility:
            from app.models.access import KnowledgeGrant
            if body.visibility == 'private':
                db.execute(delete(KnowledgeGrant).where(KnowledgeGrant.org_id == scope.org_id, KnowledgeGrant.kb_id == row.id))
            elif body.visibility == 'organization':
                if not db.scalar(select(KnowledgeGrant.id).where(KnowledgeGrant.org_id == scope.org_id, KnowledgeGrant.kb_id == row.id, KnowledgeGrant.is_org)):
                    db.add(KnowledgeGrant(org_id=scope.org_id, kb_id=row.id, is_org=True, profile='reader_v1'))
            else:
                db.execute(delete(KnowledgeGrant).where(KnowledgeGrant.org_id == scope.org_id, KnowledgeGrant.kb_id == row.id, KnowledgeGrant.is_org))
            row.acl_version += 1
            access.changed(db, scope, 'knowledge.visibility.update', row.id, {'visibility': body.visibility}, reduction=old_visibility != 'private' and body.visibility != 'organization')
            db.flush()
        record(db, scope, 'knowledge.update' if ident else 'knowledge.create', row.id)
        return base_dict(db, scope, row)


# 按知识库串行比较服务端文件指纹；只有显式重新索引才重建已有文档。
def enqueue(db: Session, scope: ExecutionScope, body: IndexRequest, *, reindex: bool = False) -> IndexJobRef:
    from pathlib import PurePosixPath
    from app.services.authorization import organization_lock
    organization_lock(db, scope.org_id)
    kb = base(db, scope, body.knowledge_base_id, True, False, action='doc.update' if reindex else 'doc.create')
    values = {'kb': str(kb.id), 'files': sorted(str(ident) for ident in body.file_ids)}
    if body.initial_restricted:
        if kb.owner_id != scope.member_id:
            fail(403, 'KNOWLEDGE_OWNER_REQUIRED', '首次仅所有者可见的资料由库所有者上传')
        access.require_kb(db, scope, kb.id, 'acl.manage')
        values['initial_restricted'] = True
    if reindex:
        values['reindex'] = True
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    check_scope(db, scope, 'files:read')
    query = select(FileAsset).where(FileAsset.org_id == scope.org_id, FileAsset.id.in_(body.file_ids), FileAsset.status == 'ready')
    if 'files:read_all' not in scope.permissions:
        query = query.where(FileAsset.owner_id == scope.member_id)
    files = list(db.scalars(query.order_by(FileAsset.id).with_for_update(read=True)))
    if len(files) != len(body.file_ids):
        fail(404, 'KNOWLEDGE_FILE_NOT_FOUND', '部分原件不存在、未就绪或无权访问')
    for file in files:
        if file.custodian_kb_id != kb.id and not db.scalar(select(func.kg_file(file.id, 'doc.download'))):
            fail(404, 'KNOWLEDGE_FILE_NOT_FOUND', '原件不存在或没有导入该资料的权限')
    if any(PurePosixPath(item.name).suffix.lower() not in SUPPORTED for item in files):
        fail(422, 'RAG_FILE_TYPE', '所选文件包含不支持入库的格式')
    # 去重请求可能没有新 Job；在原有审计事务保存完整回执，保留混合批次的幂等语义。
    receipt = db.scalar(select(AuditLog.details).where(AuditLog.org_id == scope.org_id,
        AuditLog.actor_id == scope.user_id, AuditLog.action == 'knowledge.index',
        AuditLog.details['client_request_id'].astext == str(body.client_request_id),
        AuditLog.details['owner_id'].astext == str(scope.member_id)).order_by(AuditLog.created_at.desc()).limit(1))
    if receipt:
        if receipt['request_digest'] != digest:
            fail(409, 'KNOWLEDGE_REQUEST_CONFLICT', '相同请求标识不能用于不同入库内容')
        return IndexJobRef.model_validate(receipt['result'])
    # 兼容升级前仅在新建任务中记录的请求标识。
    previous = list(db.scalars(select(KnowledgeJob).where(KnowledgeJob.org_id == scope.org_id,
        KnowledgeJob.owner_id == scope.member_id, KnowledgeJob.request_id == body.client_request_id,
        KnowledgeJob.kind == 'index').order_by(KnowledgeJob.created_at, KnowledgeJob.id)))
    if previous:
        if any(item.request_digest != digest for item in previous):
            fail(409, 'KNOWLEDGE_REQUEST_CONFLICT', '相同请求标识不能用于不同入库内容')
        return IndexJobRef(job_id=previous[0].id, status=previous[0].status,
            job_ids=[job.id for job in previous], document_ids=[job.document_id for job in previous],
            reused_count=len(files))
    queued = db.scalar(select(func.count()).select_from(KnowledgeJob).where(KnowledgeJob.org_id == scope.org_id, KnowledgeJob.status.in_(ACTIVE_JOBS)))
    snapshot, jobs, queued_count, reused_count = None, {}, 0, 0
    by_id = {file.id: file for file in files}
    for ident in body.file_ids:
        file = by_id[ident]
        document = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.org_id == scope.org_id,
            KnowledgeDocument.knowledge_base_id == kb.id, KnowledgeDocument.file_id == file.id,
            KnowledgeDocument.status != 'deleted').with_for_update())
        if not reindex and not document and file.sha256:
            same_content = select(KnowledgeDocument).join(FileAsset,
                (FileAsset.org_id == KnowledgeDocument.org_id) & (FileAsset.id == KnowledgeDocument.file_id)).where(
                KnowledgeDocument.org_id == scope.org_id, KnowledgeDocument.knowledge_base_id == kb.id,
                KnowledgeDocument.status != 'deleted', FileAsset.status == 'ready',
                FileAsset.sha256 == file.sha256, FileAsset.size_bytes == file.size_bytes)
            if 'files:read_all' not in scope.permissions:
                same_content = same_content.where(FileAsset.owner_id == scope.member_id)
            document = db.scalar(same_content.order_by((KnowledgeDocument.active_version > 0).desc(),
                KnowledgeDocument.created_at, KnowledgeDocument.id).limit(1).with_for_update(of=KnowledgeDocument))
        if document:
            if body.initial_restricted:
                from app.models.access import DocumentCap
                if document.acl_mode != 'restricted' or db.scalar(select(DocumentCap.id).where(DocumentCap.document_id == document.id).limit(1)):
                    fail(409, 'KNOWLEDGE_EXISTING_SCOPE', '相同资料已存在，请先调整已有文档权限；未改变其共享范围')
            existing = db.scalar(select(KnowledgeJob).where(KnowledgeJob.org_id == scope.org_id,
                KnowledgeJob.document_id == document.id, KnowledgeJob.kind == 'index',
                or_(KnowledgeJob.status.in_(ACTIVE_JOBS), not reindex)).order_by(
                    KnowledgeJob.status.in_(ACTIVE_JOBS).desc(), KnowledgeJob.created_at.desc(), KnowledgeJob.id.desc()).limit(1))
            if existing:
                jobs[existing.id] = existing
                reused_count += 1
                continue
        if queued + queued_count + 1 > get_settings().rag_queue_capacity:
            fail(429, 'KNOWLEDGE_QUEUE_FULL', '入库队列已满，请稍后重试')
        if snapshot is None:
            snapshot = model_access.stamp(configured_model(db, scope, kb.embedding_model_id, 'embedding'))
        if not document:
            # 同一原件移出后重新加入时恢复原行；避免碰撞既有 file_id 唯一约束。
            document = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.org_id == scope.org_id,
                KnowledgeDocument.knowledge_base_id == kb.id, KnowledgeDocument.file_id == file.id).with_for_update())
        if document:
            access.require_doc(db, scope, document.id, 'doc.update')
            document.version += 1
        else:
            document = KnowledgeDocument(org_id=scope.org_id, owner_id=kb.owner_id, created_by=scope.member_id, knowledge_base_id=kb.id, file_id=file.id,
                acl_mode='restricted' if body.initial_restricted else 'inherit')
            db.add(document); db.flush()
        document.pending_snapshot, document.status, document.stage, document.error_code = snapshot, 'queued', 'queued', None
        document.updated_at = datetime.now(UTC)
        job = KnowledgeJob(org_id=scope.org_id, owner_id=scope.member_id, document_id=document.id,
            document_version=document.version, request_id=body.client_request_id, request_digest=digest,
            options={'chunk_size': kb.chunk_size, 'chunk_overlap': kb.chunk_overlap,
                     'execution_epoch': db.get(Membership, scope.member_id).execution_epoch})
        job.options = {**job.options, 'knowledge_epoch': access.state(db, scope.org_id)['epoch']}
        db.add(job); db.flush(); jobs[job.id] = job
        queued_count += 1
    unique_jobs = list(jobs.values())
    result = IndexJobRef(job_id=unique_jobs[0].id, status=unique_jobs[0].status,
        job_ids=list(jobs), document_ids=[job.document_id for job in unique_jobs],
        queued_count=queued_count, reused_count=reused_count)
    record(db, scope, 'knowledge.index', kb.id, {'document_count': len(jobs),
        'client_request_id': str(body.client_request_id), 'owner_id': str(scope.member_id),
        'request_digest': digest, 'result': result.model_dump(mode='json')})
    return result


# 先撤销切片发布与在途租约，再排队清理已知向量 profile，原件保留。
def remove_document(db: Session, scope: ExecutionScope, document: KnowledgeDocument) -> None:
    """先撤销 SQL 可见版本，再排入有界清理；原件保留。"""
    access.require_doc(db, scope, document.id, 'doc.remove')
    for job in db.scalars(select(KnowledgeJob).where(KnowledgeJob.org_id == scope.org_id,
            KnowledgeJob.document_id == document.id, KnowledgeJob.status.in_(ACTIVE_JOBS)).with_for_update()):
        job.status, job.lease_token, job.lease_until = 'cancelled', None, None
    profiles = [document.embedding_snapshot, document.pending_snapshot]
    for snapshot in profiles:
        if snapshot.get('dimension'):
            db.add(KnowledgeJob(org_id=scope.org_id, owner_id=scope.member_id, document_id=document.id,
                document_version=document.version, request_id=uuid4(), request_digest='purge', kind='purge',
                options={'profile': snapshot['profile'], 'dimension': snapshot['dimension'], 'kb_id': str(document.knowledge_base_id)}))
    document.status, document.stage = 'deleted', 'deleted'
    document.active_version = 0
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.org_id == scope.org_id, KnowledgeChunk.document_id == document.id))
    record(db, scope, 'knowledge.document.remove', document.id)


# 软删除本人知识库及其文档索引，保留统一文件空间原件。
def delete_base(scope: ExecutionScope, ident: UUID) -> dict:
    with scoped(scope) as db:
        kb = base(db, scope, ident, True, True)
        if kb.owner_id != scope.member_id:
            fail(403, 'KNOWLEDGE_OWNER_REQUIRED', '仅所有者可以删除整个知识库')
        for document in db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.org_id == scope.org_id,
                KnowledgeDocument.knowledge_base_id == kb.id, KnowledgeDocument.status != 'deleted')):
            remove_document(db, scope, document)
        kb.deleted_at, kb.embedding_model_id, kb.rerank_model_id = datetime.now(UTC), None, None
        record(db, scope, 'knowledge.delete', kb.id)
    return {'ok': True}


# 读取未移除文档并重新验证其知识库访问或写权限。
def document(db: Session, scope: ExecutionScope, ident: UUID, write: bool = False, *, action=None) -> KnowledgeDocument:
    row = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.id == ident, KnowledgeDocument.org_id == scope.org_id,
                                                  KnowledgeDocument.status != 'deleted'))
    if not row:
        fail(404, 'KNOWLEDGE_DOCUMENT_NOT_FOUND', '知识文档不存在或已移除')
    access.require_doc(db, scope, ident, action or ('doc.update' if write else 'doc.retrieve'))
    return row


# 分页返回知识文档和原件状态，进度以持久任务为准。
def list_documents(scope: ExecutionScope, ident: UUID, page: int = 1, page_size: int = 20,
                   q: str = '', status: str = '', document_id: UUID | None = None) -> dict:
    with scoped(scope) as db:
        base(db, scope, ident)
        query = select(KnowledgeDocument, FileAsset).join(FileAsset,
            (FileAsset.org_id == KnowledgeDocument.org_id) & (FileAsset.id == KnowledgeDocument.file_id)).where(
            KnowledgeDocument.org_id == scope.org_id, KnowledgeDocument.knowledge_base_id == ident, KnowledgeDocument.status != 'deleted', access.doc_predicate())
        if q.strip():
            query = query.where(FileAsset.name.icontains(q.strip(), autoescape=True))
        if status == 'processing':
            query = query.where(KnowledgeDocument.status.in_(ACTIVE_JOBS))
        elif status:
            query = query.where(KnowledgeDocument.status == status)
        if document_id:
            query = query.where(KnowledgeDocument.id == document_id)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(KnowledgeDocument.created_at.desc(), KnowledgeDocument.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        latest = {}
        for job in db.scalars(select(KnowledgeJob).where(KnowledgeJob.org_id == scope.org_id,
                KnowledgeJob.document_id.in_([row.id for row, _ in rows]), KnowledgeJob.kind == 'index').order_by(KnowledgeJob.created_at.desc(), KnowledgeJob.id.desc())):
            latest.setdefault(job.document_id, job)
        items = []
        for row, file in rows:
            job = latest.get(row.id)
            items.append({'id': row.id, 'knowledge_base_id': row.knowledge_base_id, 'file_id': row.file_id, 'name': file.name,
                'effective_actions': access.actions(db, row.id, True), 'acl_mode': row.acl_mode, 'acl_version': row.acl_version,
                'source_custody': 'knowledge' if file.custodian_kb_id else 'personal',
                'file_status': file.status, 'size_bytes': file.size_bytes, 'status': row.status, 'stage': row.stage,
                'version': row.version, 'active_version': row.active_version, 'chunk_count': row.chunk_count, 'page_count': row.page_count,
                'error_code': row.error_code, 'error_message': error_message(row.error_code), 'updated_at': row.updated_at,
                'progress': {'completed': job.completed, 'total': job.total, 'attempts': job.attempts} if job else None})
        return {'items': items, 'total': total, 'page': page, 'page_size': page_size}


# 文件空间只显示当前成员获准访问的知识库关系。
def file_links(db: Session, ctx, file_ids: list[UUID]) -> dict:
    """文件空间只展示当前成员有权看到的知识库关系。"""
    scope = ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, '', frozenset(ctx.permissions))
    if 'rag:read' not in scope.permissions:
        return {}
    rows = db.execute(select(KnowledgeDocument, KnowledgeBase).join(KnowledgeBase,
        (KnowledgeBase.org_id == KnowledgeDocument.org_id) & (KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)).where(
        readable(scope), access.doc_predicate(), KnowledgeDocument.org_id == scope.org_id, KnowledgeDocument.file_id.in_(file_ids), KnowledgeDocument.status != 'deleted'))
    result = {}
    for doc, kb in rows:
        result.setdefault(doc.file_id, []).append({'id': kb.id, 'name': kb.name, 'document_id': doc.id,
            'status': doc.status, 'stage': doc.stage, 'active_version': doc.active_version})
    return result
