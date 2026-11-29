"""知识库、持久入库任务、混合检索与受权来源访问。"""
from typing import Annotated
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.api.deps import CTX, require
from app.core.errors import fail
from app.integrations.storage import object_storage
from app.models.entities import FileAsset
from app.models.knowledge import KnowledgeChunk, KnowledgeJob
from app.modules.base import Capability, ExecutionScope
from app.modules.rag import catalog
from app.modules.rag.contracts import IndexJobRef, IndexRequest, KnowledgeBaseIn, KnowledgeBaseUpdate, RetrievalRequest, RetrievalResult
from app.modules.rag.service import service

router = APIRouter(prefix='/rag', tags=['知识库与检索'])


# 从认证 CTX 建立知识库读取作用域，写操作由领域服务进一步校验。
def rag_scope(ctx: CTX, request: Request):
    require(ctx, 'rag:read')
    return ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request.state.request_id, frozenset(ctx.permissions), ctx.session.id)


SCOPE = Annotated[ExecutionScope, Depends(rag_scope)]


# 声明当前环境已经接入 RAG 能力，供前端决定是否开放入口。
@router.get('/capabilities', response_model=Capability)
# 报告真实已接通的 RAG 能力；不等同于外部模型当前可用。
def capabilities(scope: SCOPE):
    return Capability(module='rag', available=True, status='available')


# 按当前访问范围返回创建或配置知识库所用的选项。
@router.get('/options')
# 提供授权成员可选模型和处理服务状态。
def options(scope: SCOPE):
    return catalog.options(scope)


# 根据当前成员可见范围搜索知识库，按页返回结果。
@router.get('/knowledge-bases')
# 按私有/组织共享规则分页列出可见知识库。
def bases(scope: SCOPE, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), q: str = Query('', max_length=200)):
    return catalog.list_bases(scope, page, page_size, q)


# 按标识读取知识库详情，访问范围由目录服务统一校验。
@router.get('/knowledge-bases/{ident}')
def get_base(ident: UUID, scope: SCOPE):
    return catalog.get_base(scope, ident)


# 分页返回当前成员可见的知识库，供选择个人检索范围。
@router.get('/me/knowledge-scope')
def my_scope(scope: SCOPE, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    return catalog.list_bases(scope, page, page_size)


# 将创建请求交给目录服务，在当前组织内建立知识库。
@router.post('/knowledge-bases', status_code=201)
# 校验嵌入模型后创建本人知识库。
def create(body: KnowledgeBaseIn, scope: SCOPE):
    return catalog.save_base(scope, body)


# 按请求修改已有知识库的配置，服务层验证目标和管理权限。
@router.patch('/knowledge-bases/{ident}')
# 以预期 revision 更新本人知识库设置，冲突需刷新。
def update(ident: UUID, body: KnowledgeBaseUpdate, scope: SCOPE):
    return catalog.save_base(scope, body, ident)


# 删除指定知识库，目录服务处理相关记录和访问检查。
@router.delete('/knowledge-bases/{ident}')
# 撤销本人知识库及索引，保留文件原件。
def remove(ident: UUID, scope: SCOPE):
    return catalog.delete_base(scope, ident)


# 在指定知识库中按文档名、状态或标识筛选，再分页返回可见记录。
@router.get('/knowledge-bases/{ident}/documents')
# 返回指定授权知识库的文档、版本、阶段和进度。
def documents(ident: UUID, scope: SCOPE, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
              q: str = Query('', max_length=200), status: str = Query('', pattern='^(|ready|processing|queued|running|failed)$'),
              document_id: UUID | None = None):
    return catalog.list_documents(scope, ident, page, page_size, q, status, document_id)


# 将用户申请的范围与问题交给检索服务，返回经过授权的命中与引用。
@router.post('/query', response_model=RetrievalResult)
# 执行限定知识库范围的混合召回并返回可追溯证据。
async def query(body: RetrievalRequest, scope: SCOPE):
    return await service.retrieve(scope, body)


# 提交知识文档入库请求，返回可用于查询进度的任务标识。
@router.post('/index-jobs', response_model=IndexJobRef)
# 持久提交索引任务后返回，不在 HTTP 事务执行解析。
async def index(body: IndexRequest, scope: SCOPE):
    return await service.enqueue_index(scope, body)


# 根据现有文档和原件重新构造入库请求，以重建方式提交索引任务。
@router.post('/documents/{ident}/retry', response_model=IndexJobRef)
# 为本人文档的当前原件提交新目标版本，复用已有活动任务。
async def retry(ident: UUID, scope: SCOPE):
    with catalog.scoped(scope) as db:
        doc = catalog.document(db, scope, ident, True)
        body = IndexRequest(knowledge_base_id=doc.knowledge_base_id, file_ids=[doc.file_id], client_request_id=uuid4())
    return await service.enqueue_index(scope, body, reindex=True)


# 先检查文档操作权限，再移除其知识库记录。
@router.delete('/documents/{ident}')
# 移出知识文档并排队清理向量，不能删除原件。
def remove_document(ident: UUID, scope: SCOPE):
    with catalog.scoped(scope) as db:
        doc = catalog.document(db, scope, ident, action='doc.remove')
        catalog.remove_document(db, scope, doc)
    return {'ok': True}


# 读取本组织的入库任务状态、阶段与错误提示，过滤不宜直接暴露的内部错误。
@router.get('/index-jobs/{ident}')
# 仅返回本人任务状态，不公开模型或对象存储快照。
def job(ident: UUID, scope: SCOPE):
    with catalog.scoped(scope) as db:
        catalog.check_scope(db, scope)
        row = db.get(KnowledgeJob, ident)
        if not row or row.org_id != scope.org_id or row.owner_id != scope.member_id:
            fail(404, 'KNOWLEDGE_JOB_NOT_FOUND', '任务不存在')
        return {'id': row.id, 'document_id': row.document_id, 'status': row.status, 'stage': row.stage,
            'completed': row.completed, 'total': row.total, 'attempts': row.attempts,
            'error_code': row.error_code, 'error_message': catalog.error_message(row.error_code)}


# 核对文档权限和版本后分页返回已发布分块，避免混入仍在构建的新版本。
@router.get('/documents/{ident}/chunks')
# 仅展示仍有原件且已发布的授权文档片段。
def chunks(ident: UUID, scope: SCOPE, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    with catalog.scoped(scope) as db:
        doc = catalog.document(db, scope, ident, action='doc.preview')
        file = db.get(FileAsset, doc.file_id)
        if not file or file.status != 'ready':
            fail(404, 'KNOWLEDGE_SOURCE_UNAVAILABLE', '来源原件已不可用')
        rows = db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.org_id == scope.org_id,
            KnowledgeChunk.document_id == doc.id, KnowledgeChunk.document_version == doc.active_version)
            .order_by(KnowledgeChunk.position).offset((page - 1) * page_size).limit(page_size))
        return {'items': [{'id': row.id, 'content': row.content, 'position': row.position, 'page': row.page,
            'chapter_path': row.chapter_path, 'locator': row.locator, 'document_version': row.document_version} for row in rows],
            'total': doc.chunk_count if doc.active_version else 0, 'page': page, 'page_size': page_size}


# 检查原件可下载权限并审计访问，再以流式响应读取对象存储，避免将整份文件载入内存。
@router.get('/documents/{ident}/download')
# 知识库 ACL 与原件状态验证后下载，不能使用未经鉴权的存储 URL。
def download(ident: UUID, scope: SCOPE):
    with catalog.scoped(scope) as db:
        doc = catalog.document(db, scope, ident, action='doc.download')
        file = db.get(FileAsset, doc.file_id)
        if not file or file.status != 'ready':
            fail(404, 'KNOWLEDGE_SOURCE_UNAVAILABLE', '来源原件已不可用')
        bucket, key, name, size = file.bucket, file.object_key, file.name, file.size_bytes
        catalog.record(db, scope, 'knowledge.source.download', doc.id)
    try:
        response = object_storage().get_object(bucket, key)
    except Exception:
        fail(503, 'STORAGE_UNAVAILABLE', '原件暂时无法读取')
    # 分段发送前复核文档访问条件；请求结束或异常时关闭响应并归还存储连接。
    def stream():
        try:
            for chunk in response.stream(64 * 1024):
                with catalog.scoped(scope) as current:
                    catalog.document(current, scope, ident, action='doc.download')
                yield chunk
        finally:
            response.close(); response.release_conn()
    return StreamingResponse(stream(), media_type='application/octet-stream', headers={
        'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        'Content-Length': str(size), 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-store'})
