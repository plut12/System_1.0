import type { AgentDefinition } from './agents'
import type { ChatSkill, SkillRuntime } from './conversation'
import type { ToolDefinition } from './tools'

export type CSVSource = { kind: 'workspace_entry'; entry_id: string } | { kind: 'local_node'; node_id: string; sha256: string }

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
}
export interface CapabilityChoice { label: string; selection: TurnSelection; reason?: string; releaseNo?: number; runtime?: SkillRuntime }

export function initialCapabilityText(choice: CapabilityChoice) {
  return choice.selection.kind === 'tool' && ['list_files', 'read_file', 'export-pdf', 'export-docx', 'csv_statistics'].includes(choice.selection.key)
    ? choice.label : ''
}

export function skillChoice(skill: ChatSkill): CapabilityChoice {
  return { label: skill.name,
    releaseNo: skill.release_no,
    runtime: skill.runtime,
    selection: { kind: 'skill', key: skill.key, definition_id: skill.id, version: skill.version, release_id: skill.release_id },
    reason: skill.chat_available ? undefined : skill.chat_unavailable_reason || '需要在关联流程中使用' }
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
  return { label: tool.name, selection: { kind: 'tool', key: tool.key },
    reason: tool.direct_available ? undefined : tool.unavailable_reason || '此工具依赖所属流程的中间结果' }
}
