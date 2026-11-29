import type { AgentDefinition } from './agents'
import type { ChatSkill } from './conversation'
import type { ToolDefinition } from './tools'

export interface TurnSelection {
  kind: 'skill' | 'expert' | 'tool' | 'review'
  key: string
  definition_id?: string
  version?: number
  source_message_id?: string
  source_file_id?: string
  search_source?: 'crossref' | 'arxiv' | 'wikipedia' | 'github'
  parent_id?: string
  parent_version?: number
}
export interface CapabilityChoice { label: string; selection: TurnSelection; reason?: string }

export function initialCapabilityText(choice: CapabilityChoice) {
  return choice.selection.kind === 'tool' && ['list_files', 'read_file', 'export-pdf', 'export-docx'].includes(choice.selection.key)
    ? choice.label : ''
}

export function skillChoice(skill: ChatSkill): CapabilityChoice {
  return { label: skill.name,
    selection: { kind: 'skill', key: skill.key, definition_id: skill.id, version: skill.version },
    reason: skill.chat_available ? undefined : skill.chat_unavailable_reason || '需要在关联流程中使用' }
}
export function expertChoice(agent: AgentDefinition): CapabilityChoice {
  return { label: agent.name, reason: agent.turn_unavailable_reason || undefined,
    selection: { kind: 'expert', key: agent.key, definition_id: agent.id, version: Number(agent.version) } }
}
export function operationChoices(agent: AgentDefinition): CapabilityChoice[] {
  return (agent.operations || []).map(op => ({label: agent.name + ' › ' + op.name,
    selection: {kind: op.stage === 'reviewing' ? 'review' : 'skill', key: op.key, definition_id: op.definition_id,
      version: op.version, parent_id: agent.id, parent_version: Number(agent.version)}}))
}
export function toolChoice(tool: ToolDefinition): CapabilityChoice {
  return { label: tool.name, selection: { kind: 'tool', key: tool.key },
    reason: tool.direct_available ? undefined : tool.unavailable_reason || '此工具依赖所属流程的中间结果' }
}
