"""将用户选中的问答引用固定为带版本的证据片段，交给规划或学术写作继续使用。"""
import hashlib
import json
from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, field_validator
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.entities import Conversation, FileAsset, Membership, Message, ModelConfig
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.models.tasks import TaskRun
from app.modules.agents.loop_contracts import Strict, TaskCreate
from app.services import knowledge_access
from app.services.authorization import fresh_actor


class CitationRef(Strict):
    message_id: UUID
    chunk_id: UUID


class HandoffRequest(Strict):
    expected_workspace_revision: int | None = Field(default=None, ge=0, strict=True)
    client_request_id: UUID
    content: str = Field(min_length=1, max_length=6000)
    citations: list[CitationRef] = Field(min_length=1, max_length=8)

    # 修剪交接文本的首尾空白，拒绝没有实际内容的请求。
    @field_validator('content')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('请输入报告要求')
        return value.strip()


class HandoffIn(HandoffRequest):
    target: Literal['plan']
    format: Literal['docx', 'pdf'] = 'docx'


class AcademicHandoffIn(HandoffRequest):
    target: Literal['academic']
    template_version_id: UUID


# 用组织、成员与请求标识派生稳定的学术交接回执键，供重复请求定位原项目。
def academic_receipt_id(ctx, request_id):
    return uuid5(ctx.org_id, f'knowledge-academic/{ctx.member.id}/{request_id}')


# 按 UTF-8 为引文或请求内容计算 SHA-256，供恢复时核对是否仍为同一内容。
def checksum(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def freeze(db, source, refs):
    """只恢复问答实际使用过的有限前缀，避免扩大为整个知识分块。"""
    selected = {}
    for ref in refs:
        message = db.get(Message, ref.message_id)
        if (not message or message.org_id != source.org_id or message.conversation_id != source.id
                or message.role != 'assistant' or message.status != 'complete'):
            fail(404, 'HANDOFF_SOURCE_UNAVAILABLE', '所选回答不可用')
        if (message.run_details or {}).get('_ask_files'):
            from app.services.ask_files import allowed
            from app.services.authorization import effective_permissions
            if not allowed(db, source.org_id, source.owner_id, message.run_details['_ask_files'],
                           effective_permissions(db, source.org_id, source.owner_id)):
                fail(404, 'HANDOFF_SOURCE_UNAVAILABLE', '所选回答的附件已不可用')
        knowledge_access.guard_dependencies(db, knowledge_access.message_dependencies(db, message))
        rag = (message.run_details or {}).get('rag') or {}
        cited = next((c for c in rag.get('citations', []) if c.get('chunk_id') == str(ref.chunk_id)), None)
        candidate = next((c for c in rag.get('candidates', []) if c.get('chunk_id') == str(ref.chunk_id)), None)
        from app.modules.rag.context import actual_citations
        if (not candidate or not cited or cited.get('n') != candidate.get('n')
                or not actual_citations(message.content, [candidate])):
            fail(422, 'HANDOFF_CITATION_REQUIRED', '请从回答实际引用的片段中选择')
        chunk = db.get(KnowledgeChunk, ref.chunk_id)
        excerpt = candidate.get('text')
        if (not chunk or chunk.org_id != source.org_id or str(chunk.document_id) != candidate.get('document_id')
                or chunk.document_version != candidate.get('document_version') or not excerpt
                or not chunk.content.startswith(excerpt)):
            fail(409, 'HANDOFF_SOURCE_CHANGED', '原回答的摘录无法核对，请重新检索')
        key = (chunk.id, len(excerpt))
        if key not in selected:
            selected[key] = {'number': len(selected) + 1, 'chunk_id': str(chunk.id),
                'document_id': str(chunk.document_id), 'document_version': chunk.document_version,
                'length': len(excerpt), 'sha256': checksum(excerpt), 'message_ids': []}
        messages = selected[key]['message_ids']
        if str(message.id) not in messages:
            messages.append(str(message.id))
    return list(selected.values())


# 从选中的引用按文档和版本归并检索依赖，供交接后持续复核访问权。
def dependencies(refs):
    versions = dict.fromkeys((r['document_id'], r['document_version']) for r in refs)
    return [{'document_id': ident, 'document_version': version, 'usage': 'doc.retrieve'} for ident, version in versions]


# 按冻结的版本和分块定位原文，核对已选范围与摘要，只返回用户选中的引文及出处。
def read_excerpt(db, org, ref):
    row = db.execute(select(KnowledgeChunk, FileAsset.name).join(KnowledgeDocument,
        KnowledgeDocument.id == KnowledgeChunk.document_id).join(FileAsset, FileAsset.id == KnowledgeDocument.file_id)
        .where(KnowledgeChunk.org_id == org, KnowledgeChunk.id == UUID(ref['chunk_id']),
               KnowledgeDocument.id == UUID(ref['document_id']), KnowledgeChunk.document_version == ref['document_version'],
               KnowledgeDocument.active_version == ref['document_version'], KnowledgeDocument.status != 'deleted',
               FileAsset.status == 'ready')).first()
    if row:
        chunk, filename = row
        excerpt = chunk.content[:ref['length']]
        if len(excerpt) == ref['length'] and checksum(excerpt) == ref['sha256']:
            return {'number': ref['number'], 'title': filename, 'document_id': ref['document_id'],
                'document_version': chunk.document_version, 'chunk_id': str(chunk.id), 'page': chunk.page,
                'locator': chunk.locator or chunk.chapter_path or f'片段 {chunk.position + 1}',
                'excerpt': excerpt, 'offset': 0, 'summary': '', 'source': 'knowledge'}
    raise ModelCallError('HANDOFF_SOURCE_CHANGED', '资料版本或原文已变化，请重新检索后创建报告')


# 在成员锁内检查来源会话、已选编号及当前依赖权限，再计算请求签名并查找旧回执，作为两类交接共用的前置步骤。
def prepare_handoff(db, ctx, source_id, body):
    ctx = fresh_actor(db, ctx, 'chat:use', shared=True)
    needed = {'rag:read', 'agents:use', 'files:read', 'files:write'}
    if body.target == 'academic':
        needed.add('skills:use')
    if not needed.issubset(ctx.permissions):
        fail(403, 'HANDOFF_FORBIDDEN', '当前账号缺少此目标需要的知识检索、专家或文件权限')
    db.scalar(select(Membership).where(Membership.id == ctx.member.id).with_for_update())
    source = db.get(Conversation, source_id)
    if (not source or source.org_id != ctx.org_id or source.owner_id != ctx.member.id
            or source.archived_at or source.agent_key):
        fail(404, 'HANDOFF_SOURCE_UNAVAILABLE', '原问答会话不可用')
    values = body.model_dump(mode='json')
    if body.expected_workspace_revision is None:
        values.pop('expected_workspace_revision', None)
    signature = checksum(str(source.id) + json.dumps(values, sort_keys=True))
    previous = db.scalar(select(TaskRun).where(TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id,
        TaskRun.client_request_id == body.client_request_id))
    receipt = db.get(Message, academic_receipt_id(ctx, body.client_request_id))
    if receipt and receipt.run_details.get('handoff_signature') != signature:
        fail(409, 'TASK_REQUEST_CONFLICT', '相同提交编号已用于其他任务或材料')
    if previous and previous.request.get('handoff', {}).get('signature') != signature:
        fail(409, 'TASK_REQUEST_CONFLICT', '相同提交编号已用于其他任务或材料')
    refs = freeze(db, source, body.citations)
    deps = dependencies(refs)
    knowledge_access.guard_dependencies(db, deps)
    if body.target == 'academic':
        knowledge_access.guard_dependencies(db, deps, 'doc.preview')
    elif not knowledge_access.dependencies_allowed(db, deps, 'doc.export'):
        fail(403, 'HANDOFF_EXPORT_FORBIDDEN', '所选资料允许检索，生成可下载报告还需要导出权限')
    try:
        excerpts = [read_excerpt(db, ctx.org_id, ref) for ref in refs]
    except ModelCallError as error:
        fail(409, error.code, error.message)
    return ctx, source, signature, refs, deps, excerpts, previous or receipt


# 复用同一请求的回执，或创建学术项目并按文档分组登记已选引文；回执与项目一并持久化，供客户端断线后恢复。
def create_academic(db, ctx, source_id, body):
    from app.modules.academic import service
    from app.modules.academic.contracts import ProjectIn, SourceIn
    ctx, source, signature, refs, _, excerpts, receipt = prepare_handoff(db, ctx, source_id, body)
    if receipt:
        return service.own(db, ctx, UUID(receipt.run_details['academic_project_id']))
    if not get_settings().knowledge_academic_handoff_enabled:
        fail(409, 'HANDOFF_DISABLED', '学术写作交接暂未启用')
    from app.services.project_workspaces import snapshot_for_conversation
    snapshot_for_conversation(db, source, body.expected_workspace_revision)
    _, template = service.template(db, ctx, body.template_version_id)
    fields = {field['key']: body.content for field in template.definition['fields']
              if field['key'] == 'research_question' and len(body.content) <= field['max_length']}
    project = service.create(db, ctx, ProjectIn(template_version_id=template.id, title='知识资料学术写作',
        fields=fields, target_length=template.definition['target_length']))
    target = db.get(Conversation, project.conversation_id)
    target.model_config_id = source.model_config_id
    target.project_workspace_id = source.project_workspace_id
    groups = {}
    for ref, excerpt in zip(refs, excerpts, strict=True):
        doc = groups.setdefault((ref['document_id'], ref['document_version']), (excerpt['title'], []))
        doc[1].append(ref)
    for (doc_id, version), (title, selected) in groups.items():
        service.add_source(db, ctx, project.id, SourceIn(expected_revision=project.revision,
            title=title, knowledge_document_id=UUID(doc_id)), selected_refs=selected)
    db.add(Message(id=academic_receipt_id(ctx, body.client_request_id), org_id=ctx.org_id,
        conversation_id=project.conversation_id, role='user', content=body.content, run_details={
            'academic_project_id': str(project.id), 'handoff_signature': signature, 'handoff_source': str(source.id)}))
    return project


# 按组织、成员和请求标识恢复回执所指向的项目，检查原会话及当前项目访问权后返回入口。
def recover_academic(db, ctx, source_id, request_id):
    from app.modules.academic import service
    receipt = db.get(Message, academic_receipt_id(ctx, request_id))
    if receipt and receipt.org_id == ctx.org_id and receipt.run_details.get('handoff_source') == str(source_id):
        project = service.own(db, ctx, UUID(receipt.run_details['academic_project_id']))
        return {'conversation_id': project.conversation_id, 'project_id': project.id}


# 在创建规划会话前检查交接引文和模型预算；同一请求复用原运行，将只含选段的证据与新任务共同提交。
def create(db, ctx, source_id, body):
    from app.services import task_runs
    ctx, source, signature, refs, deps, excerpts, previous = prepare_handoff(db, ctx, source_id, body)
    if previous:
        return previous
    if not get_settings().knowledge_plan_handoff_enabled:
        fail(409, 'HANDOFF_DISABLED', '知识报告入口暂未启用，原问答仍可使用')
    from app.services.project_workspaces import snapshot_for_conversation
    snapshot_for_conversation(db, source, body.expected_workspace_revision)
    from app.modules.agents.document_workspace import section_output_tokens
    from app.modules.agents.knowledge_report import REPORT_TARGET_CHARACTERS
    from app.services.context_builder import estimate, input_budget
    model = db.get(ModelConfig, source.model_config_id) if source.model_config_id else None
    if model and model.is_enabled:
        # 入队前拒绝必然无法容纳的选择，后台进程仍会复核完整提示词。
        _, budget = input_budget(model.provider, model.context_window_tokens, section_output_tokens(model.max_tokens, REPORT_TARGET_CHARACTERS))
        selected_input = json.dumps({'goal': body.content, 'sources': excerpts}, ensure_ascii=False)
        if estimate([{'content': selected_input}]) > budget - 256:
            fail(422, 'TASK_CONTEXT_TOO_LARGE', '所选原文超过模型输入预算，请减少所选引文或缩短要求')
    task = TaskCreate(content=body.content.strip(), client_request_id=body.client_request_id)
    target = Conversation(org_id=ctx.org_id, owner_id=ctx.member.id, title='知识资料规划报告',
        project_workspace_id=source.project_workspace_id, chat_mode='plan', model_config_id=source.model_config_id)
    db.add(target)
    db.flush()
    run = task_runs.create(db, ctx, target.id, task)
    run.request = {**run.request, 'handoff': {'version': 1, 'source_id': str(source.id),
        'signature': signature, 'refs': refs, 'format': body.format, 'epoch': knowledge_access.state(db, ctx.org_id)['epoch']},
        'knowledge_dependencies': deps}
    run.state = {**run.state, '_restricted_context': True}
    message = db.get(Message, run.id)
    report_deps = [*deps, *({**dep, 'usage': 'doc.export'} for dep in deps)]
    message.run_details = {**message.run_details, '_knowledge_dependencies': report_deps}
    task_runs.event(db, run, 'sources_selected', {'message': f'已选择 {len(refs)} 条知识引文，确认计划后读取'})
    return run


# 查询交接报告原文时重新校验知识权限，再按冻结的每个引用范围取回正文。
def originals(db, run):
    handoff = run.request.get('handoff')
    if not handoff:
        fail(404, 'HANDOFF_NOT_FOUND', '此任务没有交接引文')
    knowledge_access.guard_dependencies(db, run.request['knowledge_dependencies'])
    try:
        return {'source_id': handoff['source_id'], 'items': [read_excerpt(db, run.org_id, ref) for ref in handoff['refs']]}
    except ModelCallError as error:
        fail(409, error.code, error.message)


# 对照运行绑定的知识权限代次及文档依赖，权限已撤销或来源版本失效时停止执行。
def validate_run(db, run):
    handoff = run.request['handoff']
    deps = run.request['knowledge_dependencies']
    if (knowledge_access.state(db, run.org_id)['epoch'] != handoff['epoch']
            or not knowledge_access.dependencies_allowed(db, deps)
            or not knowledge_access.dependencies_allowed(db, deps, 'doc.export')):
        raise ModelCallError('HANDOFF_SOURCE_CHANGED', '来源权限或版本已变化，请重新选择资料')
