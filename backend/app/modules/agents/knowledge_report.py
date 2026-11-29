"""根据问答中选定的引用安排报告生成动作，并将对应来源附入报告。"""
import re

from app.integrations.models import ModelCallError
from app.modules.agents.loop_contracts import LoopAction


REPORT_TARGET_CHARACTERS = 1800


# 核对报告中实际引用的编号，并按对应来源生成参考资料列表。
def add_references(content, sources):
    expected = {item['number'] for item in sources}
    cited = {int(n) for n in re.findall(r'(?<!!)\[(\d+)\](?!\()', content)}
    if not expected or cited != expected:
        raise ModelCallError('HANDOFF_CITATION_MISMATCH', '正文须按选定的编号逐项标注依据')
    lines = [content, '', '## 引用资料', '']
    for item in sorted(sources, key=lambda src: src['number']):
        page = f" · 第 {item['page']} 页" if item['page'] else ''
        lines.append(f"[{item['number']}] {item['title']} · v{item['document_version']}{page} · {item['locator']}（片段 {item['chunk_id']}）")
    return '\n'.join(lines)


# 根据交接引文、计划和已完成动作决定读取、写作、审阅或导出步骤，按实际记录推进清单。
def next_action(snapshot):
    state = snapshot['state']
    handoff = snapshot['request']['handoff']
    reads = state.get('_handoff_reads', [])
    total = len(handoff['refs'])
    if state.get('_handoff_denied'):
        raise ModelCallError('EXECUTION_POLICY_DENIED', '本次报告所需的操作未获许可')
    if not state.get('approved_version'):
        revisions = [x['text'] for x in state.get('clarifications', []) if x.get('text')]
        goal = revisions[-1] if revisions else snapshot['request']['content']
        return LoopAction(action='plan', summary=f'读取 {total} 条原文引文，撰写带编号的报告，审校并导出 {handoff["format"].upper()}。',
            tasks=[{'id': 'report', 'title': '依据所选知识引文形成报告',
                    'acceptance': '逐项给出来源与适用条件，缺失信息标注待核实。' + goal[:500]}])
    if len(reads) < total:
        number = len(reads) + 1
        return LoopAction(action='tool', name='read_knowledge_excerpt', summary=f'读取已选引文 [{number}]',
            arguments={'number': number})
    document = snapshot.get('latest_document')
    if not document:
        return LoopAction(action='tool', name='write_document_section', summary='根据已读取的引文撰写规划报告',
            arguments={'title': '知识资料分析报告', 'target_characters': REPORT_TARGET_CHARACTERS, 'source_action_ids': reads,
                       'instructions': '回应用户要求，比较材料中的事实与适用条件。逐条按原编号引用，说明证据缺口。'})
    if state.get('review_failures'):
        raise ModelCallError('TASK_REVIEW_NOT_CONVERGED', '本次报告未通过依据核查，请检查审阅意见')
    if not state.get('reviewed'):
        return LoopAction(action='reflect', summary='核对报告中的判断和来源', arguments={'candidate_file_id': document['action_id']})
    if not state.get('_handoff_export'):
        return LoopAction(action='tool', name='export_document', summary='导出已核查的报告',
            arguments={'file_id': document['action_id'], 'format': handoff['format']})
    return LoopAction(action='update_tasks', summary='完成报告与导出文件',
        changes=[{'task_id': 'report', 'status': 'completed',
                  'evidence_action_ids': [*reads, document['action_id'], state['_handoff_export']]}])
