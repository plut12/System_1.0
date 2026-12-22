"""工作流的项目空间快照、个人原件白名单和交付登记。"""
from uuid import UUID

from sqlalchemy import func, select

from app.core.errors import fail
from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.workspaces import ProjectWorkspace, WorkspaceEntry
from app.services import project_workspaces


def workspace_id(snapshot):
    value = (snapshot or {}).get('project_workspace_id')
    return UUID(str(value)) if value else None


def active(db, org, owner, snapshot, *, retry=False):
    """重试锁住原空间到入队提交；执行中的范围依据冻结 ID 实时检查。"""
    ident = workspace_id(snapshot)
    if ident is None:
        return
    query = select(ProjectWorkspace.id).where(ProjectWorkspace.id == ident, ProjectWorkspace.org_id == org,
        ProjectWorkspace.owner_id == owner, ProjectWorkspace.archived_at.is_(None))
    if db.scalar(query.with_for_update(read=True) if retry else query) is None:
        if retry:
            fail(409, 'WORKSPACE_ARCHIVED', '任务原工作空间已归档或不可用，请恢复后重试')
        raise ModelCallError('WORKSPACE_ARCHIVED', '任务原工作空间已归档或不可用')


def entries(org, owner, workspace):
    return select(WorkspaceEntry).where(WorkspaceEntry.org_id == org, WorkspaceEntry.owner_id == owner,
        WorkspaceEntry.project_workspace_id == workspace, WorkspaceEntry.removed_at.is_(None))


def permitted_file(db, org, owner, request, file, *, expected_entry=None, frozen_source_sha=None):
    """显式附件独立放行，其余读取须匹配实际目录项和当前下载权限。"""
    from app.modules.agents.task_files import eligible
    if not eligible(file, org, owner):
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '本人文件不存在或不可用于本任务')
    explicit = next((row for row in request.get('attachments', []) if row['id'] == str(file.id)), None)
    if explicit and (file.sha256 != explicit['sha256'] or file.size_bytes != explicit['size_bytes']):
        raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '本轮指定附件的版本已改变')
    workspace = workspace_id(request.get('workspace'))
    if workspace:
        if not db.scalar(select(func.kg_permission('files:read') & func.kg_file(file.id, 'doc.download'))):
            raise ModelCallError('TASK_FILE_UNAVAILABLE', '文件读取权限已失效')
        if explicit:
            return None
        query = entries(org, owner, workspace).where(WorkspaceEntry.file_id == file.id)
        if expected_entry:
            query = query.where(WorkspaceEntry.id == UUID(str(expected_entry)))
        entry = db.scalars(query.order_by(WorkspaceEntry.id).limit(1)).first()
        if entry is not None:
            return entry
        if expected_entry and frozen_source_sha and file.sha256 == frozen_source_sha:
            from app.models.connectors import ConnectorBinding, ConnectorJob, ConnectorNode
            superseded = db.scalar(select(WorkspaceEntry).join(ConnectorJob, ConnectorJob.entry_id == WorkspaceEntry.id)
                .join(ConnectorNode, ConnectorNode.id == ConnectorJob.node_id)
                .join(ConnectorBinding, ConnectorBinding.id == ConnectorJob.binding_id).where(
                    WorkspaceEntry.project_workspace_id == workspace, WorkspaceEntry.org_id == org,
                    WorkspaceEntry.owner_id == owner, WorkspaceEntry.id == UUID(str(expected_entry)),
                    WorkspaceEntry.file_id == file.id, WorkspaceEntry.source_kind == 'local_history',
                    ConnectorJob.kind == 'read', ConnectorJob.status == 'synced', ConnectorJob.sha256 == frozen_source_sha,
                    ConnectorBinding.status == 'connected', ConnectorNode.present))
            if superseded:
                return superseded
    elif file.in_file_space or explicit:
        return None
    raise ModelCallError('TASK_FILE_UNAVAILABLE', '文件未在当前项目或本轮指定的附件范围内')


def validate_sources(db, org, owner, snapshot, sources, allowed):
    if not sources:
        return
    if 'files:read' not in allowed:
        raise ModelCallError('TASK_ACCESS_REVOKED', '文件读取权限已撤销')
    for source in sources:
        file = db.get(FileAsset, UUID(source['file_id']))
        origin = {'project_workspace_id': source.get('project_workspace_id')} if source.get('project_workspace_id') else snapshot
        permitted_file(db, org, owner, {'workspace': origin}, file, expected_entry=source.get('entry_id'),
                       frozen_source_sha=source['sha256'])
        if not file.sha256:
            from app.modules.agents.task_files import read_verified_object
            try:
                read_verified_object(file.bucket, file.object_key, file.size_bytes, None, source['sha256'])
            except ModelCallError:
                raise
            except Exception:
                raise ModelCallError('TASK_FILE_UNAVAILABLE', '无法复核项目材料原件') from None
        elif file.sha256 != source['sha256']:
            raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '工作空间材料版本已改变')


def manuscript_excerpts(db, ctx, snapshot, file_ids, brief):
    """从用户点选的项目原件取限长摘录，给每份原件预留展示位置。"""
    from app.modules.agents import task_files
    if not file_ids:
        return []
    if not workspace_id(snapshot) or 'files:read' not in ctx.permissions:
        fail(403, 'WORKSPACE_MATERIAL_UNAVAILABLE', '请先选择有权使用的项目工作空间')
    if len(set(file_ids)) != len(file_ids):
        fail(422, 'WORKSPACE_MATERIAL_DUPLICATE', '相同材料只能选择一次')
    parts = [brief['reference_text']] if brief['reference_text'] else []
    remaining = 12000 - len(brief.get('previous_manuscript', '')) - sum(map(len, parts))
    sources = []
    for index, ident in enumerate(file_ids):
        file = db.get(FileAsset, ident)
        try:
            entry = permitted_file(db, ctx.org_id, ctx.member.id, {'workspace': snapshot}, file)
            task_files.check_format(file)
            label = f'【项目材料 {index + 1} · {entry.name}】\n'
            portion = remaining // (len(file_ids) - index) - len(label) - 2
            if portion < 1:
                fail(422, 'AGENT_CONTEXT_TOO_LARGE', '项目材料超过参考文本预算，请减少参考文本或所选材料')
            result = task_files.read({'org_id': ctx.org_id, 'owner_id': ctx.member.id, 'request': {'workspace': snapshot}},
                {'file_id': ident, 'max_characters': portion, '_workspace_entry_id': str(entry.id)})
        except ModelCallError as exc:
            fail(409, exc.code, exc.message)
        part = label + result['content']
        remaining -= len(part) + (2 if parts else 0)
        parts.append(part)
        sources.append({'file_id': str(ident), 'entry_id': str(entry.id), 'sha256': result['sha256'] or result['content_sha256'],
                        'project_workspace_id': snapshot['project_workspace_id'],
                        'characters': len(result['content']), 'truncated': result['truncated']})
    brief['reference_text'] = '\n\n'.join(parts)
    return sources


def publish(db, run, snapshot, asset, key, *, sandbox_delivery=None):
    workspace = workspace_id(snapshot)
    if workspace:
        return project_workspaces.publish_file(db, workspace, asset, run.conversation_id, run.id, key,
                                               sandbox_delivery=sandbox_delivery)
