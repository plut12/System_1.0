<!-- 展示规划任务的阶段、进度、证据及产物，处理待确认事项、取消和恢复操作。 -->
<script setup lang="ts">
import { api, ApiError } from '../api/client'
import { listIntegrations, type Integration } from '../api/integrations'
import { permissionLabel } from '../api/executionPermissions'
import { computed, inject, nextTick, onUnmounted, ref, watch } from 'vue'
import { useAuth } from '../stores/auth'
import { Check, Circle, ListChecks, LoaderCircle, RotateCcw, Square, GitBranch } from 'lucide-vue-next'
import { useMessage } from 'naive-ui'
import { cancelTask, getTask, reconcileSandbox, respondTask, retrySandboxDelivery, retryTask, type TaskQuestion, type TaskResponse, type TaskRun, type TeamMemberRun } from '../api/tasks'
import type { Attachment } from '../api/conversation'
import ResearchAttachmentProgress from './ResearchAttachmentProgress.vue'
import ExecutionTimeline from './ExecutionTimeline.vue'
import ArtifactCard from './ArtifactCard.vue'
import TaskEventTrace from './TaskEventTrace.vue'
import CsvApprovalScope from './CsvApprovalScope.vue'
import CodeApprovalScope from './CodeApprovalScope.vue'
import CodeRunPanel from './CodeRunPanel.vue'
import IntegrationConnect from './IntegrationConnect.vue'
import { codeScope } from '../lib/codeTasks'
import { feishuCliApproval, feishuSearchApproval } from '../lib/feishuConnector'
import { executionState, taskCurrentLabel, taskCurrentTask, taskExecutionSteps, taskFailure, taskPhase, taskPhaseLabels,
  taskRetryLabel, taskStatusLabels as labels, taskModelSummary, toolNames } from '../lib/execution'

const props = defineProps<{ runId: string; activeFileId?: string; title?: string }>()
const emit = defineEmits<{ changed: [value: TaskRun]; preview: [file: Attachment] }>()
const toast = useMessage(), run = ref<TaskRun | null>(null)
const error = ref(''), saving = ref(false), note = ref(''), answers = ref<Record<string, string | string[]>>({})
const customAnswers = ref<Record<string, string>>({})
const container = ref<HTMLElement>()
const staleConfirmation = ref<{ digest: string; revision: number } | null>(null)
const memberLabels: Record<TeamMemberRun['status'], string> = {
  queued: '等待执行', running: '正在执行', completed: '已完成', failed: '失败', blocked: '依赖未完成', cancelled: '已取消',
}
interface ReportSources {
  source_id: string
  items: { number: number; title: string; document_version: number; locator: string; excerpt: string }[]
}
const originals = ref<ReportSources | null>(null)
// 展开或收起任务的原始证据，切换任务后丢弃旧请求返回的结果。
async function inspectSources() {
  if (originals.value) { originals.value = null; return }
  const operation = epoch
  try {
    const data = await api<ReportSources>(`/task-runs/${props.runId}/evidence`)
    if (operation === epoch) originals.value = data
  } catch (e) { if (operation === epoch) toast.error((e as Error).message) }
}
let epoch = 0, readSequence = 0, timer: ReturnType<typeof setTimeout> | undefined
// 有运行记录时构造任务时间线，否则显示空列表。
const steps = computed(() => run.value ? taskExecutionSteps(run.value) : [])
// 从运行快照统计已完成的子任务。
const completedTasks = computed(() => run.value?.state.tasks.filter(task => task.status === 'completed').length || 0)
const fileContract = computed(() => run.value?.skill_workflow?.output.kind === 'artifact' || !!run.value?.sandbox || !!run.value?.code)
const delivered = computed(() => fileContract.value && run.value?.status === 'completed')
const displayedArtifacts = computed(() => {
  const state = run.value?.state
  if (!state || run.value?.code && (!delivered.value || run.value.code.unknown)) return []
  return delivered.value ? state.artifacts.filter(file => state.final_file_ids?.includes(file.id)) : state.artifacts
})
// 从当前运行推导阶段，尚未加载时保留空值。
const phase = computed(() => run.value ? taskPhase(run.value) : undefined)
// 查找当前正在执行或等待处理的任务。
const currentTask = computed(() => run.value ? taskCurrentTask(run.value) : undefined)
// 从运行中提取失败信息，供卡片展示。
const failure = computed(() => run.value ? taskFailure(run.value) : undefined)
const rejectionReason = computed(() => {
  const current = run.value
  if (current?.last_error_code !== 'TASK_TOOL_ARGUMENTS') return
  return [...current.events].reverse().find(event => event.type === 'action_rejected'
    && event.code === current.last_error_code)?.message
})
const auth = useAuth()
const redraftFeishu = inject<(run: TaskRun) => Promise<void>>('redraft-feishu')
async function reopenFeishu() {
  if (saving.value || !redraftFeishu || !run.value?.feishu_redraft) return
  const operation = epoch
  saving.value = true
  try { await redraftFeishu(run.value) }
  finally { if (operation === epoch) saving.value = false }
}
// 按规划、协调、写作和评审角色整理模型用量。
const measurements = computed(() => {
  const roles: Record<string, string> = { planning: '规划', coordinator: '协调', writing: '章节写作', review: '独立检查', delegation: '子任务' }
  // 仅显示已识别角色且能生成摘要的计量数据。
  return Object.entries(run.value?.state.runtime?.model_metrics || {}).flatMap(([role, metrics]) => {
    const value = taskModelSummary(metrics)
    return value && roles[role] ? [{ role: roles[role], value }] : []
  })
})
/** 结束后停止轮询，等待中的检查点仍同步其他标签页的决定。 */
const terminal = computed(() => !!run.value && ['completed', 'failed', 'cancelled'].includes(run.value.status))
const codePending = computed(() => {
  const value = run.value, pending = value?.state.pending
  if (value?.status === 'waiting_tool' && (value.code || pending?.name === 'sandbox_code' || pending?.name === 'run_python')) return pending
})
const scope = computed(() => run.value ? codeScope(codePending.value, run.value) : undefined)
function codeCanApprove(decision: TaskResponse['decision']) {
  const pending = codePending.value
  if (!pending?.confirmation_digest || !scope.value || !Array.isArray(pending.allowed_decisions) || !pending.allowed_decisions.includes(decision) ||
    (pending.confirmation_digest === staleConfirmation.value?.digest && run.value?.revision === staleConfirmation.value.revision)) return false
  return pending.name === 'run_python' ? decision === 'allow_once' : decision === 'allow_code_task' || decision === 'allow_code_step'
}
const csvPending = computed(() => run.value?.state.pending?.name === 'csv_statistics' ? run.value.state.pending : undefined)
const cliPending = computed(() => run.value?.status === 'waiting_tool' && run.value.state.pending?.name === 'lark_cli'
  ? run.value.state.pending : undefined)
const cliApproval = computed(() => feishuCliApproval(cliPending.value))
const sendGrant = computed(() => cliPending.value?.send_grant)
const grantItem = ref<Integration>()
const loadingGrant = ref(false)
async function openSendGrant() {
  const grant = sendGrant.value, operation = epoch
  if (!grant || loadingGrant.value || grantItem.value || saving.value) return
  loadingGrant.value = true
  try {
    const items = (await listIntegrations()).items
    if (operation !== epoch || grant.connection_id !== sendGrant.value?.connection_id) return
    const item = items.find(i => i.id === 'feishu' && i.auth_mode === 'cli' &&
      i.connection?.status === 'connected' && i.connection.id === grant.connection_id)
    if (!item || !item.cli_ready || !item.connection?.missing_send_scopes?.length) {
      toast.warning('连接状态已变化或 CLI 未就绪，请重新核对。')
      await load()
      return
    }
    grantItem.value = item
  } catch {
    if (operation === epoch) toast.error('暂时无法核对飞书连接，请稍后重试。')
  } finally {
    if (operation === epoch) loadingGrant.value = false
  }
}
function grantCompleted() {
  grantItem.value = undefined
  staleConfirmation.value = null
  void load()
}
const searchPending = computed(() => {
  const pending = run.value?.state.pending
  return run.value?.status === 'waiting_tool' && pending?.name === 'web_search'
      && pending.authorization?.scope?.kind === 'feishu_search' ? pending : undefined
})
const searchApproval = computed(() => feishuSearchApproval(searchPending.value))
const searchCanApprove = computed(() => !!searchApproval.value &&
  !(searchApproval.value.digest === staleConfirmation.value?.digest && run.value?.revision === staleConfirmation.value.revision))
const cliCanApprove = computed(() => !sendGrant.value && !!cliApproval.value &&
  (!cliPending.value?.allowed_decisions || cliPending.value.allowed_decisions.includes('allow_once')) &&
  !(cliApproval.value.digest === staleConfirmation.value?.digest && run.value?.revision === staleConfirmation.value.revision))
const csvCanApprove = computed(() => !!csvPending.value?.confirmation_digest &&
  !(csvPending.value.confirmation_digest === staleConfirmation.value?.digest && run.value?.revision === staleConfirmation.value.revision) &&
  !!csvPending.value.allowed_decisions?.includes('allow_once'))
const cleanupLabels = { pending: '等待回收沙箱资源', cleaned: '沙箱资源已回收', unknown: '沙箱回收状态待核查' }
const deliveryLabels = { server_only: '仅服务器', pending: '等待设备同步', synced: '已同步到设备',
  conflict: '设备有同名文件，已另存', failed: '设备未同步' }
const waitingReceipt = computed(() => run.value?.sandbox?.delivery_status === 'pending' || run.value?.sandbox?.cleanup_status === 'pending')
const retryableDelivery = computed(() => {
  const value = run.value, sandbox = value?.sandbox
  if (!value || !delivered.value || sandbox?.delivery_status !== 'failed' || !sandbox.can_retry_delivery ||
      !sandbox.delivery_job_id || sandbox.error_code === 'DELIVERY_UNCERTAIN') return
  const action = value.actions.find(item => item.name === 'csv_statistics' && item.status === 'completed' &&
    value.state.final_file_ids?.includes(item.id))
  const file = displayedArtifacts.value.find(item => item.id === action?.id)
  if (file?.sha256 && /^[0-9a-f]{64}$/.test(file.sha256)) return { job: sandbox.delivery_job_id, sha256: file.sha256 }
})
/** 支持逐项回答，也可通过自由补充回应全部问题。 */
// 每道待答问题至少要有选项或非空自定义回答。
const canAnswer = computed(() => !!note.value.trim() || (run.value?.state.pending?.questions || []).every(q => !!answers.value[q.id]?.length || !!customAnswers.value[q.id]?.trim()))
/** 仅检查点版本变化时刷新表单，普通进度轮询不清空正在输入的回答。 */
function accept(value: TaskRun) {
  if (run.value?.id === value.id && (run.value.event_sequence > value.event_sequence || run.value.revision > value.revision)) return
  const attention = value.status.startsWith('waiting_') && run.value?.revision !== value.revision
  if (run.value?.revision !== value.revision || run.value?.id !== value.id) { note.value = ''; answers.value = {}; customAnswers.value = {} }
  const changed = run.value?.event_sequence !== value.event_sequence || run.value?.status !== value.status ||
    run.value?.code?.unknown !== value.code?.unknown || run.value?.code?.approval !== value.code?.approval ||
    run.value?.sandbox?.cleanup_status !== value.sandbox?.cleanup_status || run.value?.sandbox?.delivery_status !== value.sandbox?.delivery_status
  run.value = value; error.value = ''
  if (changed) emit('changed', value)
  if (attention) void nextTick(showInterrupt)
}
/** 新的人工检查点从表单开头展示；普通轮询不滚动，避免打断正在填写的内容。 */
function showInterrupt() {
  const operation = epoch
  // 滚动前核对操作代次，防止旧运行把新卡片滚到错误位置。
  requestAnimationFrame(() => {
    if (operation === epoch) container.value?.querySelector('.task-interrupt')?.scrollIntoView({ block: 'start', behavior: 'auto' })
  })
}
/** 恢复持久运行；组件代次隔离离页响应，不会因刷新重复创建任务。 */
async function load() {
  if (timer) clearTimeout(timer)
  const operation = epoch, id = props.runId, sequence = ++readSequence
  const current = () => operation === epoch && sequence === readSequence
  try { const value = await getTask(id); if (current()) accept(value) }
  catch (e) {
    if (current()) {
      if (e instanceof ApiError && [401, 403, 404].includes(e.status)) { run.value = null; originals.value = null }
      error.value = (e as Error).message
    }
  }
  finally {
    if (current() && (!terminal.value || waitingReceipt.value))
      timer = setTimeout(load, terminal.value ? 10000 : error.value ? 4000 : 1500)
  }
}
/** 提交确认、调整或许可，失败时保留表单供用户修正。 */
async function respond(decision: TaskResponse['decision']) {
  if (!run.value || saving.value) return
  const operation = epoch, id = props.runId, revision = run.value.revision
  const pending = codePending.value || csvPending.value
  const digest = cliApproval.value?.digest ?? searchApproval.value?.digest ?? pending?.confirmation_digest
  if (searchPending.value && decision !== 'deny' && (decision !== 'allow_once' || !searchCanApprove.value)) return
  if (cliPending.value && (decision !== 'deny' && (decision !== 'allow_once' || !cliCanApprove.value))) return
  if (codePending.value || run.value.code) {
    if (run.value.status === 'waiting_input') {
      if (decision !== 'answer' || !canAnswer.value) return
    } else if (decision === 'deny' ? !codePending.value?.allowed_decisions?.includes('deny') : !codeCanApprove(decision)) return
  } else {
    if (decision === 'allow_code_step' || decision === 'allow_code_task') return
    if (csvPending.value && (decision === 'allow_run' || decision === 'allow_once' && !csvCanApprove.value)) return
  }
  saving.value = true
  try {
    const combined = { ...answers.value }
    for (const question of run.value.state.pending?.questions || []) {
      const custom = customAnswers.value[question.id]?.trim()
      if (custom) combined[question.id] = question.multiple ? [...(Array.isArray(combined[question.id]) ? combined[question.id] as string[] : []), custom] : custom
    }
    const value = await respondTask(id, { revision, decision, text: note.value, answers: combined,
      ...(digest ? { confirmation_digest: digest } : {}) })
    if (operation === epoch) { readSequence++; accept(value); if (timer) clearTimeout(timer); timer = setTimeout(load, 300) }
  } catch (e) {
    if (operation === epoch) {
      toast.error((e as Error).message)
      if (e instanceof ApiError && e.status === 409 && (e.code === 'SANDBOX_CONFIRMATION_CHANGED' || run.value?.code || cliPending.value || searchPending.value)) {
        if (digest && e.code !== 'LARK_SEND_SCOPE_MISSING') staleConfirmation.value = { digest, revision }
        await load()
      }
    }
  }
  finally { if (operation === epoch) saving.value = false }
}
/** 多选和单选只更新表单，不会在选择时自动提交。 */
function toggle(question: TaskQuestion, option: string, checked: boolean) {
  if (!question.multiple) { answers.value[question.id] = option; customAnswers.value[question.id] = ''; return }
  const current = answers.value[question.id], values = Array.isArray(current) ? current : []
  // 从多选回答中移除已取消的选项。
  answers.value[question.id] = checked ? [...values, option] : values.filter(value => value !== option)
}
/** 用实际答案决定控件选中状态。 */
function selected(question: TaskQuestion, option: string) {
  const value = answers.value[question.id]
  return Array.isArray(value) ? value.includes(option) : value === option
}
async function retryDeviceDelivery() {
  const target = retryableDelivery.value
  if (!target || saving.value) return
  const operation = epoch, id = props.runId
  saving.value = true
  try {
    const value = await retrySandboxDelivery(id, target.job, target.sha256)
    if (operation === epoch) {
      readSequence++
      accept(value)
      if (timer) clearTimeout(timer)
      if (waitingReceipt.value) timer = setTimeout(load, 1500)
    }
  } catch (e) {
    if (operation === epoch) { toast.error((e as Error).message); await load() }
  } finally { if (operation === epoch) saving.value = false }
}
/** 停止或重试真实后台任务，接口成功后再刷新卡片。 */
async function control(retry: boolean | 'reconcile' = false) {
  if (!run.value || saving.value) return
  if (retry === true && (run.value.code?.unknown || run.value.sandbox_reconcile)) return
  const operation = epoch, id = props.runId
  saving.value = true
  try {
    const value = await (retry === 'reconcile' ? reconcileSandbox(id) : retry ? retryTask(id) : cancelTask(id))
    if (operation === epoch) {
      readSequence++
      accept(value)
      if (timer) clearTimeout(timer)
      if (retry || waitingReceipt.value) timer = setTimeout(load, 300)
    }
  } catch (e) { if (operation === epoch) toast.error((e as Error).message) }
  finally { if (operation === epoch) saving.value = false }
}
/** 切换运行时关闭旧轮询，清理表单后恢复新的检查点。 */
// 切换运行时清除轮询和旧详情，使先前请求无法回写新卡片。
watch(() => props.runId, () => {
  epoch++
  if (timer) clearTimeout(timer)
  run.value = null; originals.value = null; staleConfirmation.value = null; saving.value = false
  grantItem.value = undefined; loadingGrant.value = false
  void load()
}, { immediate: true })
/** 离页仅关闭浏览器轮询，后台运行继续。 */
// 卸载时停止轮询并使在途结果失效。
onUnmounted(() => { epoch++; if (timer) clearTimeout(timer) })
</script>

<template>
  <section ref="container" class="task-run" :aria-label="`${title || '任务执行'}流程`" :aria-busy="saving">
    <p v-if="error" class="task-error" role="alert">{{ error }} <button type="button" @click="load">重新连接</button></p>
    <template v-if="run">
      <header class="task-header"><div><GitBranch :size="17" /><strong>{{ title || '任务执行' }}</strong><span class="task-status" role="status">{{ run.code?.unknown ? '待核查' : labels[run.status] || run.status }}</span></div><small v-if="run.state.tasks.length">已完成 {{ completedTasks }} / {{ run.state.tasks.length }} 项</small></header>
      <p v-if="run.skill_workflow" class="task-muted" aria-label="技能发布版本">{{ run.skill_workflow.name }} · 发布 v{{ run.skill_workflow.release_no }}</p>
      <CodeRunPanel v-if="run.code && !scope?.version" :code="run.code" :run-id="run.id" />
      <p v-for="method in run.auto_skills" :key="method.release_id" class="task-muted">自动加载 {{ method.name }} · 发布 v{{ method.release_no }}</p>
      <p v-if="terminal && run.sandbox?.cleanup_status" class="task-muted" role="status">{{ cleanupLabels[run.sandbox.cleanup_status] }}</p>
      <p v-else-if="run.sandbox_reconcile" class="task-muted">等待核查原沙箱尝试是否已停止和回收。</p>
      <button v-if="run.sandbox_reconcile" type="button" :disabled="saving" @click="control('reconcile')">核查原沙箱尝试</button>
      <p v-if="delivered && run.sandbox?.delivery_status" class="task-muted" role="status">
        服务器已生成 · {{ deliveryLabels[run.sandbox.delivery_status] }}
        <template v-if="run.sandbox.device_name && run.sandbox.delivery_status !== 'server_only'"> · {{ run.sandbox.device_name }}</template>
        <template v-if="run.sandbox.actual_path && ['synced', 'conflict'].includes(run.sandbox.delivery_status)"> · {{ run.sandbox.actual_path }}</template>
        <template v-if="run.sandbox.error_code === 'CONNECTOR_UPGRADE_REQUIRED'"> · 请升级设备连接器</template>
        <template v-if="run.sandbox.error_code === 'DELIVERY_UNCERTAIN'"> · 请在设备核查原作业的写入结果</template>
        <button v-if="retryableDelivery" type="button" :disabled="saving" @click="retryDeviceDelivery">重试设备同步</button>
        <button v-if="run.sandbox.delivery_status === 'failed'" type="button" :disabled="saving" @click="load">刷新设备状态</button>
      </p>
      <p v-if="run.skill_workflow?.denied_tools.includes('web_search')" class="task-muted">已拒绝公开检索。本任务继续使用获准的材料。</p>
      <ResearchAttachmentProgress v-if="run.state.research_coverage" :coverage="run.state.research_coverage" :notes="run.state.runtime?.materials?.notes" />
      <p v-if="run.evidence_progress">知识引文 · 已选择 {{ run.evidence_progress.selected }} 条 · 已读取 {{ run.evidence_progress.read }} 条 · 报告已引用 {{ run.evidence_progress.cited }} 条
        <button type="button" @click="inspectSources">{{ originals ? '收起引文' : '核对原文' }}</button></p>
      <section v-if="originals" aria-label="报告原文引文">
        <article v-for="source in originals.items" :key="source.number"><strong>[{{ source.number }}] {{ source.title }} · v{{ source.document_version }} · {{ source.locator }}</strong><blockquote>{{ source.excerpt }}</blockquote></article>
        <RouterLink :to="'/chat/' + originals.source_id">返回原知识问答</RouterLink>
      </section>
      <div v-if="phase || currentTask" class="task-current" aria-label="任务阶段与当前任务"><span v-if="phase">{{ taskPhaseLabels[phase] }}</span><span v-if="currentTask">{{ terminal ? '结束时任务' : '当前任务' }}：{{ currentTask }}</span></div>
      <ExecutionTimeline :status="executionState(run.status)" :status-text="taskCurrentLabel(run)" :steps="steps" :active-file-id="activeFileId" @preview="emit('preview', $event)">
        <TaskEventTrace :run="run" />
      </ExecutionTimeline>
      <details v-if="run.team_members?.length" class="task-run-details">
        <summary>团队成员任务 · 已完成 {{ run.team_members.filter(member => member.status === 'completed').length }} / {{ run.team_members.length }} 项</summary>
        <ul class="task-events">
          <li v-for="member in run.team_members" :key="member.id">
            <strong>{{ member.member_name }} · {{ member.step_key }}</strong>
            <span>{{ memberLabels[member.status] }} · {{ member.required ? '必需' : '可选' }}<template v-if="member.after.length"> · 依赖 {{ member.after.join('、') }}</template><template v-if="member.attempts"> · 尝试 {{ member.attempts }} 次</template></span>
          </li>
        </ul>
      </details>

      <div v-if="run.state.tasks.length" class="task-plan">
        <div class="task-plan-title"><ListChecks :size="16" /><strong>{{ run.state.plan_approval === 'automatic' && !run.skill_workflow && !run.code ? '专家工作清单' : '任务清单' }}</strong><small>版本 {{ run.state.plan_version }}<template v-if="run.state.plan_approval !== 'automatic'"> · {{ run.state.approved_version === run.state.plan_version ? '已确认' : '待确认' }}</template></small></div>
        <ol><li v-for="item in run.state.tasks" :key="item.id" :class="item.status"><Check v-if="item.status === 'completed'" :size="16" /><LoaderCircle v-else-if="item.status === 'running' && !terminal" class="task-spinner" :size="15" /><Circle v-else :size="15" /><div><strong>{{ item.title }}</strong><small>{{ item.acceptance }}</small></div></li></ol>
      </div>
      <p v-if="run.expert?.revoked && !terminal" class="task-error" role="status">此专家版本已撤回。可以停止当前任务。</p>
      <form v-else-if="run.status === 'waiting_input'" class="task-interrupt" aria-label="补充任务信息" @submit.prevent="respond('answer')">
        <h4>补充任务信息</h4><p>{{ run.state.pending?.summary }}</p>
        <fieldset v-for="question in run.state.pending?.questions" :key="question.id"><legend>{{ question.text }}<small v-if="question.multiple">（可多选）</small></legend>
          <label v-for="option in question.options" :key="option" class="task-option"><input :type="question.multiple ? 'checkbox' : 'radio'" :name="`${run.id}-${question.id}`" :checked="selected(question, option)" :disabled="saving" @change="toggle(question, option, ($event.target as HTMLInputElement).checked)" /><span>{{ option }}</span></label>
          <details class="task-custom-answer" :open="!question.options.length"><summary>{{ question.options.length ? '自行填写' : '你的回答' }}</summary><label class="task-free-answer"><span class="sr-only">{{ question.text }}，自由回答</span><input type="text" :value="customAnswers[question.id] || ''" :disabled="saving" maxlength="2000" @input="customAnswers[question.id] = ($event.target as HTMLInputElement).value; !question.multiple && (answers[question.id] = '')" /></label></details>
        </fieldset>
        <label v-if="!run.code" class="task-note">补充说明<textarea v-model="note" rows="2" maxlength="12000" :disabled="saving" placeholder="也可以直接补充任务背景、范围或要求…" /></label>
        <p v-else class="task-muted">补充要求会发送给模型，请勿输入敏感原文。提交后需要重新确认授权范围。</p>
        <button class="task-primary" type="submit" :disabled="saving || !canAnswer">提交补充并继续</button>
      </form>
      <form v-else-if="run.status === 'waiting_plan'" class="task-interrupt" aria-label="确认任务计划" @submit.prevent="respond('approve')">
        <h4>确认后开始执行</h4><p>{{ run.state.pending?.summary }}</p><p class="task-muted">按需调用工具、技能或子专家；常规个人产物自动生成，联网等操作按本次权限与组织策略确认。</p>
        <label class="task-note">调整意见<textarea v-model="note" rows="2" maxlength="12000" :disabled="saving" placeholder="需要修改范围、顺序或交付要求时，在这里说明…" /></label>
        <div class="task-decisions"><button class="task-primary" type="submit" :disabled="saving || !!note.trim()">确认计划并执行</button><button type="button" :disabled="saving || !note.trim()" @click="respond('revise')">调整计划</button></div>
      </form>
      <div v-else-if="run.status === 'waiting_tool' && (run.code || codePending)" class="task-interrupt" role="group" aria-label="沙箱编程授权">
        <h4>{{ codePending?.name === 'run_python' ? '允许执行本版脚本？' : '允许智能体在沙箱中编程？' }}</h4>
        <p>{{ codePending?.summary }}</p>
        <CodeApprovalScope v-if="scope" :scope="scope" />
        <CodeRunPanel v-if="run.code && scope?.version" :key="scope.version" :code="run.code" :run-id="run.id" :pending-version="scope.version" />
        <p v-if="!codeCanApprove('allow_code_task') && !codeCanApprove('allow_code_step') && !codeCanApprove('allow_once')" class="task-muted">
          授权信息不完整或已变更。请刷新并核对当前范围。 <button type="button" :disabled="saving" @click="load">刷新确认卡</button>
        </p>
        <p v-else-if="codePending?.name === 'sandbox_code'" class="task-muted">自动编程允许智能体在本次范围内编写、执行和修正脚本。选择逐次确认后，每次执行前都需要你批准。</p>
        <div class="task-decisions">
          <button v-if="codeCanApprove('allow_code_task')" class="task-primary" type="button" :disabled="saving" @click="respond('allow_code_task')">允许本任务内自动编程</button>
          <button v-if="codeCanApprove('allow_code_step')" type="button" :disabled="saving" @click="respond('allow_code_step')">逐次确认</button>
          <button v-if="codeCanApprove('allow_once')" class="task-primary" type="button" :disabled="saving" @click="respond('allow_once')">仅允许这一版</button>
          <button v-if="codePending?.allowed_decisions?.includes('deny')" type="button" :disabled="saving" @click="respond('deny')">拒绝</button>
        </div>
      </div>
      <div v-else-if="searchPending" class="task-interrupt cli-permission" role="group" aria-label="飞书任务公开检索确认">
        <h4>允许这次公开检索？</h4>
        <template v-if="searchApproval">
          <p>{{ searchApproval.source }} · 最多 {{ searchApproval.limit }} 条</p>
          <p v-if="searchApproval.period">{{ searchApproval.period }}（北京时间）</p>
          <strong>发往外部检索服务的关键词</strong>
          <pre>{{ searchApproval.query }}</pre>
          <p>请确认关键词中没有私人信息。此次仅授权搜索，飞书消息会在发送前单独确认。</p>
        </template>
        <p v-if="!searchCanApprove" class="task-muted">检索参数已变化或不完整。<button type="button" :disabled="saving" @click="load">刷新确认卡</button></p>
        <div class="task-decisions">
          <button type="button" class="task-primary" :disabled="saving || !searchCanApprove" @click="respond('allow_once')">仅允许这次</button>
          <button type="button" :disabled="saving" @click="respond('deny')">拒绝</button>
        </div>
      </div>
      <div v-else-if="cliPending" class="task-interrupt cli-permission" role="group" aria-label="飞书操作确认">
        <h4>{{ sendGrant ? '飞书消息尚未发送' : '允许执行这次飞书操作？' }}</h4>
        <template v-if="sendGrant">
          <div class="cli-warning" role="alert">
            <strong>需要补充飞书发送权限</strong>
            <p>当前账号已连接，缺少 {{ sendGrant.scopes.join('、') }}。已保留正文，授权后仍需你核对并确认发送。</p>
            <button type="button" class="task-primary" :disabled="saving || loadingGrant" @click="openSendGrant">补充发送权限</button>
          </div>
          <IntegrationConnect v-if="grantItem" :item="grantItem" :send-grant="sendGrant"
            @close="grantItem = undefined" @connected="grantCompleted" />
        </template>
        <p>{{ cliPending.summary }}</p>
        <template v-if="cliApproval">
          <p>飞书账号　<strong>{{ cliApproval.account }}</strong><br />技能　{{ cliApproval.skill }}</p>
          <p v-if="sendGrant" class="task-muted">如果需要审批，请先联系飞书管理员开通上述用户权限，无需解绑。</p>
          <p v-else-if="cliApproval.effect === 'write'" class="cli-warning">
            <strong v-if="cliApproval.highRisk">高风险操作。确认后将附加 --yes，飞书 CLI 不再二次询问。</strong>
            本次写入可能对外发送信息或更改飞书内容。请本人核对账号、命令、操作对象、数据及影响。
          </p>
          <p v-else-if="cliApproval.local">本次仅查询本地命令说明，结果将交给当前模型处理。请核对命令及参数。</p>
          <p v-else>本次读取的飞书数据将交给当前模型处理。请核对账号、命令及访问范围。</p>
          <template v-if="cliApproval.message">
            <p><strong>收件人</strong>　{{ cliApproval.message.recipient }}</p>
            <strong>即将发送的正文</strong>
            <pre class="feishu-body">{{ cliApproval.message.body }}</pre>
          </template>
          <details v-if="cliApproval.message"><summary>查看命令与参数</summary><pre>{{ cliApproval.display }}</pre></details>
          <template v-else><strong>命令与参数</strong><pre>{{ cliApproval.display }}</pre></template>
        </template>
        <p v-if="!sendGrant && !cliCanApprove" class="task-muted">当前确认信息不完整或已变化，暂不能允许。<button type="button" :disabled="saving" @click="load">刷新确认卡</button></p>
        <div class="task-decisions">
          <button v-if="!sendGrant" type="button" class="task-primary" :disabled="saving || !cliCanApprove" @click="respond('allow_once')">仅允许这次</button>
          <button v-else type="button" :disabled="saving" @click="load">刷新权限状态</button>
          <button type="button" :disabled="saving" @click="respond('deny')">拒绝</button>
        </div>
      </div>
      <div v-else-if="run.status === 'waiting_tool'" class="task-interrupt" role="group" aria-label="工具调用许可">
        <h4>允许{{ csvPending ? 'CSV 统计' : toolNames[run.state.pending?.name || ''] || run.state.pending?.name }}？</h4><p>{{ run.state.pending?.summary }}</p>
        <template v-if="csvPending">
          <CsvApprovalScope :args="csvPending.arguments || {}" />
          <p v-if="!csvCanApprove" class="task-muted">请刷新并核对当前授权范围。 <button type="button" :disabled="saving" @click="load">刷新确认卡</button></p>
        </template>
        <template v-else>
          <p v-if="run.state.pending?.authorization?.restricted" class="task-muted">已使用私有资料，请核对以下检索参数。本次许可仅覆盖当前动作与参数。</p>
          <details class="task-tool-parameters" :open="!!run.state.pending?.authorization?.restricted"><summary>查看本次操作参数</summary><pre>{{ JSON.stringify(run.state.pending?.arguments, null, 2) }}</pre></details>
        </template>
        <div class="task-decisions"><button v-if="!run.state.pending?.allowed_decisions || run.state.pending.allowed_decisions.includes('allow_once')" class="task-primary" type="button" :disabled="saving || (!!csvPending && !csvCanApprove)" @click="respond('allow_once')">仅允许这次</button>
          <button v-if="!csvPending && !run.state.pending?.authorization?.restricted && (!run.state.pending?.allowed_decisions || run.state.pending.allowed_decisions.includes('allow_run'))" type="button" :disabled="saving" @click="respond('allow_run')">{{ run.state.pending?.authorization?.scope?.source ? `本任务允许此来源（${run.state.pending.authorization.scope.source}）` : '本任务允许此工具' }}</button>
          <button v-if="!run.state.pending?.allowed_decisions || run.state.pending.allowed_decisions.includes('deny')" type="button" :disabled="saving" @click="respond('deny')">拒绝</button></div>
      </div>
      <div v-if="displayedArtifacts.length" class="task-artifacts" :aria-label="delivered ? '正式交付' : '任务产物'"><ArtifactCard v-for="file in displayedArtifacts" :key="file.id" :file="file" :active="activeFileId === file.id" :label="delivered ? '正式交付' : fileContract ? '草稿产物' : '任务产物'" @preview="emit('preview', $event)" /></div>
      <div v-if="failure" class="task-error task-failure" role="alert">
        <p v-if="run.feishu_redraft?.model_changed && run.last_error_code === 'MODEL_AUTH_FAILED'">上次生成计划时，旧模型配置未通过认证。</p>
        <p v-else>{{ failure.message }}</p>
        <p v-if="rejectionReason && rejectionReason !== failure.message">{{ rejectionReason }}</p>
        <template v-if="run.feishu_redraft">
          <p>尚未执行飞书操作。{{ run.feishu_redraft.model_changed
            ? '模型配置已更新，可恢复原问题和飞书技能，核对后再提交。'
            : '可选择其他获批模型重新起草，或在原模型恢复后重试。' }}</p>
          <div class="feishu-recovery">
            <button v-if="redraftFeishu" class="task-primary" type="button" :disabled="saving" @click="reopenFeishu">
              <RotateCcw :size="14" />{{ run.feishu_redraft.model_changed ? '用新配置重新起草' : '换模型重新起草' }}
            </button>
            <RouterLink v-if="auth.can('models:manage')" to="/models">检查模型配置</RouterLink>
          </div>
        </template>
        <p v-if="failure.code" class="task-error-code">错误代码：<code>{{ failure.code }}</code></p>
        <p v-if="failure.diagnostic">{{ failure.diagnostic }}</p>
        <p v-if="failure.context" class="task-context">{{ failure.context }}</p>
      </div>
      <p v-if="run.status === 'cancelled'" class="task-muted">{{ run.code?.unknown ? '已申请停止，等待核查沙箱进程。' : '已停止，清单及已完成记录保留。' }}</p>
      <details class="task-run-details"><summary>运行详情</summary><p v-if="run.expert" class="task-muted">{{ run.expert.display_name }} · v{{ run.expert.release_no }}</p><p class="task-muted">{{ permissionLabel(run.permission_snapshot) }} · 已决策 {{ run.rounds }} 次<template v-if="run.round_limit"> · 上限 {{ run.round_limit }} 次</template></p>
      <p v-if="run.state.runtime?.research?.calls" class="task-muted" aria-label="检索预算">
        检索 {{ run.state.runtime.research.calls }} / {{ run.state.runtime.research.limit }} 轮 · 已有 {{ run.state.runtime.research.unique_sources }} 个不同来源
        <template v-if="run.state.runtime.research.closed"> · 已结束检索，使用已有资料整理成稿或说明缺口</template>
      </p>
      <p v-if="run.state.runtime?.budget" class="task-muted" aria-label="任务资源进度">
        读取 {{ run.state.runtime.budget.counts.reading || 0 }} 次 · 整理与写作 {{ run.state.runtime.budget.counts.writing || 0 }} 次 · 检查 {{ run.state.runtime.budget.counts.review || 0 }} 次
        <template v-if="run.state.closing && !terminal"> · 正在整理已有材料并检查交付；资料缺口将明确说明</template>
      </p>
      <p v-if="run.state.runtime?.materials?.files && !run.state.research_coverage" class="task-muted" aria-label="材料处理进度">
        已读取 {{ run.state.runtime.materials.files }} 份材料，覆盖 {{ run.state.runtime.materials.covered_characters }} / {{ run.state.runtime.materials.total_characters }} 字符 · 笔记 {{ run.state.runtime.materials.notes }} 条；读取覆盖不等于结论已核实
      </p>
      <details v-if="measurements.length" class="task-muted"><summary>模型用量与耗时（各阶段最近一次调用）</summary><p v-for="item in measurements" :key="item.role">{{ item.role }}：{{ item.value }}</p></details>
      </details>
      <footer class="task-footer"><span>{{ run.model_name }}<template v-if="run.state.reviewed"> · 已通过独立反思检查</template><template v-else-if="run.state.closing && !terminal"> · 正在收尾</template></span><button v-if="run.status === 'failed' && run.can_retry && !run.code?.unknown && !run.sandbox_reconcile" type="button" :disabled="saving" @click="control(true)"><RotateCcw :size="13" />{{ taskRetryLabel(run) }}</button><button v-else-if="!terminal" type="button" :disabled="saving" @click="control()"><Square :size="12" />停止任务</button></footer>
    </template>
    <p v-else-if="!error" class="task-muted" role="status">正在恢复任务进度…</p>
  </section>
</template>

<style scoped>
.feishu-recovery{display:flex;align-items:center;flex-wrap:wrap;gap:8px 16px;margin:12px 0;font-size:13px}
.feishu-recovery button{display:inline-flex;align-items:center;gap:6px}
.feishu-recovery a{color:var(--accent);text-underline-offset:3px}
.task-run button.task-primary:hover:not(:disabled){background:var(--accent-hover);color:var(--on-accent)}
.cli-permission{overflow-wrap:anywhere}
.cli-permission pre.feishu-body{font:inherit;font-size:14px;line-height:1.7;max-height:340px;overflow:auto}
.cli-warning{padding:10px;border-radius:8px;color:var(--warning);background:var(--warning-soft)}
.cli-permission pre{margin:8px 0 12px;padding:12px;border:1px solid var(--border-soft);border-radius:8px;background:var(--surface);white-space:pre-wrap;overflow-wrap:anywhere}
.task-run{margin:4px 0 22px;padding-left:18px;border-left:2px solid var(--accent);color:var(--text-primary);background:var(--surface);min-width:0}.task-header,.task-header>div,.task-plan-title,.task-current,.task-footer,.task-footer button,.task-artifacts button{display:flex;align-items:center;gap:8px}.task-header{justify-content:space-between;gap:12px;flex-wrap:wrap}.task-header strong{font-size:15px}.task-header small,.task-plan-title small,.task-muted,.task-footer{color:var(--text-muted);font-size:12px}.task-status{font-size:12px;color:var(--accent)}.task-current{font-size:13px;line-height:1.7;color:var(--text-secondary);margin:16px 0}.task-plan{margin:18px 0}.task-plan-title{flex-wrap:wrap;font-size:13px}.task-plan ol{padding:0;margin:14px 0;list-style:none}.task-plan li{display:flex;align-items:flex-start;gap:10px;padding:10px 0;border-bottom:1px solid var(--border-soft)}.task-plan li>svg{margin-top:3px;flex-shrink:0;color:var(--text-muted)}.task-plan li.running>svg,.task-plan li.completed>svg{color:var(--accent)}.task-plan li strong{font-size:13px;font-weight:500}.task-plan li small{display:block;margin-top:4px;line-height:1.6;color:var(--text-muted)}
.task-interrupt{background:var(--surface-sunken);border:1px solid var(--border);border-radius:12px;padding:18px;margin:18px 0}.task-interrupt h4{margin:0 0 10px;font-size:15px}.task-interrupt p{font-size:13px;line-height:1.75}.task-interrupt fieldset{border:0;padding:0;margin:18px 0;min-width:0}.task-interrupt legend{font-size:13px;font-weight:600;line-height:1.7;margin-bottom:8px}.task-option{display:inline-flex;align-items:flex-start;gap:8px;padding:8px 16px 8px 0;font-size:13px;line-height:1.6}.task-option input{margin-top:3px;accent-color:var(--accent)}.task-free-answer,.task-note{display:flex;flex-direction:column;gap:7px;margin:12px 0;font-size:12px;color:var(--text-secondary)}.task-free-answer input,.task-note textarea{box-sizing:border-box;max-width:100%;width:100%;border:1px solid var(--border);border-radius:7px;padding:9px 10px;background:var(--surface);color:var(--text-primary);font:inherit;font-size:13px;line-height:1.6}.task-note textarea{resize:vertical;min-height:68px}.task-run button{font:inherit;font-size:12px;color:var(--text-secondary);background:var(--surface);border:1px solid var(--border);border-radius:7px;padding:8px 12px;cursor:pointer}.task-run button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}.task-run button:disabled{opacity:.5;cursor:not-allowed}.task-run button.task-primary{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}.task-run button:focus-visible,.task-run input:focus-visible,.task-run textarea:focus-visible,.task-run summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px}.task-decisions{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.task-trace{margin:16px 0;font-size:12px}.task-trace>summary{cursor:pointer;color:var(--text-secondary);padding:8px 0}.task-trace>summary>span{margin-left:8px;color:var(--text-muted)}.task-events{list-style:none;padding:0}.task-events li{display:flex;gap:12px;padding:5px 0;line-height:1.7}.task-events small{min-width:18px;color:var(--text-muted)}.task-action{border-top:1px solid var(--border-soft);padding:10px 0}.task-action>summary{cursor:pointer;line-height:1.7}.task-action>summary small{color:var(--text-muted);margin-left:12px}.task-run pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;font-size:12px;line-height:1.7;padding:12px;border-radius:6px;background:var(--surface);border:1px solid var(--border-soft)}.task-artifacts{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}.task-artifacts button{max-width:100%;overflow-wrap:anywhere;text-align:left}.task-footer{justify-content:space-between;flex-wrap:wrap;gap:10px;margin-top:14px}.task-error{font-size:13px;color:var(--text-secondary);line-height:1.7}.task-spinner{animation:task-turn 1.2s linear infinite;flex-shrink:0}@keyframes task-turn{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.task-spinner{animation:none}}@media(max-width:520px){.task-run{padding-left:10px}.task-interrupt{padding:13px}.task-header{gap:6px}.task-plan-title small{width:100%;margin-left:24px}}
.task-custom-answer{font-size:12px;color:var(--text-muted);margin-top:6px}.task-custom-answer summary{cursor:pointer}.task-interrupt{scroll-margin-top:12px}
.task-current{flex-wrap:wrap;align-items:baseline;gap:4px 12px;margin:10px 0;overflow-wrap:anywhere}.task-current>span{min-width:0;max-width:100%}.task-failure{border:1px solid var(--border-soft);border-radius:8px;background:var(--surface-sunken);padding:10px 12px;overflow-wrap:anywhere}.task-failure p{margin:4px 0}.task-error-code,.task-context{font-size:12px;color:var(--text-muted)}.task-error-code code{font:inherit}
.task-artifact{display:flex;max-width:100%;border:1px solid var(--border);border-radius:7px;overflow:hidden}.task-artifact>button{border:0;border-radius:0;min-width:0}.task-artifact>button:first-child{flex:1}.task-artifact>button span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.task-artifact>.task-artifact-download{border-left:1px solid var(--border-soft);padding-inline:9px}
.task-run-details{margin:16px 0;border-top:1px solid var(--border-soft);padding-top:12px}.task-run-details>summary,.task-tool-parameters>summary{cursor:pointer;color:var(--text-secondary);font-size:13px;line-height:1.8}.task-run-details p{margin:10px 0}@media(pointer:coarse){.task-run button,.task-run summary{min-height:44px}}
</style>
