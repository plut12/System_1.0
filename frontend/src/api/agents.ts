/** 内置文稿 Agent：持久任务、序号 SSE 和 DOCX/PDF 产物。 */
import { api, authorizedFetch } from './client'
import { permissionFields, type PermissionSnapshot } from './executionPermissions'
import type { ExtensionCapability } from './extensions'
import type { MessageFeedback } from './conversation'

export interface AgentRunRequest { agent_version_id: string; client_request_id: string; prompt: string; conversation_id?: string | null; model_config_id?: string | null }
export interface AgentRunRef { run_id: string; status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' }
export interface AgentEvent {
  run_id: string; sequence: number
  type: 'started' | 'status' | 'delta' | 'citation' | 'tool_started' | 'tool_finished' | 'heartbeat' | 'completed' | 'failed' | 'cancelled'
  data: Record<string, unknown>
}
/** agentCapability: 查询 Agent 的真实能力状态，供页面区分可运行和未接入功能。 */
export const agentCapability = () => api<ExtensionCapability>('/agents/capabilities')
/** createAgentRun: 提交带幂等请求号的 Agent 任务，返回运行引用，不在客户端自动重试创建。 */
export const createAgentRun = (body: AgentRunRequest) => api<AgentRunRef>('/agents/runs', { method: 'POST', body: JSON.stringify({ ...body, ...permissionFields(body.conversation_id) }) })
/** cancelAgentRun: 按运行 ID 请求持久取消，只影响当前账号获准操作的运行。 */
export const cancelAgentRun = (id: string) => api<AgentRunRef>(`/agents/runs/${encodeURIComponent(id)}/cancel`, { method: 'POST' })
// 实现后由调用者读取 Response.body、校验 sequence 并处理终态；不在这里自动重试运行。
/** agentEvents: 取得指定序号之后的事件响应，调用者负责消费并用 AbortSignal 关闭订阅。 */
export const agentEvents = (id: string, afterSequence = 0, signal?: AbortSignal) => authorizedFetch(`/agents/runs/${encodeURIComponent(id)}/events?after_sequence=${afterSequence}`, { signal })

export interface ManuscriptBrief {
  model_config_id: string; title: string; requirements: string; kind: string; audience: string
  tone: string; target_length: number; reference_text: string; workspace_file_ids?: string[]; expected_workspace_revision?: number
  conversation_id?: string | null
}
export interface ManuscriptOptions {
  workspace_path?: string | null; executor_key?: string
  agent_name: string; agent_enabled: boolean; agent_retired?: boolean
  agent_version_id: string; version: number; agent_key: string
  models: { id: string; name: string; provider: string; is_default: boolean; max_tokens: number }[]
  kinds: { value: string; label: string }[]; worker_online: boolean; export_ready: boolean; can_create: boolean
  expert?: ExpertReleaseSummary; current_release_id?: string | null; examples?: string[]; blocked_reason?: string | null
}
export interface ExpertReleaseSummary {
  agent_key: string; display_name: string; release_id: string; release_no: number
  runtime_kind: 'task'; expert_type: 'agent' | 'team'; content_sha256: string; revoked: boolean
}
export interface ManuscriptRun extends AgentRunRef, Partial<MessageFeedback> {
  permission_snapshot?: PermissionSnapshot
  can_retry?: boolean
  retry_blocked_code?: string | null; retry_blocked_reason?: string | null; restart_required?: boolean
  error_diagnostics?: Record<string, string | number>
  message_id?: string | null
  harness_version?: string | null
  agent_name: string; agent_id: string | null
  conversation_id: string | null
  title: string; stage: string; stage_label: string; created_at: string; started_at: string | null
  finished_at: string | null; event_sequence: number; model_name: string; model_config_id: string
  error_code: string | null; error_message: string | null
  brief?: ManuscriptBrief & { command?: 'prepare' | 'compose' | 'review' | 'rewrite' | 'export'; section_id?: string | null }
  outline?: { sections: string[] } | null; document_markdown?: string; review?: string[]
  steps?: { name: string; label: string; status: string; details: Record<string, unknown> }[]
  artifacts?: { format: string; file_id: string; name: string; size_bytes: number; sha256: string; available: boolean }[]
}
/** manuscriptOptions: 读取指定专家的可用模型、阶段和导出就绪状态，不获取模型密钥。 */
export const manuscriptOptions = (agentKey = 'manuscript', conversationId?: string) => api<ManuscriptOptions>(`/agents/manuscript/options?agent_key=${encodeURIComponent(agentKey)}${conversationId ? '&conversation_id=' + encodeURIComponent(conversationId) : ''}`)
export const prepareExpert = (key: string, releaseId: string, workspaceId?: string | null, modelId?: string | null) =>
  api<{ release_id: string | null }>(`/agents/${encodeURIComponent(key)}/prepare`, {
    method: 'POST', body: JSON.stringify({ expected_release_id: releaseId, project_workspace_id: workspaceId, model_config_id: modelId }),
  })
/** generateManuscript: 提交结构化文稿要求和幂等标识，后台持久任务负责后续生成。 */
export const generateManuscript = (body: ManuscriptBrief & { client_request_id: string }) => api<ManuscriptRun>('/agents/manuscript/runs', { method: 'POST', body: JSON.stringify({ ...body, ...permissionFields(body.conversation_id) }) })
/** manuscriptDetail: 重新读取运行事实，供刷新、重连或流终止后核对结果。 */
export const manuscriptDetail = (id: string) => api<ManuscriptRun>(`/agents/runs/${encodeURIComponent(id)}`)
/** manuscriptHistory: 分页读取本人历史，可限定会话以恢复专家聊天中的连续文稿。 */
export const manuscriptHistory = (page = 1, conversationId?: string) => api<{ items: ManuscriptRun[]; total: number }>(`/agents/runs?page=${page}${conversationId ? `&page_size=10&conversation_id=${encodeURIComponent(conversationId)}` : ''}`)
/** stopManuscript: 请求文稿流程安全停止，已完成检查点仍由服务端保留。 */
export const stopManuscript = (id: string) => api<ManuscriptRun>(`/agents/runs/${encodeURIComponent(id)}/cancel`, { method: 'POST' })
/** retryManuscript: 继续失败运行的未完成步骤，不重新创建另一份文稿任务。 */
export const retryManuscript = (id: string) => api<ManuscriptRun>(`/agents/runs/${encodeURIComponent(id)}/retry`, { method: 'POST' })

export interface ResearchGuide {
  code: string
  lead?: string
  inputs: string
  outputs: string
  choices: { name: string; instruction: string }[]
  fields?: { key: string; label: string; placeholder: string }[]
}

export interface AgentDefinition {
  research_guide?: ResearchGuide
  turn_unavailable_reason?: string | null
  operations?: { key: string; definition_id: string; version: number; release_id?: string | null; stage: string; name: string }[]
  id: string
  key: string; name: string; subtitle: string; description: string; version: string; version_id: string
  category: string; icon: string; tags: string[]; abilities: string[]; examples: string[]
  steps: { key: string; label: string }[]
  executor_key?: string; workspace_path?: string | null
  release_id?: string; release_no?: number; expert_type?: 'agent' | 'team'
  team_execution?: 'sequential' | 'parallel'
  members?: { key: string; name: string }[]
  presentation?: {
    alias: string; author: string; source_version: string; source_name: string | null
    category_label: string; has_avatar: boolean; description: string
  }
}
/** agentCatalog: 加载当前成员有权发现的组织专家卡片，召唤前仍由后端复核权限。 */
export const agentCatalog = (signal?: AbortSignal) => api<{ items: AgentDefinition[] }>('/agents/catalog', { signal })

export async function fetchExpertAvatar(key: string, releaseId?: string, signal?: AbortSignal) {
  const releaseQuery = releaseId ? '?release_id=' + encodeURIComponent(releaseId) : ''
  const response = await authorizedFetch('/agents/catalog/' + encodeURIComponent(key) + '/avatar' + releaseQuery, { signal })
  return response.blob()
}

/** 有界解析跨分片 UTF-8/SSE，逐帧通知调用者，错误或终态时退出。reader 在 finally 取消并释放锁。 */
export async function readAgentEvents(id: string, after: number, signal: AbortSignal, onEvent: (event: AgentEvent) => void) {
  const response = await agentEvents(id, after, signal)
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) throw new Error('运行流程未返回有效响应流')
  const reader = response.body.getReader(), decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer = (buffer + decoder.decode(value, { stream: !done })).replace(/\r\n/g, '\n')
      if (buffer.length > 1024 * 1024) throw new Error('运行流程响应分片过大')
      let boundary: number
      while ((boundary = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2)
        const data = frame.split('\n').filter(/** 只保留 SSE 的 data 行，忽略事件注释与其他帧字段。 */ line => line.startsWith('data:')).map(/** 移除 data 前缀并保留多行正文，拼接后再解析单个 SSE 事件。 */ line => line.slice(5).trimStart()).join('\n')
        if (!data) continue
        const event = JSON.parse(data)
        if (event.type === 'error') throw new Error(event.data.message)
        onEvent(event)
        if (['completed', 'failed', 'cancelled'].includes(event.type)) return
      }
      if (done) return
    }
  } finally { await reader.cancel().catch(/** 读取器清理失败不覆盖原始流结果，随后仍会释放读取锁。 */ () => {}); reader.releaseLock() }
}
