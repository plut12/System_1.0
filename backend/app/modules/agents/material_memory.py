"""从成功读取附件的动作记录中固定来源和引文，供后续写作追溯材料。"""
from uuid import UUID

from pydantic import Field
from sqlalchemy import select

from app.integrations.models import ModelCallError
from app.models.entities import FileAsset
from app.models.tasks import TaskAction
from app.modules.agents.loop_contracts import Strict
from app.modules.agents.task_files import eligible


class MaterialNote(Strict):
    source_action_id: UUID
    quote: str = Field(min_length=1, max_length=1500)
    finding: str = Field(min_length=1, max_length=1000)


# 从成功的附件读取结果提取文件标识、哈希、位置和实际引文，信息不全时跳过。
def attachment_entry(row) -> dict | None:
    if row.status != 'completed':
        return None
    result = row.result
    if row.name == 'read_file':
        text, start = result.get('content'), result.get('offset')
        if not isinstance(text, str) or type(start) is not int or not text or not result.get('sha256'):
            return None
        return {'action_id': str(row.id), 'source': 'attachment', 'file_id': result['file_id'],
            'sha256': result['sha256'], 'title': result.get('name', '附件'), 'offset': start,
            'end_offset': start + len(text), 'excerpt': text, 'summary': '',
            'total_characters': result.get('total_characters'), 'interpretation': False}
    if row.name == 'record_material_note' and isinstance(result.get('material_note'), dict):
        note = result['material_note']
        return {**note, 'action_id': str(row.id), 'source': 'attachment', 'summary': '',
                'excerpt': note['quote'], 'interpretation': True}
    return None


def validate_entries(db, run, entries: list[dict]) -> None:
    """缓存的文本不能绕过后续发生的删除、所有者或版本变化。"""
    for entry in entries:
        file = db.get(FileAsset, UUID(entry['file_id']))
        if not eligible(file, run.org_id, run.owner_id) or file.sha256 != entry['sha256']:
            raise ModelCallError('TASK_ATTACHMENT_UNAVAILABLE', '引用附件已不可访问或版本改变')


# 将材料笔记绑定到真实读取动作并核对逐字引文及其偏移，固定文件版本、观察和出处。
def freeze_note(db, run, values: dict) -> dict:
    row = db.scalar(select(TaskAction).where(TaskAction.id == UUID(str(values['source_action_id'])),
        TaskAction.run_id == run.id, TaskAction.org_id == run.org_id, TaskAction.owner_id == run.owner_id,
        TaskAction.name == 'read_file', TaskAction.status == 'completed'))
    entry = attachment_entry(row) if row else None
    quote = values['quote']
    if not entry or not quote.strip() or not values['finding'].strip() or quote not in entry['excerpt']:
        from app.modules.agents.research_coverage import eligible as research_attachment_task
        # 无效笔记仍然拒绝。五位文件版专家可在原任务的有限纠错轮次中重新选择合法来源。
        if research_attachment_task(getattr(run, 'request', None) or {}):
            if not entry:
                reason = 'source_action_id 须从本任务成功的 read_file 观察复制外层 id，不能使用 file_id 或笔记编号。'
            elif not values['finding'].strip():
                reason = '请在 finding 中填写对原文的解读。'
            else:
                reason = 'quote 未逐字匹配所选读件。仅复制该次 content 中一段连续短原文，保留空格和标点，不拼接。'
            raise ModelCallError('TASK_TOOL_ARGUMENTS', reason + '如已看不到原文请定向回读。未核实的内容保留待核。')
        raise ModelCallError('TASK_SOURCE_UNAVAILABLE', '材料笔记必须引用本任务成功读取的真实原文')
    validate_entries(db, run, [entry])
    start = entry['offset'] + entry['excerpt'].index(quote)
    return {'file_id': entry['file_id'], 'sha256': entry['sha256'], 'title': entry['title'],
            'source_action_id': str(row.id), 'offset': start, 'end_offset': start + len(quote),
            'quote': quote, 'finding': values['finding'], 'interpretation': True}
