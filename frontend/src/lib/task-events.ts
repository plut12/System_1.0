// 将规划任务的原始事件转换为带阶段、结果和用户决策信息的可读轨迹。
import type { TaskEvent, TaskRun } from '../api/tasks'
import { taskContextSummary, taskPhaseLabels, toolNames } from './execution'

export interface TaskTraceEntry {
  sequence: number
  label: string
  message: string
  tone: 'neutral' | 'info' | 'success' | 'warning' | 'danger'
  deciding: boolean
  waiting: boolean
}

const selectionTypes = new Set(['tool', 'delegate', 'reflect'])
const eventLabels: Record<string, string> = {
  status: '状态更新', ask: '需要补充', plan: '计划待确认', update_tasks: '清单更新',
  completed: '任务完成', final: '任务完成', cancelled: '已停止', failed: '任务失败',
  retry: '恢复执行', closing: '进入收尾', action_rejected: '动作需调整', subagent_checkpoint: '子任务进度',
  context_compacted: '上下文已整理', phase_changed: '阶段切换', progress_warning: '进展提醒', research_closed: '检索已结束',
  focus_tools: '能力已加载', model_measured: '模型调用完成',
  protocol_upgraded: '恢复执行', execution_rescheduled: '继续执行',
}

/** 保留原事件序号；历史记录缺少 message 时，用已有类型和结果恢复可读含义。 */
export function taskEventTrace(run: TaskRun): TaskTraceEntry[] {
  // 建立动作标识与动作详情的索引。
  const actions = new Map(run.actions.map(action => [action.id, action]))
  // 优先按动作标识关联事件；旧记录缺少标识时只在同一次工具选择范围内查找开始事件。
  const actionFor = (event: TaskEvent, index: number) => {
    if (event.action_id) return actions.get(event.action_id)
    if (!selectionTypes.has(event.type)) return undefined
    // 旧版选择事件没有 action_id；只关联下一次选择前明确开始的动作。
    const next = run.events.slice(index + 1).find(item => item.type === 'action_started' || selectionTypes.has(item.type))
    return next?.type === 'action_started' && next.action_id ? actions.get(next.action_id) : undefined
  }
  let selectedTool = ''
  // 按事件关联动作，构造可展示的轨迹并保留事件顺序。
  return run.events.flatMap((event, index): TaskTraceEntry[] => {
    const action = actionFor(event, index)
    const name = action?.result.skill?.name || toolNames[event.name || action?.name || ''] || event.name || action?.name || '动作'
    const deciding = event.type === 'status' && (event.stage === 'deciding' || event.message === '正在根据目标、计划和已执行结果选择下一步')
    const entry: TaskTraceEntry = { sequence: event.sequence, label: eventLabels[event.type] || '状态更新',
      message: event.message || '', tone: 'neutral', deciding, waiting: false }
    if (deciding) {
      entry.label = '协调决策'
      entry.message ||= '根据目标、计划与最新结果选择下一步'
      if (event.phase) entry.message = `${taskPhaseLabels[event.phase]} · ${entry.message}`
    } else if (event.type === 'phase_changed') {
      entry.tone = 'info'
      if (event.phase) entry.message ||= `进入${taskPhaseLabels[event.phase]}`
    } else if (event.type === 'context_compacted') {
      entry.tone = 'info'
      entry.message ||= taskContextSummary(event.context) || ''
    } else if (event.type === 'progress_warning') {
      entry.tone = 'warning'
    } else if (selectionTypes.has(event.type)) {
      entry.label = '已选择'; entry.tone = 'info'; entry.waiting = event.stage === 'permission'
      entry.message ||= name
      selectedTool = event.type === 'tool' ? name === '动作' ? '此工具' : name : ''
    } else if (event.type === 'action_started') {
      entry.label = '开始执行'; entry.message = name; entry.tone = 'info'
    } else if (event.type === 'action_finished') {
      entry.label = event.status === 'completed' ? '执行完成' : event.status === 'failed' ? '执行失败'
        : event.status === 'denied' ? '已拒绝' : '执行结束'
      entry.tone = event.status === 'completed' ? 'success' : event.status === 'failed' ? 'danger'
        : event.status === 'denied' ? 'warning' : 'neutral'
      entry.message ||= name
      // 重试可能已更新 action.result；失败事件不能借用后来成功的文件或检查结论。
      if (!run.code && event.status === 'completed' && action?.status === 'completed') {
        const resultFile = action.result.file
        const fileId = resultFile && typeof resultFile === 'object' ? (resultFile as Record<string, unknown>).id : undefined
        // 定位本次事件所关联的产物文件。
        const file = run.state.artifacts.find(item => item.id === fileId)
        if (file) entry.message = `${name}：${file.name}`
        else if (action.name === 'reflect' && typeof action.result.passed === 'boolean') {
          entry.label = action.result.passed ? '检查通过' : '检查未通过'
          entry.tone = action.result.passed ? 'success' : 'warning'
        } else if (action.name === 'web_search' && Array.isArray(action.result.items)) {
          entry.message = action.result.cache_hit === true
            ? `${name}：复用已保存的 ${action.result.items.length} 条结果，未再次联网`
            : `${name}：返回 ${action.result.items.length} 条结果`
        }
      }
    } else if (event.type === 'user_response') {
      const decision = {
        answer: ['信息已补充', '已提交补充信息，继续处理任务'],
        approve: ['计划已确认', '已确认当前计划，继续执行'],
        revise: ['调整计划', '已提交调整意见，重新规划'],
        allow_once: ['许可已授予', run.code ? '仅批准本版脚本执行一次' : `仅允许本次使用${selectedTool || '此工具'}`],
        allow_run: ['许可已授予', `本任务允许使用${selectedTool || '此工具'}`],
        allow_code_task: ['许可已授予', '允许本任务在已确认范围内自动编程'],
        allow_code_step: ['逐次确认', '每次执行脚本前须再次确认'],
        deny: ['已拒绝', run.code ? '已拒绝沙箱编程请求' : `已拒绝使用${selectedTool || '此工具'}，继续选择后续方案`],
      }[event.decision || 'answer']
      entry.label = event.decision ? decision[0] : '用户已回应'
      entry.message = event.decision ? decision[1] : event.message || '已收到用户回应'
      entry.tone = event.decision === 'deny' ? 'warning' : 'info'
    } else if (event.type === 'failed') entry.tone = 'danger'
    else if (event.type === 'completed' || event.type === 'final') entry.tone = 'success'
    else if (event.type === 'action_rejected') entry.tone = 'warning'
    // 未知事件只有在有公开正文时才展示，避免凭空补造执行记录。
    if (!entry.message) return []
    return [entry]
  })
}
