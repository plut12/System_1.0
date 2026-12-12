<!-- 展示规划任务的阶段、进度、证据及产物，处理待确认事项、取消和恢复操作。 -->
<script setup lang="ts">
import { api, ApiError } from '../api/client'
import { permissionLabel } from '../api/executionPermissions'
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { Check, Circle, ListChecks, LoaderCircle, RotateCcw, Square, GitBranch } from 'lucide-vue-next'
import { useMessage } from 'naive-ui'
import { cancelTask, getTask, reconcileSandbox, respondTask, retryTask, type TaskQuestion, type TaskResponse, type TaskRun, type TeamMemberRun } from '../api/tasks'
import type { Attachment } from '../api/conversation'
import ExecutionTimeline from './ExecutionTimeline.vue'
import ArtifactCard from './ArtifactCard.vue'
import TaskEventTrace from './TaskEventTrace.vue'
import { executionState, taskCurrentLabel, taskCurrentTask, taskExecutionSteps, taskFailure, taskPhase, taskPhaseLabels,
  taskRetryLabel, taskStatusLabels as labels, taskModelSummary, toolNames } from '../lib/execution'

const props = defineProps<{ runId: string; activeFileId?: string; title?: string }>()
const emit = defineEmits<{ changed: [value: TaskRun]; preview: [file: Attachment] }>()
const toast = useMessage(), run = ref<TaskRun | null>(null)
const error = ref(''), saving = ref(false), note = ref(''), answers = ref<Record<string, string | string[]>>({})
const customAnswers = ref<Record<string, string>>({})
const container = ref<HTMLElement>()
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
let epoch = 0, timer: ReturnType<typeof setTimeout> | undefined
// 有运行记录时构造任务时间线，否则显示空列表。
const steps = computed(() => run.value ? taskExecutionSteps(run.value) : [])
// 从运行快照统计已完成的子任务。
const completedTasks = computed(() => run.value?.state.tasks.filter(task => task.status === 'completed').length || 0)
const fileContract = computed(() => run.value?.skill_workflow?.output.kind === 'artifact' || !!run.value?.sandbox)
const delivered = computed(() => fileContract.value && run.value?.status === 'completed')
const displayedArtifacts = computed(() => {
  const state = run.value?.state
  if (!state) return []
  return delivered.value ? state.artifacts.filter(file => state.final_file_ids?.includes(file.id)) : state.artifacts
})
// 从当前运行推导阶段，尚未加载时保留空值。
const phase = computed(() => run.value ? taskPhase(run.value) : undefined)
// 查找当前正在执行或等待处理的任务。
const currentTask = computed(() => run.value ? taskCurrentTask(run.value) : undefined)
// 从运行中提取失败信息，供卡片展示。
const failure = computed(() => run.value ? taskFailure(run.value) : undefined)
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
/** 支持逐项回答，也可通过自由补充回应全部问题。 */
// 每道待答问题至少要有选项或非空自定义回答。
const canAnswer = computed(() => !!note.value.trim() || (run.value?.state.pending?.questions || []).every(q => !!answers.value[q.id]?.length || !!customAnswers.value[q.id]?.trim()))
/** 仅检查点版本变化时刷新表单，普通进度轮询不清空正在输入的回答。 */
function accept(value: TaskRun) {
  if (run.value?.id === value.id && (run.value.event_sequence > value.event_sequence || run.value.revision > value.revision)) return
  const attention = value.status.startsWith('waiting_') && run.value?.revision !== value.revision
  if (run.value?.revision !== value.revision || run.value?.id !== value.id) { note.value = ''; answers.value = {}; customAnswers.value = {} }
  const changed = run.value?.event_sequence !== value.event_sequence || run.value?.status !== value.status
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
  const operation = epoch, id = props.runId
  try { const value = await getTask(id); if (operation === epoch) accept(value) }
  catch (e) {
    if (operation === epoch) {
      if (e instanceof ApiError && [401, 403, 404].includes(e.status)) { run.value = null; originals.value = null }
      error.value = (e as Error).message
    }
  }
  finally { if (operation === epoch && !terminal.value) timer = setTimeout(load, error.value ? 4000 : 1500) }
}
/** 提交确认、调整或许可，失败时保留表单供用户修正。 */
async function respond(decision: TaskResponse['decision']) {
  if (!run.value || saving.value) return
  const operation = epoch, id = props.runId, revision = run.value.revision
  saving.value = true
  try {
    const combined = { ...answers.value }
    for (const question of run.value.state.pending?.questions || []) {
      const custom = customAnswers.value[question.id]?.trim()
      if (custom) combined[question.id] = question.multiple ? [...(Array.isArray(combined[question.id]) ? combined[question.id] as string[] : []), custom] : custom
    }
    const value = await respondTask(id, { revision, decision, text: note.value, answers: combined })
    if (operation === epoch) { accept(value); if (timer) clearTimeout(timer); timer = setTimeout(load, 300) }
  } catch (e) { if (operation === epoch) toast.error((e as Error).message) }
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
/** 停止或重试真实后台任务，接口成功后再刷新卡片。 */
async function control(retry: boolean | 'reconcile' = false) {
  if (!run.value || saving.value) return
  const operation = epoch, id = props.runId
  saving.value = true
  try {
    const value = await (retry === 'reconcile' ? reconcileSandbox(id) : retry ? retryTask(id) : cancelTask(id))
    if (operation === epoch) { accept(value); if (timer) clearTimeout(timer); if (retry) timer = setTimeout(load, 300) }
  } catch (e) { if (operation === epoch) toast.error((e as Error).message) }
  finally { if (operation === epoch) saving.value = false }
}
/** 切换运行时关闭旧轮询，清理表单后恢复新的检查点。 */
// 切换运行时清除轮询和旧详情，使先前请求无法回写新卡片。
watch(() => props.runId, () => { epoch++; if (timer) clearTimeout(timer); run.value = null; originals.value = null; saving.value = false; void load() }, { immediate: true })
/** 离页仅关闭浏览器轮询，后台运行继续。 */
// 卸载时停止轮询并使在途结果失效。
onUnmounted(() => { epoch++; if (timer) clearTimeout(timer) })
</script>

<template>
  <section ref="container" class="task-run" :aria-label="`${title || '任务执行'}流程`" :aria-busy="saving">
    <p v-if="error" class="task-error" role="alert">{{ error }} <button type="button" @click="load">重新连接</button></p>
    <template v-if="run">
      <header class="task-header"><div><GitBranch :size="17" /><strong>{{ title || '任务执行' }}</strong><span class="task-status" role="status">{{ labels[run.status] || run.status }}</span></div><small v-if="run.state.tasks.length">已完成 {{ completedTasks }} / {{ run.state.tasks.length }} 项</small></header>
      <p v-if="run.skill_workflow" class="task-muted" aria-label="技能发布版本">{{ run.skill_workflow.name }} · 发布 v{{ run.skill_workflow.release_no }}</p>
      <p v-for="method in run.auto_skills" :key="method.release_id" class="task-muted">自动加载 {{ method.name }} · 发布 v{{ method.release_no }}</p>
      <p v-if="run.sandbox_reconcile" class="task-muted">等待核查原沙箱尝试是否已停止和回收。</p>
      <button v-if="run.sandbox_reconcile" type="button" :disabled="saving" @click="control('reconcile')">核查原沙箱尝试</button>
      <p v-if="run.skill_workflow?.denied_tools.includes('web_search')" class="task-muted">已拒绝公开检索。本任务继续使用获准的材料。</p>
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
        <div class="task-plan-title"><ListChecks :size="16" /><strong>{{ run.state.plan_approval === 'automatic' && !run.skill_workflow ? '专家工作清单' : '任务清单' }}</strong><small>版本 {{ run.state.plan_version }}<template v-if="run.state.plan_approval !== 'automatic'"> · {{ run.state.approved_version === run.state.plan_version ? '已确认' : '待确认' }}</template></small></div>
        <ol><li v-for="item in run.state.tasks" :key="item.id" :class="item.status"><Check v-if="item.status === 'completed'" :size="16" /><LoaderCircle v-else-if="item.status === 'running' && !terminal" class="task-spinner" :size="15" /><Circle v-else :size="15" /><div><strong>{{ item.title }}</strong><small>{{ item.acceptance }}</small></div></li></ol>
      </div>
      <p v-if="run.expert?.revoked && !terminal" class="task-error" role="status">此专家版本已撤回。可以停止当前任务。</p>
      <form v-else-if="run.status === 'waiting_input'" class="task-interrupt" aria-label="补充任务信息" @submit.prevent="respond('answer')">
        <h4>补充任务信息</h4><p>{{ run.state.pending?.summary }}</p>
        <fieldset v-for="question in run.state.pending?.questions" :key="question.id"><legend>{{ question.text }}<small v-if="question.multiple">（可多选）</small></legend>
          <label v-for="option in question.options" :key="option" class="task-option"><input :type="question.multiple ? 'checkbox' : 'radio'" :name="`${run.id}-${question.id}`" :checked="selected(question, option)" :disabled="saving" @change="toggle(question, option, ($event.target as HTMLInputElement).checked)" /><span>{{ option }}</span></label>
          <details class="task-custom-answer" :open="!question.options.length"><summary>{{ question.options.length ? '自行填写' : '你的回答' }}</summary><label class="task-free-answer"><span class="sr-only">{{ question.text }}，自由回答</span><input type="text" :value="customAnswers[question.id] || ''" :disabled="saving" maxlength="2000" @input="customAnswers[question.id] = ($event.target as HTMLInputElement).value; !question.multiple && (answers[question.id] = '')" /></label></details>
        </fieldset>
        <label class="task-note">补充说明<textarea v-model="note" rows="2" maxlength="12000" :disabled="saving" placeholder="也可以直接补充任务背景、范围或要求…" /></label>
        <button class="task-primary" type="submit" :disabled="saving || !canAnswer">提交补充并继续</button>
      </form>
      <form v-else-if="run.status === 'waiting_plan'" class="task-interrupt" aria-label="确认任务计划" @submit.prevent="respond('approve')">
        <h4>确认后开始执行</h4><p>{{ run.state.pending?.summary }}</p><p class="task-muted">按需调用工具、技能或子专家；常规个人产物自动生成，联网等操作按本次权限与组织策略确认。</p>
        <label class="task-note">调整意见<textarea v-model="note" rows="2" maxlength="12000" :disabled="saving" placeholder="需要修改范围、顺序或交付要求时，在这里说明…" /></label>
        <div class="task-decisions"><button class="task-primary" type="submit" :disabled="saving || !!note.trim()">确认计划并执行</button><button type="button" :disabled="saving || !note.trim()" @click="respond('revise')">调整计划</button></div>
      </form>
      <div v-else-if="run.status === 'waiting_tool'" class="task-interrupt" role="group" aria-label="工具调用许可">
        <h4>允许{{ toolNames[run.state.pending?.name || ''] || run.state.pending?.name }}？</h4><p>{{ run.state.pending?.summary }}</p><p v-if="run.state.pending?.authorization?.restricted" class="task-muted">已使用私有资料，请核对以下检索参数。本次许可仅覆盖当前动作与参数。</p><details class="task-tool-parameters" :open="!!run.state.pending?.authorization?.restricted"><summary>查看本次操作参数</summary><pre>{{ JSON.stringify(run.state.pending?.arguments, null, 2) }}</pre></details>
        <p v-if="run.state.pending?.name === 'csv_statistics'" class="task-muted">{{ run.state.pending?.arguments?.name }} → 统计摘要.csv · 无网络 · 最长 30 秒</p>
        <div class="task-decisions"><button class="task-primary" type="button" :disabled="saving" @click="respond('allow_once')">仅允许这次</button><button v-if="!run.state.pending?.authorization?.restricted && (!run.state.pending?.allowed_decisions || run.state.pending.allowed_decisions.includes('allow_run'))" type="button" :disabled="saving" @click="respond('allow_run')">{{ run.state.pending?.authorization?.scope?.source ? `本任务允许此来源（${run.state.pending.authorization.scope.source}）` : '本任务允许此工具' }}</button><button type="button" :disabled="saving" @click="respond('deny')">拒绝</button></div>
      </div>
      <div v-if="displayedArtifacts.length" class="task-artifacts" :aria-label="delivered ? '正式交付' : '任务产物'"><ArtifactCard v-for="file in displayedArtifacts" :key="file.id" :file="file" :active="activeFileId === file.id" :label="delivered ? '正式交付' : fileContract ? '草稿产物' : '任务产物'" @preview="emit('preview', $event)" /></div>
      <div v-if="failure" class="task-error task-failure" role="alert"><p>{{ failure.message }}</p><p v-if="failure.code" class="task-error-code">错误代码：<code>{{ failure.code }}</code></p><p v-if="failure.diagnostic">{{ failure.diagnostic }}</p><p v-if="failure.context" class="task-context">{{ failure.context }}</p></div>
      <p v-if="run.status === 'cancelled'" class="task-muted">已停止，清单及已完成记录保留。</p>
      <details class="task-run-details"><summary>运行详情</summary><p v-if="run.expert" class="task-muted">{{ run.expert.display_name }} · v{{ run.expert.release_no }}</p><p class="task-muted">{{ permissionLabel(run.permission_snapshot) }} · 已决策 {{ run.rounds }} 次<template v-if="run.round_limit"> · 上限 {{ run.round_limit }} 次</template></p>
      <p v-if="run.state.runtime?.research?.calls" class="task-muted" aria-label="检索预算">
        检索 {{ run.state.runtime.research.calls }} / {{ run.state.runtime.research.limit }} 轮 · 已有 {{ run.state.runtime.research.unique_sources }} 个不同来源
        <template v-if="run.state.runtime.research.closed"> · 已结束检索，使用已有资料整理成稿或说明缺口</template>
      </p>
      <p v-if="run.state.runtime?.budget" class="task-muted" aria-label="任务资源进度">
        读取 {{ run.state.runtime.budget.counts.reading || 0 }} 次 · 整理与写作 {{ run.state.runtime.budget.counts.writing || 0 }} 次 · 检查 {{ run.state.runtime.budget.counts.review || 0 }} 次
        <template v-if="run.state.closing && !terminal"> · 正在整理已有材料并检查交付；资料缺口将明确说明</template>
      </p>
      <p v-if="run.state.runtime?.materials?.files" class="task-muted" aria-label="材料处理进度">
        已读取 {{ run.state.runtime.materials.files }} 份材料，覆盖 {{ run.state.runtime.materials.covered_characters }} / {{ run.state.runtime.materials.total_characters }} 字符 · 笔记 {{ run.state.runtime.materials.notes }} 条；读取覆盖不等于结论已核实
      </p>
      <details v-if="measurements.length" class="task-muted"><summary>模型用量与耗时（各阶段最近一次调用）</summary><p v-for="item in measurements" :key="item.role">{{ item.role }}：{{ item.value }}</p></details>
      </details>
      <footer class="task-footer"><span>{{ run.model_name }}<template v-if="run.state.reviewed"> · 已通过独立反思检查</template><template v-else-if="run.state.closing && !terminal"> · 正在收尾</template></span><button v-if="run.status === 'failed' && run.can_retry" type="button" :disabled="saving" @click="control(true)"><RotateCcw :size="13" />{{ taskRetryLabel(run) }}</button><button v-else-if="!terminal" type="button" :disabled="saving" @click="control()"><Square :size="12" />停止任务</button></footer>
    </template>
    <p v-else-if="!error" class="task-muted" role="status">正在恢复任务进度…</p>
  </section>
</template>

<style scoped>
.task-run{margin:4px 0 22px;padding-left:18px;border-left:2px solid var(--accent);color:var(--text-primary);background:var(--surface);min-width:0}.task-header,.task-header>div,.task-plan-title,.task-current,.task-footer,.task-footer button,.task-artifacts button{display:flex;align-items:center;gap:8px}.task-header{justify-content:space-between;gap:12px;flex-wrap:wrap}.task-header strong{font-size:15px}.task-header small,.task-plan-title small,.task-muted,.task-footer{color:var(--text-muted);font-size:12px}.task-status{font-size:12px;color:var(--accent)}.task-current{font-size:13px;line-height:1.7;color:var(--text-secondary);margin:16px 0}.task-plan{margin:18px 0}.task-plan-title{flex-wrap:wrap;font-size:13px}.task-plan ol{padding:0;margin:14px 0;list-style:none}.task-plan li{display:flex;align-items:flex-start;gap:10px;padding:10px 0;border-bottom:1px solid var(--border-soft)}.task-plan li>svg{margin-top:3px;flex-shrink:0;color:var(--text-muted)}.task-plan li.running>svg,.task-plan li.completed>svg{color:var(--accent)}.task-plan li strong{font-size:13px;font-weight:500}.task-plan li small{display:block;margin-top:4px;line-height:1.6;color:var(--text-muted)}
.task-interrupt{background:var(--surface-sunken);border:1px solid var(--border);border-radius:12px;padding:18px;margin:18px 0}.task-interrupt h4{margin:0 0 10px;font-size:15px}.task-interrupt p{font-size:13px;line-height:1.75}.task-interrupt fieldset{border:0;padding:0;margin:18px 0;min-width:0}.task-interrupt legend{font-size:13px;font-weight:600;line-height:1.7;margin-bottom:8px}.task-option{display:inline-flex;align-items:flex-start;gap:8px;padding:8px 16px 8px 0;font-size:13px;line-height:1.6}.task-option input{margin-top:3px;accent-color:var(--accent)}.task-free-answer,.task-note{display:flex;flex-direction:column;gap:7px;margin:12px 0;font-size:12px;color:var(--text-secondary)}.task-free-answer input,.task-note textarea{box-sizing:border-box;max-width:100%;width:100%;border:1px solid var(--border);border-radius:7px;padding:9px 10px;background:var(--surface);color:var(--text-primary);font:inherit;font-size:13px;line-height:1.6}.task-note textarea{resize:vertical;min-height:68px}.task-run button{font:inherit;font-size:12px;color:var(--text-secondary);background:var(--surface);border:1px solid var(--border);border-radius:7px;padding:8px 12px;cursor:pointer}.task-run button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}.task-run button:disabled{opacity:.5;cursor:not-allowed}.task-run button.task-primary{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}.task-run button:focus-visible,.task-run input:focus-visible,.task-run textarea:focus-visible,.task-run summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px}.task-decisions{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.task-trace{margin:16px 0;font-size:12px}.task-trace>summary{cursor:pointer;color:var(--text-secondary);padding:8px 0}.task-trace>summary>span{margin-left:8px;color:var(--text-muted)}.task-events{list-style:none;padding:0}.task-events li{display:flex;gap:12px;padding:5px 0;line-height:1.7}.task-events small{min-width:18px;color:var(--text-muted)}.task-action{border-top:1px solid var(--border-soft);padding:10px 0}.task-action>summary{cursor:pointer;line-height:1.7}.task-action>summary small{color:var(--text-muted);margin-left:12px}.task-run pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;font-size:12px;line-height:1.7;padding:12px;border-radius:6px;background:var(--surface);border:1px solid var(--border-soft)}.task-artifacts{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}.task-artifacts button{max-width:100%;overflow-wrap:anywhere;text-align:left}.task-footer{justify-content:space-between;flex-wrap:wrap;gap:10px;margin-top:14px}.task-error{font-size:13px;color:var(--text-secondary);line-height:1.7}.task-spinner{animation:task-turn 1.2s linear infinite;flex-shrink:0}@keyframes task-turn{to{transform:rotate(360deg)}}@media(prefers-reduced-motion:reduce){.task-spinner{animation:none}}@media(max-width:520px){.task-run{padding-left:10px}.task-interrupt{padding:13px}.task-header{gap:6px}.task-plan-title small{width:100%;margin-left:24px}}
.task-custom-answer{font-size:12px;color:var(--text-muted);margin-top:6px}.task-custom-answer summary{cursor:pointer}.task-interrupt{scroll-margin-top:12px}
.task-current{flex-wrap:wrap;align-items:baseline;gap:4px 12px;margin:10px 0;overflow-wrap:anywhere}.task-current>span{min-width:0;max-width:100%}.task-failure{border:1px solid var(--border-soft);border-radius:8px;background:var(--surface-sunken);padding:10px 12px;overflow-wrap:anywhere}.task-failure p{margin:4px 0}.task-error-code,.task-context{font-size:12px;color:var(--text-muted)}.task-error-code code{font:inherit}
.task-artifact{display:flex;max-width:100%;border:1px solid var(--border);border-radius:7px;overflow:hidden}.task-artifact>button{border:0;border-radius:0;min-width:0}.task-artifact>button:first-child{flex:1}.task-artifact>button span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.task-artifact>.task-artifact-download{border-left:1px solid var(--border-soft);padding-inline:9px}
.task-run-details{margin:16px 0;border-top:1px solid var(--border-soft);padding-top:12px}.task-run-details>summary,.task-tool-parameters>summary{cursor:pointer;color:var(--text-secondary);font-size:13px;line-height:1.8}.task-run-details p{margin:10px 0}@media(pointer:coarse){.task-run button,.task-run summary{min-height:44px}}
</style>
