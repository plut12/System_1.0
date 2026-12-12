<!-- 管理评测题库和运行，在页面中查看试次证据、提交人工复核并对比基线。 -->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NDrawer, NDrawerContent, NSpin, NInput, NInputNumber, NModal, NSelect, NTag, NPagination, NCheckbox, useMessage } from 'naive-ui'
import { ArrowLeft, ClipboardCheck, Download, Plus, RefreshCw } from 'lucide-vue-next'
import EvaluationAssetSelect from '../../components/EvaluationAssetSelect.vue'
import { createReviewDrafts, type ReviewDraft } from '../../lib/evaluationReviewDrafts'
import { useAuth } from '../../stores/auth'
import { formatTime } from '../../api/client'
import { evaluationOptions, evaluationDatasets, evaluationDataset, evaluationStarter, publishEvaluationDataset,
  evaluationRuns, evaluationRun, createEvaluationRun, cancelEvaluationRun, approveEvaluationBaseline,
  compareEvaluationRuns, evaluationTrial, evaluationEvents, reviewEvaluationTrial, evaluationReport,
  type EvalOptions, type EvalDataset, type EvalRun, type EvalTrial, type EvalEvent, type EvalCase, type EvalComparison, type EvalStarterSource } from '../../api/evaluations'

const route = useRoute(), router = useRouter(), auth = useAuth(), toast = useMessage()
const options = ref<EvalOptions | null>(null), datasets = ref<EvalDataset[]>([]), runs = ref<EvalRun[]>([])
const current = ref<EvalRun | null>(null), trial = ref<EvalTrial | null>(null), events = ref<EvalEvent[]>([])
const error = ref(''), busy = ref(false), loading = ref(false), tab = ref<'runs' | 'datasets'>('runs')
const page = ref(1), total = ref(0), datasetPage = ref(1), datasetTotal = ref(0)
const createOpen = ref(false), datasetOpen = ref(false), datasetJson = ref(''), editorError = ref('')
const starterSource = ref<EvalStarterSource>('rag-public'), editingExisting = ref(false)
const datasetSplit = ref<'all' | 'development' | 'validation' | 'holdout'>('validation')
const splitLabels = { development: '开发集', validation: '验证集', holdout: '保留集' }
const datasetDraft = ref<{ name: string; description: string; cases: EvalCase[]; series_id?: string | null } | null>(null)
const selectedCases = ref<string[]>([]), comparison = ref<EvalComparison | null>(null), compareId = ref<string | null>(null)
const form = ref({ title: '论文审稿专家评测', agent_id: null as string | null, model_id: null as string | null, expert_release_id: null as string | null,
  dataset_id: null as string | null, trials: 1, max_rounds: 20, max_calls: 36, token_budget: 1000000,
  timeout_seconds: 600, model_timeout_seconds: 600, max_output_tokens: 8192, baseline_id: null as string | null })
const selectedAgent = computed(() => options.value?.agents.find(agent => agent.id === form.value.agent_id))
const releaseChoices = computed(() => selectedAgent.value?.releases?.map(release => ({
  value: release.release_id, label: `v${release.release_no} · ${release.display_name}`,
})) || [])
function selectAgent(id: string | null) {
  form.value.agent_id = id
  form.value.expert_release_id = selectedAgent.value?.current_release_id || releaseChoices.value[0]?.value || null
}
const dimensions: Record<string, string> = { accuracy: '意见准确性', coverage: '缺陷覆盖', evidence: '原文与证据', actionability: '修改可操作性', calibration: '范围与严重度校准' }
// 构造空的人工复核表单，初始化判定、意见和各维度分数。
// 为各项人工评审维度设置初始分数。
const emptyReview = (): ReviewDraft => ({ decision: 'pass', comment: '', scores: Object.fromEntries(Object.keys(dimensions).map(key => [key, 3])) })
const reviewForm = ref<ReviewDraft>(emptyReview())
const reviewDrafts = createReviewDrafts(), reviewDirty = ref(false), reviewLoading = ref(false), reviewOpen = ref(false), trialError = ref('')
const selectedTrialId = ref('')
const selectedDataset = ref<EvalDataset | null>(null)
// 从当前试验之后寻找待评审的已完成试验。
const nextUnreviewed = computed(() => {
  // 确定当前试验在列表中的位置。
  const list = current.value?.trials || [], index = list.findIndex(item => item.id === trial.value?.id)
  // 只选择运行完成且尚无人工评审修订的试验。
  return [...list.slice(index + 1), ...list.slice(0, index)].find(item => item.status === 'completed' && !item.review_revision)
})
let installingReview = false
// 按试次及其修订版本恢复草稿或最新复核数据，使不同试次的意见互相隔离。
function installReview(value: ReviewDraft) { installingReview = true; reviewForm.value = value; installingReview = false }
// 用户修改评审内容且仍有评审权时，标记并保存草稿。
watch(reviewForm, () => { if (!installingReview && trial.value && auth.can('evaluations:review')) {
  reviewDirty.value = true; reviewDrafts.save(trial.value.id, trial.value.review_revision, reviewForm.value)
} }, { deep: true, flush: 'sync' })
const labels: Record<string, string> = { queued: '排队', running: '运行中', completed: '执行结束', failed: '执行失败', cancelled: '已取消', pending: '等待执行', pending_review: '待质量复核', pass: '通过', fail: '未通过', incomplete: '不完整' }
// 评测仍排队或执行时保持活动状态。
const active = computed(() => current.value && ['queued', 'running'].includes(current.value.status))
const canCancel = computed(() => active.value && current.value?.id === route.params.id && auth.can('evaluations:run'))
const cancelRunId = ref(''), cancelError = ref('')
watch(canCancel, allowed => { if (!allowed) cancelRunId.value = '' }, { flush: 'sync' })
// 任一必须通过的自动评分失败时标出阻断状态。
const autoFailed = computed(() => trial.value?.grades.some(g => g.required && g.passed === false))
let timer: ReturnType<typeof setTimeout> | undefined, epoch = 0, trialEpoch = 0, requestId = crypto.randomUUID()

// 将有效比例转换为百分比显示，尚无统计时展示未评估状态。
function percent(value: unknown) { return typeof value === 'number' ? `${(value * 100).toFixed(1)}%` : '未评估' }
// 把评测运行或试次状态映射成页面标签的提示类型。
function statusType(value: string): 'success' | 'error' | 'warning' | 'info' | 'default' { return value === 'pass' ? 'success' : ['fail', 'failed'].includes(value) ? 'error' : ['incomplete', 'pending_review'].includes(value) ? 'warning' : value === 'running' ? 'info' : 'default' }
const errorReasons: Record<string, string> = {
  AGENT_MODEL_TIMEOUT: '单次模型生成超时，可调整单次时限或缩小输出',
  EVAL_TIMEOUT: '整题执行超时，可调整整题预算',
  EVAL_RUNTIME_CHANGED: '执行代码变化，请在服务重启后创建新批次',
  AGENT_INVALID_OUTPUT: '动作格式纠正失败，查看证据中的校验位置',
  AGENT_OUTPUT_TRUNCATED: '动作输出被截断，可调整单次输出预算',
  EVAL_BUDGET_EXCEEDED: '已达到调用或Token预算',
}
// 从错误对象提取可读提示，供评测页面统一反馈请求失败。
function message(e: unknown) { return e instanceof Error ? e.message : '操作失败' }

/** 刷新个人资源列表；若用户已离开当前页面，则丢弃本次请求的结果。 */
async function load() {
  const token = ++epoch; loading.value = true; error.value = ''
  try {
    const [opts, data, batches] = await Promise.all([evaluationOptions(), evaluationDatasets(datasetPage.value), evaluationRuns(page.value)])
    if (token !== epoch) return
    options.value = opts; datasets.value = data.items; datasetTotal.value = data.total; runs.value = batches.items; total.value = batches.total
    const id = route.params.id
    if (typeof id === 'string') {
      const result = await evaluationRun(id)
      if (token !== epoch) return
      current.value = result
      // 核对当前试验仍属于所选运行。
      if (trial.value && result.trials?.some(t => t.id === trial.value?.id)) await selectTrial(trial.value.id, false)
    } else { current.value = null; trial.value = null; events.value = []; comparison.value = null; reviewOpen.value = false }
  } catch (e) { if (token === epoch) error.value = message(e) }
  finally { if (token === epoch) { loading.value = false; schedule() } }
}
// 按页面和当前运行状态调度下一次刷新，避免重复轮询。
function schedule() {
  clearTimeout(timer)
  if (active.value && !error.value) /* 页面可见时刷新，隐藏时推迟到下一次轮询。 */ timer = setTimeout(() => { if (!document.hidden) void load(); else schedule() }, 3000)
}
// 切换试次前保存未提交的复核草稿，再加载所选试次及其执行事件。
async function selectTrial(id: string, reveal = true) {
  if (busy.value && reveal) return
  if (trial.value && reviewDirty.value) reviewDrafts.save(trial.value.id, trial.value.review_revision, reviewForm.value)
  selectedTrialId.value = id
  if (trial.value?.id !== id) { trial.value = null; events.value = []; reviewDirty.value = false }
  const token = ++trialEpoch
  if (reveal) reviewOpen.value = true
  if (reveal) reviewLoading.value = true
  trialError.value = ''
  try {
    const [data, first] = await Promise.all([evaluationTrial(id), evaluationEvents(id)])
    let all = first.items, cursor = first.last_sequence
    while (cursor < first.event_sequence) {
      const next = await evaluationEvents(id, cursor)
      if (!next.items.length) break
      all = [...all, ...next.items]; cursor = next.last_sequence
    }
    if (token !== trialEpoch) return
    const changed = trial.value?.id !== id || trial.value.review_revision !== data.review_revision
    trial.value = data; events.value = all
    if (changed) {
      const last = data.reviews?.at(-1)
      const draft = reviewDrafts.get(id, data.review_revision)
      installReview(draft || { decision: last?.decision || 'pass', comment: last?.comment || '', scores: { ...(last?.scores || emptyReview().scores) } })
      reviewDirty.value = !!draft
    }
  } catch (e) { if (token === trialEpoch) { trialError.value = message(e); error.value = message(e) } }
  finally { if (token === trialEpoch) reviewLoading.value = false }
}
// 串行执行评测页面的写操作，统一维护忙碌状态、错误提示和完成后的界面状态。
async function action(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; editorError.value = ''
  try { await work() } catch (e) { error.value = message(e); editorError.value = message(e) }
  finally { busy.value = false }
}
// 打开运行创建表单并准备可选专家、模型、题库及默认参数。
function openCreate(copy = false) {
  if (copy && current.value) {
    const r = current.value
    Object.assign(form.value, { model_timeout_seconds: 600 }, r.config, { title: `${r.title} · 重跑`, agent_id: r.agent_id, model_id: r.model_id, dataset_id: r.dataset_id, baseline_id: r.baseline_id,
      expert_release_id: r.snapshot.expert_release?.release_id || null })
  } else {
    // 优先按路由指定标识匹配专家。
    selectAgent(options.value?.agents.find(a => a.id === route.query.agent)?.id || options.value?.agents.find(a => a.key.includes('paper-review'))?.id || options.value?.agents[0]?.id || null)
    form.value.model_id ||= options.value?.models[0]?.id || null
    form.value.dataset_id ||= datasets.value[0]?.id || null
  }
  requestId = crypto.randomUUID(); editorError.value = ''; createOpen.value = true
}
// 按表单提交评测运行，成功后将页面定位到新建运行。
async function create() {
  // 确认已选专家、模型与数据集后提交评测。
  await action(async () => {
    if (!form.value.agent_id || !form.value.model_id || !form.value.dataset_id) throw new Error('请选择专家、模型和已发布题库')
    if (releaseChoices.value.length && !releaseChoices.value.some(choice => choice.value === form.value.expert_release_id)) throw new Error('请选择当前可评测的专家发布版本')
    const data = await createEvaluationRun({ ...form.value, client_request_id: requestId })
    createOpen.value = false; await router.push(`/admin/evaluations/runs/${data.id}`)
    toast.success('评测已进入独立队列')
  })
}
// 将已发布数据集或示例内容复制到本地题库编辑草稿。
async function editDataset(id?: string, source: EvalStarterSource = starterSource.value) {
  // 按标识读取已有数据集，或按指定来源载入起始样本。
  await action(async () => {
    const data = id ? await evaluationDataset(id) : await evaluationStarter(source)
    starterSource.value = source; editingExisting.value = !!id
    datasetDraft.value = { name: data.name, description: data.description, cases: data.cases || [], series_id: 'series_id' in data ? data.series_id : null }
    selectDatasetSplit(!id && source !== 'synthetic' ? 'validation' : 'all')
    datasetJson.value = JSON.stringify(datasetDraft.value, null, 2); datasetOpen.value = true
  })
}
// 切换公开题库的数据分组，并使当前选中的用例与分组保持一致。
function selectDatasetSplit(split: 'all' | 'development' | 'validation' | 'holdout') {
  datasetSplit.value = split
  // 按选定数据分组筛选样本。
  selectedCases.value = (datasetDraft.value?.cases || []).filter(c => split === 'all' || c.provenance?.split === split).map(c => c.id)
}
// 将当前题目选择同步为可编辑的 JSON，供发布前核对。
function syncDatasetJson() {
  try {
    const body = JSON.parse(datasetJson.value) as { name: string; description: string; cases: EvalCase[]; series_id?: string | null }
    // 校验样本标识类型，避免将不合法标识作为选择键。
    if (!Array.isArray(body.cases) || body.cases.some(c => typeof c.id !== 'string')) throw new Error('题库需要带id的cases数组')
    datasetDraft.value = body; /* 提取样本标识以恢复已选集合。 */ selectedCases.value = body.cases.map(c => c.id); editorError.value = ''
  } catch (e) { editorError.value = message(e) }
}
// 解析题库草稿并提交不可变版本，成功后刷新可选题库。
async function publish() {
  // 解析编辑后的数据集并按已选样本组织发布请求。
  await action(async () => {
    const body = JSON.parse(datasetJson.value) as { name: string; description: string; cases: EvalCase[] }
    if (!Array.isArray(body.cases)) throw new Error('题库需要 cases 数组')
    // 仅发布用户勾选的测试样本。
    body.cases = body.cases.filter(c => selectedCases.value.includes(c.id))
    if (!body.cases.length) throw new Error('请至少选择一个用例')
    // 检查所有样本是否都包含来源记录。
    if (!editingExisting.value && body.cases.every(c => c.provenance)) {
      // 从来源记录中提取各样本所属分组。
      const splits = [...new Set(body.cases.map(c => c.provenance!.split))]
      if (splits.length === 1) body.name += ` · ${splitLabels[splits[0]!]}`
      // 将数据分组编码转换为中文展示标签。
      body.description = `本版本选取${body.cases.length}题（${splits.map(s => splitLabels[s]).join('、')}）；母集：${body.description}`
    }
    const data = await publishEvaluationDataset(body)
    datasetOpen.value = false; form.value.dataset_id = data.id; datasetPage.value = 1; await load(); toast.success('不可变题库版本已发布')
  })
}
// 提交时携带试次复核修订号，成功后清除对应草稿并刷新运行结论。
async function saveReview() {
  if (!trial.value) return
  const id = trial.value.id
  // 携带当前试验的评审版本提交，避免旧草稿覆盖更新的评审。
  await action(async () => {
    const saved = await reviewEvaluationTrial(id, { ...reviewForm.value, expected_revision: trial.value!.review_revision })
    reviewDrafts.remove(id); reviewDirty.value = false
    if (trial.value?.id === id) trial.value = { ...trial.value, ...saved }
    await load(); toast.success('质量复核已保存')
  })
}
// 取得当前运行的评测报告，以下载文件提供给用户。
async function download() {
  if (!current.value) return
  // 读取指定运行的报告并生成可下载的 JSON 文件。
  await action(async () => {
    const data = await evaluationReport(current.value!.id), blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob), anchor = document.createElement('a')
    anchor.href = url; anchor.download = `evaluation-${current.value!.id}.json`; anchor.click(); URL.revokeObjectURL(url)
  })
}
function openCancel() {
  if (!canCancel.value || !current.value || busy.value) return
  cancelError.value = ''
  cancelRunId.value = current.value.id
}

async function confirmCancel() {
  const id = cancelRunId.value
  if (!id || busy.value || !canCancel.value || current.value?.id !== id) return
  busy.value = true
  cancelError.value = ''
  try {
    const updated = await cancelEvaluationRun(id)
    if (cancelRunId.value !== id || route.params.id !== id) return
    current.value = updated
    runs.value = runs.value.map(run => run.id === id ? updated : run)
    cancelRunId.value = ''
    if (updated.status === 'cancelled') toast.success('评测已取消')
    else toast.info(`评测状态已更新为“${labels[updated.status] || updated.status}”`)
    await load()
  } catch (e) {
    if (cancelRunId.value === id) cancelError.value = `${message(e)}。请核对批次状态后重试。`
  } finally {
    busy.value = false
  }
}
// 将满足审批条件的当前运行设为基线，再刷新对比选项。
async function baseline() { /* 批准当前评测为基线后刷新并反馈结果。 */ await action(async () => { await approveEvaluationBaseline(current.value!.id); await load(); toast.success('基线已批准') }) }
// 请求指定候选与基线的服务端对照结果并展示逐项差异。
async function compare() { /* 已有对照运行才加载两次评测的比较结果。 */ await action(async () => { if (compareId.value) comparison.value = await compareEvaluationRuns(current.value!.id, compareId.value) }) }
// 切换运行时废弃旧试验请求，清理详情、对照与评审界面。
watch(() => route.params.id, () => { trialEpoch++; trial.value = null; events.value = []; comparison.value = null; reviewOpen.value = false; reviewLoading.value = false; void load() })
// 评审范围变化时切换草稿空间并清除旧试验的编辑状态。
watch(() => auth.user && auth.can('evaluations:review') ? `${auth.user.org.id}:${auth.user.membership_id}:${auth.user.authz_version}` : '', scope => {
  reviewDrafts.setScope(scope); trialEpoch++; reviewDirty.value = false; reviewOpen.value = false; reviewLoading.value = false; trial.value = null; events.value = []; installReview(emptyReview())
}, { immediate: true, flush: 'sync' })
onMounted(load)
// 卸载时废弃运行及试验请求，停止轮询并清理评审草稿。
onBeforeUnmount(() => { epoch++; trialEpoch++; clearTimeout(timer); reviewDrafts.clear() })
</script>

<template>
  <section class="evaluation-page" :aria-busy="loading">
    <header class="eval-heading">
      <div><h2><ClipboardCheck :size="24" />专家评测</h2><p>用固定论文材料验证审稿表现，追溯每条结论的依据。</p></div>
      <div class="eval-actions"><NButton aria-label="刷新评测" :disabled="busy" @click="load"><RefreshCw :size="16" /></NButton><NButton v-if="auth.can('evaluations:run')" type="primary" @click="openCreate()"><Plus :size="16" />新建评测</NButton></div>
    </header>
    <div class="eval-scope">{{ options?.scope || '审稿沙箱：本次材料与冻结技能独立执行。' }}<NTag size="small" :type="options?.worker_online ? 'success' : 'warning'">{{ options?.worker_online ? '评测进程在线' : '评测进程离线，任务将排队' }}</NTag></div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>

    <template v-if="!current">
      <nav class="eval-tabs" aria-label="评测分类"><button :class="{ selected: tab === 'runs' }" @click="tab = 'runs'">评测任务</button><button :class="{ selected: tab === 'datasets' }" @click="tab = 'datasets'">用例与题库</button></nav>
      <div v-if="tab === 'runs'" class="eval-panel">
        <div v-if="!runs.length" class="eval-empty"><h3>从一组可核查的审稿任务开始</h3><p>先在“用例与题库”发布论文审稿验证集，再选择已导入专家和模型创建评测。</p><NButton @click="tab = 'datasets'">准备审稿题库</NButton></div>
        <div v-else class="eval-table-wrap"><table><thead><tr><th>批次 / 专家</th><th>题库</th><th>执行</th><th>质量结论</th><th>完成 / 计划</th><th>创建时间</th></tr></thead><tbody>
          <tr v-for="r in runs" :key="r.id"><td><RouterLink :to="`/admin/evaluations/runs/${r.id}`">{{ r.title }}</RouterLink><small>{{ r.snapshot.agent.name }} · {{ r.snapshot.model.name }} <span v-if="r.is_baseline">· 已批准基线</span></small></td><td>{{ r.snapshot.dataset_name }} v{{ r.snapshot.dataset_version }}</td><td><NTag size="small" :type="statusType(r.status)">{{ labels[r.status] }}</NTag></td><td><NTag size="small" :type="statusType(r.verdict)">{{ labels[r.verdict] }}</NTag></td><td>{{ r.metrics.finished }}/{{ r.metrics.planned }}</td><td>{{ formatTime(r.created_at) }}</td></tr>
        </tbody></table></div>
        <NPagination v-if="total > 20" v-model:page="page" :item-count="total" :page-size="20" @update:page="load" />
      </div>
      <div v-else class="eval-panel">
        <div class="eval-section-heading"><div><h3>已发布题库</h3><p>发布后固定材料、预期缺陷和断言；修改会生成新版本。</p></div><NButton v-if="auth.can('evaluations:manage_datasets')" :loading="busy" @click="editDataset()">准备论文审稿验证集</NButton></div>
        <div v-if="!datasets.length" class="eval-empty">尚未发布题库。可准备AI/RAG或海工公开审稿评测集，也可使用6个合成场景进行基础验证。</div>
        <article v-for="d in datasets" :key="d.id" class="eval-dataset"><div><h4>{{ d.name }} <NTag size="small">v{{ d.version }}</NTag></h4><p>{{ d.description }}</p><small>{{ d.case_count }}个用例 · {{ d.manifest_hash.slice(0, 12) }}</small></div><NButton v-if="auth.can('evaluations:manage_datasets')" @click="editDataset(d.id)">查看并发布新版本</NButton></article>
        <NPagination v-if="datasetTotal > 20" v-model:page="datasetPage" :item-count="datasetTotal" :page-size="20" @update:page="load" />
      </div>
    </template>

    <template v-else>
      <div class="eval-detail-title"><NButton text @click="router.push('/admin/evaluations')"><ArrowLeft :size="16" />返回任务</NButton><h3 :key="current.id">{{ current.title }}</h3><NTag :type="statusType(current.status)">执行状态：{{ labels[current.status] }}</NTag><NTag :type="statusType(current.verdict)">{{ labels[current.verdict] }}</NTag></div>
      <p class="eval-description">{{ current.snapshot.agent.name }} {{ current.snapshot.expert_release ? '发布 v' + current.snapshot.expert_release.release_no : '定义修订 ' + current.snapshot.agent.version }} · {{ current.snapshot.model.name }} · {{ current.snapshot.dataset_name }} v{{ current.snapshot.dataset_version }} · 每题{{ current.config.trials }}次</p>
      <div class="eval-actions eval-detail-actions"><NButton v-if="canCancel" :disabled="busy" @click="openCancel">取消评测</NButton><NButton v-if="auth.can('evaluations:run')" @click="openCreate(true)">复制配置重新执行</NButton><NButton @click="download"><Download :size="15" />导出JSON报告</NButton><NButton v-if="current.verdict === 'pass' && !current.is_baseline && auth.can('evaluations:manage_baselines')" :disabled="busy" @click="baseline">批准为基线</NButton><NTag v-if="current.is_baseline" type="success">已批准基线</NTag></div>
      <div class="eval-metrics"><article><span>完成试次</span><strong>{{ current.metrics.finished }}/{{ current.metrics.planned }}</strong></article><article><span>自动断言通过</span><strong>{{ current.metrics.auto_passed }}</strong></article><article><span>人工已复核</span><strong>{{ current.metrics.reviewed }}</strong></article><article><span>任务成功率</span><strong>{{ percent(current.metrics.success_rate) }}</strong></article><article><span>实测Token覆盖</span><strong>{{ percent(current.metrics.token_coverage) }}</strong></article><article><span>模型调用</span><strong>{{ current.metrics.calls }}</strong></article></div>
      <p class="eval-note">自动检查为可解释的代理断言，不替代专业质量复核。覆盖不完整不授予通过结论；费用未配置计价，不显示为零。</p>
      <div class="eval-table-wrap eval-panel"><table><thead><tr><th>用例 / 试次</th><th>执行</th><th>自动检查</th><th>人工复核</th><th>错误</th><th>详情</th></tr></thead><tbody><tr v-for="t in current.trials" :key="t.id" :class="{ selected: trial?.id === t.id }"><td>{{ t.title }}<small>第{{ t.trial_index }}次</small></td><td>{{ labels[t.status] }}</td><td>{{ t.grades.length ? `${t.grades.filter(/* 检查自动评分项目是否通过。 */ g => g.passed).length}/${t.grades.length}` : '待评估' }}</td><td>{{ t.review_revision ? `已复核 · v${t.review_revision}` : '未复核' }}</td><td>{{ t.error_code || '—' }}<small v-if="t.error_code && errorReasons[t.error_code]">{{ errorReasons[t.error_code] }}</small></td><td><NButton text type="primary" :disabled="busy" @click="selectTrial(t.id)">查看证据</NButton></td></tr></tbody></table></div>

      <NDrawer v-model:show="reviewOpen" placement="right" :width="1040" :style="{ maxWidth: '100vw' }" :mask-closable="!busy" :close-on-esc="!busy"><NDrawerContent title="试次证据与质量复核" closable>
        <div class="eval-review-navigation"><p role="status">{{ reviewDirty ? '未提交的复核草稿已在本页保留，切换试次可继续编辑。' : '查看材料与交付，完成后提交质量复核。' }}</p><NButton :disabled="busy || reviewLoading || !nextUnreviewed" @click="nextUnreviewed && selectTrial(nextUnreviewed.id)">下一条未复核</NButton></div>
        <p v-if="trialError" role="alert" class="inline-error">{{ trialError }} <NButton text @click="selectTrial(selectedTrialId)">重试</NButton></p>
        <NSpin :show="reviewLoading"><div v-if="trial" class="eval-trial-detail" :inert="reviewLoading || undefined">
        <article class="eval-panel"><h3 :key="trial.id">{{ trial.title }} · 第{{ trial.trial_index }}次</h3><details><summary>任务要求与论文材料</summary><p>{{ trial.case?.prompt }}</p><pre>{{ trial.case?.material }}</pre></details><details v-if="trial.case?.provenance"><summary>公开来源与版本</summary><p>{{ splitLabels[trial.case.provenance.split] }} · 同一论文的用例保持同组 · 标注待领域专家复核</p><p v-for="source in trial.case.provenance.sources" :key="source.url + source.locator"><a :href="source.url" target="_blank" rel="noopener noreferrer">{{ source.role === 'manuscript' ? '论文版本' : '公开审稿来源' }} · {{ source.attribution }}</a><br>{{ source.locator }} · {{ source.license }}<br><small>SHA-256：{{ source.sha256 }}</small></p></details><details><summary>评分参考（不进入被测模型输入）</summary><pre>{{ trial.case?.reference_notes }}</pre></details>
          <h4>断言与证据</h4><div v-for="g in trial.grades" :key="g.id" class="eval-grade"><NTag size="small" :type="g.passed ? 'success' : g.required ? 'error' : 'warning'">{{ g.passed ? '通过' : g.required ? '未通过' : '提示' }}</NTag><span>{{ g.label }} · {{ g.required ? '必需' : '非阻断' }}</span><small>{{ g.evidence?.join('、') || '未命中 / 无违规记录，见对应判据' }}</small></div>
          <h4>审稿交付</h4><pre class="eval-output">{{ trial.output || '尚无完整交付。失败时已取得的候选正文会保留。' }}</pre>
          <details v-for="file in trial.artifacts" :key="file.id"><summary>沙箱产物：{{ file.name }}</summary><pre>{{ file.content }}</pre></details>
        </article>
        <aside class="eval-panel"><h3>人工质量复核</h3><p>评价专家的审稿意见；各项0–5分，分数与判定均保留版本。</p><form v-if="trial.status === 'completed' && auth.can('evaluations:review') && !current?.is_baseline" :inert="busy || reviewLoading || undefined" @submit.prevent="saveReview"><label v-for="(name, key) in dimensions" :key="key">{{ name }}<NInputNumber v-model:value="reviewForm.scores[key]" :min="0" :max="5" :precision="0" :aria-label="name" /></label><label>质量判定<NSelect v-model:value="reviewForm.decision" :options="[{ label: '通过', value: 'pass', disabled: autoFailed }, { label: '未通过', value: 'fail' }]" /></label><label>复核依据<NInput v-model:value="reviewForm.comment" type="textarea" :maxlength="4000" placeholder="指出正确或错误的意见及其材料依据（至少5字）" :autosize="{ minRows: 4, maxRows: 8 }" /></label><p v-if="autoFailed" class="eval-note">必需自动断言未通过，当前仅可记录未通过的复核。</p><NButton attr-type="submit" type="primary" :loading="busy" :disabled="reviewLoading">保存质量复核</NButton></form><p v-else>执行未结束、无复核权限或已批准为基线时不可修改。</p><details v-for="r in trial.reviews" :key="r.revision"><summary>复核 v{{ r.revision }} · {{ labels[r.decision] }}</summary><p>{{ r.comment }}</p><pre>{{ JSON.stringify(r.scores, null, 2) }}</pre></details></aside>
        <article class="eval-panel eval-event-panel"><h3>真实动作与运行记录 <small>{{ events.length }}条</small></h3><details v-for="event in events" :key="event.sequence"><summary>#{{ event.sequence }} · {{ event.type }} <span>{{ event.data.summary || event.data.name || event.data.code || '' }}</span></summary><pre>{{ JSON.stringify(event.data, null, 2) }}</pre></details></article>
      </div></NSpin></NDrawerContent></NDrawer>
      <details class="eval-panel"><summary>冻结配置与统计口径</summary><p>至少一次成功 pass@{{ current.config.trials }}：{{ percent(current.metrics.pass_at_k) }}；全部成功 pass^{{ current.config.trials }}：{{ percent(current.metrics.pass_all_k) }}。语义质量复核完成前不生成可靠性结论。</p><p>整题时限：{{ current.config.timeout_seconds }}秒；单次生成时限：{{ current.config.model_timeout_seconds ?? 180 }}秒{{ current.config.model_timeout_seconds == null ? '（历史批次默认值）' : '' }}。</p><pre>{{ JSON.stringify(current.snapshot, null, 2) }}</pre></details>
      <div class="eval-panel"><h3>逐任务基线对比</h3><div class="eval-actions"><EvaluationAssetSelect v-model="compareId" kind="baseline" clearable style="max-width:480px" /><NButton :disabled="!compareId" @click="compare">比较</NButton></div><p v-if="comparison">{{ comparison.note }}</p><div v-if="comparison" class="eval-table-wrap"><table><thead><tr><th>用例 / 试次</th><th>基线状态</th><th>本次状态</th><th>自动通过项变化</th></tr></thead><tbody><tr v-for="pair in comparison.pairs" :key="`${pair.case_id}-${pair.trial_index}`"><td>{{ pair.case_id }} / {{ pair.trial_index }}</td><td>{{ labels[pair.baseline?.status || ''] }}</td><td>{{ labels[pair.candidate.status] }}</td><td>{{ pair.baseline?.grades.filter(/* 筛选通过的评分项目。 */ g => g.passed).length }} → {{ pair.candidate.grades.filter(/* 读取评分通过标志以计算展示结果。 */ g => g.passed).length }}</td></tr></tbody></table></div></div>
    </template>

    <NModal :show="!!cancelRunId" preset="dialog" title="取消评测批次" aria-label="取消评测批次"
      type="warning" :closable="false" :mask-closable="!busy" :close-on-esc="!busy"
      :style="{ maxWidth: 'calc(100vw - 24px)', overflowWrap: 'anywhere' }" @update:show="show => { if (!show) cancelRunId = '' }">
      <p>确认取消“{{ current?.title }}”？排队和运行中的试次将停止，已完成试次的结果将保留。</p>
      <p v-if="cancelError" role="alert" class="inline-error">{{ cancelError }}</p>
      <template #action>
        <NButton :disabled="busy" @click="cancelRunId = ''">继续评测</NButton>
        <NButton type="error" aria-label="确认取消评测" :aria-busy="busy" :loading="busy" :disabled="busy" @click="confirmCancel">确认取消评测</NButton>
      </template>
    </NModal>
    <NModal v-model:show="createOpen" preset="card" title="新建专家评测" class="eval-modal" :style="{ width: '720px', maxWidth: 'calc(100vw - 24px)' }" :mask-closable="!busy">
      <form class="eval-form" @submit.prevent="create"><label>评测名称<NInput v-model:value="form.title" :maxlength="160" /></label><label>被测专家<NSelect :value="form.agent_id" @update:value="selectAgent" :options="options?.agents.map(/* 在专家选择中同时展示名称与定义版本。 */ a => ({ value: a.id, label: `${a.name} · v${a.version}` }))" placeholder="选择通用专家" /></label><label v-if="releaseChoices.length">专家发布版本<NSelect v-model:value="form.expert_release_id" :options="releaseChoices" /></label><p v-else-if="selectedAgent" class="eval-note">此专家尚无可评测发布版本，运行会固定当前定义。</p><label>被测模型<NSelect v-model:value="form.model_id" :options="options?.models.map(/* 按配置名称展示模型选项。 */ m => ({ value: m.id, label: m.name }))" /></label><label>固定题库版本<EvaluationAssetSelect v-model="form.dataset_id" kind="dataset" @dataset="selectedDataset = $event" /></label><label>每题试次数<NInputNumber v-model:value="form.trials" :min="1" :max="5" :precision="0" /></label><label>对比基线（可选）<EvaluationAssetSelect v-model="form.baseline_id" kind="baseline" clearable /></label><details><summary>执行预算（每个试次）</summary><div class="eval-form-grid"><label>整题最长秒数<NInputNumber v-model:value="form.timeout_seconds" :min="10" :max="1800" :precision="0" /></label><label>单次生成最长秒数<NInputNumber v-model:value="form.model_timeout_seconds" :min="5" :max="1800" :precision="0" /></label><label>最大轮数<NInputNumber v-model:value="form.max_rounds" :min="2" :max="40" :precision="0" /></label><label>最大模型调用数<NInputNumber v-model:value="form.max_calls" :min="1" :max="100" :precision="0" /></label><label>Token预留预算<NInputNumber v-model:value="form.token_budget" :min="10000" :max="5000000" :precision="0" /></label><label>单次最大输出Token<NInputNumber v-model:value="form.max_output_tokens" :min="512" :max="8192" :precision="0" /></label></div></details><p class="eval-note">计划 {{ (selectedDataset?.id === form.dataset_id ? selectedDataset.case_count : datasets.find(/* 用标识匹配当前数据集。 */ d => d.id === form.dataset_id)?.case_count || 0) * form.trials }}个试次，串行执行。单次生成也受整题剩余时间约束。缺少实测用量的调用按保守上限扣减预算；不承诺固定金额。</p><p v-if="editorError" role="alert" class="inline-error">{{ editorError }}</p><NButton attr-type="submit" type="primary" :loading="busy">冻结配置并创建评测</NButton></form>
    </NModal>
    <NModal v-model:show="datasetOpen" preset="card" title="发布论文审稿题库" class="eval-modal" :style="{ width: '850px', maxWidth: 'calc(100vw - 24px)' }" :mask-closable="!busy"><label v-if="!editingExisting">题库来源<NSelect :value="starterSource" :disabled="busy" :options="[{ value: 'rag-public', label: 'AI/RAG公开审稿评测集（6篇论文·18题）' }, { value: 'marine-public', label: '海工公开审稿评测集（真实原稿与公开审稿）' }, { value: 'synthetic', label: '合成论文基础验证集（6题）' }]" @update:value="/* 以选定的来源载入起始样本。 */ value => editDataset(undefined, value)" /></label><p>{{ datasetDraft?.description }}</p><p>选择用例后发布固定版本。公开审稿为参考判断，标注待专家复核；开发集用于调试，验证集用于选型，保留集用于最终评估。按论文分组使用，避免同一论文进入不同分组。</p><label v-if="datasetDraft?.cases.some(/* 检查样本是否有可展示的来源信息。 */ c => c.provenance)">选择用途<NSelect :value="datasetSplit" :options="[{ value: 'validation', label: '验证集（模型与专家选型）' }, { value: 'development', label: '开发集（调试与改进）' }, { value: 'holdout', label: '保留集（最终评估）' }, { value: 'all', label: '全部用例（仅用于题库检查）' }]" @update:value="selectDatasetSplit" /></label><p>已选 {{ selectedCases.length }} / {{ datasetDraft?.cases.length || 0 }} 题</p><div class="eval-case-selection"><label v-for="c in datasetDraft?.cases" :key="c.id"><NCheckbox :checked="selectedCases.includes(c.id)" @update:checked="/* 依据勾选状态加入或移除样本标识。 */ checked => selectedCases = checked ? [...selectedCases, c.id] : selectedCases.filter(/* 取消勾选时保留其他已选样本。 */ id => id !== c.id)">{{ c.title }} <span v-if="c.provenance">· {{ splitLabels[c.provenance.split] }}</span></NCheckbox></label></div><NButton size="small" @click="syncDatasetJson">从JSON更新用例清单</NButton><label>题库JSON<NInput v-model:value="datasetJson" type="textarea" :autosize="{ minRows: 10, maxRows: 18 }" /></label><p v-if="editorError" role="alert" class="inline-error">{{ editorError }}</p><NButton type="primary" :loading="busy" @click="publish">发布选中用例的固定版本</NButton></NModal>
  </section>
</template>

<style scoped>
.evaluation-page{max-width:1440px;margin:auto;color:var(--text-primary)}.eval-heading,.eval-section-heading,.eval-detail-title,.eval-dataset{display:flex;justify-content:space-between;align-items:center;gap:16px}.eval-heading h2{display:flex;gap:10px;align-items:center;font-size:22px;margin:0}.eval-heading p,.eval-description,.eval-note,.eval-section-heading p,.eval-panel>p{color:var(--text-muted);font-size:13px;line-height:1.8}.eval-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.eval-scope{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;padding:14px 18px;background:var(--accent-soft);border-radius:12px;font-size:12px;line-height:1.8;margin:20px 0}.eval-tabs{display:flex;gap:8px;margin:20px 0}.eval-tabs button{background:transparent;border:0;color:var(--text-secondary);border-radius:8px;padding:10px 20px;cursor:pointer}.eval-tabs .selected{background:var(--accent-soft);color:var(--accent)}.eval-panel{border:1px solid var(--border-soft);border-radius:12px;background:var(--surface);padding:20px;margin:16px 0;min-width:0}.eval-panel h3{font-size:16px;margin:0 0 14px}.eval-panel h4{font-size:14px;margin:22px 0 12px}.eval-table-wrap{overflow-x:auto}.eval-table-wrap table{border-collapse:collapse;width:100%;font-size:13px;min-width:700px}.eval-table-wrap th{text-align:left;font-weight:500;color:var(--text-muted);padding:12px;background:var(--surface-sunken);white-space:nowrap}.eval-table-wrap td{padding:14px 12px;border-bottom:1px solid var(--border-soft);vertical-align:top;line-height:1.7}.eval-table-wrap td small{display:block;color:var(--text-muted);font-size:11px}.eval-table-wrap tr.selected{background:var(--accent-soft)}.eval-empty{text-align:center;padding:50px 20px;color:var(--text-muted);line-height:1.8}.eval-empty h3{color:var(--text-primary)}.eval-dataset{padding:18px 0;border-bottom:1px solid var(--border-soft)}.eval-dataset h4{margin:0 0 8px;font-size:15px}.eval-dataset p{font-size:13px;color:var(--text-secondary);margin:8px 0}.eval-dataset small{color:var(--text-muted)}.eval-detail-title{justify-content:flex-start;flex-wrap:wrap;margin-top:22px}.eval-detail-title h3{font-size:18px;margin:0}.eval-detail-actions{margin:18px 0}.eval-metrics{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:12px;margin:22px 0}.eval-metrics article{border:1px solid var(--border-soft);border-radius:10px;padding:18px 14px}.eval-metrics span{display:block;color:var(--text-muted);font-size:12px}.eval-metrics strong{display:block;margin-top:10px;font-size:22px;font-weight:500}.eval-trial-detail{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:16px}.eval-trial-detail .eval-panel{margin:0 0 16px}.eval-event-panel{grid-column:1/-1}.eval-grade{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px;margin:10px 0}.eval-grade small{color:var(--text-muted);overflow-wrap:anywhere}details{margin:12px 0;font-size:13px}summary{cursor:pointer;line-height:1.8;color:var(--text-secondary)}summary span{color:var(--text-muted);margin-left:8px}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--surface-sunken);border-radius:8px;padding:14px;font-size:12px;line-height:1.85;max-height:600px;overflow:auto}.eval-output{max-height:none}.eval-form,.eval-trial-detail form{display:grid;gap:16px}.eval-form label,.eval-trial-detail form label,.eval-case-selection label{display:grid;gap:7px;font-size:13px;line-height:1.8}.eval-form-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:14px 0}.eval-case-selection{display:grid;gap:10px;margin:18px 0}.eval-modal :deep(.n-card__content){max-height:80dvh;overflow-y:auto}.eval-panel a{color:var(--accent);text-decoration:none}.eval-panel a:hover{text-decoration:underline}
@media(max-width:900px){.eval-metrics{grid-template-columns:repeat(3,minmax(0,1fr))}.eval-trial-detail{grid-template-columns:1fr}.eval-event-panel{grid-column:auto}.eval-heading,.eval-section-heading{align-items:flex-start;flex-wrap:wrap}.eval-dataset{align-items:flex-start;flex-direction:column}.eval-panel{padding:14px}}
@media(max-width:480px){.eval-metrics{grid-template-columns:1fr 1fr}.eval-form-grid{grid-template-columns:1fr}.eval-heading h2{font-size:20px}.eval-detail-title h3{font-size:16px}.eval-scope{padding:12px}.eval-metrics article{padding:14px 10px}.eval-metrics strong{font-size:20px}.eval-actions{gap:8px}}
.eval-review-navigation{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:20px}.eval-review-navigation p{font-size:13px;color:var(--text-muted);margin:0;line-height:1.8}.eval-trial-detail{grid-template-columns:minmax(0,1fr) 280px;align-items:start}@media(max-width:900px){.eval-trial-detail{grid-template-columns:minmax(0,1fr)}}
</style>
