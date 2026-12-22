"""项目文件、会话及发布使用的成员级范围和目录操作。"""
from datetime import UTC, datetime
from pathlib import PurePosixPath
import unicodedata

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from app.core.errors import fail
from app.models.agents import AgentRun
from app.models.entities import Conversation, FileAsset, Message
from app.models.tasks import TaskRun
from app.models.workspaces import ProjectWorkspace, WorkspaceEntry


def segment(value):
    name = unicodedata.normalize('NFC', value or '').strip()
    if (not name or len(name) > 255 or name in {'.', '..'} or name.endswith('.')
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF or c in '/\\:*?"<>|' for c in name)):
        fail(422, 'WORKSPACE_NAME', '请使用有效且不含路径分隔符的名称')
    return name


def key(name):
    return unicodedata.normalize('NFC', name.casefold())


def scoped(org_id, owner_id):
    return select(ProjectWorkspace).where(ProjectWorkspace.org_id == org_id, ProjectWorkspace.owner_id == owner_id)


def get_space(db, org_id, owner_id, ident, *, lock=False, active=False):
    query = scoped(org_id, owner_id).where(ProjectWorkspace.id == ident)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    space = db.scalar(query)
    if space is None:
        fail(404, 'WORKSPACE_NOT_FOUND', '工作空间不存在或不可访问')
    if active and space.archived_at:
        fail(409, 'WORKSPACE_ARCHIVED', '请恢复工作空间或将会话移出后继续')
    return space


def lock_space(db, org_id, owner_id, id, *, active=False):
    return get_space(db, org_id, owner_id, id, lock=True, active=active)


def snapshot_for_conversation(db, conversation, expected_revision=None):
    before = conversation.project_workspace_id
    space = lock_space(db, conversation.org_id, conversation.owner_id, before, active=True) if before else None
    locked = db.scalar(select(Conversation).where(Conversation.id == conversation.id,
        Conversation.org_id == conversation.org_id, Conversation.owner_id == conversation.owner_id
        ).with_for_update().execution_options(populate_existing=True))
    if not locked or locked.archived_at:
        fail(404, 'NOT_FOUND', '会话不存在')
    if (before != locked.project_workspace_id or
            expected_revision is not None and expected_revision != locked.workspace_revision):
        fail(409, 'WORKSPACE_REVISION_CHANGED', '会话所属空间已改变，请刷新后重试')
    if space:
        space.last_used_at = datetime.now(UTC)
    return {'project_workspace_id': str(before) if before else None, 'workspace_revision': locked.workspace_revision}


def space_data(space, count=None):
    result = {k: getattr(space, k) for k in ('id', 'name', 'revision', 'last_used_at', 'archived_at', 'created_at')}
    if count is not None:
        result['conversation_count'] = count
    return result


def list_spaces(db, ctx, q, archived, page, page_size, offset=None):
    query = scoped(ctx.org_id, ctx.member.id).where(
        ProjectWorkspace.archived_at.is_not(None) if archived else ProjectWorkspace.archived_at.is_(None))
    if q.strip():
        query = query.where(ProjectWorkspace.name.icontains(q.strip(), autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    has_message = select(Message.id).where(Message.org_id == Conversation.org_id,
        Message.conversation_id == Conversation.id, Message.role == 'user').exists()
    count = select(func.count(Conversation.id)).where(Conversation.project_workspace_id == ProjectWorkspace.id,
        Conversation.org_id == ctx.org_id, Conversation.owner_id == ctx.member.id, Conversation.archived_at.is_(None),
        has_message).correlate(ProjectWorkspace).scalar_subquery()
    start = offset if offset is not None else (page - 1) * page_size
    rows = db.execute(query.add_columns(count).order_by(ProjectWorkspace.last_used_at.desc(), ProjectWorkspace.id)
                      .offset(start).limit(page_size))
    return {'items': [space_data(space, n) for space, n in rows], 'total': total, 'page': page, 'page_size': page_size}


def create_space(db, ctx, name, request_id):
    name = segment(name)
    params = dict(org_id=ctx.org_id, owner_id=ctx.member.id, name=name, name_key=key(name), creation_name=name,
                  client_request_id=request_id)
    result = db.scalar(insert(ProjectWorkspace).values(**params).on_conflict_do_nothing().returning(ProjectWorkspace))
    if result:
        return result
    previous = db.scalar(scoped(ctx.org_id, ctx.member.id).where(ProjectWorkspace.client_request_id == request_id))
    if previous and previous.creation_name == name:
        return previous
    if previous:
        fail(409, 'REQUEST_CHANGED', '创建请求已用于其他名称')
    fail(409, 'WORKSPACE_NAME_EXISTS', '已有同名工作空间')


def assert_workspace_idle(db, space):
    conversations = select(Conversation.id).where(Conversation.org_id == space.org_id,
        Conversation.owner_id == space.owner_id, Conversation.project_workspace_id == space.id)
    for model, snapshot, statuses in (
        (TaskRun, TaskRun.request['workspace'], ['queued', 'running', 'waiting_input', 'waiting_plan', 'waiting_tool']),
        (AgentRun, AgentRun.workspace_snapshot, ['queued', 'running']),
    ):
        running = select(model.id).where(model.org_id == space.org_id, model.owner_id == space.owner_id,
            or_(model.conversation_id.in_(conversations), snapshot['project_workspace_id'].astext == str(space.id)),
            model.status.in_(statuses))
        if db.scalar(select(running.exists())):
            fail(409, 'EXECUTION_ACTIVE', '空间内仍有运行中或待确认的任务')
    streaming = select(Message.id).where(Message.org_id == space.org_id, Message.status == 'streaming',
        or_(Message.conversation_id.in_(conversations),
            Message.run_details['_workspace_snapshot']['project_workspace_id'].astext == str(space.id)))
    if db.scalar(select(streaming.exists())):
        fail(409, 'EXECUTION_ACTIVE', '空间内仍有回复正在生成')


def edit_space(db, ctx, ident, body):
    space = lock_space(db, ctx.org_id, ctx.member.id, ident)
    if space.revision != body.expected_revision:
        fail(409, 'WORKSPACE_REVISION_CHANGED', '工作空间已改变，请刷新后重试')
    name = segment(body.name) if body.name is not None else space.name
    archived = bool(space.archived_at) if body.archived is None else body.archived
    if name == space.name and archived == bool(space.archived_at):
        return space
    if space.archived_at and archived:
        fail(409, 'WORKSPACE_ARCHIVED', '请先恢复工作空间')
    if archived:
        assert_workspace_idle(db, space)
    try:
        with db.begin_nested():
            space.name, space.name_key = name, key(name)
            space.archived_at = datetime.now(UTC) if archived else None
            space.revision += 1
            db.flush()
    except IntegrityError:
        fail(409, 'WORKSPACE_NAME_EXISTS', '已有同名工作空间，可换一个名称恢复')
    return space


def entries(space):
    return select(WorkspaceEntry).where(WorkspaceEntry.project_workspace_id == space.id,
        WorkspaceEntry.org_id == space.org_id, WorkspaceEntry.owner_id == space.owner_id,
        WorkspaceEntry.removed_at.is_(None))


def visible_file():
    return and_(FileAsset.status == 'ready', FileAsset.custodian_kb_id.is_(None),
                func.kg_file(FileAsset.id, 'doc.download'))


def entry_data(entry, asset=None):
    data = {k: getattr(entry, k) for k in ('id', 'kind', 'name', 'relative_path', 'parent_id', 'file_id',
        'source_kind', 'source_conversation_id', 'source_message_id', 'created_at')}
    from app.api.files import file_dict
    data['file'] = file_dict(asset) if asset else None
    return data


def reference_files(db, space, q, page, page_size):
    from app.api.files import file_dict

    query = entries(space).add_columns(FileAsset).join(FileAsset, FileAsset.id == WorkspaceEntry.file_id).where(
        WorkspaceEntry.kind == 'file', visible_file())
    if q.strip():
        query = query.where(WorkspaceEntry.relative_path.icontains(q.strip(), autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(query.order_by(func.lower(WorkspaceEntry.relative_path), WorkspaceEntry.id)
                      .offset((page - 1) * page_size).limit(page_size))
    return {'items': [{**file_dict(file), 'name': entry.name, 'source_kind': 'workspace',
                       'relative_path': entry.relative_path, 'workspace_entry_id': entry.id,
                       'workspace_source_id': space.id, 'workspace_source_name': space.name} for entry, file in rows],
            'total': total, 'page': page, 'page_size': page_size}


def list_entries(db, space, parent_id, q, artifacts, page, page_size):
    if parent_id:
        folder(db, space, parent_id)
    query = entries(space).add_columns(FileAsset).outerjoin(FileAsset, FileAsset.id == WorkspaceEntry.file_id
        ).where(or_(WorkspaceEntry.kind == 'folder', visible_file()))
    if artifacts:
        query = query.where(WorkspaceEntry.source_kind == 'artifact')
    if q.strip():
        query = query.where(WorkspaceEntry.relative_path.icontains(q.strip(), autoescape=True))
    if parent_id or (not q.strip() and not artifacts):
        query = query.where(WorkspaceEntry.parent_id == parent_id)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    order = (WorkspaceEntry.kind == 'folder').desc()
    if artifacts:
        query = query.add_columns(Conversation.title).outerjoin(Conversation, and_(
            Conversation.id == WorkspaceEntry.source_conversation_id,
            Conversation.owner_id == space.owner_id, Conversation.org_id == space.org_id))
        order = WorkspaceEntry.source_conversation_id
    rows = db.execute(query.order_by(order, WorkspaceEntry.name_key, WorkspaceEntry.id)
        .offset((page - 1) * page_size).limit(page_size))
    items = [{**entry_data(row[0], row[1]), **({'source_conversation_title': row[2]} if artifacts else {})}
             for row in rows]
    if artifacts and items:
        from app.services import workspace_connectors as connectors
        from app.models.connectors import ConnectorJob
        binding = connectors.binding_for(db, space)
        jobs = {job.entry_id: {'status': job.status, 'relative_path': job.relative_path, 'actual_path': job.actual_path, 'error_code': job.error_code}
                for job in db.scalars(connectors.write_jobs(binding).where(ConnectorJob.entry_id.in_(
                    [item['id'] for item in items])))} if binding and binding.status == 'connected' else {}
        for item in items:
            item['writeback'] = jobs.get(item['id'])
    return {'items': items, 'total': total, 'page': page, 'page_size': page_size}


def folder(db, space, parent_id):
    if not parent_id:
        return None
    parent = db.scalar(entries(space).where(WorkspaceEntry.id == parent_id, WorkspaceEntry.kind == 'folder'))
    if parent is None:
        fail(404, 'WORKSPACE_FOLDER_NOT_FOUND', '目录不存在')
    return parent


def child(db, space, parent, name):
    return db.scalar(entries(space).where(WorkspaceEntry.parent_id == (parent.id if parent else None),
        WorkspaceEntry.name_key == key(name)))


def add_entry(db, space, parent, name, *, asset=None, source_kind='manual', conversation_id=None,
              message_id=None, publication_key=None):
    name = segment(name)
    entry = WorkspaceEntry(org_id=space.org_id, owner_id=space.owner_id, project_workspace_id=space.id,
        parent_id=parent.id if parent else None, name=name, name_key=key(name),
        relative_path=f'{parent.relative_path}/{name}' if parent else name,
        kind='file' if asset else 'folder', file_id=asset.id if asset else None, source_kind=source_kind,
        source_conversation_id=conversation_id, source_message_id=message_id, publication_key=publication_key)
    db.add(entry)
    db.flush()
    return entry


def add_manual_entry(db, space, body):
    parent = folder(db, space, body.parent_id)
    asset = None
    if body.kind == 'file':
        asset = db.scalar(select(FileAsset).where(FileAsset.id == body.file_id, FileAsset.org_id == space.org_id,
            FileAsset.owner_id == space.owner_id, visible_file()))
        if not asset:
            fail(404, 'WORKSPACE_FILE_UNAVAILABLE', '文件不存在或不可用')
    name = segment(body.name or (asset.name if asset else None))
    existing = child(db, space, parent, name)
    if existing:
        if asset and existing.file_id == asset.id:
            return entry_data(existing, asset)
        fail(409, 'WORKSPACE_ENTRY_EXISTS', '同一目录已有同名条目')
    return entry_data(add_entry(db, space, parent, name, asset=asset), asset)


def remove_entry(db, space, ident):
    entry = db.scalar(entries(space).outerjoin(FileAsset, FileAsset.id == WorkspaceEntry.file_id)
        .where(WorkspaceEntry.id == ident, or_(WorkspaceEntry.kind == 'folder', visible_file())))
    if not entry:
        fail(404, 'WORKSPACE_ENTRY_NOT_FOUND', '条目不存在')
    if entry.kind == 'folder' and db.scalar(entries(space).where(WorkspaceEntry.parent_id == ident).limit(1)):
        fail(409, 'WORKSPACE_FOLDER_NOT_EMPTY', '请先移除目录中的条目')
    entry.removed_at = datetime.now(UTC)


def publish_file(db, workspace_id, asset, conversation_id, message_id, publication_key, *, sandbox_delivery=None):
    if not workspace_id:
        return None
    if not publication_key or asset.status != 'ready' or asset.custodian_kb_id:
        fail(409, 'WORKSPACE_ARTIFACT_UNAVAILABLE', '交付文件不可用')
    space = lock_space(db, asset.org_id, asset.owner_id, workspace_id, active=True)
    old = db.scalar(select(WorkspaceEntry).where(WorkspaceEntry.project_workspace_id == space.id,
        WorkspaceEntry.publication_key == publication_key))
    if old:
        if old.file_id != asset.id:
            fail(409, 'WORKSPACE_PUBLICATION_CHANGED', '交付记录与文件不匹配')
        return old
    name = segment(asset.name)
    stem, suffix = PurePosixPath(name).stem, PurePosixPath(name).suffix
    number = 1
    while child(db, space, None, name):
        number += 1
        tail = f' ({number}){suffix}'
        name = stem[:255-len(tail)] + tail
    entry = add_entry(db, space, None, name, asset=asset, source_kind='artifact', conversation_id=conversation_id,
                      message_id=message_id, publication_key=publication_key)
    from app.services.connector_transfers import queue_artifact
    queue_artifact(db, space, entry, asset, sandbox_delivery=sandbox_delivery)
    return entry
