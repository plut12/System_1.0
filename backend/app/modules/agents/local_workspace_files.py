"""把设备清单中的版本解析为项目文件。任务仅使用相对路径和内容摘要。"""
from uuid import UUID

from fastapi import HTTPException

from app.integrations.models import ModelCallError
from app.services import project_workspaces, workspace_connectors


def listed(db, org, owner, workspace, query, page):
    space = project_workspaces.get_space(db, org, owner, workspace, active=True)
    result = workspace_connectors.local_files(db, space, query, page, 40)
    items = [{'local_node_id': str(node['id']), 'relative_path': node['relative_path'],
              'sha256': node['sha256'], 'size_bytes': node['size_bytes']} for node in result['items']]
    return items, page * 40 < result['total']


def checked_node(db, run, args, *, lock=False):
    workspace = (run.request.get('workspace') or {}).get('project_workspace_id')
    if not workspace:
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '此任务没有绑定可读取本地目录的工作空间')
    try:
        space = project_workspaces.get_space(db, run.org_id, run.owner_id, UUID(str(workspace)), lock=lock, active=True)
        node = workspace_connectors.lookup_node(db, space, UUID(args['local_node_id']))
    except HTTPException as exc:
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '本地目录已不可用，请重新查看项目文件') from exc
    if not node or node['sha256'] != args['sha256']:
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '本地文件已变更或解除绑定，请重新查看项目文件')
    return space, node


def request_version(db, run, args):
    space, node = checked_node(db, run, args, lock=True)
    try:
        result = workspace_connectors.request_read(db, space, UUID(str(node['id'])), args['sha256'])
    except HTTPException as exc:
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '当前账号或设备无法提供所选版本') from exc
    if result['status'] not in {'pending', 'synced'}:
        raise ModelCallError('TASK_FILE_UNAVAILABLE', '本地文件同步失败，请检查设备并重新选择文件')
    return result
