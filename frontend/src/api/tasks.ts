// 封装规划任务的创建、读取、人工响应、取消和重试接口，并定义运行与事件类型。
import { api } from './client'
import { permissionFields, type PermissionSnapshot } from './executionPermissions'
import type { Attachment } from './conversation'

export interface TaskQuestion { id: string; text: string; options: string[]; multiple: boolean }
export interface PlanItem { id: string; title: string; acceptance: string; status: 'pending' | 'running' | 'completed' }
export type TaskPhase = 'planning' | 'executing' | 'reviewing'
export interface TaskModelMetrics {
  input_tokens?: number; output_tokens?: number; requested_context?: number
  latency_ms?: number; first_content_ms?: number; prepare_ms?: number; prompt_eval_ms?: number
  generation_ms?: number; max_output_tokens?: number; finish_reason?: string
  outcome?: 'complete' | 'truncated' | 'incomplete' | 'failed'
  attempts?: number; output_retries?: number; received_characters?: number
}
export interface TaskContextBudget {
  budget_tokens: number; estimated_tokens: number; compacted: boolean
  omitted_observations: number; omitted_sources: number
  estimation?: string
}
export interface TaskRuntime {
  version: 2; phase: TaskPhase; current_task_id?: string; context?: TaskContextBudget; stagnant_rounds?: number
  materials?: { files: number; covered_characters: number; total_characters: number; notes: number; coverage_is_verification: false }
  budget?: { used: number; limit: number; remaining: number; counts: Record<string, number> }
  research?: { calls: number; limit: number; unique_sources: number; closed: boolean; reason: string; no_gain: number; cache_hits: number }
  model_metrics?: Record<string, TaskModelMetrics>
}
export interface TaskEvent {
  sequence: number; type: string; message?: string; name?: string; status?: string; code?: string
  execution_ms?: number
  action_id?: string; stage?: string; decision?: TaskResponse['decision']
  phase?: TaskPhase; current_task_id?: string; context?: TaskContextBudget
  role?: string; metrics?: TaskModelMetrics
}
export interface TaskRun {
  evidence_progress?: { selected: number; read: number; cited: number }
  permission_snapshot?: PermissionSnapshot
  id: string; conversation_id: string; status: string; stage: string; revision: number; rounds: number
  protocol_version?: number
  event_sequence: number; last_error_code: string | null; last_error_message: string | null; round_limit: number; model_name: string
  last_error_details?: TaskModelMetrics & { stage?: string; exception_type?: string; sqlstate?: string; storage_code?: string
    model_role?: 'planning' | 'coordinator'; model_phase?: TaskPhase }
  can_retry: boolean; retry_mode: 'retry' | 'finish' | 'compact' | 'synthesize' | null
  state: { tasks: PlanItem[]; plan_version: number; approved_version: number | null; reviewed: boolean; plan_approval?: 'automatic' | 'manual'
    artifacts: Attachment[]; final?: string; closing?: boolean; runtime?: TaskRuntime; pending?: { authorization?: { restricted?: boolean; scope?: { source?: string } }; summary: string; questions?: TaskQuestion[]; name?: string; arguments?: Record<string, unknown> } }
  actions: { id: string; position: number; kind: string; name: string; summary: string; status: string; arguments?: Record<string, unknown>; result: Record<string, unknown> & { skill?: { key: string; name: string; version: number } } }[]
  events: TaskEvent[]
}
export interface TaskResponse { revision: number; decision: 'answer' | 'approve' | 'revise' | 'allow_once' | 'allow_run' | 'deny'; text?: string; answers?: Record<string, string | string[]> }
/** 启动真实后台规划循环，不复用单次问答 SSE。 */
export const startTask = (conversationId: string, content: string, requestId: string, attachmentIds: string[] = [], selection?: import('./turnCapabilities').TurnSelection, workspaceRevision?: number) => api<TaskRun>(`/conversations/${conversationId}/task-runs`, { method: 'POST', body: JSON.stringify({ content, client_request_id: requestId, selection, expected_workspace_revision: workspaceRevision, ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}), ...permissionFields(conversationId) }) })
/** 恢复当前成员的清单和真实能力调用记录。 */
export const getTask = (id: string) => api<TaskRun>(`/task-runs/${id}`)
/** 回答或确认携带检查点版本，服务端拒绝过期决定。 */
export const respondTask = (id: string, body: TaskResponse) => api<TaskRun>(`/task-runs/${id}/respond`, { method: 'POST', body: JSON.stringify(body) })
/** 离页不停止后台工作，只有显式取消才终止执行。 */
export const cancelTask = (id: string) => api<TaskRun>(`/task-runs/${id}/cancel`, { method: 'POST' })
/** 重试保留已保存的检查点和真实动作结果。 */
export const retryTask = (id: string) => api<TaskRun>(`/task-runs/${id}/retry`, { method: 'POST' })
