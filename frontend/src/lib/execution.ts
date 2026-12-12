// 将聊天、规划和专家运行的状态、事件与失败信息转换为页面可展示的执行步骤。
import type { Attachment, ChatEvent, ChatMessage } from '../api/conversation'
import type { TaskContextBudget, TaskModelMetrics, TaskPhase, TaskRun } from '../api/tasks'
import type { ManuscriptRun } from '../api/agents'

export type ExecutionState = 'pending' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled' | 'denied'
export interface ExecutionStep {
  id: string
  title: string
  state: ExecutionState
  description?: string
  input?: Record<string, unknown>
  output?: Record<string, unknown>
  content?: string
  file?: Attachment
}

export const executionLabels: Record<ExecutionState, string> = {
  pending: '等待执行', running: '执行中', waiting: '等待确认', completed: '已完成',
  failed: '未完成', cancelled: '已停止', denied: '已拒绝',
}
export const taskStatusLabels: Record<string, string> = {
  queued: '等待执行', running: '正在执行', waiting_input: '需要补充信息', waiting_plan: '计划待确认',
  waiting_tool: '工具待许可', completed: '已完成', failed: '执行未完成', cancelled: '已停止',
}
export const taskPhaseLabels: Record<TaskPhase, string> = {
  planning: '规划阶段', executing: '执行阶段', reviewing: '审阅阶段',
}
export const toolNames: Record<string, string> = {
  read_knowledge_excerpt: '读取知识引文', record_material_note: '保存材料笔记', web_search: '公开资料检索', list_files: '查看文件空间', read_file: '读取文件', save_markdown: '保存 Markdown',
  execute_skill: '调用 Skill', export_document: '导出文稿', reflect: '独立反思检查',
  research: '资料分析子代理', reviewer: '审阅子代理', delegate_team: '团队成员委派',
  load_skill: '加载技能', read_package_resource: '读取包内参考',
  write_document_section: '撰写文档章节', assemble_document: '合并完整文稿',
}

/** 不把运行终止时尚未结束的动作误画为仍在执行，更不能推断为成功。 */
export function executionState(status: string, runStatus?: string): ExecutionState {
  const state: ExecutionState = ({ complete: 'completed', completed: 'completed', streaming: 'running', running: 'running',
    failed: 'failed', cancelled: 'cancelled', denied: 'denied', pending: 'pending', queued: 'pending',
    waiting_input: 'waiting', waiting_plan: 'waiting', waiting_tool: 'waiting' } as Record<string, ExecutionState>)[status] || 'pending'
  if (state !== 'running' && state !== 'waiting') return state
  if (runStatus === 'cancelled' || runStatus === 'failed') return runStatus
  if (runStatus === 'completed' || runStatus === 'complete') return 'pending'
  return state
}

/** 同一 status 帧可以同时携带多类信息，不能用互斥分支丢掉其中一项。 */
export function mergeChatStatus(run: ChatMessage['run'], event: Extract<ChatEvent, { type: 'status' }>): NonNullable<ChatMessage['run']> {
  return { ...run, phase: { key: event.phase, message: event.message },
    ...(event.skill ? { skill: event.skill } : {}), ...(event.memory ? { memory: event.memory } : {}),
    ...(event.rag ? { rag: event.rag } : {}), ...(event.phase === 'retrieval' ? { retrieval_status: event.message } : {}) }
}

// 依据回答的实际阶段及终态生成状态文字，避免用过期进度替代当前结果。
export function chatStatusLabel(message: ChatMessage): string {
  if (message.status !== 'streaming') return { complete: '回答已完成', failed: '生成未完成', cancelled: '已停止生成' }[message.status]
  if (message.content) return '正在输出回答'
  if (message.run?.phase?.key === 'memory' || message.run?.phase?.key === 'skill' || message.run?.phase?.key === 'retrieval' && message.run.rag) return '等待模型响应'
  return message.run?.phase?.message || '等待模型响应'
}

// 把聊天的检索、生成等真实状态转换为可展示步骤，缺少记录时不虚构执行事件。
export function chatExecutionSteps(message: ChatMessage): ExecutionStep[] {
  const run = message.run, active = message.status === 'streaming'
  const steps: ExecutionStep[] = [{ id: 'received', title: '问题已接收', state: 'completed',
    description: run?.model_label || run?.model_name || '使用所选模型' }]
  if (run?.rag || run?.phase?.key === 'retrieval') steps.push({ id: 'retrieval', title: '检索知识库',
    state: run.rag ? 'completed' : executionState('running', message.status),
    description: run.rag ? `检索已结束 · ${run.rag.evidence_count} 条参考证据` : run.phase?.message })
  if (run?.memory) {
    const memory = run.memory
    steps.push({ id: 'context', title: '上下文已准备', state: 'completed',
      description: [`个人记忆 ${memory.memory_ids.length} 条`, memory.summary_version !== null ? `摘要版本 ${memory.summary_version}` : '',
        memory.history_truncated ? '较早历史未全部带入' : '', memory.degradation ? '语义检索降级，采用偏好与标签匹配' : ''].filter(Boolean).join(' · ') })
  }
  const retrieving = !run?.rag && run?.phase?.key === 'retrieval' && !message.content
  steps.push({ id: 'answer', title: '生成回答', state: active && retrieving ? 'pending' : executionState(message.status),
    description: message.content ? run?.first_content_ms !== undefined ? `首段输出 ${(run.first_content_ms / 1000).toFixed(1)} 秒${active ? ' · 正文持续更新' : ''}` : '已收到回答正文'
      : active ? retrieving ? '检索结束后请求模型' : '等待模型返回首段输出' : '本轮没有收到正文' })
  return steps
}

// 将规划运行的动作、阶段和审批状态整理为时间线，保留动作与产物的对应关系。
export function taskExecutionSteps(run: TaskRun): ExecutionStep[] {
  // 依据动作结果关联产物，构造可展示的执行步骤。
  return run.actions.map(action => {
    const fileId = action.result.file && typeof action.result.file === 'object' ? (action.result.file as Record<string, unknown>).id : undefined
    const { content, ...output } = action.result
    return { id: action.id, title: `${action.kind === 'delegate' ? '委派专家 · ' : ''}${action.result.skill?.name || toolNames[action.name] || action.name}`,
      state: action.status === 'pending' && run.status === 'waiting_tool' ? 'waiting' : executionState(action.status, run.status), description: action.summary,
      input: action.arguments, output: Object.keys(output).length ? output : undefined,
      content: typeof content === 'string' ? content : undefined, file: run.state.artifacts.find(/* 按动作返回的文件标识定位产物。 */ file => file.id === fileId) }
  })
}

/** 新运行以服务端阶段为准；旧记录只从已有阶段及已确认清单恢复含义。 */
export function taskPhase(run: TaskRun): TaskPhase | undefined {
  if (run.state.runtime?.version === 2) return run.state.runtime.phase
  if (['reviewing', 'reflect', 'reflection'].includes(run.stage)) return 'reviewing'
  if (['executing', 'tool', 'delegate', 'permission'].includes(run.stage)) return 'executing'
  if (run.stage === 'planning') return 'planning'
  if (run.stage === 'deciding') return run.state.plan_version > 0 && run.state.approved_version === run.state.plan_version ? 'executing' : 'planning'
  return undefined
}

/** 不把第一条待办擅自当成当前任务；旧记录只使用明确 running 的清单项。 */
export function taskCurrentTask(run: TaskRun): string | undefined {
  const runtime = run.state.runtime
  if (runtime?.version === 2) /* 优先按运行记录中的当前任务标识定位任务。 */ return run.state.tasks?.find(item => item.id === runtime.current_task_id)?.title
  // 当前标识不可用时查找仍在执行的任务。
  return run.state.tasks?.find(item => item.status === 'running')?.title
}

/** 预算仅来自服务端已公开的数字，不从原始响应或隐藏推理拼出详情。 */
export function taskContextSummary(context?: TaskContextBudget): string | undefined {
  if (!context || !Number.isFinite(context.budget_tokens) || context.budget_tokens <= 0
    || !Number.isFinite(context.estimated_tokens) || context.estimated_tokens < 0) return undefined
  // 将数值向下取整并按中文区域规则格式化，统一展示计量结果。
  const count = (value: number) => Math.floor(value).toLocaleString('zh-CN')
  const omitted: string[] = []
  if (context.omitted_observations > 0) omitted.push(`${count(context.omitted_observations)} 条观察记录`)
  if (context.omitted_sources > 0) omitted.push(`${count(context.omitted_sources)} 条来源`)
  const conservative = context.estimation === 'conservative_utf8_bytes'
  return [`上下文${conservative ? '保守' : ''}估算 ${count(context.estimated_tokens)} / 预算 ${count(context.budget_tokens)}${conservative ? '（UTF-8字节上界，非实际令牌数）' : ' tokens'}`,
    context.compacted ? '已整理上下文' : '', omitted.length ? `本次未带入 ${omitted.join('、')}` : ''].filter(Boolean).join(' · ')
}

/** 已知旧错误也给出具体原因；其余说明采用后端受控的公开错误文案。 */
export function taskFailure(run: TaskRun): { message: string; code: string | null; context?: string; diagnostic?: string } | undefined {
  if (run.status !== 'failed') return undefined
  const explanation: Record<string, string> = {
    TASK_CONTEXT_TOO_LARGE: '当前任务输入超出了应用的上下文预算检查，已保存已有成果。可整理已有资料后重试；若必要要求仍超限，请缩小范围或使用更大上下文的模型新建任务。',
    AGENT_OUTPUT_TRUNCATED: '模型输出达到本阶段长度上限，尚未形成完整结果；已有文件和检查点已保留，可从检查点重试。',
    AGENT_RESPONSE_INCOMPLETE: '模型响应在完成前中断；已有文件和检查点已保留，可检查模型连接后从检查点重试。',
  }
  const server = run.last_error_message?.trim()
  const specific = server && !server.startsWith('任务执行未完成')
  const stages: Record<string, string> = { artifact_render: '文件准备', artifact_preflight: '保存前复核',
    artifact_upload: '文件上传', artifact_publish: '文件发布入库', action_execution: '动作执行',
    action_completion: '动作结果提交', task_execution: '任务执行', authorization_check: '执行权限复核' }
  const stage = stages[run.last_error_details?.stage || '']
  const details = run.last_error_details
  const phase = details?.model_phase && { planning: '计划生成', executing: '执行协调', reviewing: '收尾协调' }[details.model_phase]
  const diagnostic = [stage && `失败阶段：${stage}`, phase && `模型阶段：${phase}`]
  if (details && Number.isFinite(details.max_output_tokens) && details.max_output_tokens! > 0) diagnostic.push(`本次输出上限：${Math.floor(details.max_output_tokens!)} tokens`)
  if (details && Number.isFinite(details.output_tokens) && details.output_tokens! >= 0) diagnostic.push(`实际输出：${Math.floor(details.output_tokens!)} tokens`)
  if (details?.finish_reason && ['stop', 'length', 'limit'].includes(details.finish_reason)) diagnostic.push(`结束原因：${details.finish_reason}`)
  const outputFailure = ['AGENT_OUTPUT_TRUNCATED', 'AGENT_RESPONSE_INCOMPLETE'].includes(run.last_error_code || '')
  return { message: (outputFailure ? explanation[run.last_error_code || ''] : undefined)
      || (specific ? server : explanation[run.last_error_code || '']) || server || '任务执行未完成，已完成步骤已保存，可查看执行记录。',
    code: run.last_error_code, context: taskContextSummary(run.state.runtime?.context),
    ...(diagnostic.some(Boolean) ? { diagnostic: diagnostic.filter(Boolean).join(' · ') } : {}) }
}

/** 只展示实际测得的数值，API 未提供的用量保持缺失。 */
export function taskModelSummary(metrics?: TaskModelMetrics): string | undefined {
  if (!metrics) return undefined
  const parts: string[] = []
  // 检查计量值类型、范围和有限性，避免无效数据被显示为实际用量。
  const valid = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
  if (valid(metrics.input_tokens)) parts.push(`实际输入 ${Math.floor(metrics.input_tokens).toLocaleString('zh-CN')} tokens`)
  if (valid(metrics.output_tokens)) parts.push(`输出 ${Math.floor(metrics.output_tokens).toLocaleString('zh-CN')} tokens`)
  if (valid(metrics.first_content_ms)) parts.push(`首段 ${(metrics.first_content_ms / 1000).toFixed(1)} 秒`)
  if (valid(metrics.latency_ms)) parts.push(`用时 ${(metrics.latency_ms / 1000).toFixed(1)} 秒`)
  return parts.length ? parts.join(' · ') : undefined
}

// 根据运行的失败阶段和可用恢复方式选择重试按钮的文字。
export function taskRetryLabel(run: TaskRun): string {
  return run.retry_mode === 'compact' ? '整理已有资料后重试'
    : run.retry_mode === 'finish' ? '基于现有资料继续收尾'
    : run.retry_mode === 'synthesize' ? '基于已检索资料继续写作' : '从检查点重试'
}

// 结合当前任务阶段、计划项和活动动作，生成用户能核对的进度标签。
export function taskCurrentLabel(run: TaskRun): string {
  if (run.status.startsWith('waiting_') || ['completed', 'failed', 'cancelled'].includes(run.status)) return taskStatusLabels[run.status] || run.status
  // 选取尚在运行或等待处理的动作。
  const active = [...run.actions].reverse().find(action => action.status === 'running' || action.status === 'pending')
  const phase = taskPhase(run), task = taskCurrentTask(run)
  const actionName = active ? active.result.skill?.name || toolNames[active.name] || active.name : undefined
  if (phase) {
    const phaseMessage = { planning: '正在制定或调整任务清单', executing: '正在协调任务执行', reviewing: '正在核对结果与验收要求' }[phase]
    return `${taskPhaseLabels[phase]} · ${actionName || task || phaseMessage}`
  }
  // 查找带可展示消息的事件。
  return actionName || [...run.events].reverse().find(event => event.message)?.message || taskStatusLabels[run.status] || '准备执行'
}

// 把专家运行阶段与步骤映射为通用时间线，使会话页和任务页使用一致的状态含义。
export function agentExecutionSteps(run: ManuscriptRun): ExecutionStep[] {
  // 把执行步骤转换为时间线所需的标题、状态和说明。
  return (run.steps || []).map(step => ({ id: step.name, title: step.label, state: executionState(step.status, run.status),
    description: typeof step.details.message === 'string' ? step.details.message : undefined,
    output: Object.keys(step.details).length ? step.details : undefined }))
}
