import type { AgentDefinition } from './agents'
import type { ChatSkill, SkillRuntime } from './conversation'
import type { ToolDefinition } from './tools'

export type CSVSource = { kind: 'workspace_entry'; entry_id: string } | { kind: 'local_node'; node_id: string; sha256: string }
export type CSVDeliveryMode = 'server_only' | 'create_only'

export interface TurnSelection {
  kind: 'skill' | 'expert' | 'tool' | 'review'
  key: string
  definition_id?: string
  version?: number
  release_id?: string
  source_message_id?: string
  source_file_id?: string
  search_source?: 'crossref' | 'arxiv' | 'wikipedia' | 'github'
  parent_id?: string
  parent_version?: number
  source?: CSVSource
  delivery_mode?: CSVDeliveryMode
}
export interface CapabilityChoice { label: string; selection: TurnSelection; reason?: string; releaseNo?: number; runtime?: SkillRuntime
  codeMode?: import('./tasks').CodeMode
  codeChecks?: import('../lib/codeTasks').CodeCheckDraft[]
  csvScope?: { projects: boolean; devices: boolean } }

export function initialCapabilityText(choice: CapabilityChoice) {
  return choice.selection.kind === 'tool' && ['list_files', 'read_file', 'export-pdf', 'export-docx', 'csv_statistics'].includes(choice.selection.key)
    ? choice.label : ''
}

export function skillUnavailableReason(skill: ChatSkill, canUseAgents: boolean): string {
  if (!skill.chat_available) return skill.chat_unavailable_reason || '需要在关联流程中使用'
  if (skill.runtime?.mode === 'tool_guided' && !canUseAgents) return '此技能需要智能体使用权限'
  return ''
}

export function matchesSkill(skill: ChatSkill, query: string): boolean {
  const term = query.trim().toLowerCase()
  return !term || [skill.name, skill.key, skill.description].some(text => text?.toLowerCase().includes(term))
}

export function sameSkill(selection: TurnSelection | undefined, skill: ChatSkill): boolean {
  return selection?.kind === 'skill' && !selection.parent_id && selection.definition_id === skill.id
    && selection.version === skill.version && selection.release_id === skill.release_id
}

export function skillChoice(skill: ChatSkill, canUseAgents = true): CapabilityChoice {
  return { label: skill.name,
    releaseNo: skill.release_no,
    runtime: skill.runtime,
    selection: { kind: 'skill', key: skill.key, definition_id: skill.id, version: skill.version, release_id: skill.release_id },
    reason: skillUnavailableReason(skill, canUseAgents) || undefined }
}
export function expertChoice(agent: AgentDefinition): CapabilityChoice {
  return { label: agent.name, reason: agent.turn_unavailable_reason || undefined,
    selection: { kind: 'expert', key: agent.key, definition_id: agent.id, version: Number(agent.version), release_id: agent.release_id } }
}
export function operationChoices(agent: AgentDefinition): CapabilityChoice[] {
  return (agent.operations || []).map(op => ({label: agent.name + ' › ' + op.name,
    selection: {kind: op.stage === 'reviewing' ? 'review' : 'skill', key: op.key, definition_id: op.definition_id,
      version: op.version, release_id: op.release_id || undefined, parent_id: agent.id, parent_version: Number(agent.version)}}))
}
export function toolChoice(tool: ToolDefinition): CapabilityChoice {
  // 仅供选择器与草稿标识。代码模式提交为独立任务字段，不走直接工具分派。
  if (tool.key === 'sandbox_code') return { label: '沙箱编程', codeMode: 'requested',
    selection: { kind: 'tool', key: tool.key }, reason: tool.available ? undefined : '当前未开放沙箱编程' }
  return { label: tool.name, selection: { kind: 'tool', key: tool.key, ...(tool.key === 'csv_statistics' ? { delivery_mode: 'server_only' } : {}) },
    ...(tool.key === 'csv_statistics' ? { csvScope: { projects: tool.sandbox_allow_projects === true, devices: tool.sandbox_allow_devices === true } } : {}),
    reason: tool.direct_available ? undefined : tool.unavailable_reason || '此工具依赖所属流程的中间结果' }
}

export function codeInputError(files: { name: string; size_bytes: number; status: string; workspace_source_id?: string; workspace_entry_id?: string }[]) {
  if (!files.length || files.length > 10) return '请选择 1 至 10 份个人附件'
  if (files.some(file => file.workspace_entry_id || file.workspace_source_id)) return '沙箱编程暂不支持项目文件，请选择个人附件'
  if (files.some(file => file.status !== 'ready' || !Number.isSafeInteger(file.size_bytes) || file.size_bytes <= 0)) return '请检查附件是否为空或尚未就绪'
  if (files.some(file => !/\.(csv|xlsx|txt|md)$/i.test(file.name))) return '沙箱编程仅支持 CSV、XLSX、TXT 和 Markdown 文件'
  if (files.some(file => file.size_bytes > 20 * 1024 * 1024)) return '单个附件不能超过 20 MiB'
  if (files.reduce((total, file) => total + file.size_bytes, 0) > 50 * 1024 * 1024) return '沙箱编程附件合计不能超过 50 MiB'
  return ''
}
