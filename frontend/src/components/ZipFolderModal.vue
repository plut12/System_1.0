<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { NButton, NModal, NPagination, NTag, useMessage } from 'naive-ui'
import { Copy, Download, RefreshCw } from 'lucide-vue-next'
import { listFolders, prepareFolders, previewFolder, publishFolder, retryFolder, downloadSource,
  type ZipFolder, type ZipPlan, type PreparePlan } from '../api/zipFolders'

const props = defineProps<{ agentId?: string }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const toast = useMessage()
const states = { ready: '文件就绪', queued: '正在生成', failed: '写入失败', conflict: '需要核对', unbound: '尚未生成', off: '未配置目录' }
const actions = { added: '新增', removed: '移除', modified: '修改' }
const labels: Record<string,string> = { name: '名称', description: '描述', subtitle: '副标题', category: '分类',
  tags: '标签', examples: '推荐问题', abilities: '能力', icon: '图标', instructions: '角色指令' }
const rows = shallowRef<ZipFolder[]>([]), active = ref(props.agentId || ''), page = ref(1), total = ref(0)
const current = computed(() => rows.value.find(i => i.agent_id === active.value))
const preparing = shallowRef<PreparePlan>(), plan = shallowRef<ZipPlan>(), review = shallowRef<ZipPlan>()
const resolved = ref<Record<string,string>>({}), message = ref(''), loading = ref(false), busy = ref(false)
const input = ref<HTMLInputElement>()
const missing = computed(() => rows.value.filter(i => i.state === 'unbound').map(i => i.agent_id))
const controller = new AbortController()
const signal = controller.signal
let timer = 0, epoch = 0, request = ''
const title = computed(() => preparing.value ? '核对生成范围' : review.value ? '核对专家版本' : 'ZIP 导入专家 · 本地文件')
const unresolved = computed(() => review.value?.conflicts.some(k => !resolved.value[k]))

function stop() { window.clearTimeout(timer); epoch++; loading.value = false }
function later() { if (!signal.aborted && !busy.value && !review.value && !preparing.value) timer = window.setTimeout(refresh, 5000) }
async function refresh() {
  stop()
  if (busy.value || review.value || preparing.value) return
  const n = epoch
  loading.value = true
  try {
    const data = await listFolders(page.value, props.agentId, signal)
    if (n !== epoch) return
    total.value = data.total
    rows.value = data.items
    if (!current.value) active.value = data.items[0]?.agent_id || ''
    const row = current.value
    const info = row?.state === 'ready' && !row.needs_copy ? await previewFolder(row.agent_id, false, signal) : undefined
    if (n !== epoch) return
    plan.value = info
    message.value = ''
  } catch (e) {
    if (n === epoch) { plan.value = undefined; message.value = (e as Error).message }
  } finally {
    if (n === epoch) { loading.value = false; later() }
  }
}
function select(id: string) { active.value = id; plan.value = undefined; message.value = ''; void refresh() }
function reset() { preparing.value = undefined; review.value = undefined; resolved.value = {}; plan.value = undefined }
async function run(fn: () => Promise<void>) {
  if (busy.value) return
  stop()
  busy.value = true
  message.value = ''
  try { await fn() }
  catch (e) { message.value = (e as Error).message }
  finally {
    busy.value = false
    if (!preparing.value && !review.value && !message.value) void refresh()
    else later()
  }
}
function prepare(ids: string[], copy = false) {
  void run(async () => { preparing.value = await prepareFolders(ids, copy) })
}
function confirmPrepare() {
  const data = preparing.value
  if (!data) return
  void run(async () => {
    const result = await prepareFolders(data.items.map(i => i.agent_id), data.items.some(i => i.action === 'copy'), data.digest)
    toast.success('已提交 ' + result.queued + ' 个目录任务，专家版本保持不变')
    reset()
  })
}
function check(restore: boolean) {
  if (!current.value) return
  const id = active.value
  void run(async () => {
    const data = await previewFolder(id, restore, signal)
    if (!restore && data.digest !== plan.value?.digest) { plan.value = data; throw new Error('文件或定义发生变化，请重新核对') }
    request = crypto.randomUUID()
    resolved.value = {}
    review.value = plan.value = data
  })
}
function publish() {
  const data = review.value
  if (!data || unresolved.value) return
  void run(async () => {
    const result = await publishFolder(data, request, resolved.value)
    toast.success(data.name + ' 已发布第 ' + result.release_no + ' 版')
    reset()
    emit('changed')
  })
}
async function copyPath(path: string) {
  try { await navigator.clipboard.writeText(path); toast.success('已复制本机路径') }
  catch { input.value?.select(); toast.info('已选中路径，请手动复制') }
}
onMounted(refresh)
onBeforeUnmount(() => { stop(); controller.abort() })
</script>

<template>
  <NModal show preset="card" :title="title" style="width:min(960px,calc(100vw - 24px))"
    :closable="!busy" :mask-closable="!busy" :close-on-esc="!busy" @update:show="v => !v && !busy && emit('close')">
    <section class="zip" aria-label="ZIP 专家本地文件">
      <p v-if="message" class="error" role="alert">{{ message }}</p>
      <template v-if="preparing">
        <p>只生成本地文件，不改变专家定义或发布版本。新副本会成为新的编辑目录，上一份文件原样保留。</p>
        <div v-for="entry in preparing.items" :key="entry.agent_id" class="panel">
          <b>{{ entry.name }} · v{{ entry.version }}</b> · {{ entry.file_count }} 个文件
          <code>{{ entry.directory }}</code>
        </div>
      </template>
      <template v-else>
        <div v-if="!review" class="bar">
          <select v-if="!agentId && rows.length" aria-label="选择导入专家" :value="active" :disabled="busy" @change="select(($event.target as HTMLSelectElement).value)">
            <option v-for="row in rows" :key="row.agent_id" :value="row.agent_id">{{ row.name }} · {{ states[row.state] }}</option>
          </select>
          <NPagination v-if="total > 50" v-model:page="page" :item-count="total" :page-size="50" @update:page="() => select('')" />
          <NButton size="small" :loading="loading" :disabled="busy" @click="refresh"><RefreshCw :size="14" />刷新预览</NButton>
          <NButton v-if="!agentId && missing.length > 1" size="small" :disabled="busy" @click="prepare(missing)">补齐本页 {{ missing.length }} 项</NButton>
        </div>
        <p v-if="!current && !loading && !message">当前没有可管理的 ZIP 导入专家。</p>
        <template v-if="current">
          <div class="bar">
            <strong>{{ current.name }}</strong><span>v{{ current.version }}</span>
            <NTag size="small">{{ current.needs_copy ? '已有其他修订' : states[current.state] }}</NTag>
            <span>{{ current.published ? '已发布' : '尚未发布' }}</span>
            <NButton v-if="!review" text :disabled="busy" @click="downloadSource(current).catch(e => toast.error(e.message))"><Download :size="15" />下载原包</NButton>
          </div>
          <div v-if="current.directory" class="bar">
            <input ref="input" readonly aria-label="本机专家目录" :value="current.directory" />
            <NButton size="small" @click="copyPath(current.directory)"><Copy :size="14" />复制路径</NButton>
          </div>
          <p v-if="current.error" class="error">{{ current.error }}</p>
          <div v-if="!review" class="bar">
            <NButton v-if="current.state === 'unbound'" type="primary" :disabled="busy" @click="prepare([active])">生成本地目录</NButton>
            <NButton v-if="current.state === 'failed'" :disabled="busy" @click="run(async () => { await retryFolder(active) })">重试写入</NButton>
            <NButton v-if="current.needs_copy || current.state === 'conflict' || (current.state === 'ready' && !plan && !!message)"
              :disabled="busy" @click="prepare([active], true)">生成独立副本</NButton>
            <NButton v-if="plan && plan.original_id !== current.package_id" :disabled="busy" @click="check(true)">核对恢复原版</NButton>
          </div>
          <p v-if="current.state === 'off'">当前部署未配置本组织的 ZIP 目录。可下载原包，待配置后再生成本地目录。</p>
          <template v-if="plan">
            <p v-if="!review">在本机编辑 plugin.json、agents/*.md 或 skills/，这里每 5 秒刷新。保存文件不会自动发布。</p>
            <p v-else class="notice">仅发布 {{ current.name }} · v{{ plan.target_version }}，已暂停刷新。{{ plan.restore ? '将恢复首次绑定的专家内容，本地文件保持原样。' : '' }}未绑定版本的历史会话可能在下一轮使用新定义。</p>
            <p v-for="warning in plan.warnings" :key="warning" class="notice">{{ warning }}</p>
            <p v-for="blocker in plan.blockers" :key="blocker" class="error">{{ blocker }}</p>
            <div class="panel">
              <b>{{ plan.changes.length ? plan.changes.length + ' 个文件有变化' : '文件无变化' }}</b>
              <details v-for="file in plan.changes" :key="file.path">
                <summary>{{ actions[file.action] }} · {{ file.path }}</summary>
                <small>{{ file.before?.size ?? '—' }} → {{ file.after?.size ?? '—' }} B</small>
                <pre v-if="file.diff">{{ file.diff }}</pre>
                <code v-else>{{ file.before?.sha256 || '—' }} → {{ file.after?.sha256 || '—' }}</code>
              </details>
              <details><summary>全部文件（{{ plan.files.length }}）</summary><code v-for="file in plan.files" :key="file">{{ file }}</code></details>
            </div>
            <div class="panel">
              <b>角色与运行范围</b>
              <p v-for="role in plan.roles" :key="role.name">{{ role.name }} · 预载 {{ role.preloads.join('、') || '无' }}</p>
              <p>包内技能 · {{ plan.private_skills.join('、') || '无' }}</p>
              <p>公共技能 · {{ plan.public_skills.join('、') || '无' }}</p>
              <p>允许的工具 · {{ plan.tools.join('、') || '无' }}</p>
              <details><summary>查看文件解析后的专家配置</summary>
                <div v-for="(value, key) in plan.proposed" :key="key"><strong>{{ labels[key] || key }}</strong><pre>{{ value }}</pre></div>
              </details>
            </div>
            <div v-for="(field,k) in plan.fields" :key="k" class="panel">
              <strong>{{ labels[k] || k }}</strong>
              <details><summary>基准内容</summary><pre>{{ field.base }}</pre></details>
              <div class="columns"><div>当前定义<pre>{{ field.current }}</pre></div><div>本地文件<pre>{{ field.local }}</pre></div></div>
              <label v-if="review && plan.conflicts.includes(k)">两边均有修改
                <select v-model="resolved[k]"><option disabled value="">请选择</option><option value="local">使用本地</option><option value="current">保留后台</option></select>
              </label>
              <p v-else-if="plan.conflicts.includes(k)" class="notice">两边均有修改，请在核对时选择。</p>
              <p v-else>{{ JSON.stringify(field.effective) === JSON.stringify(field.current) ? '保留当前定义' : '采用文件中的修改' }}</p>
            </div>
          </template>
        </template>
      </template>
    </section>
    <template #footer>
      <div class="bar end">
        <NButton v-if="review || preparing" :disabled="busy" @click="reset(); refresh()">返回预览</NButton>
        <NButton v-else :disabled="busy" @click="emit('close')">关闭</NButton>
        <NButton v-if="preparing" type="primary" :loading="busy" @click="confirmPrepare">确认生成目录</NButton>
        <NButton v-else-if="review" type="primary" :loading="busy" :disabled="!review.can_publish || unresolved" @click="publish">{{ review.published ? '发布该专家新版' : '首次发布该专家' }}</NButton>
        <NButton v-else-if="plan" type="primary" :disabled="!plan.can_publish || loading || busy" @click="check(false)">核对文件变更</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.zip { display:grid; gap:14px; max-height:65dvh; overflow:auto; overflow-wrap:anywhere; padding:2px 6px; grid-template-columns:minmax(0,1fr) }
.bar { display:flex; align-items:center; flex-wrap:wrap; gap:10px }
.end { justify-content:flex-end }
.bar input, select { font:inherit; color:inherit; border:1px solid var(--border); background:var(--surface-sunken); border-radius:7px; padding:7px; max-width:100% }
.bar input { flex:1; min-width:120px }
.panel { border:1px solid var(--border); border-radius:10px; padding:14px; display:grid; gap:8px; grid-template-columns:minmax(0,1fr) }
.notice,.error { padding:10px; border-radius:8px; background:rgba(203,137,31,.12) }
.error { color:var(--danger,#ba4538) }
p { margin:0 }
summary { cursor:pointer }
pre,code { display:block; white-space:pre-wrap; overflow-wrap:anywhere; font-size:13px; line-height:1.6; margin:6px 0; padding:8px; background:var(--surface-sunken); max-height:230px; overflow:auto }
.columns { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px }
@media(max-width:650px){.columns{grid-template-columns:minmax(0,1fr)}}
</style>
