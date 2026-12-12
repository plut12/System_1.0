<!-- 让用户在专家目录或个人收藏中搜索、筛选和确认会话专家。 -->
<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useId, watch } from 'vue'
import { NButton, NInput, NModal, NSpin, type InputInst } from 'naive-ui'
import { Bot, Check, FileText, Search, X } from 'lucide-vue-next'
import { agentCatalog, type AgentDefinition } from '../api/agents'
import { listLibrary, type LibraryItem } from '../api/capabilityLibrary'
import { useAuth } from '../stores/auth'

const props = defineProps<{ show: boolean; scopeKey: string; disabled: boolean; currentKey?: string; currentReleaseId?: string | null; selectionNote?: string }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; select: [key: string, releaseId: string | undefined, name: string]; closed: [] }>()
const auth = useAuth(), identifier = useId(), searchInput = ref<InputInst>()
const agents = ref<AgentDefinition[]>([]), library = ref<LibraryItem[]>([])
const search = ref(''), category = ref('全部'), tab = ref<'all' | 'mine'>('all'), selectedKey = ref('')
const loading = ref(false), error = ref(''), libraryError = ref('')
let controller: AbortController | undefined, epoch = 0
// 选择专家需要同时具备专家使用权和聊天权限。
const allowed = computed(() => auth.can('agents:use') && auth.can('chat:use'))
// 从可用专家中定位当前选择。
const selected = computed(() => agents.value.find(item => item.key === selectedKey.value))
// 从个人库中提取专家定义标识并去重。
const mineIds = computed(() => new Set(library.value.filter(item => item.kind === 'agents').map(item => item.definition_id)))
/** 分类来自实际授权目录，个人收藏不创建另一份专家定义。 */
// 仅保留已加入个人库的专家。
const scopeAgents = computed(() => tab.value === 'mine' ? agents.value.filter(item => mineIds.value.has(item.id)) : agents.value)
// 从当前范围的专家生成去重的分类选项。
const categories = computed(() => ['全部', ...new Set(scopeAgents.value.map(item => item.category).filter(Boolean))])
// 组合类别与关键词筛选当前范围内的专家。
const filtered = computed(() => {
  const keyword = search.value.trim().toLocaleLowerCase()
  // 检查分类是否匹配，并在专家展示字段内查找关键词。
  return scopeAgents.value.filter(item => (category.value === '全部' || item.category === category.value)
    && `${item.name} ${item.subtitle} ${item.description} ${item.key} ${item.tags.join(' ')}`.toLocaleLowerCase().includes(keyword))
})
// 统计可用专家中已加入个人库的数量。
const mineCount = computed(() => agents.value.filter(item => mineIds.value.has(item.id)).length)
// 权限、加载状态和已选专家都满足要求后才允许确认。
const canConfirm = computed(() => allowed.value && !props.disabled && !loading.value && !error.value && !!selected.value)

/** 关闭或作用域变化立即取消目录读取，并拒绝已到达但过期的响应。 */
function invalidate() { epoch++; controller?.abort(); controller = undefined; loading.value = false }

/** 并行加载授权目录与个人收藏；收藏接口失败不影响浏览全部专家。 */
async function load() {
  invalidate()
  if (!props.show || !allowed.value) return
  controller = new AbortController()
  const operation = epoch, signal = controller.signal
  loading.value = true; error.value = ''; libraryError.value = ''
  const [catalogResult, libraryResult] = await Promise.allSettled([agentCatalog(signal), listLibrary(signal)])
  if (operation !== epoch || !props.show) return
  if (catalogResult.status === 'fulfilled') agents.value = catalogResult.value.items
  else { agents.value = []; error.value = (catalogResult.reason as Error).message }
  if (libraryResult.status === 'fulfilled') library.value = libraryResult.value.items
  else { library.value = []; libraryError.value = (libraryResult.reason as Error).message }
  if (!selected.value) selectedKey.value = ''
  if (!categories.value.includes(category.value)) category.value = '全部'
  loading.value = false
}

/** 切换视图重置分类和搜索，暂存选择仍在确认区可见。 */
function changeTab(value: 'all' | 'mine') { tab.value = value; category.value = '全部'; search.value = '' }

/** 确认之前不创建会话、不更改草稿，也不触发模型；使用当前专家只关闭弹窗。 */
function confirm() {
  if (!canConfirm.value || !selected.value) return
  const { key, release_id, name } = selected.value
  emit('update:show', false)
  if (key !== props.currentKey || (props.currentReleaseId !== undefined && (release_id ?? null) !== props.currentReleaseId))
    emit('select', key, release_id, name)
}

/** 打开后把键盘焦点放入搜索框，模态焦点约束和 Esc 由 NModal 管理。 */
async function focusSearch() { await nextTick(); searchInput.value?.focus() }

/** 两个真实目录视图使用可访问标签，方向键和鼠标共用同一状态。 */
function tabKey(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  changeTab(event.key === 'Home' ? 'all' : event.key === 'End' ? 'mine' : tab.value === 'all' ? 'mine' : 'all')
  document.getElementById(`${identifier}-${tab.value}`)?.focus()
}

// 打开或关闭时废弃旧请求，权限不足或禁用时直接关闭。
watch(() => props.show, show => {
  invalidate()
  if (!show) return
  if (!allowed.value || props.disabled) { emit('update:show', false); return }
  agents.value = []; library.value = []; search.value = ''; category.value = '全部'; tab.value = 'all'
  selectedKey.value = props.currentKey || ''; error.value = ''; libraryError.value = ''
  void load()
}, { immediate: true })
// 范围或身份变化时清空结果和选择，防止沿用其他成员的数据。
watch([() => props.scopeKey, () => auth.user?.membership_id, allowed], () => {
  invalidate(); agents.value = []; library.value = []; selectedKey.value = ''; emit('update:show', false)
})
// 操作被禁用时使当前请求失效并关闭选择器。
watch(() => props.disabled, disabled => { if (disabled && props.show) { invalidate(); emit('update:show', false) } })
onUnmounted(invalidate)
</script>

<template>
  <NModal :show="show" :mask-closable="true" @update:show="emit('update:show', $event)" @after-enter="focusSearch" @after-leave="emit('closed')">
    <!-- vueuc 的模态焦点约束以 div 识别内容根节点，保留该根类型以支持正常输入。 -->
    <div class="expert-picker-modal" role="dialog" aria-modal="true" :aria-labelledby="`${identifier}-title`">
      <header class="expert-picker-header"><h2 :id="`${identifier}-title`">选择专家</h2><NInput ref="searchInput" v-model:value="search" clearable placeholder="搜索专家名称或用途" :maxlength="200" :input-props="{ 'aria-label': '搜索全部专家' }"><template #prefix><Search :size="15" /></template></NInput><button type="button" class="icon-button" aria-label="关闭专家选择" title="关闭专家选择" @click="emit('update:show', false)"><X :size="19" /></button></header>
      <div class="expert-picker-filters"><div class="expert-picker-tabs" role="tablist" aria-label="专家目录视图"><button :id="`${identifier}-all`" type="button" role="tab" :aria-selected="tab === 'all'" :tabindex="tab === 'all' ? 0 : -1" :aria-controls="`${identifier}-results`" @click="changeTab('all')" @keydown="tabKey">专家<span>{{ agents.length }}</span></button><button :id="`${identifier}-mine`" type="button" role="tab" :aria-selected="tab === 'mine'" :tabindex="tab === 'mine' ? 0 : -1" :aria-controls="`${identifier}-results`" @click="changeTab('mine')" @keydown="tabKey">我的专家<span>{{ mineCount }}</span></button></div><div class="expert-picker-categories" role="group" aria-label="专家分类"><button v-for="item in categories" :key="item" type="button" :aria-pressed="category === item" @click="category = item">{{ item }}</button></div></div>
      <div :id="`${identifier}-results`" class="expert-picker-results" role="tabpanel" :aria-labelledby="`${identifier}-${tab}`" :aria-busy="loading">
        <div v-if="loading" class="expert-picker-state" role="status"><NSpin :size="26" /><p>正在加载专家…</p></div>
        <div v-else-if="error || (tab === 'mine' && libraryError)" class="expert-picker-state" role="alert"><Bot :size="32" /><p>{{ error || libraryError }}</p><NButton @click="load">重新加载专家</NButton></div>
        <div v-else-if="!filtered.length" class="expert-picker-state"><Search v-if="search || category !== '全部'" :size="30" /><Bot v-else :size="32" /><strong>{{ search || category !== '全部' ? '没有找到匹配的专家' : tab === 'mine' ? '还没有添加个人专家' : '暂无可用专家' }}</strong><p>{{ search || category !== '全部' ? '换个关键词或分类再试试。' : tab === 'mine' ? '可切换到“专家”选择当前可用的专家。' : '当前目录没有可使用的专家，请联系管理员检查启用状态与权限。' }}</p><NButton v-if="tab === 'mine'" @click="changeTab('all')">浏览专家</NButton><NButton v-else-if="!search && category === '全部'" @click="load">刷新目录</NButton></div>
        <div v-else class="expert-picker-grid" role="radiogroup" aria-label="选择一位专家"><label v-for="item in filtered" :key="item.key" class="expert-picker-card" :class="{ selected: selectedKey === item.key }"><input v-model="selectedKey" class="sr-only" type="radio" :name="`${identifier}-expert`" :value="item.key" :disabled="disabled" :aria-label="`选择专家 ${item.name}`" /><span class="expert-picker-card-heading"><span class="expert-picker-avatar"><FileText v-if="item.icon === 'file'" :size="23" /><Bot v-else :size="23" /></span><span class="expert-picker-identity"><strong :title="item.name">{{ item.name }}</strong><small>{{ item.subtitle || item.category }}</small></span><span class="expert-picker-check" aria-hidden="true"><Check v-if="selectedKey === item.key" :size="15" /></span></span><span class="expert-picker-description">{{ item.description }}</span><span v-if="item.tags.length" class="expert-picker-tags"><span v-for="tag in item.tags.slice(0, 3)" :key="tag">{{ tag }}</span></span><span v-else class="expert-picker-tags"><span>{{ item.category || '通用' }}</span></span></label></div>
      </div>
      <footer class="expert-picker-footer"><div class="expert-picker-selection"><span v-if="selected">已选择：<strong>{{ selected.name }}</strong></span><span v-else>选择一位专家</span><small>{{ selectionNote || '确认后进入专家会话，保留当前输入，不自动运行。' }}</small></div><div class="expert-picker-buttons"><NButton @click="emit('update:show', false)">取消</NButton><NButton type="primary" :disabled="!canConfirm" @click="confirm">确认选择</NButton></div></footer>
    </div>
  </NModal>
</template>

<style>
.expert-picker-modal{display:flex;flex-direction:column;width:1060px;max-width:calc(100vw - 40px);height:min(780px,calc(100dvh - 64px));min-height:0;overflow:hidden;border:1px solid var(--border);border-radius:16px;background:var(--surface);color:var(--text-primary);box-shadow:0 24px 80px #173b6426}
.expert-picker-header{display:flex;align-items:center;gap:14px;padding:17px 20px;border-bottom:1px solid var(--border-soft);flex-shrink:0}.expert-picker-header h2{flex:1;margin:0;font-size:17px;line-height:1.5}.expert-picker-header .n-input{width:250px}.expert-picker-header .icon-button{flex-shrink:0}
.expert-picker-filters{padding:12px 20px 6px;flex-shrink:0}.expert-picker-tabs{display:flex;gap:8px;margin-bottom:10px}.expert-picker-tabs button{display:flex;align-items:center;gap:8px;padding:7px 13px;border:0;border-radius:7px;background:transparent;color:var(--text-muted);font-size:13px}.expert-picker-tabs button[aria-selected=true]{background:var(--accent-soft);color:var(--accent);font-weight:600}.expert-picker-tabs button span{font-size:11px;font-weight:400;opacity:.85}.expert-picker-categories{display:flex;gap:8px;overflow-x:auto;padding-bottom:8px;scrollbar-width:thin}.expert-picker-categories button{flex-shrink:0;padding:5px 11px;border:0;border-radius:6px;background:transparent;color:var(--text-muted);font-size:12px}.expert-picker-categories button[aria-pressed=true]{background:var(--surface-raised);color:var(--accent)}
.expert-picker-results{flex:1;min-height:0;overflow-y:auto;overscroll-behavior:contain;padding:12px 20px 22px;scrollbar-width:thin;scrollbar-color:var(--border-accent) transparent}.expert-picker-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}.expert-picker-card{display:flex;flex-direction:column;gap:12px;position:relative;min-width:0;min-height:174px;padding:17px;border:1px solid var(--border-soft);border-radius:13px;background:var(--surface-sunken);cursor:pointer}.expert-picker-card:hover{border-color:var(--border-accent);background:var(--surface-hover)}.expert-picker-card.selected{border-color:var(--accent);background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent)}.expert-picker-card:has(input:focus-visible){outline:3px solid var(--focus-ring);outline-offset:3px}
.expert-picker-card-heading{display:flex;align-items:center;gap:10px;min-width:0}.expert-picker-avatar{display:flex;align-items:center;justify-content:center;flex-shrink:0;width:40px;height:40px;border-radius:11px;background:var(--surface);color:var(--accent);border:1px solid var(--border-soft)}.expert-picker-identity{flex:1;min-width:0}.expert-picker-identity strong{display:block;font-size:14px;line-height:1.6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.expert-picker-identity small{display:block;color:var(--text-muted);font-size:11px;line-height:1.6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.expert-picker-check{display:flex;align-items:center;justify-content:center;width:19px;height:19px;border:1px solid var(--border);border-radius:50%;color:var(--accent);flex-shrink:0}.selected .expert-picker-check{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.expert-picker-description{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;color:var(--text-secondary);font-size:12px;line-height:1.8;overflow-wrap:anywhere}.expert-picker-tags{display:flex;flex-wrap:wrap;gap:5px;margin-top:auto}.expert-picker-tags>span{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;border-radius:4px;background:var(--surface);border:1px solid var(--border-soft);color:var(--text-muted);padding:2px 6px;font-size:10px}
.expert-picker-state{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;min-height:100%;padding:25px 12px;text-align:center;color:var(--text-muted);font-size:13px}.expert-picker-state p{margin:0;max-width:360px}.expert-picker-state strong{color:var(--text-primary);font-size:15px}
.expert-picker-footer{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:14px 20px;border-top:1px solid var(--border-soft);flex-shrink:0}.expert-picker-selection{min-width:0;font-size:12px;color:var(--text-secondary)}.expert-picker-selection>span{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.expert-picker-selection small{display:block;margin-top:4px;color:var(--text-muted);font-size:11px;line-height:1.6}.expert-picker-buttons{display:flex;gap:10px;flex-shrink:0}
@media(max-width:900px){.expert-picker-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:600px){.expert-picker-modal{max-width:calc(100vw - 24px);height:calc(100dvh - 32px);border-radius:13px}.expert-picker-header{flex-wrap:wrap;padding:12px 14px;gap:9px}.expert-picker-header h2{font-size:16px}.expert-picker-header>.n-input{order:3;width:100%}.expert-picker-filters{padding:10px 14px 0}.expert-picker-results{padding:10px 14px 16px}.expert-picker-grid{grid-template-columns:1fr;gap:10px}.expert-picker-card{min-height:160px;padding:14px}.expert-picker-footer{align-items:stretch;flex-direction:column;padding:12px 14px;gap:10px}.expert-picker-buttons{justify-content:flex-end}.expert-picker-selection small{font-size:10px}}
</style>
