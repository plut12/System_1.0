"""为原生科研专家核对本轮指定附件。覆盖度来自读取动作，不能证明审批或人工复核。"""

from collections import Counter

from app.modules.agents.loop_memory import durable_context


EXPERT_CODES = {
    'project-mandate': 'R04', 'project-opening': 'R05', 'project-docs': 'R06',
    'project-summary': 'R10', 'project-evidence-audit': 'R12',
}

READ_POLICY = (
    'research_coverage 按本轮附件顺序列出解析文本的读取状态。complete 仅表示工具已覆盖解析文本，'
    '不证明模型已见全部原文、表格完整或业务已复核。观察中的 visible_range 为实际可见的左闭右开字符区间。'
    '需要 record_material_note 时，source_action_id 必须复制对应 read_file 观察的外层 id，'
    '不能用 file_id、笔记 ID 或自拟编号。quote 只复制该次读取中一段连续短原文，保留原标点、数字和空格。'
    '多处原文分别记录，不能把概括、改写或拼接写入 quote。看不到原句时按位置回读。'
    '核对关键条款时按未读位置续读，或按实际需要定向回读被压缩的原文。'
    'read_file 只读获准的原始材料。不得用它读取本轮生成的工作稿或导出件，也不要把工作稿当作原件。'
    '保存后 document_delivery.candidate_file_id 指向最新主稿。仅用户要求且已开放导出工具时，先以该值作为 '
    'export_document 的 file_id 导出所需格式，再以同一值作为 reflect 的 candidate_file_id 审查。'
    '同一主稿每种格式只导出一次，已成功的导出在审阅后不重复。'
    '交付前将结尾的每个缺项与正文和原句逐一反查。已给摘录、登记已补、未见底稿、明确缺件分别表述。'
    '只对照用户要求和适用条款，不扩充强制清单。附件名、版次和原文位置可作出处，不抄系统编号、散列和解析字符数。'
    '交付限字时先压缩流程描述及重复说明，保留各项数值、单位和相应标签。'
    '审阅时以 research_coverage 内 team_steps 和 read_package_resource 核对分工与已读路径。当前可用工具或最近观察不代表执行历史。'
    '未要求导出时直接检查主稿。只在内容确实需要修订时另存，换稿后旧版导出不能代替新稿导出。'
    'closing_save_used 为真表示本次收尾已保存修订稿，不能继续另存。交付文件名由系统依据同源文件列出。'
    '仅在用户要求的范围内核对。原件无法读取、版本不符或所需内容缺失时，明确指出受影响的条款，'
    '可以追问、提交局部结果或列缺件，不能声称已核对完整原件或已获批准。'
)


def eligible(request):
    profile = request.get('_expert') or {}
    release = profile.get('expert_release') or {}
    key = profile.get('key')
    if profile.get('package'):
        from app.modules.agents.bundled_experts import ENTRIES
        entry = ENTRIES.get(key)
        return bool(entry and profile.get('research_code') == entry.code and request.get('attachments')
                    and profile.get('executor_key') == 'workbuddy' and 'read_file' in profile.get('tool_keys', [])
                    and release.get('release_id') and release.get('agent_key') == key
                    and release.get('expert_type') == ('team' if entry.group == 'teams' else 'agent'))
    return bool(request.get('attachments') and key in EXPERT_CODES
                and profile.get('research_code') == EXPERT_CODES[key]
                and profile.get('executor_key') == 'workbuddy' and not profile.get('package')
                and release.get('release_id') and release.get('agent_key') == key
                and release.get('expert_type') == 'agent')


def _file(index, attachment, progress, attempted):
    ident = attachment['id']
    item = {'index': index, 'file_id': ident, 'attempted': attempted or bool(progress),
            'status': 'unread' if attempted else 'pending', 'ranges': [], 'unread_ranges': [],
            'total_characters': None, 'covered_characters': 0, 'next_unread_offset': None}
    if not progress:
        return item
    if attachment.get('sha256') and progress.get('sha256') != attachment['sha256']:
        return {**item, 'status': 'version_changed'}

    # durable_context 已按版本合并连续和重叠区间，空结果不算已读。
    total = progress['total_characters']
    ranges = [[start, end] for start, end in progress['ranges'] if end > start]
    gaps, cursor = [], 0
    for start, end in ranges:
        if start > cursor:
            gaps.append([cursor, start])
        cursor = end
    if cursor < total:
        gaps.append([cursor, total])
    return {**item, 'status': 'unread' if not ranges else 'partial' if gaps else 'complete',
            'total_characters': total, 'covered_characters': progress['covered_characters'],
            'ranges': ranges, 'unread_ranges': gaps, 'next_unread_offset': gaps[0][0] if gaps else None}


def report(request, state, *, progress=None, actions=()):
    """公开状态用已查询的动作重建，决策与审阅共用当前快照，均不依赖短期观察。"""
    if not eligible(request):
        return None
    attempted = set(state.get('_attachments_prepared', ()))
    if progress is None:
        # 单轮专家遇到读取失败时可能直接结束，未写入预读标记。
        reads = [row for row in actions if row.kind == 'tool' and row.name == 'read_file']
        attempted.update(row.arguments.get('file_id') for row in reads if row.status in {'completed', 'failed'})
        progress = durable_context(reads)['file_read_progress']
    by_id = {row['file_id']: row for row in progress}
    files = [_file(i, item, by_id.get(item['id']), item['id'] in attempted)
             for i, item in enumerate(request['attachments'], start=1)]
    counts = Counter(row['status'] for row in files)
    labels = {'complete': '解析文本已读完', 'partial': '仅读取部分', 'unread': '未取得有效文本',
              'pending': '待预读', 'version_changed': '版本不符'}
    summary = '，'.join(f'{counts[key]} 份{label}' for key, label in labels.items() if counts[key])
    return {'summary': summary + '。原件版式、关键条款和结论仍需人工复核。',
            'manual_review_required': True, 'files': files}


def for_model(coverage):
    """压缩审阅载荷。详细已读范围仍在 file_read_progress，未读区间不重复发送长列表。"""
    return {**coverage, 'files': [
        {key: item[key] for key in ('index', 'file_id', 'status', 'total_characters', 'covered_characters',
                                     'next_unread_offset')}
        for item in coverage['files']]}
