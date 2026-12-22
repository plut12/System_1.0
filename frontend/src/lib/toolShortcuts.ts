import type { ToolDefinition } from '../api/tools'
import type { ChatMessage } from '../api/conversation'

export const documentFormats = ['export-docx', 'export-pdf']

const groups = [
  { id: 'search', name: '查公开资料', hint: '论文、百科与开源项目', keys: ['web_search'], terms: '文献 crossref arxiv github wikipedia' },
  { id: 'read', name: '读文件', hint: '选取文件或浏览目录', keys: ['read_file', 'list_files'], terms: '资料 附件 文件空间' },
  { id: 'csv', name: '统计 CSV', hint: '行数、缺失值与数值范围', keys: ['csv_statistics'], terms: '数据统计 表格' },
  { id: 'export', name: '导出文档', hint: 'Word、PDF 与 Markdown', keys: [...documentFormats, 'save_markdown'], terms: '下载 报告 稿件' },
] as const

/** 只展示实际注册的直接动作。搜索命中组内格式时优先选中该格式。 */
export function toolGroups(tools: ToolDefinition[], query = '') {
  const text = query.trim().toLowerCase()
  const byKey = new Map(tools.filter(tool => tool.direct_supported).map(tool => [tool.key, tool]))
  return groups.flatMap(group => {
    const actions = group.keys.flatMap(key => byKey.get(key) || [])
    const matches = actions.filter(tool => [tool.name, tool.key, tool.description, ...tool.output_formats]
      .some(field => field.toLowerCase().includes(text)))
    if (!actions.length || (!matches.length && ![group.name, group.hint, group.terms]
      .some(field => field.toLowerCase().includes(text)))) return []
    const candidates = matches.length ? matches : actions
    return [{ ...group, actions, first: candidates.find(tool => tool.direct_available) || candidates[0] }]
  })
}

/** 仅作为来源选择的显示条件，提交时服务端仍复核消息、稿件和来源权限。 */
function readableReply(message: ChatMessage) {
  const run = message.run
  return message.role === 'assistant' && message.status === 'complete' && !!message.content.trim()
    && !run?.knowledge_unavailable && !run?.file_unavailable && !run?.rag?.evidence_count && !run?.rag?.citations?.length
}

export function exportableReply(message: ChatMessage) {
  return readableReply(message) && !message.run?.integration
}

/** 只有普通答复和单来源任务提供外部操作入口。服务端还需复核原消息及授权。 */
export function transferableReply(message: ChatMessage) {
  const run = message.run
  return readableReply(message) && run?.integration?.mode !== 'live' && !message.attachments?.length && !run?.rag && !run?.file_sources
    && (!run?.agent_key || !!run.integration) && !run?.agent_run_id && !run?.academic_project_id && !run?.workspace_request
    && (!run?.task_run_id || !!run.integration)
}
