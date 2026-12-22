// 封装规划任务的创建、读取、人工响应、取消和重试接口，并定义运行与事件类型。
import { api } from './client'
import { permissionFields, type PermissionSnapshot } from './executionPermissions'
import type { ExpertReleaseSummary } from './agents'
import type { AppliedSkill, Attachment, SkillOutput, SkillValue } from './conversation'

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
export interface ResearchCoverage {
  summary: string
  manual_review_required: true
  files: {
    index: number
    file_id: string
    attempted: boolean
    status: 'pending' | 'unread' | 'version_changed' | 'partial' | 'complete'
    ranges: [number, number][]
    unread_ranges: [number, number][]
    next_unread_offset: number | null
    covered_characters: number
    total_characters: number | null
  }[]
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
export interface TeamMemberRun {
  id: string; action_id: string; step_key: string; member_key: string; member_name: string
  member_release_id: string | null; after: string[]; required: boolean; attempts: number
  status: 'queued' | 'running' | 'completed' | 'failed' | 'blocked' | 'cancelled'
  error_code: string | null
}
export type CodeMode = 'requested' | 'propose'
export interface CodeCheck { name: string; rows?: number; columns?: number }
export interface CodeVersion {
  version: number; sha256: string; bytes: number; added: number; removed: number
}
export interface CodeTask {
  mode: CodeMode
  checks?: CodeCheck[]
  approval: 'pending' | 'task' | 'step'
  runs: number; elapsed_ms: number; max_runs: number; max_seconds: number
  versions: CodeVersion[]; error?: string | null; expires_at?: string | null; unknown: boolean
}
export interface CodeScript { version: number; source: string; sha256: string }
export interface TaskRun {
  feishu_redraft?: { binding_id: string; skill: string; model_id: string; model_changed: boolean; workspace_id: string | null }
  code?: CodeTask | null
  sandbox?: { attempt_id: string; generation: number; phase: string
    cleanup_status?: 'pending' | 'cleaned' | 'unknown'
    delivery_status?: 'server_only' | 'pending' | 'synced' | 'conflict' | 'failed'
    actual_path?: string | null; device_name?: string | null; error_code?: string | null
    can_retry_delivery?: boolean; delivery_job_id?: string | null }
  sandbox_reconcile?: boolean
  skill_workflow?: AppliedSkill & { output: SkillOutput; denied_tools: string[] }
  auto_skills?: AppliedSkill[]
  expert?: ExpertReleaseSummary | null
  team_members?: TeamMemberRun[]
  evidence_progress?: { selected: number; read: number; cited: number }
  permission_snapshot?: PermissionSnapshot
  id: string; conversation_id: string; status: string; stage: string; revision: number; rounds: number
  protocol_version?: number
  event_sequence: number; last_error_code: string | null; last_error_message: string | null; round_limit: number; model_name: string
  last_error_details?: TaskModelMetrics & { stage?: string; exception_type?: string; sqlstate?: string; storage_code?: string
    model_role?: 'planning' | 'coordinator'; model_phase?: TaskPhase }
  can_retry: boolean; retry_mode: 'retry' | 'finish' | 'compact' | 'synthesize' | null
  state: { tasks: PlanItem[]; plan_version: number; approved_version: number | null; reviewed: boolean; plan_approval?: 'automatic' | 'manual'
    research_coverage?: ResearchCoverage
    artifacts: Attachment[]; final_file_ids?: string[]; final?: string; closing?: boolean; runtime?: TaskRuntime; pending?: {
      authorization?: { restricted?: boolean; arguments_sha256?: string
        scope?: { kind?: string; source?: string; date_window?: string[] | null
          account_label?: string; skill?: string; resolved_skill?: string; effect?: 'read' | 'write'
          risk?: 'read' | 'write' | 'high-risk-write' | 'schema' | 'help' } }
      send_grant?: import('./integrations').FeishuSendGrant
      summary: string; questions?: TaskQuestion[]; name?: string; arguments?: Record<string, unknown>
      allowed_decisions?: TaskResponse['decision'][]; confirmation_digest?: string } }
  actions: { id: string; position: number; kind: string; name: string; summary: string; status: string; arguments?: Record<string, unknown>; result: Record<string, unknown> & { skill?: { key: string; name: string; version: number } } }[]
  events: TaskEvent[]
}
export interface TaskResponse { revision: number; decision: 'answer' | 'approve' | 'revise' | 'allow_once' | 'allow_run' | 'allow_code_task' | 'allow_code_step' | 'deny'; text?: string; answers?: Record<string, string | string[]>; confirmation_digest?: string }
export interface GitHubSelection {
  service: 'github'
  binding_id: string
  resource_ids: [string]
  actions: ['list_open_prs'] | ['list_open_prs', 'get_pr_summary']
}
/** 启动真实后台规划循环，不复用单次问答 SSE。 */
export const startTask = (conversationId: string, content: string, requestId: string, attachmentIds: string[] = [],
  selection?: import('./turnCapabilities').TurnSelection, workspaceRevision?: number, expertReleaseId?: string | null,
  skillReleaseId?: string, skillArguments?: Record<string, SkillValue>, codeMode?: CodeMode, codeChecks?: CodeCheck[], source?: string | GitHubSelection) => api<TaskRun>(`/conversations/${conversationId}/task-runs`, {
  method: 'POST', body: JSON.stringify({ content, client_request_id: requestId, selection,
    ...(typeof source === 'string' ? { integration_source_id: source } : source ? { connector_selections: [source] } : {}),
    code_mode: codeMode, ...(codeMode && codeChecks?.length ? { code_checks: codeChecks } : {}),
    expected_workspace_revision: workspaceRevision, expected_expert_release_id: expertReleaseId || undefined,
    expected_skill_release_id: skillReleaseId, skill_arguments: skillArguments,
    ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}), ...permissionFields(conversationId) }),
})
/** 恢复当前成员的清单和真实能力调用记录。 */
export const getTask = (id: string) => api<TaskRun>(`/task-runs/${id}`)
/** 只在用户展开脚本时读取该任务的指定版本，避免进入通用任务快照和浏览器缓存。 */
export const getCodeScript = (id: string, version: number, signal: AbortSignal) =>
  api<CodeScript>(`/task-runs/${encodeURIComponent(id)}/code/scripts/${version}`, { cache: 'no-store', signal })
/** 回答或确认携带检查点版本，服务端拒绝过期决定。 */
export const respondTask = (id: string, body: TaskResponse) => api<TaskRun>(`/task-runs/${id}/respond`, { method: 'POST', body: JSON.stringify(body) })
/** 离页不停止后台工作，只有显式取消才终止执行。 */
export const cancelTask = (id: string) => api<TaskRun>(`/task-runs/${id}/cancel`, { method: 'POST' })
/** 重试保留已保存的检查点和真实动作结果。 */
export const retryTask = (id: string) => api<TaskRun>(`/task-runs/${id}/retry`, { method: 'POST' })
export const reconcileSandbox = (id: string) => api<TaskRun>(`/task-runs/${id}/sandbox/reconcile`, { method: 'POST' })
export const retrySandboxDelivery = (id: string, jobId: string, sha256: string) =>
  api<TaskRun>(`/task-runs/${encodeURIComponent(id)}/sandbox/delivery/${encodeURIComponent(jobId)}/retry`,
    { method: 'POST', body: JSON.stringify({ sha256 }) })
