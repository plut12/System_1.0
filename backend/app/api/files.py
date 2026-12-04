# 提供个人文件的上传、列表、预览、下载和删除接口，按文件归属检查访问权限。
import hashlib
import logging
import mimetypes
import tempfile
from pathlib import PurePosixPath
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import func, select

from app.api.deps import CTX, DB, require
from app.core.config import get_settings
from app.core.db import set_memory_scope
from app.core.errors import fail
from app.core.validation import database_text
from app.integrations.storage import object_storage
from app.models.entities import FileAsset
from app.services.audit import audit

router = APIRouter(prefix="/files", tags=["文件"])
ALLOWED = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv", ".png", ".jpg", ".jpeg"}
logger = logging.getLogger(__name__)
MARKDOWN_PREVIEW_BYTES = 1024 * 1024


# 返回文件的业务元数据，不生成可绕过认证的对象存储地址。
def file_dict(item):
    return {"id": item.id, "name": item.name, "owner_id": item.owner_id, "size_bytes": item.size_bytes,
            "content_type": item.content_type, "status": item.status, "created_at": item.created_at}


# 查找当前组织内有权操作的文件；跨成员访问还需额外权限。
def own_file(db, ctx, file_id, for_write=False):
    query = select(FileAsset).where(FileAsset.id == file_id, FileAsset.org_id == ctx.org_id, FileAsset.status != "deleted")
    if for_write or "files:read_all" not in ctx.permissions:
        query = query.where(FileAsset.owner_id == ctx.member.id)
    item = db.scalar(query)
    if not item:
        fail(404, "NOT_FOUND", "文件不存在")
    if not db.scalar(select(func.kg_file(item.id, 'doc.remove' if for_write else 'doc.download'))):
        fail(404, 'NOT_FOUND', '文件不存在或来源权限已失效')
    return item


# 按文件读取权限分页查询可访问的有效文件，保留稳定的时间排序。
@router.get("")
def list_files(db: DB, ctx: CTX, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
               q: str = Query('', max_length=200), status: str = Query('', pattern='^(|ready|pending|failed|deleting)$'),
               file_type: str = Query('', pattern='^(|pdf|docx|xlsx|pptx|txt|md|csv|png|jpg|jpeg)$'),
               owned_only: bool = False):
    require(ctx, "files:read")
    query = select(FileAsset).where(FileAsset.org_id == ctx.org_id, FileAsset.in_file_space, FileAsset.status != "deleted", func.kg_file(FileAsset.id, 'doc.download'))
    if owned_only or "files:read_all" not in ctx.permissions:
        query = query.where(FileAsset.owner_id == ctx.member.id)
    if owned_only:
        query = query.where(FileAsset.custodian_kb_id.is_(None))
    if q.strip():
        query = query.where(FileAsset.name.icontains(q.strip(), autoescape=True))
    if status:
        query = query.where(FileAsset.status == status)
    if file_type:
        query = query.where(FileAsset.name.iendswith('.' + file_type, autoescape=True))
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    items = list(db.scalars(query.order_by(FileAsset.created_at.desc(), FileAsset.id.desc()).offset((page - 1) * page_size).limit(page_size)))
    from app.modules.rag.catalog import file_links
    links = file_links(db, ctx, [item.id for item in items])
    return {"items": [{**file_dict(f), 'knowledge_bases': links.get(f.id, [])} for f in items], "total": count, "page": page, "page_size": page_size}


# 校验类型与大小，持久化元数据并上传私有对象；失败时保存补偿状态。
@router.post("", status_code=201)
def upload_file(request: Request, file: UploadFile, db: DB, ctx: CTX, custodian_kb_id: UUID | None = Query(None)):
    return store_upload(request, file, db, ctx, custodian_kb_id, in_file_space=True)


@router.post('/chat-attachments', status_code=201)
def upload_chat_attachment(request: Request, file: UploadFile, db: DB, ctx: CTX):
    require(ctx, 'chat:use')
    return store_upload(request, file, db, ctx, None, in_file_space=ctx.member.chat_upload_to_space)


def store_upload(request, file, db, ctx, custodian_kb_id, *, in_file_space: bool):
    require(ctx, "files:write")
    if custodian_kb_id:
        from app.modules.base import ExecutionScope
        from app.services.knowledge_access import require_kb
        scope = ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request.state.request_id, frozenset(ctx.permissions))
        require_kb(db, scope, custodian_kb_id, 'doc.create')
    settings = get_settings()
    name = PurePosixPath((file.filename or "file").replace("\\", "/")).name[:255]
    try:
        database_text(name)
    except ValueError:
        fail(422, "FILE_NAME", "文件名包含无效字符，请重命名后上传")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in ALLOWED:
        fail(422, "FILE_TYPE", "支持 PDF、Office 文档、文本、CSV 和常见图片")
    size, digest = 0, hashlib.sha256()
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as temporary:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_bytes:
                fail(413, "FILE_TOO_LARGE", "文件不能超过 20 MiB")
            digest.update(chunk)
            temporary.write(chunk)
        if size == 0:
            fail(422, "EMPTY_FILE", "不能上传空文件")
        temporary.seek(0)
        file_id = uuid4()
        item = FileAsset(id=file_id, org_id=ctx.org_id, owner_id=ctx.member.id, name=name,
            bucket=settings.minio_bucket, object_key=f"{ctx.org_id}/{file_id}/{uuid4().hex}{suffix}",
            in_file_space=in_file_space,
            size_bytes=size, sha256=digest.hexdigest(), content_type=mimetypes.guess_type(name)[0] or "application/octet-stream", custodian_kb_id=custodian_kb_id)
        db.add(item)
        db.commit()
        set_memory_scope(db, ctx.org_id, ctx.member.id)
        try:
            object_storage().put_object(item.bucket, item.object_key, temporary, size, content_type=item.content_type)
        except Exception:
            item.status = "failed"
            db.commit()
            logger.warning("Object upload failed", exc_info=False)
            fail(503, "STORAGE_UNAVAILABLE", "文件存储暂时不可用，请稍后重试")
        item.status = "ready"
        audit(db, ctx, request, "file.upload", "file", item.id, {"size_bytes": size})
        db.flush()
        return file_dict(item)


# 重新验证文件权限和 ready 状态，再以流响应传输 MinIO 对象。
@router.get("/{file_id}/download")
def download_file(file_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, "files:read")
    item = own_file(db, ctx, file_id)
    if item.status != "ready":
        fail(409, "FILE_NOT_READY", "文件当前不可下载")
    try:
        stream = object_storage().get_object(item.bucket, item.object_key)
    except Exception:
        fail(503, "STORAGE_UNAVAILABLE", "文件存储暂时不可用")
    audit(db, ctx, request, "file.download", "file", item.id)

    # 逐块读取对象正文，并在正常结束或客户端断开时关闭、释放连接。
    def chunks():
        try:
            for chunk in stream.stream(64 * 1024):
                from app.core.db import SessionFactory
                with SessionFactory.begin() as probe:
                    set_memory_scope(probe, ctx.org_id, ctx.member.id)
                    own_file(probe, ctx, file_id)
                yield chunk
        finally:
            stream.close()
            stream.release_conn()
    return StreamingResponse(chunks(), media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(item.name, safe='')}",
        "Content-Length": str(item.size_bytes), "X-Content-Type-Options": "nosniff"})


# 只读预览实际 Markdown 对象，复用下载授权；限制解码体积，不向浏览器暴露存储路径。
@router.get("/{file_id}/preview")
def preview_file(file_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, "files:read")
    item = own_file(db, ctx, file_id)
    if item.status != "ready":
        fail(409, "FILE_NOT_READY", "文件当前不可预览")
    if PurePosixPath(item.name).suffix.lower() not in {".md", ".markdown"}:
        fail(415, "PREVIEW_TYPE", "当前仅支持 Markdown 报告预览，请下载此文件查看")
    if item.size_bytes > MARKDOWN_PREVIEW_BYTES:
        fail(413, "PREVIEW_TOO_LARGE", "报告超过 1 MiB，请下载查看完整内容")
    stream = None
    try:
        stream = object_storage().get_object(item.bucket, item.object_key)
        # 同时检查真实字节数，元数据不能绕过内存上限。
        raw = stream.read(MARKDOWN_PREVIEW_BYTES + 1)
    except Exception:
        fail(503, "STORAGE_UNAVAILABLE", "报告内容暂时无法读取，请稍后重试")
    finally:
        if stream is not None:
            stream.close()
            stream.release_conn()
    if len(raw) > MARKDOWN_PREVIEW_BYTES:
        fail(413, "PREVIEW_TOO_LARGE", "报告超过 1 MiB，请下载查看完整内容")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        fail(422, "PREVIEW_ENCODING", "报告不是 UTF-8 文本，请下载查看")
    if "\x00" in content:
        fail(422, "PREVIEW_ENCODING", "报告包含非文本内容，请下载查看")
    audit(db, ctx, request, "file.preview", "file", item.id)
    return JSONResponse({"id": str(item.id), "name": item.name, "size_bytes": len(raw), "content": content},
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


# 校验删除权限后删除私有对象并推进元数据状态；不把异常标记为成功。
@router.delete("/{file_id}")
def delete_file(file_id: UUID, request: Request, db: DB, ctx: CTX):
    require(ctx, "files:write")
    item = own_file(db, ctx, file_id, for_write=True)
    from app.models.knowledge import KnowledgeDocument
    from app.modules.base import ExecutionScope
    from app.modules.rag import catalog
    if 'rag:write' in ctx.permissions:
        scope = ExecutionScope(ctx.org_id, ctx.member.id, ctx.user.id, request.state.request_id, frozenset(ctx.permissions))
        for doc in db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.org_id == ctx.org_id,
                KnowledgeDocument.file_id == item.id, KnowledgeDocument.owner_id == ctx.member.id, KnowledgeDocument.status != 'deleted')):
            catalog.remove_document(db, scope, doc)
    item.status = "deleting"
    db.commit()
    set_memory_scope(db, ctx.org_id, ctx.member.id)
    try:
        object_storage().remove_object(item.bucket, item.object_key)
    except Exception:
        fail(503, "STORAGE_UNAVAILABLE", "删除未完成，可稍后重试")
    item.status = "deleted"
    audit(db, ctx, request, "file.delete", "file", item.id)
    return {"ok": True}
