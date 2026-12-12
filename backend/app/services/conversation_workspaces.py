"""将本人会话归入项目，并只收录用户勾选、仍可访问的真实交付文件。"""
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select

from app.api.deps import require
from app.core.errors import fail
from app.models.academic import WritingDocumentVersion, WritingExport, WritingProject, WritingSource
from app.models.agents import AgentArtifact, AgentRun
from app.models.entities import FileAsset, Message, MessageAttachment
from app.models.tasks import TaskAction, TaskRun
from app.models.workspaces import WorkspaceEntry
from app.services import execution_policy, project_workspaces


def ask_snapshot(db, conversation, body):
    if not body.user_message_id:
        return project_workspaces.snapshot_for_conversation(db, conversation, body.expected_workspace_revision)
    original = db.scalar(select(Message.run_details['_workspace_snapshot']).where(
        Message.org_id == conversation.org_id, Message.conversation_id == conversation.id,
        Message.reply_to_id == body.user_message_id, Message.role == 'assistant'
    ).order_by(Message.created_at, Message.id).limit(1)) or {}
    original_id = UUID(original['project_workspace_id']) if original.get('project_workspace_id') else None
    for ident in sorted({conversation.project_workspace_id, original_id} - {None}):
        project_workspaces.lock_space(db, conversation.org_id, conversation.owner_id, ident, active=True)
    project_workspaces.snapshot_for_conversation(db, conversation, body.expected_workspace_revision)
    return {'project_workspace_id': str(original_id) if original_id else None,
            'workspace_revision': original.get('workspace_revision', 0)}


def _artifact_origins(db, ctx, conversation):
    """Collect delivered files from producer records, never from a client-supplied filename."""
    candidates = dict(db.execute(select(MessageAttachment.file_id, Message.id).join(
        Message, Message.id == MessageAttachment.message_id).where(
        Message.org_id == ctx.org_id, Message.conversation_id == conversation.id,
        Message.role == 'assistant', Message.status == 'complete')).all())
    candidates.update(db.execute(select(AgentArtifact.file_id, AgentRun.id).join(
        AgentRun, AgentRun.id == AgentArtifact.run_id).where(
        AgentRun.org_id == ctx.org_id, AgentRun.owner_id == ctx.member.id,
        AgentRun.conversation_id == conversation.id, AgentRun.status == 'completed')).all())

    scope = (TaskRun.org_id == ctx.org_id, TaskRun.owner_id == ctx.member.id,
             TaskRun.conversation_id == conversation.id, TaskRun.status == 'completed')
    legacy_runs = {}
    for run_id, final_ids, reviewed, selection in db.execute(select(TaskRun.id, TaskRun.state['final_file_ids'],
            TaskRun.state['reviewed_file'], TaskRun.request['_selection']).where(*scope)):
        if final_ids is None:
            legacy_runs[run_id] = (reviewed or {}, selection or {})
            final_ids = [reviewed['file_id']] if reviewed and reviewed.get('file_id') else []
        candidates.update((UUID(str(ident)), run_id) for ident in final_ids)
    if legacy_runs:
        for run_id, args, result in db.execute(select(TaskAction.run_id, TaskAction.arguments, TaskAction.result).where(
                TaskAction.run_id.in_(legacy_runs.keys()), TaskAction.name == 'export_document', TaskAction.status == 'completed')):
            file_id = (result.get('file') or {}).get('id')
            reviewed, choice = legacy_runs[run_id]
            via_review = (reviewed.get('file_id') and args.get('file_id') == reviewed['file_id']
                          and result.get('source_sha256') == reviewed.get('sha256'))
            via_selection = (choice.get('action') == 'export_document' and choice.get('key') == 'export-' + str(args.get('format'))
                             and (args.get('message_id') or args.get('conversation_file_id')))
            if file_id and (via_review or via_selection):
                candidates[UUID(file_id)] = run_id

    # A legacy academic export may pre-date conversation messages. The published
    # document revision establishes its project even when the message is absent.
    published = db.execute(select(WritingExport.file_id, WritingExport.project_id, WritingDocumentVersion.revision)
        .join(WritingDocumentVersion, WritingDocumentVersion.id == WritingExport.document_id)
        .join(WritingProject, WritingProject.id == WritingExport.project_id)
        .where(WritingProject.conversation_id == conversation.id, WritingProject.org_id == ctx.org_id,
               WritingProject.owner_id == ctx.member.id, WritingDocumentVersion.accepted_at.is_not(None))).all()
    if published:
        origins = {(project_id, version): run_id for project_id, version, run_id in db.execute(
            select(AgentRun.project_id, AgentRun.brief['accepted_document_revision'].as_integer(), AgentRun.id)
            .where(AgentRun.conversation_id == conversation.id, AgentRun.status == 'completed',
                   AgentRun.brief['command'].as_string() == 'export').order_by(AgentRun.created_at))}
        candidates.update((file_id, origins.get((project_id, version))) for file_id, project_id, version in published)
    return candidates


def artifacts(db, ctx, conversation):
    require(ctx, 'files:read')
    candidates = _artifact_origins(db, ctx, conversation)
    if not candidates:
        return {}
    files = db.scalars(select(FileAsset).where(FileAsset.id.in_(candidates.keys()),
        FileAsset.org_id == ctx.org_id, FileAsset.owner_id == ctx.member.id, FileAsset.status == 'ready',
        FileAsset.custodian_kb_id.is_(None), func.kg_file(FileAsset.id, 'doc.download')).order_by(
            FileAsset.created_at.desc(), FileAsset.id.desc()))
    messages = set(db.scalars(select(Message.id).where(Message.conversation_id == conversation.id,
        Message.org_id == ctx.org_id, Message.id.in_({ident for ident in candidates.values() if ident}))))
    return {file.id: (file, candidates[file.id] if candidates[file.id] in messages else None) for file in files}


def reference_files(db, ctx, conversation, q, page, page_size):
    from app.api.files import file_dict
    from app.services.knowledge_access import dependencies_allowed, project_dependencies

    if conversation.project_workspace_id:
        space = project_workspaces.get_space(db, ctx.org_id, ctx.member.id, conversation.project_workspace_id, active=True)
        return project_workspaces.reference_files(db, space, q, page, page_size)

    inputs = select(MessageAttachment.file_id).join(Message, Message.id == MessageAttachment.message_id).where(
        MessageAttachment.org_id == ctx.org_id, Message.org_id == ctx.org_id,
        Message.conversation_id == conversation.id, Message.role == 'user')
    # Academic projects register uploaded originals before a message or run exists.
    if conversation.agent_key and 'agents:use' in ctx.permissions:
        project_id = db.scalar(select(WritingProject.id).where(WritingProject.org_id == ctx.org_id,
            WritingProject.owner_id == ctx.member.id, WritingProject.conversation_id == conversation.id))
        if project_id and dependencies_allowed(db, project_dependencies(db, project_id)):
            inputs = inputs.union_all(select(WritingSource.file_id).where(WritingSource.project_id == project_id,
                WritingSource.file_id.is_not(None), WritingSource.knowledge_document_id.is_(None)))

    delivered_ids = _artifact_origins(db, ctx, conversation)
    delivered = and_(FileAsset.id.in_(delivered_ids.keys()), FileAsset.owner_id == ctx.member.id,
                     FileAsset.custodian_kb_id.is_(None))
    query = select(FileAsset, delivered.label('delivered')).where(
        FileAsset.org_id == ctx.org_id, FileAsset.status == 'ready', func.kg_file(FileAsset.id, 'doc.download'),
        or_(FileAsset.id.in_(inputs), delivered))
    if 'files:read_all' not in ctx.permissions:
        query = query.where(FileAsset.owner_id == ctx.member.id)
    if q.strip():
        query = query.where(FileAsset.name.icontains(q.strip(), autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(FileAsset.created_at.desc(), FileAsset.id)
                      .offset((page - 1) * page_size).limit(page_size))
    return {'items': [{**file_dict(file), 'source_kind': 'artifact' if published else 'upload',
                       'relative_path': file.name} for file, published in rows],
            'total': total, 'page': page, 'page_size': page_size}


def move(db, ctx, conversation, body):
    old, target = conversation.project_workspace_id, body.project_workspace_id
    spaces = {}
    for ident in sorted({old, target} - {None}):
        spaces[ident] = project_workspaces.lock_space(db, ctx.org_id, ctx.member.id, ident, active=ident == target)
    db.refresh(conversation, with_for_update=True)
    if conversation.archived_at:
        fail(404, 'NOT_FOUND', '会话已归档')
    if conversation.project_workspace_id != old or conversation.workspace_revision != body.expected_workspace_revision:
        fail(409, 'WORKSPACE_REVISION_CHANGED', '会话所属空间已改变，请刷新后重试')
    execution_policy.assert_idle(db, ctx, conversation, operation='调整所属工作空间')
    if body.artifact_ids:
        if not target:
            fail(422, 'WORKSPACE_REQUIRED', '请先选择收录产物的空间')
        require(ctx, 'files:write')
        available = artifacts(db, ctx, conversation)
        if any(ident not in available for ident in body.artifact_ids):
            fail(404, 'ARTIFACT_UNAVAILABLE', '部分产物不属于本会话或已不可用')
        linked = set(db.scalars(project_workspaces.entries(spaces[target]).with_only_columns(WorkspaceEntry.file_id)
            .where(WorkspaceEntry.source_conversation_id == conversation.id, WorkspaceEntry.source_kind == 'artifact',
                   WorkspaceEntry.file_id.in_(body.artifact_ids))))
        for ident in dict.fromkeys(body.artifact_ids):
            if ident in linked:
                continue
            file, message_id = available[ident]
            project_workspaces.publish_file(db, target, file, conversation.id, message_id, f'conversation:{conversation.id}:{ident}')
    if old != target:
        conversation.project_workspace_id = target
        conversation.workspace_revision += 1
        if target:
            spaces[target].last_used_at = datetime.now(UTC)
    return spaces.get(target)
