<!-- 按用途维护模型配置、默认模型和连接测试，在页面展示测试状态与用时。 -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { NButton, NDropdown, NModal, NSpin, NTag, useDialog, useMessage } from 'naive-ui'
import { CircleCheck, Link2, Pencil, Plus, RefreshCw, SlidersHorizontal, MoreHorizontal, TriangleAlert } from 'lucide-vue-next'
import { api } from '../api/client'
import { modelTypes, streamModelTest, type ModelConfig, type ModelTestResult, type ModelType } from '../api/models'
import ModelEditorDialog from '../components/ModelEditorDialog.vue'

const toast = useMessage(), dialog = useDialog()
const rows = ref<ModelConfig[]>([]), kind = ref<ModelType>('chat'), loading = ref(false), error = ref('')
const editorOpen = ref(false), editing = ref<ModelConfig | null>(null), mutating = ref<string | null>(null)
const testOpen = ref(false), testing = ref(false), testModel = ref<ModelConfig | null>(null)
const testResult = ref<ModelTestResult | null>(null), testError = ref('')
const testTimeout = ref(180), testElapsed = ref(0)
const testStatus = ref(''), partialReply = ref(''), testCancelled = ref(false)
let testController: AbortController | undefined
/** timingRows: 只展示服务端实际提供的数值耗时，缺失指标不补成零。 */
const timingRows = computed(() => {
  const data = testResult.value?.diagnostics
  if (!data) return []
  const rows: [string, number | undefined][] = [['模型准备（含调度 / 加载）', data.prepare_ms], ['输入处理', data.prompt_eval_ms],
    ['生成', data.generation_ms], ['服务内等待及其他', data.other_ms]]
  return rows.filter(/** 剔除缺失或非数值诊断，避免把未知耗时显示为零。 */ (row): row is [string, number] => typeof row[1] === 'number')
})
/** 将诊断毫秒值转换为易读单位，不把网络全程误标为模型纯生成时间。 */
function duration(ms: number) { return ms >= 1000 ? `${(ms / 1000).toFixed(2)} 秒` : `${Math.round(ms)} ms` }
let elapsedTimer: ReturnType<typeof setInterval> | undefined
/** visible: 筛选当前用途的模型配置，避免不同协议用途混在同一列表。 */
const visible = computed(() => rows.value.filter(/** 只保留指定用途的模型，不能将嵌入或重排配置当作普通对话模型。 */ row => row.model_type === kind.value))
/** label: 从模型用途目录取得当前标签名称。 */
const label = computed(() => modelTypes.find(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ type => type.value === kind.value)?.label)
let epoch = 0, testEpoch = 0
/** 按用途和页码读取模型配置，不获取已保存密钥原值。 */
async function load() {
  const current = ++epoch
  loading.value = true; error.value = ''
  try {
    const data = await api<{ items: ModelConfig[]; test_timeout_seconds?: number }>('/model-configs')
    if (current === epoch) { rows.value = data.items; testTimeout.value = data.test_timeout_seconds ?? 180 }
  }
  catch (e) { if (current === epoch) error.value = (e as Error).message }
  finally { if (current === epoch) loading.value = false }
}
/** 打开新增或编辑弹窗，密钥字段由编辑组件建立空白副本。 */
function edit(model: ModelConfig | null = null) { editing.value = model; editorOpen.value = true }
/** 把服务端返回的模型结果同步到当前列表，再按需要重新加载分页。 */
function saved(model: ModelConfig) {
  rows.value = [...rows.value.filter(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ row => row.id !== model.id).map(/** 更新同用途默认模型的展示状态，其他用途的默认项保持各自独立。 */ row => ({ ...row,
    is_default: row.model_type === model.model_type && model.is_default ? false : row.is_default })), model]
  kind.value = model.model_type
  void load()
}
/** 请求后端切换当前用途默认模型，界面根据真实结果刷新。 */
async function setDefault(model: ModelConfig) {
  if (mutating.value) return
  mutating.value = model.id
  try { const data = await api<ModelConfig>(`/model-configs/${model.id}/default`, { method: 'POST' }); saved(data); toast.success('默认模型已更新') }
  catch (e) { toast.error((e as Error).message) }
  finally { mutating.value = null }
}
/** 展示模型删除确认，保留历史引用限制由后端统一检查。 */
function remove(model: ModelConfig) {
  dialog.warning({ title: '删除模型？', content: `将删除“${model.name}”及保存的密钥。${model.is_default ? '删除后需重新选择此分类的默认模型。' : ''}`, positiveText: '删除', negativeText: '取消', onPositiveClick: /** 确认后删除指定配置并刷新列表，依赖冲突时显示服务端安全错误。 */ async () => {
    mutating.value = model.id
    try { await api(`/model-configs/${model.id}`, { method: 'DELETE' }); rows.value = rows.value.filter(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ row => row.id !== model.id); toast.success('模型配置已删除') }
    catch (e) { toast.error((e as Error).message); return false }
    finally { mutating.value = null }
  } })
}
/** 为选中模型启动可取消的真实测试流，分开展示服务连通、首段输出和最终结果。 */
async function test(model: ModelConfig) {
  if (testing.value) return
  const current = ++testEpoch
  const controller = new AbortController()
  testController = controller
  testModel.value = model; testResult.value = null; testError.value = ''; testOpen.value = true; testing.value = true
  partialReply.value = ''; testCancelled.value = false; testStatus.value = '正在发起模型调用…'
  testElapsed.value = 0
  const started = Date.now()
  clearInterval(elapsedTimer)
  elapsedTimer = setInterval(/** 周期更新显示用日期或等待时长，不把计时器经过时间当作模型实际生成进度。 */ () => { testElapsed.value = Math.floor((Date.now() - started) / 1000) }, 1000)
  const deadline = setTimeout(/** 到达本次测试预算后中止连接，不能无限等待上游。 */ () => controller.abort(), (testTimeout.value + 15) * 1000)
  try {
    const data = model.model_type === 'chat'
      ? await streamModelTest(model.id, controller.signal, /** 按本次测试代次同步真实阶段、首段和输出，关闭弹窗后的旧事件被丢弃。 */ event => {
        if (current !== testEpoch) return
        if (event.type === 'status') testStatus.value = event.message
        else if (event.type === 'delta') { partialReply.value += event.text; testStatus.value = '模型正在输出…' }
      })
      : await api<ModelTestResult>(`/model-configs/${model.id}/test`, { method: 'POST', signal: controller.signal })
    if (current === testEpoch) testResult.value = data
  }
  catch (e) { if (current === testEpoch) testError.value = (e as Error).name === 'AbortError' ? '模型测试等待已结束，未收到完整响应' : (e as Error).message }
  finally {
    clearTimeout(deadline)
    if (current === testEpoch) { testing.value = false; testController = undefined; clearInterval(elapsedTimer) }
  }
}
/** 中止本次测试连接及计时器，防止关闭弹窗后继续消费输出。 */
function cancelTest() {
  if (!testing.value) return
  ++testEpoch; testController?.abort(); testController = undefined
  testing.value = false; testCancelled.value = true; clearInterval(elapsedTimer)
}
watch(testOpen, /** 测试弹窗关闭时立即中止本次流和计时器，旧结果不得写入已关闭页面。 */ open => { if (!open) cancelTest() })
/** 处理用途标签的键盘切换，重置分页并关闭不再适用的测试状态。 */
function changeTab(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const index = modelTypes.findIndex(/** 按稳定标识匹配或排除当前目标，避免标题重名造成错选。 */ type => type.value === kind.value)
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? 2 : (index + (event.key === 'ArrowRight' ? 1 : 2)) % 3
  kind.value = modelTypes[target]!.value
  document.getElementById(`model-tab-${kind.value}`)?.focus()
}
onMounted(load)
onUnmounted(/** 组件卸载时取消所属观察、订阅或计时资源，并阻止旧异步响应继续写入页面。 */ () => { ++epoch; cancelTest(); ++testEpoch; clearInterval(elapsedTimer) })
</script>

<template>
  <section class="content-page model-library-page">
    <div class="page-heading model-library-heading"><div><h1>模型库</h1><p>统一配置对话、嵌入和检索重排序模型</p></div><div class="row-actions"><NButton quaternary :disabled="loading" aria-label="刷新模型库" @click="load"><template #icon><RefreshCw :size="17" /></template></NButton><NButton type="primary" @click="edit()"><template #icon><Plus :size="19" /></template>添加模型</NButton></div></div>
    <div class="model-library-tabs" role="tablist" aria-label="模型分类" @keydown="changeTab"><button v-for="type in modelTypes" :id="`model-tab-${type.value}`" :key="type.value" type="button" role="tab" :aria-selected="kind === type.value" :tabindex="kind === type.value ? 0 : -1" :aria-controls="`model-panel-${type.value}`" :class="{ selected: kind === type.value }" @click="kind = type.value">{{ type.label }}</button></div>
    <p v-if="error" class="inline-error">{{ error }} <NButton text @click="load">重试</NButton></p>
    <NSpin :show="loading"><div :id="`model-panel-${kind}`" role="tabpanel" :aria-labelledby="`model-tab-${kind}`">
      <div v-if="visible.length" class="model-library-grid">
        <article v-for="model in visible" :key="model.id" class="model-library-card" :aria-label="model.name">
          <h2 :title="model.name">{{ model.name }}</h2>
          <div class="model-library-badges"><NTag v-if="model.is_default" type="info" size="small" :bordered="false">默认</NTag><NTag type="info" size="small" class="model-provider-tag">{{ model.provider === 'ollama' ? 'Ollama' : 'API' }}</NTag><NTag v-if="!model.is_enabled" size="small" :bordered="false">已停用</NTag></div>
          <dl class="model-library-details"><div><dt>模型</dt><dd :title="model.model_name">{{ model.model_name }}</dd></div><div><dt>地址</dt><dd :title="model.base_url">{{ model.base_url }}</dd></div><div v-if="model.provider === 'api' || model.has_api_key"><dt>密钥</dt><dd>{{ model.has_api_key ? 'API Key 已配置' : '未配置 API Key' }}</dd></div></dl>
          <div class="model-library-actions"><NButton secondary type="primary" :disabled="!model.is_enabled || testing" @click="test(model)"><template #icon><Link2 :size="15" /></template>测试</NButton><NButton secondary :disabled="!!mutating" @click="edit(model)"><template #icon><Pencil :size="15" /></template>编辑</NButton><NDropdown trigger="click" :options="[{ label: model.is_default ? '当前默认' : '设为默认', key: 'default', disabled: model.is_default || !model.is_enabled || !!mutating }, { label: '删除模型', key: 'delete', disabled: !!mutating }]" @select="/* 按菜单动作设置默认模型或进入删除流程。 */ key => key === 'default' ? setDefault(model) : remove(model)"><NButton secondary :disabled="!!mutating" :aria-label="`${model.name}的更多操作`"><MoreHorizontal :size="17" />更多</NButton></NDropdown></div>
        </article>
      </div>
      <div v-else-if="!loading && !error" class="model-library-empty"><SlidersHorizontal :size="32" :stroke-width="1.4" /><h2>还没有{{ label }}</h2><p>添加 Ollama 本地模型或 API 服务，保存后即可测试调用。</p><NButton type="primary" secondary @click="edit()"><template #icon><Plus :size="16" /></template>添加模型</NButton></div>
    </div></NSpin>
    <ModelEditorDialog v-model:show="editorOpen" :model="editing" :initial-type="kind" @saved="saved" />
    <NModal v-model:show="testOpen" preset="card" title="模型测试" class="form-modal model-test-modal" :style="{ width: '560px' }">
      <div class="model-test-heading"><strong>{{ testModel?.name }}</strong><span>{{ testModel?.provider === 'ollama' ? 'Ollama' : 'API' }}</span></div>
      <div v-if="testing" class="model-test-pending"><NSpin size="small" /><p role="status">{{ testStatus }}</p><span aria-live="polite">已等待 {{ testElapsed }} 秒，响应等待上限 {{ testTimeout }} 秒。</span><p class="model-test-wait-hint">服务可达与生成成功会分别确认；可以取消本次测试。</p><p v-if="partialReply" class="model-test-reply">{{ partialReply }}</p></div>
      <p v-else-if="testCancelled" role="status" class="model-test-wait-hint">本次测试已取消，已停止等待模型响应。</p>
      <div v-else-if="testError" class="model-test-failure" role="alert"><TriangleAlert :size="22" /><div><strong>测试失败</strong><p>{{ testError }}</p></div></div>
      <div v-else-if="testResult" class="model-test-success"><div class="model-test-status"><CircleCheck :size="21" /><strong>{{ testResult.summary }}</strong><span>{{ testResult.latency_ms }} ms</span></div><p v-if="testResult.first_content_ms !== undefined" class="model-test-first-content">首段输出 {{ duration(testResult.first_content_ms) }}</p><p v-if="testResult.reply" class="model-test-reply">{{ testResult.reply }}</p>
        <div v-if="timingRows.length" class="model-test-timing"><dl><div v-for="[name, ms] in timingRows" :key="name"><dt>{{ name }}</dt><dd>{{ duration(ms) }}</dd></div></dl><p>本次请求上下文 {{ testResult.diagnostics?.requested_context.toLocaleString() }} tokens<span v-if="testResult.diagnostics?.output_tokens !== undefined"> · 输出 {{ testResult.diagnostics.output_tokens }} tokens</span></p><p>服务内等待包含推理槽位等待等开销，不能单独等同于网络延迟。</p></div>
        <p v-if="testResult.dimensions" class="model-test-dimensions">返回向量维度 <strong>{{ testResult.dimensions }}</strong></p><div v-if="testResult.results" class="model-test-scores"><div v-for="row in testResult.results" :key="row.index"><span>测试文档 {{ row.index + 1 }}</span><strong>{{ row.relevance_score.toFixed(4) }}</strong></div><p v-if="testResult.method === 'llm_scoring'">本次使用 Ollama 对话模型进行相关性评分。</p></div></div>
      <div class="modal-actions"><NButton v-if="testing" @click="cancelTest">取消测试</NButton><NButton v-if="!testing && (testError || testCancelled) && testModel" @click="test(testModel)">重试</NButton><NButton @click="testOpen = false">关闭</NButton></div>
    </NModal>
  </section>
</template>

<style scoped>
.model-library-actions{display:flex;flex-wrap:wrap}.model-library-actions :deep(.n-button){flex:1;min-width:70px}
</style>
