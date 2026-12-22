<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { ArrowDown, ArrowUp, Check, History, Plus, RefreshCw, Save } from 'lucide-vue-next'
import { NModal, useMessage } from 'naive-ui'
import { ApiError, formatTime } from '../api/client'
import {
  getLayoutRevisions, getLayoutState, getMemberLayout, previewLayout, publishLayout, saveLayoutDraft,
  type AdminBlock, type Candidate, type Layout, type LayoutPreview, type LayoutState,
  type MemberLayout, type ModuleKey, type Revision, type Surface,
} from '../api/catalogLayouts'
import { hubCategories } from '../api/skillMarket'
import { previewResearchExperts } from '../api/researchExperts'
import { researchAdditions } from '../lib/researchExperts'
import CatalogBlockEditor from '../components/catalog-layout/CatalogBlockEditor.vue'
import CatalogLayoutPreview from '../components/catalog-layout/CatalogLayoutPreview.vue'
import { copy, kinds, kindNames, layoutChanges, modules, newBlock, shift, surfaceNames, uuid } from '../lib/catalogLayoutEditor'
import { useAuth } from '../stores/auth'
import '../styles/catalog-layout-editor.css'

const route = useRoute(), router = useRouter(), auth = useAuth(), toast = useMessage()
const allowed = computed(() => (Object.keys(modules) as ModuleKey[]).filter(m => auth.can(m === 'skills' ? 'skills:use' : 'agents:use')))
const moduleKey = computed(() => allowed.value.find(m => m === route.query.module) ?? allowed.value[0] ?? 'agents')
const surfaces = computed(() => modules[moduleKey.value].surfaces)
const surface = computed(() => surfaces.value.find(s => s === route.query.surface) ?? surfaces.value[0])
const state = ref<LayoutState>()
const layout = ref<Layout>({ mode: 'custom', blocks: [] })
const payload = computed<Layout>(() => layout.value.mode === 'default' ? { mode: 'default', blocks: [] } : layout.value)
const dirty = computed(() => !!state.value && JSON.stringify(state.value.draft) !== JSON.stringify(layout.value))
const changes = computed(() => state.value ? layoutChanges(state.value.current, payload.value) : [])
const active = ref(''), busy = ref(''), failure = ref(''), conflict = ref(false)
const current = ref(false), projection = ref<MemberLayout | null>(null), issues = ref<string[]>([])
const previewBusy = ref(false), previewError = ref(''), previewTick = ref(0)
const history = ref<Revision[]>([]), showHistory = ref(false), historyPage = ref(1)
const review = ref<LayoutPreview>(), reason = ref(''), requestId = ref('')
const sources = ref<{ key: string; name: string }[]>([]), sourceError = ref('')
const hubRows = ref<Candidate[]>([])
const candidates = computed(() => [...state.value?.candidates ?? [], ...hubRows.value])
const groups = computed(() => kinds(surface.value).map(kind => ({
  kind, label: surface.value === 'hub' && kind === 'category' ? '自选专题' : kindNames[kind],
  blocks: layout.value.blocks.filter(b => !b.archived && b.surface === surface.value && b.kind === kind),
})))
const archived = computed(() => layout.value.blocks.filter(b => b.archived && b.surface === surface.value))
const selected = computed(() => groups.value.flatMap(g => g.blocks).find(b => b.id === active.value))
const modalStyle = { width: '640px', maxWidth: 'calc(100vw - 24px)' }
let loadIndex = 0
function selectBlock(id?: unknown) {
  active.value = layout.value.blocks.find(b => b.id === id && !b.archived && b.surface === surface.value)?.id
    || groups.value.flatMap(g => g.blocks)[0]?.id || ''
}
function adopt(next: LayoutState, id: unknown) {
  state.value = next
  layout.value = copy(next.draft)
  issues.value = next.issues
  selectBlock(id)
  failure.value = ''; conflict.value = false
  current.value = false; previewTick.value++
}
function report(e: unknown) {
  failure.value = (e as Error).message
  conflict.value = e instanceof ApiError && e.status === 409 && e.code !== 'LAYOUT_PREVIEW_CHANGED'
}
async function load() {
  const epoch = ++loadIndex
  busy.value = '加载中'; failure.value = ''; conflict.value = false
  state.value = undefined; hubRows.value = []; review.value = undefined; showHistory.value = false
  try {
    const result = await getLayoutState(moduleKey.value)
    if (epoch === loadIndex) adopt(result, route.query.block)
  } catch (e) { if (epoch === loadIndex) report(e) }
  finally { if (epoch === loadIndex) busy.value = '' }
}
async function loadSources() {
  sourceError.value = ''
  try { sources.value = (await hubCategories()).items }
  catch (e) { sourceError.value = (e as Error).message }
}
watch(moduleKey, load, { immediate: true })
watch([surface, () => route.query.block], () => {
  selectBlock(route.query.block)
  if (surface.value === 'hub' && !sources.value.length) void loadSources()
}, { immediate: true })

// 按当前身份获取实际投影，快速编辑时丢弃已过期的返回。
watch([state, layout, current, previewTick], (_, __, cleanup) => {
  projection.value = null; previewError.value = ''
  if (!state.value) return
  previewBusy.value = true
  let cancelled = false
  const timer = window.setTimeout(async () => {
    try {
      if (current.value) {
        const published = await getMemberLayout(moduleKey.value)
        if (!cancelled) projection.value = published
      } else {
        const result = await previewLayout(moduleKey.value, payload.value)
        if (!cancelled) { projection.value = result.preview; issues.value = result.issues }
      }
    } catch (e) {
      if (!cancelled) { previewError.value = (e as Error).message; issues.value = [] }
    } finally { if (!cancelled) previewBusy.value = false }
  }, current.value ? 0 : 350)
  cleanup(() => { cancelled = true; clearTimeout(timer) })
}, { deep: true })

function discard() {
  return !dirty.value || window.confirm('「' + modules[moduleKey.value].name + '」仍有未保存的修改。确定放弃本次修改？')
}
function leave() {
  if (!auth.user?.is_system_admin || !auth.can('agents:manage') || !auth.can('skills:manage')) return true
  return (!busy.value || busy.value === '加载中') && discard()
}
onBeforeRouteLeave(leave)
onBeforeRouteUpdate(to => to.query.module === route.query.module || (to.query.module || 'agents') === moduleKey.value || leave())
function beforeUnload(e: BeforeUnloadEvent) {
  if (dirty.value) { e.preventDefault(); e.returnValue = '' }
}
onMounted(() => window.addEventListener('beforeunload', beforeUnload))
onBeforeUnmount(() => { ++loadIndex; window.removeEventListener('beforeunload', beforeUnload) })
function switchTo(module: ModuleKey, surface: Surface = modules[module].surfaces[0]) {
  void router.replace({ path: route.path, query: { module, surface } })
}
function create(kind: AdminBlock['kind'], original?: AdminBlock) {
  if (layout.value.blocks.length >= 150) { toast.warning('本模块最多可配置 150 个板块'); return }
  const block = newBlock(surface.value, kind, layout.value.blocks, original)
  layout.value.blocks.push(block)
  active.value = block.id; current.value = false
}
function archive(block: AdminBlock) {
  if (!window.confirm('归档「' + surfaceNames[block.surface] + ' / ' + block.title + '」？发布后该入口将隐藏，资源仍保留在原目录。')) return
  block.archived = true
  selectBlock()
}
function remember(rows: Candidate[]) {
  hubRows.value = [...new Map([...hubRows.value, ...rows].map(c => [c.id, c])).values()]
}
async function run(action: string, task: () => Promise<void>) {
  if (!state.value || busy.value) return
  busy.value = action; failure.value = ''
  try { await task() } catch (e) { report(e) }
  finally { busy.value = '' }
}
function save() {
  if (layout.value.mode === 'default' && layout.value.blocks.length && !window.confirm('确定保存「系统默认目录」？这将替换当前模块的自定义草稿，已发布的版本仍保留在历史中。')) return
  void run('正在保存', async () => {
    adopt(await saveLayoutDraft(moduleKey.value, state.value!, payload.value), active.value)
    toast.success('草稿已保存，成员端仍使用现行版本')
  })
}
function addResearchScenes() {
  if (moduleKey.value !== 'agents' || layout.value.mode !== 'custom' || conflict.value) return
  const epoch = loadIndex
  void run('正在核对科研专家', async () => {
    const preview = await previewResearchExperts('all')
    if (epoch !== loadIndex || !state.value) return
    const blocks = researchAdditions(layout.value, state.value.candidates, preview)
    if (!blocks.length) { toast.info('当前布局已包含这些科研场景'); return }
    layout.value.blocks.push(...blocks)
    selectBlock(blocks[0].id)
    current.value = false
    toast.success('已加入 ' + blocks.length + ' 个板块，请核对后保存草稿')
  })
}
function check() {
  if (dirty.value || !state.value?.has_draft) { toast.info('请先保存草稿，再检查并发布'); return }
  void run('正在检查', async () => {
    const result = await previewLayout(moduleKey.value, payload.value)
    issues.value = result.issues
    review.value = result
    requestId.value = uuid(); reason.value = ''
  })
}
function publish() {
  if (!review.value || review.value.issues.length || !reason.value.trim() || dirty.value || conflict.value) return
  void run('正在发布', async () => {
    const result = await publishLayout(moduleKey.value, state.value!, review.value!.expected_digest, requestId.value, reason.value.trim())
    review.value = undefined
    adopt(result, active.value)
    toast.success(modules[moduleKey.value].name + '已发布为 V' + result.version)
  })
}
function openHistory(page = 1) {
  void run('正在读取历史', async () => {
    history.value = (await getLayoutRevisions(moduleKey.value, page)).items
    historyPage.value = page
    showHistory.value = true
  })
}
function restore(revision: Revision) {
  if (!window.confirm('用 V' + revision.version + ' 替换当前编辑内容？未保存的修改将丢失。保存后将覆盖原草稿，确认发布后才影响成员。')) return
  layout.value = copy(revision.layout)
  current.value = false; showHistory.value = false
  selectBlock()
  toast.info('已载入历史布局，请核对并保存草稿')
}
</script>

<template>
  <section class="cle" aria-label="分类与板块">
    <div class="cle-row cle-header">
      <div class="cle-grow">
        <h2>分类与板块</h2>
        <p>{{ auth.user?.org.name }} <template v-if="state"> · {{ state.version ? '现行 V' + state.version : '系统默认' }}
          · <span :class="{ 'cle-changed': dirty }">{{ dirty ? '修改未保存' : state.has_draft ? '草稿已保存' : state.current.mode === 'custom' ? '与现行一致' : '初始草稿' }}</span>
        </template></p>
      </div>
      <button class="cle-btn" :disabled="!!busy || !state" @click="openHistory()"><History :size="15" />历史版本</button>
      <button class="cle-btn" :disabled="!!busy || !state || conflict" @click="save"><Save :size="15" />保存草稿</button>
      <button class="cle-btn primary" :disabled="!!busy || !state || conflict" @click="check"><Check :size="15" />检查变更</button>
    </div>
    <div class="cle-row cle-modules">
      <div class="cle-segment">
        <button v-for="key in allowed" :key="key" :disabled="!!busy" :aria-pressed="moduleKey === key" @click="switchTo(key)">{{ modules[key].name }}</button>
      </div>
      <div v-if="surfaces.length > 1" class="cle-row cle-chips">
        <button v-for="s in surfaces" :key="s" :disabled="!!busy" :aria-pressed="s === surface" @click="switchTo(moduleKey, s)">{{ surfaceNames[s] }}</button>
      </div>
      <span class="cle-grow" />
      <button v-if="state && moduleKey === 'agents'" class="cle-btn" :disabled="!!busy || conflict || layout.mode === 'default'"
        title="在自定义布局中加入科研写作与审校分类和三张场景卡" @click="addResearchScenes"><Plus :size="15" />加入科研场景</button>
      <select v-if="state" v-model="layout.mode" :disabled="!!busy" aria-label="目录模式">
        <option value="custom">自定义布局</option><option value="default">系统默认目录</option>
      </select>
    </div>
    <div v-if="failure" class="cle-warning cle-row" role="alert">
      <span class="cle-grow">{{ failure }} {{ conflict ? '请核对最新版本后重新编辑。' : '' }}</span>
      <button v-if="conflict || !state" class="cle-btn" :disabled="!!busy" @click="discard() && load()"><RefreshCw :size="15" />重新加载</button>
    </div>
    <p v-if="busy" role="status">{{ busy }}…</p>
    <div v-for="(warning, i) in state?.warnings" :key="i" class="cle-warning">{{ warning }}</div>
    <div v-if="state" class="cle-workbench" :inert="!!busy">
      <nav class="cle-panel cle-list" aria-label="板块与顺序">
        <div class="cle-heading"><h3>板块与顺序</h3></div>
        <div v-for="g in groups" :key="g.kind" class="cle-group">
          <div class="cle-row">
            <h4 class="cle-grow">{{ g.label }}</h4>
            <button class="cle-link" :aria-label="'新建' + g.label" :disabled="layout.mode === 'default'" @click="create(g.kind)"><Plus :size="14" />新建</button>
          </div>
          <small v-if="!g.blocks.length">尚未配置</small>
          <div v-for="(b, i) in g.blocks" :key="b.id" class="cle-block" :class="{ active: b.id === active }">
            <button class="cle-pick" :aria-pressed="b.id === active" @click="active = b.id">
              <span>{{ b.title || '未命名' }}</span>
              <small v-if="!b.visible">已隐藏</small>
              <small v-else-if="b.starts_at || b.ends_at">已定时</small>
              <small v-else-if="b.group_ids.length">指定分组</small>
              <small v-else-if="b.scope !== 'both'">{{ b.scope === 'agent' ? '仅专家' : '仅专家团' }}</small>
            </button>
            <button class="cle-icon" :aria-label="'上移' + b.title" :disabled="!i || layout.mode === 'default'" @click="shift(layout.blocks, g.blocks, b, -1)"><ArrowUp :size="14" /></button>
            <button class="cle-icon" :aria-label="'下移' + b.title" :disabled="i === g.blocks.length - 1 || layout.mode === 'default'" @click="shift(layout.blocks, g.blocks, b, 1)"><ArrowDown :size="14" /></button>
          </div>
        </div>
        <details v-if="archived.length" class="cle-group">
          <summary>已归档 · {{ archived.length }}</summary>
          <div v-for="b in archived" :key="b.id" class="cle-row cle-match">
            <span class="cle-grow">{{ b.title }}</span>
            <button class="cle-link" :disabled="layout.mode === 'default'" @click="b.archived = false; active = b.id">恢复</button>
          </div>
        </details>
      </nav>
      <section v-if="layout.mode === 'default'" class="cle-panel cle-empty">
        <h3>使用系统默认目录</h3>
        <p>发布后，{{ modules[moduleKey].name }}将恢复原有分类。仍可通过历史版本恢复已发布的布局。</p>
        <button class="cle-btn" @click="layout.mode = 'custom'">继续自定义</button>
      </section>
      <CatalogBlockEditor v-else-if="selected" :key="selected.id" :block="selected" :layout="layout" :state="state"
        :candidates="candidates" :sources="sources" :source-error="sourceError" @remember="remember" @refresh-sources="loadSources"
        @duplicate="create(selected!.kind, selected)" @archive="archive(selected!)" />
      <section v-else class="cle-panel cle-empty">
        <h3>为{{ surfaceNames[surface] }}添加板块</h3>
        <p>可以把同一项内容加入多个分类。未归类的内容仍在「全部」中。</p>
        <button class="cle-btn" @click="create('category')"><Plus :size="15" />新建{{ surface === 'hub' ? '自选专题' : '横向分类' }}</button>
      </section>
      <CatalogLayoutPreview v-model:current="current" :active="active" :surface="surface" :candidates="candidates"
        :preview="projection" :loading="previewBusy" :error="previewError" :issues="issues" @refresh="previewTick++" />
    </div>

    <NModal v-model:show="showHistory" preset="card" :title="modules[moduleKey].name + ' · 历史版本'" class="cle-modal" :style="modalStyle">
      <div v-if="failure" class="cle-warning" role="alert">{{ failure }}</div>
      <div :key="historyPage" class="cle-scroll">
        <p v-if="!history.length">暂无已发布版本。</p>
        <div v-for="r in history" :key="r.id" class="cle-revision">
          <div class="cle-row">
            <strong class="cle-grow">V{{ r.version }} {{ r.version === state?.version ? ' · 现行' : '' }}</strong>
            <small>{{ formatTime(r.created_at) }}</small>
            <button class="cle-btn" :disabled="!!busy" @click="restore(r)">载入为草稿</button>
          </div>
          <p>{{ r.reason }}</p>
          <details v-if="state && r.version !== state.version">
            <summary>与现行版本比较</summary>
            <p v-for="(change, i) in layoutChanges(state.current, r.layout)" :key="i">{{ change }}</p>
          </details>
        </div>
      </div>
      <div v-if="state && state.version > 20" class="cle-row cle-history-page">
        <button class="cle-btn" :disabled="!!busy || historyPage === 1" @click="openHistory(historyPage - 1)">上一页</button>
        <span>{{ historyPage }} / {{ Math.ceil(state.version / 20) }}</span>
        <button class="cle-btn" :disabled="!!busy || historyPage * 20 >= state.version" @click="openHistory(historyPage + 1)">下一页</button>
      </div>
    </NModal>
    <NModal :show="!!review" preset="card" title="检查变更" class="cle-modal" :style="modalStyle" :mask-closable="!busy"
      :closable="!busy" :close-on-esc="!busy" @update:show="review = undefined">
      <div v-if="review && state" class="cle-review">
        <strong>{{ auth.user?.org.name }} · {{ modules[moduleKey].name }} · V{{ state.version }} → V{{ state.version + 1 }}</strong>
        <p>本次只更新这个模块的展示布局。其他模块、资源权限与个人设置保持不变。</p>
        <div class="cle-scroll">
          <div v-if="review.issues.length" class="cle-warning">
            <strong>请先处理以下问题</strong><div v-for="(issue, i) in review.issues" :key="i">{{ issue }}</div>
          </div>
          <p v-for="(change, i) in changes" :key="i">{{ change }}</p>
          <p v-if="!changes.length">本次草稿与现行布局相同。</p>
        </div>
        <label class="cle-field">发布说明
          <textarea v-model="reason" :disabled="!!busy" maxlength="200" rows="2" placeholder="填写本次调整的目的，最多 200 字" />
        </label>
        <div v-if="failure" class="cle-warning" role="alert">{{ failure }}</div>
        <div class="cle-row">
          <button class="cle-btn" :disabled="!!busy" @click="review = undefined">返回编辑</button>
          <span class="cle-grow" />
          <button class="cle-btn primary" :disabled="!!busy || conflict || !reason.trim() || !!review.issues.length || !changes.length"
            @click="publish">{{ busy || '确认发布' }}</button>
        </div>
      </div>
    </NModal>
  </section>
</template>
