<!-- 通过独立文稿表单提交生成需求，订阅执行进度并支持重试和下载文稿。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NForm, NFormItem, NInput, NInputNumber, NSelect, useMessage } from 'naive-ui'
import { FilePenLine, FileDown, Plus, RefreshCw, Square, Check, Circle, LoaderCircle } from 'lucide-vue-next'
import { ApiError, authorizedFetch, formatTime, formatBytes } from '../../api/client'
import { agentEvents, generateManuscript, manuscriptOptions, manuscriptHistory, manuscriptDetail, retryManuscript, stopManuscript, type ManuscriptBrief, type ManuscriptOptions, type ManuscriptRun } from '../../api/agents'
import MarkdownReply from '../../components/MarkdownReply.vue'

const route = useRoute(), router = useRouter(), toast = useMessage()
const options = ref<ManuscriptOptions | null>(null), selected = ref<ManuscriptRun | null>(null), history = ref<ManuscriptRun[]>([])
const loading = ref(false), sending = ref(false), error = ref(''), streamNote = ref(''), mobileTab = ref('brief'), page = ref(1), total = ref(0)
const form = ref<ManuscriptBrief>({ model_config_id: '', title: '', requirements: '', kind: 'report', audience: '相关工作负责人', tone: 'formal', target_length: 1800, reference_text: '' })
const statuses: Record<string, string> = { queued: '等待执行', running: '执行中', completed: '已完成', failed: '未完成', cancelled: '已停止' }
const toneOptions = [{ value: 'formal', label: '正式严谨' }, { value: 'concise', label: '简洁直接' }, { value: 'accessible', label: '通俗易读' }]
/** modelOptions: 由专家选项生成模型下拉列表并标记默认项。 */
const modelOptions = computed(() => options.value?.models.map(/** 更新同用途默认模型的展示状态，其他用途的默认项保持各自独立。 */ m => ({ value: m.id, label: m.name + (m.is_default ? ' · 默认' : '') })) || [])
/** active: 判断当前选中运行是否仍处于排队或执行阶段。 */
const active = computed(() => selected.value && ['queued', 'running'].includes(selected.value.status))
const showWritingForm = computed(() => !!options.value && !options.value.agent_retired)
/** canSubmit: 综合导出就绪、模型、必填输入和活动任务状态决定能否提交。 */
const canSubmit = computed(() => !!options.value?.can_create && options.value.export_ready && !!form.value.model_config_id && !!form.value.title.trim() && !!form.value.requirements.trim())
let controller: AbortController | null = null, sequence = 0, generation = 0, timer: ReturnType<typeof setInterval> | null = null
let pendingPayload = '', pendingRequest = ''

/** 分页加载独立文稿工作台的本人运行历史。 */
async function loadHistory() {
  const data = await manuscriptHistory(page.value)
  history.value = page.value === 1 ? data.items : [...history.value, ...data.items]; total.value = data.total
}
/** 重新读取文稿选项、可用模型和能力状态，不自行假定 Worker 已上线。 */
async function refresh() {
  try {
    try { options.value = await manuscriptOptions() }
    catch (e) {
      if (!(e instanceof ApiError && e.code === 'AGENT_UNAVAILABLE')) throw e
      options.value = null
    }
    if (!form.value.model_config_id) form.value.model_config_id = options.value?.models[0]?.id || ''
    page.value = 1; await loadHistory()
    if (selected.value) selected.value = await manuscriptDetail(selected.value.run_id)
  } catch (e) { error.value = (e as Error).message }
}
/** 以查询参数切换当前运行，保留浏览器刷新与前进后退恢复能力。 */
async function choose(id?: string) { await router.replace({ path: '/agents/manuscript', query: id ? { run: id } : {} }) }
/** 加载指定运行详情并复原表单与检查点，旧请求由代次检查隔离。 */
async function loadRun(id: string) {
  const turn = ++generation
  controller?.abort(); controller = null; streamNote.value = ''; loading.value = true; error.value = ''
  try {
    const run = await manuscriptDetail(id)
    if (turn !== generation) return
    selected.value = run; sequence = run.event_sequence
    if (run.brief) form.value = { ...run.brief, model_config_id: run.model_config_id }
    if (['queued', 'running'].includes(run.status)) void subscribe(run.run_id, turn)
  } catch (e) { if (turn === generation) { selected.value = null; error.value = (e as Error).message } }
  finally { if (turn === generation) loading.value = false }
}
/** 为当前选中运行建立 SSE，按序号恢复事件并拒绝过期页面的回调。 */
async function subscribe(id: string, turn: number) {
  controller = new AbortController()
  try {
    const response = await agentEvents(id, sequence, controller.signal), reader = response.body!.getReader(), decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      buffer = (buffer + decoder.decode(value, { stream: !done })).replace(/\r\n/g, '\n')
      let boundary: number
      while ((boundary = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2)
        const data = frame.split('\n').filter(/** 只保留 SSE 的 data 行，忽略事件注释与其他帧字段。 */ l => l.startsWith('data:')).map(/** 移除 data 前缀并保留多行正文，拼接后再解析单个 SSE 事件。 */ l => l.slice(5).trimStart()).join('\n')
        if (!data || turn !== generation) continue
        const event = JSON.parse(data)
        if (event.type === 'error') throw new Error(event.data.message)
        if (event.sequence <= sequence) continue
        sequence = event.sequence
        if (event.type === 'delta' && selected.value) selected.value.document_markdown = event.data.text
        else if (event.type === 'status') streamNote.value = event.data.message
        else if (['completed', 'failed', 'cancelled'].includes(event.type)) {
          const run = await manuscriptDetail(id)
          if (turn !== generation) return
          selected.value = run; streamNote.value = ''; page.value = 1; await loadHistory()
        }
      }
      if (done || turn !== generation) break
    }
  } catch (e) { if ((e as Error).name !== 'AbortError' && turn === generation) streamNote.value = '进度连接已断开，正在通过状态查询恢复' }
}
/** 校验文稿输入和模型后创建持久运行，再切换详情与事件订阅。 */
async function submit() {
  if (!canSubmit.value || sending.value) return
  sending.value = true; error.value = ''
  try {
    const payload = JSON.stringify(form.value)
    if (payload !== pendingPayload || !pendingRequest) { pendingPayload = payload; pendingRequest = crypto.randomUUID() }
    const run = await generateManuscript({ ...form.value, client_request_id: pendingRequest })
    pendingRequest = ''; pendingPayload = ''
    mobileTab.value = 'result'; await choose(run.run_id); page.value = 1; await loadHistory()
    toast.success('任务已保存，离开页面后仍会继续执行')
  } catch (e) { error.value = (e as Error).message }
  finally { sending.value = false }
}
/** 请求当前文稿取消，保留已生成阶段和可下载历史产物。 */
async function stop() {
  if (!selected.value) return
  try { selected.value = await stopManuscript(selected.value.run_id); await loadHistory() } catch (e) { toast.error((e as Error).message) }
}
/** 继续当前失败运行的剩余阶段，并恢复真实进度订阅。 */
async function retry() {
  if (!selected.value || sending.value) return
  sending.value = true
  try { const run = await retryManuscript(selected.value.run_id); selected.value = run; await loadRun(run.run_id); page.value = 1; await loadHistory() }
  catch (e) { toast.error((e as Error).message) }
  finally { sending.value = false }
}
/** 通过受保护端点下载当前产物，不直接暴露 MinIO 路径。 */
async function download(file: NonNullable<ManuscriptRun['artifacts']>[number]) {
  try {
    const response = await authorizedFetch(`/files/${file.file_id}/download`), url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a'); link.href = url; link.download = file.name; link.click(); setTimeout(/** 下载已触发后释放临时 Blob URL，避免重复下载累积浏览器内存。 */ () => URL.revokeObjectURL(url), 1000)
  } catch (e) { toast.error((e as Error).message) }
}
watch(/** 明确声明本监听器的响应式来源，只跟踪相关字段而非整个表单或路由对象。 */ () => route.query.run, /** 运行查询参数变化时终止旧订阅并恢复目标任务，无运行时清空详情。 */ value => {
  if (typeof value === 'string') void loadRun(value)
  else { ++generation; controller?.abort(); selected.value = null; loading.value = false; streamNote.value = ''; form.value.title = ''; form.value.requirements = ''; form.value.reference_text = '' }
}, { immediate: true })
onMounted(/** 挂载时恢复当前模块数据并启动状态或日期轮询，卸载路径负责清理计时器。 */ async () => {
  await refresh()
  timer = setInterval(/** 只轮询仍活动的持久运行，并以请求代次或忙碌标志防止重复刷新。 */ async () => {
    if (!selected.value || !active.value) return
    const id = selected.value.run_id, turn = generation
    try {
      const run = await manuscriptDetail(id)
      if (turn === generation) {
        selected.value = run
        if (!['queued', 'running'].includes(run.status)) { controller?.abort(); streamNote.value = ''; page.value = 1; await loadHistory() }
      }
    } catch { /* SSE 或手动刷新仍可恢复；不重提模型任务。 */ }
  }, 3000)
})
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => { ++generation; controller?.abort(); if (timer) clearInterval(timer) })
</script>

<template>
  <section class="agent-page">
    <header class="agent-heading"><div class="agent-heading-title"><FilePenLine :size="26" /><div><h1>{{ showWritingForm ? '文稿生成' : '历史文稿' }}</h1><p v-if="showWritingForm">从写作要求到完整文稿，导出可编辑 DOCX 与 PDF。</p></div></div><NButton v-if="showWritingForm" @click="choose()"><Plus :size="16" /> 新建文稿</NButton></header>
    <div v-if="error" role="alert" class="agent-error">{{ error }}</div>
    <nav class="agent-mobile-tabs" aria-label="文稿面板"><button :class="{ active: mobileTab === 'brief' }" @click="mobileTab = 'brief'">{{ showWritingForm ? '写作要求' : '我的文稿' }}</button><button :class="{ active: mobileTab === 'result' }" @click="mobileTab = 'result'">文稿与进度</button></nav>
    <div class="agent-workspace">
      <aside class="agent-brief" :class="{ 'mobile-hidden': mobileTab !== 'brief' }">
        <div v-if="showWritingForm" class="agent-form-title"><h2>写作要求</h2><span>仅自己可见</span></div>
        <NForm v-if="showWritingForm" label-placement="top" @submit.prevent="submit">
          <NFormItem label="文稿标题" required><NInput v-model:value="form.title" placeholder="例如 项目阶段工作总结" :maxlength="120" :input-props="{ 'aria-label': '文稿标题' }" /></NFormItem>
          <div class="agent-field-pair"><NFormItem label="文稿类型"><NSelect v-model:value="form.kind" :options="options?.kinds || []" :input-props="{ role: 'combobox', 'aria-label': '文稿类型' }" filterable /></NFormItem><NFormItem label="表达风格"><NSelect v-model:value="form.tone" :options="toneOptions" :input-props="{ role: 'combobox', 'aria-label': '表达风格' }" filterable /></NFormItem></div>
          <NFormItem label="写作要求" required><NInput v-model:value="form.requirements" type="textarea" placeholder="说明写作目的、重点内容、结构要求和应避免的内容。" :autosize="{ minRows: 4, maxRows: 10 }" :maxlength="6000" show-count :input-props="{ 'aria-label': '写作要求' }" /></NFormItem>
          <div class="agent-field-pair"><NFormItem label="目标读者"><NInput v-model:value="form.audience" :maxlength="200" :input-props="{ 'aria-label': '目标读者' }" /></NFormItem><NFormItem label="期望字数"><NInputNumber v-model:value="form.target_length" :min="300" :max="6000" :step="100" :input-props="{ 'aria-label': '期望字数' }" /></NFormItem></div>
          <details class="agent-reference"><summary>参考材料 <span>可选</span></summary><NInput v-model:value="form.reference_text" type="textarea" placeholder="粘贴需要使用的事实、数据或原始材料。请勿填写密码、密钥。" :autosize="{ minRows: 5, maxRows: 12 }" :maxlength="12000" show-count :input-props="{ 'aria-label': '参考材料' }" /><p>只使用本次填写的材料；尚未连接知识库。</p></details>
          <NFormItem label="写作模型" required><NSelect v-model:value="form.model_config_id" :options="modelOptions" placeholder="选择已启用的对话模型" :input-props="{ role: 'combobox', 'aria-label': '写作模型' }" filterable /></NFormItem>
          <p v-if="options && !options.worker_online" class="agent-warning">后台处理服务未在线，已提交任务将在服务恢复后执行。</p>
          <p v-if="options && !options.export_ready" class="agent-warning">中文 PDF 字体未就绪，请联系管理员配置后再生成。</p>
          <p v-if="options && !options.can_create" class="agent-warning">生成文稿需要智能体与文件读写权限。</p>
          <NButton type="primary" block :disabled="!canSubmit" :loading="sending" @click="submit"><FilePenLine :size="16" /> 开始生成</NButton>
          <p class="agent-form-hint">规划、起草、审校、导出。任务保存在后台，离开页面不影响执行。</p>
        </NForm>
        <section class="agent-history"><div class="agent-history-heading"><h2>我的文稿</h2><button class="icon-button" aria-label="刷新文稿列表" @click="refresh"><RefreshCw :size="15" /></button></div><p v-if="!history.length" class="agent-muted">生成的文稿会保存在这里。</p><button v-for="item in history" :key="item.run_id" class="agent-history-item" :class="{ selected: selected?.run_id === item.run_id }" @click="choose(item.run_id); mobileTab = 'result'"><strong>{{ item.title }}</strong><span><time>{{ formatTime(item.created_at) }}</time><em :class="item.status">{{ statuses[item.status] }}</em></span></button><NButton v-if="history.length < total" size="small" text @click="page++; loadHistory()">加载更多</NButton></section>
      </aside>
      <section class="agent-result" :class="{ 'mobile-hidden': mobileTab !== 'result' }" aria-label="文稿结果">
        <template v-if="selected">
          <div class="agent-result-toolbar"><div><strong>{{ selected.title }}</strong><span>{{ selected.model_name }}</span></div><div class="agent-downloads"><NButton v-for="file in selected.artifacts" :key="file.file_id" :disabled="!file.available" size="small" :title="formatBytes(file.size_bytes)" @click="download(file)"><FileDown :size="15" />{{ file.format.toUpperCase() }}</NButton><NButton v-if="active" size="small" @click="stop"><Square :size="13" />停止任务</NButton><NButton v-else-if="['failed', 'cancelled'].includes(selected.status) && selected.can_retry !== false" size="small" :loading="sending" @click="retry">重试未完成步骤</NButton></div></div>
          <ol class="agent-steps" aria-label="生成步骤"><li v-for="step in selected.steps" :key="step.name" :class="step.status"><Check v-if="step.status === 'completed'" :size="17" /><LoaderCircle v-else-if="step.status === 'running'" class="agent-spinner" :size="17" /><Circle v-else :size="15" /><span>{{ step.label }}</span></li></ol>
          <p v-if="active || streamNote" class="agent-progress" role="status">{{ streamNote || selected.stage_label }}<span v-if="active">可离开页面，稍后从“我的文稿”继续查看。</span></p>
          <div v-if="selected.error_message" role="alert" class="agent-error">{{ selected.error_message }}</div>
          <details v-if="selected.review?.length" class="agent-review"><summary>审校提示（{{ selected.review.length }}）</summary><ul><li v-for="(note, index) in selected.review" :key="index">{{ note }}</li></ul></details>
          <article class="agent-paper" :aria-busy="!!active"><MarkdownReply v-if="selected.document_markdown" :content="selected.document_markdown" /><div v-else class="agent-paper-wait"><FilePenLine :size="36" /><h2>{{ active ? '正在准备文稿' : '暂无正文' }}</h2><p>{{ active ? '提纲与正文通过检查后，将在这里呈现。' : '可查看已保存的任务状态和提纲。' }}</p><ul v-if="selected.outline"><li v-for="(line, index) in selected.outline.sections" :key="index">{{ line }}</li></ul></div></article>
          <p class="agent-result-hint">{{ selected.status === 'completed' ? 'DOCX 和 PDF 使用同一份终稿生成；正式使用前请核验内容。' : '预览会在各阶段完成后更新，最终导出以审校后的正文为准。' }}</p>
        </template>
        <div v-else class="agent-empty"><div class="agent-empty-sheet"><FilePenLine :size="42" /><span /><span /><span /></div><h2>{{ loading ? '正在读取文稿' : showWritingForm ? '让一段想法，成为完整文稿' : '请选择一份历史文稿' }}</h2><p v-if="showWritingForm">填写写作要求，Agent 将整理提纲、起草正文并审校，<br class="agent-desktop-break" />最后生成 DOCX 与 PDF。</p><div v-if="showWritingForm" class="agent-format-labels"><span>报告与方案</span><span>总结与发言稿</span><span>文章与备忘录</span></div></div>
      </section>
    </div>
  </section>
</template>
