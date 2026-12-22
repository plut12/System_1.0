"""Resolve a member's explicit, single-turn selection before queueing any work."""
import hashlib
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.entities import Message
from app.models.tasks import TaskAction, TaskRun
from app.sandbox.contract import TOOL as CSV_TOOL


class CSVSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['local_node', 'workspace_entry']
    node_id: UUID | None = None
    entry_id: UUID | None = None
    sha256: str | None = Field(None, pattern=r'^[0-9a-f]{64}$')

    @model_validator(mode='after')
    def strict_source(self):
        if self.kind == 'local_node' and self.node_id and self.sha256 and not self.entry_id:
            return self
        if self.kind == 'workspace_entry' and self.entry_id and not self.node_id and not self.sha256:
            return self
        raise ValueError('请选择精确的项目文件或设备文件版本')


class TurnSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['skill', 'expert', 'tool', 'review']
    key: str = Field(min_length=1, max_length=100)
    definition_id: UUID | None = None
    version: int | None = Field(default=None, ge=1)
    release_id: UUID | None = None
    source_message_id: UUID | None = None
    source_file_id: UUID | None = None
    search_source: Literal['crossref', 'arxiv', 'wikipedia', 'github'] | None = None
    parent_id: UUID | None = None
    parent_version: int | None = Field(default=None, ge=1)
    source: CSVSource | None = None
    delivery_mode: Literal['server_only', 'create_only'] | None = None

    @model_validator(mode='after')
    def validate_reference(self):
        if self.release_id and self.kind not in {'expert', 'skill', 'review'}:
            raise ValueError('该能力选择不能指定发布版本')
        if self.kind == 'tool':
            if self.definition_id or self.version:
                raise ValueError('工具应使用已注册的工具标识')
        elif not self.definition_id or not self.version:
            raise ValueError('请选择具体定义及其版本')
        if (self.parent_id is None) != (self.parent_version is None) or (self.parent_id and self.kind not in {'skill', 'review'}):
            raise ValueError('请选择有效的专家操作及其所属版本')
        if (self.source_message_id or self.source_file_id) and (self.kind != 'tool' or self.key not in {'export-docx', 'export-pdf'}):
            raise ValueError('只有导出工具可指定稿件来源')
        if self.search_source and (self.kind != 'tool' or self.key != 'web_search'):
            raise ValueError('只有资料检索可指定检索来源')
        if self.source and (self.kind != 'tool' or self.key != CSV_TOOL):
            raise ValueError('只有 CSV 统计支持选择此类来源')
        if self.kind == 'tool' and self.key == CSV_TOOL:
            self.delivery_mode = self.delivery_mode or 'server_only'
        elif self.delivery_mode is not None:
            raise ValueError('只有 CSV 统计支持选择结果交付方式')
        return self


def resolve_method(db, ctx, selection, *, mode='ask'):
    from app.services import chat_skills, definition_catalog
    from app.api.deps import require
    from app.models.catalog import Agent
    skill = chat_skills.resolve(db, ctx, selection.definition_id, visible=True, release_id=selection.release_id, mode=mode)
    if skill['key'] != selection.key or skill['version'] != selection.version:
        fail(409, 'CAPABILITY_CHANGED', '指定技能已变化，请重新选择')
    if selection.parent_id:
        require(ctx, 'agents:use')
        parent = definition_catalog.own(db, Agent, ctx.org_id, selection.parent_id)
        skills = definition_catalog.linked(db, parent)
        if (parent.version != selection.parent_version or not parent.is_visible or parent.executor_key != 'manuscript'
                or not definition_catalog.executable(parent, skills, ctx.permissions)
                or not any(item.id == selection.definition_id for item in skills)):
            fail(409, 'CAPABILITY_CHANGED', '专家与所选操作的关联已变化，请重新选择')
    if selection.kind == 'review' and skill['stage'] != 'reviewing':
        fail(409, 'CAPABILITY_CHANGED', '所选操作不支持独立审校')
    return skill


DIRECT_TOOLS = {'web_search', 'read_file', 'list_files', 'export-docx', 'export-pdf', 'save_markdown', CSV_TOOL}


def source_message(db, conversation, ident, allowed):
    """Only export a completed reply belonging to the selected conversation."""
    from app.services import ask_files, knowledge_access
    from app.modules.agents import task_files
    message = db.scalar(select(Message).where(Message.id == ident, Message.org_id == conversation.org_id,
        Message.conversation_id == conversation.id, Message.role == 'assistant', Message.status == 'complete'))
    if not message or not message.content.strip():
        raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '请选择本会话已完成且有正文的回复')
    details = message.run_details or {}
    if details.get('integration'):
        raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '外部来源仅限当前任务，不能作为普通回复导出')
    if knowledge_access.message_dependencies(db, message) or (details.get('rag') or {}).get('evidence_count'):
        raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '知识库来源请使用带引用权限的报告导出')
    if refs := details.get('_ask_files'):
        if not ask_files.allowed(db, conversation.org_id, conversation.owner_id, refs, allowed):
            raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '回复引用的附件已不可用')
    if details.get('task_run_id'):
        prior = db.get(TaskRun, message.id)
        if not prior or prior.request.get('knowledge_dependencies') or prior.request.get('handoff'):
            raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '该任务需要通过原任务导出')
        task_files.validate(db, prior, allowed)
        from app.modules.agents.loop_tools import check_access
        for read in db.scalars(select(TaskAction).where(TaskAction.org_id == conversation.org_id,
                TaskAction.run_id == prior.id, TaskAction.name == 'read_file', TaskAction.status == 'completed')):
            check_access(db, prior, read, allowed)
    return message


def source_artifact(db, conversation, ident, allowed):
    from app.modules.agents.document_workspace import artifact_metadata
    prior = db.scalar(select(TaskRun).join(TaskAction, TaskRun.id == TaskAction.run_id).where(
        TaskAction.id == ident, TaskRun.org_id == conversation.org_id, TaskRun.owner_id == conversation.owner_id,
        TaskRun.conversation_id == conversation.id, TaskRun.status == 'completed'))
    if not prior or 'files:read' not in allowed:
        raise ModelCallError('CAPABILITY_SOURCE_UNAVAILABLE', '请选择本会话可读取的已完成稿件')
    source_message(db, conversation, prior.id, allowed)
    return artifact_metadata(db, prior, ident)


def resolve(db, ctx, conversation, selection, content, attachment_ids):
    from app.services import chat_skills, definition_catalog
    from app.modules.tools.service import catalog
    from app.modules.agents.loop_tools import TOOL_PERMISSIONS
    request = selection.model_dump(mode='json', exclude_none=True)
    kind, key = selection.kind, selection.key
    if kind == 'tool':
        tool = next((t for t in catalog(ctx.permissions) if t.key == key), None)
        if key not in DIRECT_TOOLS or not tool or not tool.available:
            fail(409, 'CAPABILITY_UNAVAILABLE', '此工具未就绪或需要在所属流程中使用')
        action = 'export_document' if key.startswith('export-') else key
        if not TOOL_PERMISSIONS[action].issubset(ctx.permissions):
            fail(403, 'FORBIDDEN', '缺少使用此工具所需的权限')
        if key == 'read_file' and len(attachment_ids) != 1:
            fail(422, 'CAPABILITY_INPUT', '请为本次读取选择一个文件')
        if key == CSV_TOOL and len(attachment_ids) != (0 if selection.source else 1):
            fail(422, 'CAPABILITY_INPUT', '请单独选择一份 CSV 附件、项目文件或设备文件')
        if key not in {'read_file', CSV_TOOL} and attachment_ids:
            fail(422, 'CAPABILITY_INPUT', '此工具不使用草稿中的附件，请移除附件或更换能力')
        if key == 'web_search' and len(content) > 300:
            fail(422, 'CAPABILITY_INPUT', '检索词最多 300 个字符')
        if action == 'export_document':
            if bool(selection.source_message_id) == bool(selection.source_file_id):
                fail(422, 'CAPABILITY_INPUT', '请选择一份已保存稿件或一条回复')
            try:
                if selection.source_file_id:
                    request['source_sha256'] = source_artifact(db, conversation, selection.source_file_id, ctx.permissions)['sha256']
                else:
                    source = source_message(db, conversation, selection.source_message_id, ctx.permissions)
                    request['source_sha256'] = hashlib.sha256(source.content.encode()).hexdigest()
            except ModelCallError as exc:
                fail(422, exc.code, exc.message)
        return {**request, 'action': action, 'name': tool.name}
    if kind in {'skill', 'review'}:
        from app.modules.skills.guided import is_guided
        skill = resolve_method(db, ctx, selection, mode='plan')
        if len(content) > 6000:
            fail(422, 'CAPABILITY_INPUT', '请将长篇原稿作为附件提交，任务要求最多 6000 字')
        return {**request, 'action': 'skill_workflow' if is_guided(skill) else 'execute_skill',
                'name': skill['name'], '_skill': skill}
    from app.services import expert_releases
    row = definition_catalog.by_key(db, ctx.org_id, key)
    if not row.is_visible or row.id != selection.definition_id:
        fail(409, 'CAPABILITY_CHANGED', '专家已变更，请重新选择')
    release, profile = expert_releases.launch(db, ctx, row, selection.release_id, lock=True)
    if (release.definition_revision if release else row.version) != selection.version:
        fail(409, 'CAPABILITY_CHANGED', '专家已变更，请重新选择')
    if release:
        request['release_id'] = str(release.id)
    if reason := definition_catalog.turn_unavailable_reason(row, ctx.permissions):
        fail(403, 'FORBIDDEN', reason)
    if row.executor_key.startswith('academic_'):
        return {**request, 'action': 'workspace', 'name': row.name}
    if row.executor_key not in {'manuscript', 'workbuddy'}:
        fail(422, 'CAPABILITY_WORKSPACE', '此专家尚未接入对话执行')
    if row.executor_key == 'manuscript' and len(content) > 6000:
        fail(422, 'CAPABILITY_INPUT', '文稿要求最多 6000 字，长篇材料请用附件提交')
    return {**request, 'action': 'expert' if row.executor_key == 'workbuddy' else 'delegate',
            'name': profile['name'], '_definition': profile}


def direct_action(snapshot):
    from app.modules.agents.loop_contracts import LoopAction
    selected = snapshot['request']['_selection']
    action, content = selected['action'], snapshot['request']['content']
    args = {}
    if action in {'execute_skill', 'delegate'}:
        args = {'task': content, 'context': snapshot.get('selected_material', '')}
        if action == 'execute_skill':
            args['skill_key'] = selected['key']
    elif action == 'web_search':
        args = {'query': content, 'source': selected.get('search_source', 'crossref')}
    elif action == 'read_file':
        args = {'file_id': snapshot['request']['attachments'][0]['id']}
    elif action == 'export_document':
        args = {'format': selected['key'].split('-')[1]}
        if selected.get('source_file_id'):
            args['conversation_file_id'] = selected['source_file_id']
        else:
            args['message_id'] = selected['source_message_id']
    elif action == 'save_markdown':
        args = {'name': content.splitlines()[0][:80], 'content': content}
    elif action == CSV_TOOL:
        args = {key: value for key, value in snapshot['request']['_sandbox_input'].items() if not key.startswith('_')}
    return LoopAction(action='delegate' if action == 'delegate' else 'tool',
        name=selected['key'] if action == 'delegate' else action, arguments=args, summary=selected['name'])


def material_context(db, run):
    """Include the actual excerpts read by this run; never silently truncate a draft."""
    entries = db.scalars(select(TaskAction).where(TaskAction.run_id == run.id,
        TaskAction.name == 'read_file', TaskAction.status == 'completed').order_by(TaskAction.position))
    parts = []
    for entry in entries:
        result = entry.result
        body = result.get('content', '')
        if not body or result.get('next_offset') is not None:
            raise ModelCallError('CAPABILITY_MATERIAL_LIMIT', '稿件超出单次审阅范围，请分段提交')
        parts.append(body)
    context = '\n\n'.join(parts)
    if len(context) > 12000:
        raise ModelCallError('CAPABILITY_MATERIAL_LIMIT', '材料超过 12000 字，请分段提交')
    return context


def delivery(row, result):
    if result.get('file'):
        return '已生成 ' + result['file']['name']
    if row.name == 'web_search':
        items = result.get('items', [])
        return '\n\n'.join(f"{i}. {item['title']}\n{item['url']}" for i, item in enumerate(items, 1)) or '检索完成，未找到匹配来源。'
    if row.name == 'list_files':
        return '\n'.join('- ' + item['name'] for item in result['files']) or '文件空间中没有可用文件。'
    if row.name == 'read_file':
        note = '\n\n以上为部分内容，可在文件空间查看原件。' if result.get('next_offset') is not None else ''
        return (result.get('content') or '文件中未提取到文本。') + note
    return result.get('content') or result.get('summary') or '该能力执行完成。'
