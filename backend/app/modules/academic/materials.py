"""重新校验写作材料的访问权限，解析原件并为当前写作任务选择相关段落。

在访问边界复核授权，将耗时的原件解析放在数据库事务外执行。
"""

import hashlib
import json
import math
import re
from types import SimpleNamespace

from minio.error import MinioException
from sqlalchemy import select
from urllib3.exceptions import HTTPError

from app.api.files import own_file
from app.core.config import get_settings
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.integrations.storage import object_storage
from app.models.entities import Membership, User
from app.models.knowledge import KnowledgeChunk
from app.modules.base import ExecutionScope
from app.modules.rag import catalog
from app.modules.rag.parsing import parse_document
from app.services import agent_runs


# 后台任务按运行的组织和成员重新构造授权上下文，以最新权限访问写作材料。
def runtime_context(db, run):
    member = db.get(Membership, run.owner_id)
    return SimpleNamespace(
        org_id=run.org_id,
        member=member,
        user=db.get(User, member.user_id),
        permissions=agent_runs.permissions(db, run.org_id, run.owner_id),
    )


# 把当前成员权限转换为材料读取所需的执行范围，供知识库目录复核访问。
def scope(ctx) -> ExecutionScope:
    return ExecutionScope(
        ctx.org_id,
        ctx.member.id,
        ctx.user.id,
        "academic-materials",
        frozenset(ctx.permissions),
    )


# 根据来源种类分别复核个人文件或知识文档的访问条件与版本，在来源失效时阻止继续使用。
def validate_access(db, ctx, source) -> None:
    if source.knowledge_document_id:
        doc = catalog.document(db, scope(ctx), source.knowledge_document_id, action='doc.preview')
        if (
            not doc.active_version
            or doc.active_version != source.document_version
            or doc.file_id != source.file_id
        ):
            fail(
                409,
                "ACADEMIC_SOURCE_CHANGED",
                "知识文档版本已改变，请重新添加资料并准备提纲",
            )
        from app.models.entities import FileAsset

        file = db.get(FileAsset, source.file_id)
    elif source.file_id:
        file = own_file(db, ctx, source.file_id)
    else:
        return
    if not file or file.status != "ready" or file.sha256 != source.file_sha256:
        fail(409, "ACADEMIC_SOURCE_CHANGED", "资料原件不可用或已改变，请重新选择")


def selection_query(title: str, fields: dict, instructions: str = "") -> str:
    """按已固定的用户目标评估相关度，字段名不参与关键词匹配。"""
    return json.dumps([title, *fields.values(), instructions], ensure_ascii=False)


# 从查询中提取中英文词项并去重，用于给材料窗口排序。
def _terms(query: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,6}", query.lower())))


# 按指定长度切分带位置的材料段落，供选段时兼顾相关性与覆盖面。
def _windows(passages, size: int = 1500):
    for passage in passages:
        parent = passage.get("source_passage_id", passage["id"])
        base = passage.get("offset", 0)
        for start in range(0, len(passage["text"]), size):
            offset = base + start
            yield {**passage, "id": f"{parent}:{offset}", "source_passage_id": parent,
                   "offset": offset, "text": passage["text"][start:start + size]}


def _select_windows(passages, query: str, limit: int, *, document_order=False) -> list[dict]:
    """优先选择相关证据的完整窗口，并在剩余预算内兼顾材料覆盖面。"""
    if limit < 50:
        return []
    size = min(1500, limit)
    terms = _terms(query)
    ranked = []
    for index, passage in enumerate(_windows(passages, size)):
        text = passage["text"].lower()
        ranked.append((sum(term in text for term in terms), index, passage))
    # 命中查询词越多的窗口越靠前；同分时按文中位置选择，使重复执行得到相同结果。
    by_score = sorted(ranked, key=lambda row: (-row[0], row[1]))
    chosen, seen, remaining = [], set(), limit

    # 在可用预算内选入尚未使用的窗口，同时更新去重集合和已选内容。
    def take(row, available):
        nonlocal remaining
        _, index, passage = row
        count = len(passage["text"])
        if index in seen or count > min(available, remaining):
            return False
        chosen.append(row)
        seen.add(index)
        remaining -= count
        return True

    # 为不同文档保留覆盖空间，后续拟合提示词时仍优先考虑最相关的片段。
    priority_remaining = max(size, limit * 3 // 4)
    for row in by_score:
        if not row[0]:
            break
        if take(row, priority_remaining):
            priority_remaining -= len(row[2]["text"])
    # 余下预算按文档位置均匀取样，先尝试首尾窗口，以便没有查询词命中时仍能覆盖文档两端。
    anchors = min(len(ranked), max(2, math.ceil(limit / size)))
    positions = list(dict.fromkeys(round(i * (len(ranked) - 1) / max(1, anchors - 1)) for i in range(anchors)))
    positions = [positions[0], positions[-1], *positions[1:-1]] if positions else []
    for index in positions:
        take(ranked[index], remaining)
    for row in by_score:
        take(row, remaining)
    if document_order:
        # 材料展示需要原文顺序时只重排已经选中的窗口，不重新计算入选范围。
        chosen.sort(key=lambda row: row[1])
    return [row[2] for row in chosen]


# 按来源身份标记识别由问答交接的已选片段，限制后续可读范围。
def is_selected(source):
    return (getattr(source, 'identity_key', '') or '').startswith('selected:')


# 重新读取每条已选引文对应的原始片段和位置，证据缺失或不匹配时拒绝使用。
def selected_originals(db, org_id, source):
    from app.services.evidence_handoffs import read_excerpt
    passages = []
    for ref in source.passages:
        if ref['document_id'] != str(source.knowledge_document_id) or ref['document_version'] != source.document_version:
            fail(409, 'ACADEMIC_SOURCE_CHANGED', '材料与交接记录不一致')
        try:
            item = read_excerpt(db, org_id, ref)
        except ModelCallError as error:
            fail(409, error.code, error.message)
        passages.append({'id': str(ref['number']), 'chunk_id': ref['chunk_id'], 'text': item['excerpt'],
                         'page': item['page'], 'locator': item['locator'], 'number': ref['number']})
    if not passages:
        fail(409, 'ACADEMIC_SOURCE_CHANGED', '已选材料清单为空，请重新交接')
    return passages


# 复核来源访问权，再按来源类型固定文本、文件标识或知识分块。交接引文只保留已选范围，普通材料按选择器版本处理。
def snapshot(db, ctx, source, *, query: str = "", selection_version: int = 1) -> dict:
    validate_access(db, ctx, source)
    result = {
        "id": str(source.id),
        "title": source.title,
        "authors": source.authors,
        "year": source.year,
        "doi": source.doi,
        "evidence_level": source.evidence_level,
        "metadata_status": source.metadata_status,
        "file_sha256": source.file_sha256,
        "document_version": source.document_version,
        "passages": source.passages,
    }
    if is_selected(source):
        result['passages'] = selected_originals(db, ctx.org_id, source)
        result.update(scope='selected_excerpts', knowledge_document_id=str(source.knowledge_document_id),
                      original_characters=sum(len(p['text']) for p in result['passages']))
    elif source.knowledge_document_id:
        chunks = db.scalars(
            select(KnowledgeChunk)
            .where(
                KnowledgeChunk.org_id == ctx.org_id,
                KnowledgeChunk.document_id == source.knowledge_document_id,
                KnowledgeChunk.document_version == source.document_version,
            )
            .order_by(KnowledgeChunk.position)
            .execution_options(yield_per=128)
        )
        result["passages"] = []
        count = 0
        # 按入库约定，含重复标题前缀在内的单个分块最多 3000 个字符。
        # 由于前缀和重叠内容会重复，各分块的总长度可能超过原文两倍。
        settings = get_settings()
        scan_limit = settings.rag_max_chunks * 3000
        for index, chunk in enumerate(chunks):
            count += len(chunk.content)
            if selection_version >= 2 and (count > scan_limit or index >= settings.rag_max_chunks):
                raise ModelCallError("ACADEMIC_SOURCE_TOO_LARGE", "知识文档切片超过扫描上限，请拆分资料或重新索引")
            if selection_version < 2 and count > 100000:
                continue
            result["passages"].append(
                {
                    "id": str(chunk.id),
                    "text": chunk.content,
                    "page": chunk.page,
                    "locator": chunk.locator or chunk.chapter_path,
                }
            )
        result["original_characters"] = count
        if selection_version >= 2:
            result["passages"] = _select_windows(result["passages"], query, 100000, document_order=True)
            result["selection_version"] = 2
            result["selected_characters"] = sum(len(item["text"]) for item in result["passages"])
            result["truncated"] = result["selected_characters"] < count
        if not result["passages"]:
            fail(409, "ACADEMIC_SOURCE_NOT_READY", "知识文档尚无可用切片")
    elif source.file_id and not source.passages:
        from app.models.entities import FileAsset

        file = db.get(FileAsset, source.file_id)
        result["object"] = {
            "bucket": file.bucket,
            "key": file.object_key,
            "name": file.name,
            "sha256": file.sha256,
        }
    return result


# 从对象存储限量读取原件并检查内容摘要，解析为带位置的段落；无论解析成功与否都释放下载连接。
def parse_file(value: dict) -> list[dict]:
    try:
        handle = object_storage().get_object(value["bucket"], value["key"])
        try:
            raw = handle.read(get_settings().max_upload_bytes + 1)
        finally:
            handle.close()
            handle.release_conn()
    except (MinioException, OSError, HTTPError):
        raise ModelCallError("ACADEMIC_SOURCE_UNAVAILABLE", "无法读取附件原件，请核对文件是否仍可用后重试") from None
    if (
        len(raw) > get_settings().max_upload_bytes
        or hashlib.sha256(raw).hexdigest() != value["sha256"]
    ):
        raise ModelCallError("ACADEMIC_SOURCE_CHANGED", "资料原件校验失败")
    blocks = parse_document(value["name"], raw)
    result, count = [], 0
    for index, block in enumerate(blocks):
        for offset in range(0, len(block.text), 5000):
            text = block.text[offset : offset + 5000]
            count += len(text)
            if count > 100000:
                raise ModelCallError(
                    "ACADEMIC_SOURCE_TOO_LARGE",
                    "单篇资料文本超过10万字符，请拆分或改用指定知识库文档",
                )
            result.append(
                {
                    "id": f"p{index}-{offset}",
                    "text": text,
                    "page": block.page,
                    "locator": block.locator,
                }
            )
    return result


# 根据冻结的选段协议处理材料，在给定预算内保留相关段落；已选引文和旧版快照沿用各自的范围。
def selected_passages(source: dict, query: str, limit: int = 12000, *, selection_version: int = 1) -> list[dict]:
    if source.get('scope') == 'selected_excerpts':
        return source['passages']
    if selection_version >= 2:
        return _select_windows(source["passages"], query, limit)

    terms = re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,6}", query.lower())
    passages = sorted(
        enumerate(source["passages"]),
        key=lambda pair: (
            -sum(term in pair[1]["text"].lower() for term in terms),
            pair[0],
        ),
    )
    result, remaining = [], limit
    for _, passage in passages:
        if remaining < 50:
            break
        text = passage["text"][: min(5000, remaining)]
        result.append({**passage, "text": text})
        remaining -= len(text)
    return result
