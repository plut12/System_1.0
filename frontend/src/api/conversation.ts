// 定义会话与消息类型，解析问答事件流，并封装回答反馈和附件下载请求。
import { api, authorizedFetch } from './client'
import { permissionFields, type PermissionSnapshot } from './executionPermissions'
import type { KnowledgeBase, RagContext } from './rag'

export type MessageReaction = 'like' | 'dislike'
export type ChatMode = 'ask' | 'plan'
export interface AppliedMode { key: ChatMode | 'workbuddy'; name: string; version: number; sha256: string }
export interface MessageFeedback {
  feedback: MessageReaction | null; feedback_by_id: string | null; feedback_updated_at: string | null
}
/** setMessageFeedback: 保存或取消指定回答的评价；后端验证私有会话归属并执行幂等更新。 */
export const setMessageFeedback = (conversationId: string, messageId: string, feedback: MessageReaction | null) =>
  api<MessageFeedback & { message_id: string }>(`/conversations/${conversationId}/messages/${messageId}/feedback`, {
    method: 'PATCH', body: JSON.stringify({ feedback }),
  })

export interface ChatModel {
  id: string; name: string; model_name: string; provider: 'ollama' | 'api'; is_default: boolean; is_available: boolean
}
export interface Attachment {
  sha256?: string
  workspace_source_id?: string
  workspace_entry_id?: string
  workspace_source_name?: string
  id: string; name: string; size_bytes: number; status: string
}
export interface ComposerOptions {
  ask_file_qa?: boolean
  knowledge_academic_handoff?: boolean
  knowledge_plan_handoff?: boolean
  models: ChatModel[]; knowledge: { available: boolean; items?: KnowledgeBase[] }; max_attachments: number; generation_available: boolean
  chat_timeout_seconds: number
  skills?: ChatSkill[]
}
export interface ChatSkill {
  discovery_mode?: 'explicit_only' | 'suggested'
  auto_enabled?: boolean
  id: string; key: string; name: string; description: string; version: number; stage: string
  chat_available: boolean; chat_unavailable_reason: string | null
  release_id?: string; release_no?: number; source?: 'builtin' | 'package' | 'native'; source_version?: string | null
  has_icon?: boolean
  usage_modes?: ChatMode[]
  runtime?: SkillRuntime
}
export type SkillValue = string | number | boolean
export interface SkillField {
  type: 'string' | 'number' | 'integer' | 'boolean'; title?: string; description?: string
  enum?: SkillValue[]; default?: SkillValue; minLength?: number; maxLength?: number
}
export interface SkillOutput { kind: 'markdown' | 'structured' | 'artifact'; formats?: string[]; min_count?: number }
export interface SkillRuntime {
  message_argument?: string
  mode: 'tool_guided' | 'stage'; input_schema: { properties?: Record<string, SkillField>; required?: string[] }
  output: SkillOutput; min_attachments: number; max_attachments: number
  required_tool_keys: string[]; optional_tool_keys: string[]
  resources: { path: string; kind: string; size: number }[]
}
export interface AppliedSkill { id: string; key: string; name: string; version: number; stage: string; sha256: string; release_id?: string; release_no?: number }
export interface ChatMessage extends Partial<MessageFeedback> {
  client_request_id?: string | null
  id: string; role: string; content: string; created_at: string; attachments: Attachment[]
  status: 'complete' | 'streaming' | 'cancelled' | 'failed'; reply_to_id?: string | null
  run?: { capability?: { name: string; workspace_id?: string }; workspace_request?: boolean; source_conversation_id?: string; agent_key?: string; agent_run_id?: string; academic_project_id?: string; academic_command?: string; task_run_id?: string; model_name?: string; model_label?: string; provider?: string; latency_ms?: number; first_content_ms?: number
    file_unavailable?: boolean; knowledge_unavailable?: boolean
    integration?: { id: string; service: string; action: string; mode?: 'live'; resource?: string }
    file_sources?: { coverage: { file_id: string; name: string; size_bytes: number; selected: number; total: number; ranges?: { page: number | null; locator: string; offset: number; length: number }[] }[]; citations: AskFileCitation[] }
    permission_snapshot?: PermissionSnapshot
    mode?: AppliedMode; skill?: AppliedSkill; rag?: RagContext; retrieval_status?: string; phase?: { key: string; message: string }; error_code?: string; error_message?: string; finish_reason?: string; diagnostics?: { generation_ms?: number; output_tokens?: number }; memory?: ContextMemory }
}
export interface AskFileCitation {
  n: number; file_id: string; name: string; sha256: string; page: number | null; locator: string; offset: number; text: string
}
export interface ContextMemory { summary_version: number | null; summary_status: string; memory_ids: string[]; history_truncated: boolean; degradation: string | null; input_estimate: number; input_budget: number; estimation_method: string }
export type ChatEvent = { type: 'started'; run_id: string; user_message: ChatMessage; model_name: string; timeout_seconds: number; skill?: AppliedSkill | null; mode?: AppliedMode | null }
  | { type: 'status'; phase: string; message: string; memory?: ContextMemory; skill?: AppliedSkill; rag?: RagContext }
  | { type: 'accepted'; run_id: string }
  | { type: 'delta'; text: string; first_content_ms: number }
  | { type: 'heartbeat'; elapsed_ms: number }
  | { type: 'completed' | 'failed' | 'cancelled'; message: ChatMessage; code?: string }
  | { type: 'error'; code: string; message: string }

/** 提交新问题或重生成请求，有界拆分 SSE 并分发实际事件，连接提前结束视为未完成而非成功。 */
export async function streamConversation(id: string, body: { attachment_entry_ids?: Record<string,string>; expected_workspace_revision?: number; client_request_id: string; content?: string; attachment_ids?: string[]; user_message_id?: string; retry_from_assistant_message_id?: string; skill_id?: string | null; skill_version?: number; skill_release_id?: string; chat_mode?: ChatMode; selection?: import('./turnCapabilities').TurnSelection },
  signal: AbortSignal, onEvent: (event: ChatEvent) => void): Promise<void> {
  const response = await authorizedFetch(`/conversations/${id}/runs`, { method: 'POST', body: JSON.stringify({ ...body, ...permissionFields(id) }), signal })
  if (!response.headers.get('content-type')?.includes('text/event-stream') || !response.body) throw new Error('对话服务未返回有效响应流')
  const reader = response.body.getReader(), decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      pending += decoder.decode(value, { stream: !done })
      pending = pending.replace(/\r\n/g, '\n')
      if (pending.length > 1024 * 1024) throw new Error('对话响应分片过大')
      let boundary: number
      while ((boundary = pending.indexOf('\n\n')) !== -1) {
        const frame = pending.slice(0, boundary); pending = pending.slice(boundary + 2)
        const data = frame.split('\n').filter(/** 只保留 SSE 的 data 行，忽略事件注释与其他帧字段。 */ line => line.startsWith('data:')).map(/** 移除 data 前缀并保留多行正文，拼接后再解析单个 SSE 事件。 */ line => line.slice(5).trimStart()).join('\n')
        if (!data) continue
        const event: ChatEvent = JSON.parse(data)
        onEvent(event)
        if (event.type === 'error') throw new Error(event.message)
        if (['accepted', 'completed', 'failed', 'cancelled'].includes(event.type)) return
      }
      if (done) throw new Error('对话连接在完成前中断，请核对会话记录后重试')
    }
  } finally { await reader.cancel().catch(/** 读取器清理失败不覆盖原始流结果，随后仍会释放读取锁。 */ () => {}); reader.releaseLock() }
}
/** 通过鉴权端点下载附件，临时对象 URL 在浏览器完成触发后释放。 */
export async function downloadAttachment(file: Pick<Attachment, 'id' | 'name'> & Partial<Attachment>, path = `/files/${file.id}/download`) {
  const response = await authorizedFetch(path)
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url; anchor.download = file.name; anchor.click()
  setTimeout(/** 下载已触发后释放临时 Blob URL，避免重复下载累积浏览器内存。 */ () => URL.revokeObjectURL(url), 1000)
}
