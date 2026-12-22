"""校验和绑定个人任务附件，按范围读取文件文本供规划执行器使用。

任务附件仅读取所需内容，不触发知识库入库。
"""
import hashlib
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import fail
from app.core.db import SessionFactory, set_memory_scope
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.entities import FileAsset
from app.modules.rag.parsing import SUPPORTED, parse_document
from app.modules.agents.parsed_file_cache import ParsedText, ParsedTextCache


_PARSED_TEXT_VERSION = 1
_parsed_texts = ParsedTextCache()


# 检查文件所属组织、所有者及可用状态，用于绑定和读取时复核同一原件。
def eligible(file, org, owner):
    return (file is not None and file.org_id == org and file.owner_id == owner
            and file.status == 'ready' and not file.custodian_kb_id and not file.knowledge_dependencies)


def check_format(file):
    if PurePosixPath(file.name).suffix.lower() not in SUPPORTED:
        fail(422, 'TASK_FILE_TYPE', '附件支持PDF、DOCX、XLSX、PPTX、文本、CSV及常见图片')
    if file.size_bytes > get_settings().max_upload_bytes:
        fail(413, 'TASK_FILE_TOO_LARGE', '附件超过文件上传大小限制，请拆分文件')


# 一次查询当前成员可用的附件，按请求顺序检查文件类型和元数据，生成任务绑定信息。
def bind(db, ctx, identifiers):
    if not identifiers:
        return []
    if 'files:read' not in ctx.permissions:
        fail(403, 'FORBIDDEN', '读取附件需要文件读取权限')
    available = {file.id: file for file in db.scalars(select(FileAsset).where(
        FileAsset.id.in_(identifiers), FileAsset.org_id == ctx.org_id,
        FileAsset.owner_id == ctx.member.id).order_by(FileAsset.id).with_for_update(read=True))}
    result = []
    for ident in identifiers:
        file = available.get(ident)
        if not eligible(file, ctx.org_id, ctx.member.id):
            fail(404, 'ATTACHMENT_UNAVAILABLE', '部分附件不存在或已不可用，请重新选择本人文件')
        check_format(file)
        result.append({'id': str(file.id), 'name': file.name, 'size_bytes': file.size_bytes,
                       'sha256': file.sha256, 'content_type': file.content_type})
    return result


# 重新检查任务绑定的附件与当前可读范围，文件已删除或权限失效时中止执行。
def validate(db, run, allowed, *, require_active=True):
    attachments = run.request.get('attachments', [])
    from app.modules.agents import workspace_scope
    snapshot = run.request.get('workspace')
    if require_active:
        workspace_scope.active(db, run.org_id, run.owner_id, snapshot)
    sources = (run.state or {}).get('_workspace_reads', []) if workspace_scope.workspace_id(snapshot) else []
    if not attachments and not sources:
        return
    if 'files:read' not in allowed:
        raise ModelCallError('TASK_ACCESS_REVOKED', '附件读取权限已撤销')
    workspace_scope.validate_sources(db, run.org_id, run.owner_id, snapshot, sources, allowed)
    validate_bound_attachments(db, run)


def validate_bound_attachments(db, run):
    """已核对文件权限后，单独检查显式绑定的附件元数据，不读取工作区其他材料。"""
    attachments = run.request.get('attachments', [])
    if not attachments:
        return
    rows = {str(file.id): file for file in db.scalars(select(FileAsset).where(
        FileAsset.id.in_([UUID(item['id']) for item in attachments]),
        FileAsset.org_id == run.org_id, FileAsset.owner_id == run.owner_id))}
    for item in attachments:
        file = rows.get(item['id'])
        if (not eligible(file, run.org_id, run.owner_id) or file.sha256 != item['sha256']
                or file.size_bytes != item['size_bytes']):
            raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '附件已删除、不可访问或版本改变，请重新选择文件启动任务')


def read_verified_object(bucket, key, size, sha256, expected_sha=None):
    handle = object_storage().get_object(bucket, key)
    try:
        raw = handle.read(get_settings().max_upload_bytes + 1)
    finally:
        handle.close()
        handle.release_conn()
    if len(raw) > get_settings().max_upload_bytes:
        raise ModelCallError('TASK_FILE_TOO_LARGE', '文件超过读取大小限制')
    content_hash = hashlib.sha256(raw).hexdigest()
    if len(raw) != size or sha256 and content_hash != sha256:
        raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '附件原件校验失败，请重新上传文件')
    if expected_sha is not None and expected_sha != content_hash:
        raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '附件版本已改变，请重新选择')
    return raw, content_hash


# 每次先复核文件归属并校验下载字节的哈希，再复用解析缓存，按请求范围返回文本与位置。
def read(snapshot, values):
    from app.modules.agents import workspace_scope
    with SessionFactory.begin() as db:
        set_memory_scope(db, snapshot['org_id'], snapshot['owner_id'])
        request = snapshot.get('request', {})
        workspace_scope.active(db, snapshot['org_id'], snapshot['owner_id'], request.get('workspace'))
        file = db.get(FileAsset, UUID(str(values['file_id'])))
        entry = workspace_scope.permitted_file(db, snapshot['org_id'], snapshot['owner_id'],
                    request, file, expected_entry=values.get('_workspace_entry_id'),
                    frozen_source_sha=values.get('_frozen_local_sha256'))
        entry_id = str(entry.id) if entry else None
        if file.size_bytes > get_settings().max_upload_bytes:
            raise ModelCallError('TASK_FILE_TOO_LARGE', '文件超过读取大小限制，请拆分文件')
        name, bucket, key, sha256, size = file.name, file.bucket, file.object_key, file.sha256, file.size_bytes
    raw, content_hash = read_verified_object(bucket, key, size, sha256)
    settings = get_settings()
    # 缓存命中仅略过重复解析；每次读取仍校验所有者、可用状态与当前对象字节，
    # 旧元数据缺少哈希时也须完成上述检查。
    cache_key = (str(snapshot['org_id']), str(snapshot['owner_id']), str(values['file_id']),
                 content_hash, PurePosixPath(name).suffix.lower(), settings.rag_max_pages,
                 settings.rag_max_characters, settings.max_upload_bytes, _PARSED_TEXT_VERSION)
    # 从经校验的原件字节提取文本和页数，将解析失败转为任务可识别的错误。
    def extract():
        try:
            blocks = parse_document(name, raw)
        except ModelCallError as error:
            raise ModelCallError('TASK_FILE_PARSE_FAILED', error.message.replace('入库', '读取')) from None
        # 位置与偏移量的序列化方式必须和材料笔记一致，才能准确还原来源。
        text = '\n\n'.join((f'[{block.locator}]\n' if block.locator else '') + block.text for block in blocks)
        return ParsedText(text, max((block.page or 0 for block in blocks), default=0))
    parsed = _parsed_texts.get_or_parse(cache_key, extract)
    text = parsed.text
    offset, limit = values.get('offset', 0), values.get('max_characters', 10000)
    if offset >= len(text) and offset != 0:
        raise ModelCallError('TASK_FILE_RANGE', '读取位置超出文档范围，请使用上次返回的next_offset')
    end = min(len(text), offset + limit)
    return {'file_id': str(values['file_id']), 'name': name, 'sha256': sha256,
            **({'content_sha256': content_hash} if entry_id and not sha256 else {}),
            **({'entry_id': entry_id} if entry_id else {}),
            'content': text[offset:end], 'offset': offset, 'next_offset': end if end < len(text) else None,
            'total_characters': len(text), 'truncated': end < len(text),
            'page_count': parsed.page_count,
            'note': '正文为有界摘录；next_offset非空时可继续read_file，不能声称仅据摘录已审阅全文。'}
