<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Check, FileText } from 'lucide-vue-next'
import { api, type Page } from '../api/client'
import type { Attachment } from '../api/conversation'
import { queryString, type WorkspaceChoice } from '../api/workspaces'
import { useLocalMentionFiles, type LocalMentionFile } from '../composables/useLocalMentionFiles'

interface ReferenceFile extends Attachment {
  source_kind: 'upload' | 'artifact' | 'workspace'
  relative_path: string
}
interface Option {
  key: string
  name: string
  detail: string
  file?: Attachment
  local?: LocalMentionFile
}
const props = defineProps<{
  listId: string
  conversationId?: string
  space?: WorkspaceChoice | null
  archived?: boolean
  query: string
  attachments: Attachment[]
  limit: number
}>()
const emit = defineEmits<{ select: [file: Attachment]; close: [] }>()
const stored = ref<ReferenceFile[]>([]), page = ref(0), total = ref(0)
const loading = ref(false), failure = ref(''), selectionError = ref('')
const active = ref(0)
let controller: AbortController | undefined
let timer: ReturnType<typeof setTimeout> | undefined
const local = useLocalMentionFiles({
  spaceId: () => props.space?.id, spaceName: () => props.space?.name,
  open: () => true, query: () => props.query, archived: () => !!props.archived,
})
function cancelSearch() {
  clearTimeout(timer)
  controller?.abort()
}
async function loadPage(number: number) {
  const path = props.conversationId ? '/conversations/' + props.conversationId
    : props.space ? '/workspaces/' + props.space.id : undefined
  if (!path) { loading.value = false; return }
  controller?.abort()
  const request = new AbortController()
  controller = request
  loading.value = true
  failure.value = ''
  try {
    const search = queryString({ q: props.query, page: number, page_size: 30 })
    const result = await api<Page<ReferenceFile>>(path + '/reference-files?' + search, { signal: request.signal })
    if (request.signal.aborted) return
    stored.value = number === 1 ? result.items : [...stored.value, ...result.items]
    total.value = result.total
    page.value = result.page
  } catch {
    if (!request.signal.aborted) failure.value = '文件列表暂时无法加载。'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
watch([() => props.query, () => props.conversationId, () => props.space?.id], () => {
  cancelSearch()
  stored.value = []
  page.value = total.value = active.value = 0
  failure.value = selectionError.value = ''
  loading.value = !!(props.conversationId || props.space)
  timer = setTimeout(() => void loadPage(1), props.query ? 120 : 0)
}, { immediate: true, flush: 'sync' })
onBeforeUnmount(cancelSearch)

const options = computed(() => {
  const rows: Option[] = []
  const indexed = new Set(stored.value.map(f => f.workspace_entry_id))
  const parent = (path: string) => path.slice(0, Math.max(0, path.lastIndexOf('/')))
  for (const file of stored.value) {
    const folder = parent(file.relative_path)
    rows.push({ key: file.workspace_entry_id || file.id, name: file.name, file,
      detail: file.source_kind === 'workspace' ? [file.workspace_source_name, folder].filter(Boolean).join(' / ')
        : file.source_kind === 'artifact' ? '会话产物' : '会话附件' })
  }
  if (!props.space) {
    const ids = new Set(stored.value.map(file => file.id))
    for (const file of props.attachments) {
      if (!ids.has(file.id) && !file.workspace_source_id && file.status === 'ready' && file.name.toLowerCase().includes(props.query.toLowerCase())) {
        rows.push({ key: file.id, name: file.name, file, detail: '本条附件' })
      }
    }
  }
  for (const item of local.items.value) {
    if (item.workspace_entry_id && indexed.has(item.workspace_entry_id)) continue
    rows.push({ key: item.key, name: item.name, local: item,
      detail: [item.source === 'connector' ? '连接器目录' : '原目录', parent(item.relative_path)].filter(Boolean).join(' / ') })
  }
  return rows
})
const activeId = computed(() => options.value[active.value] ? props.listId + '-' + active.value : undefined)
const atLimit = computed(() => props.attachments.length >= props.limit)
function unavailable(row: Option) {
  return local.resolving.value || (atLimit.value && !props.attachments.some(f => f.id === row.file?.id))
}
const hasMore = computed(() => stored.value.length < total.value || local.hasMore.value)
function more() {
  if (!loading.value && stored.value.length < total.value) void loadPage(page.value + 1)
  local.loadMore()
}
async function choose(row?: Option) {
  if (!row || unavailable(row)) return
  selectionError.value = ''
  try {
    const file = row.file || (row.local && await local.resolve(row.local))
    if (file) emit('select', file)
  } catch (e) {
    if ((e as Error).name !== 'AbortError') selectionError.value = (e as Error).message
  }
}
function keydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault(); event.stopPropagation(); emit('close'); return true
  }
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault(); void choose(options.value[active.value]); return true
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return false
  event.preventDefault()
  const length = options.value.length
  if (length) {
    active.value = (active.value + (event.key === 'ArrowDown' ? 1 : -1) + length) % length
    void nextTick(() => activeId.value && document.getElementById(activeId.value)?.scrollIntoView({ block: 'nearest' }))
  }
  return true
}
defineExpose({ keydown, activeId, resolving: local.resolving })
</script>

<template>
  <section class="file-mention-menu" @keydown.esc.stop.prevent="emit('close')">
    <div :id="listId" role="listbox" aria-label="可引用文件">
      <button v-for="(row, i) in options" :id="listId + '-' + i" :key="row.key" type="button" role="option"
        tabindex="-1" :aria-selected="i === active" :disabled="unavailable(row)" :title="row.name + ' · ' + row.detail"
        @pointermove="active = i" @mousedown.prevent @click="choose(row)">
        <FileText :size="16" aria-hidden="true" /><strong>{{ row.name }}</strong><small>{{ row.detail }}</small>
        <Check v-if="row.file && attachments.some(f => f.id === row.file?.id)" :size="14" aria-label="已添加" />
      </button>
    </div>
    <p v-if="local.resolving.value" role="status">{{ local.resolvingLabel.value }}</p>
    <p v-else-if="loading || local.loading.value" role="status">正在查找文件…</p>
    <p v-if="failure" role="alert">{{ failure }} <button type="button" @mousedown.prevent @click="loadPage(page + 1)">重试</button></p>
    <p v-if="local.error.value" role="alert">{{ local.error.value }} <button type="button" @mousedown.prevent @click="local.retry">重试本地目录</button></p>
    <p v-if="selectionError" role="alert">{{ selectionError }}</p>
    <p v-if="atLimit" role="status">本条已添加 {{ limit }} 个附件，移除一个后可继续添加。</p>
    <p v-if="!options.length && !loading && !local.loading.value && !failure && !local.error.value" class="file-mention-empty" role="status">
      {{ query.trim() ? '没有匹配的文件' : '当前对话中暂无文件' }}
    </p>
    <button v-if="hasMore" type="button" :disabled="loading || local.loading.value" @mousedown.prevent @click="more">加载更多文件</button>
  </section>
</template>

<style scoped>
.file-mention-menu{box-sizing:border-box;position:absolute;bottom:calc(100% + 5px);inset-inline:0;z-index:14;max-height:min(310px,35dvh);overflow:auto;padding:5px;border:1px solid var(--border);border-radius:10px;background:var(--surface);box-shadow:0 6px 22px #10202d22}
.file-mention-menu button{border:0;background:transparent;color:var(--accent);font:inherit;cursor:pointer}
.file-mention-menu [role=option]{display:flex;align-items:center;gap:8px;width:100%;min-height:34px;padding:5px 9px;border-radius:6px;color:var(--text-primary);text-align:start}
.file-mention-menu [role=option][aria-selected=true]{background:var(--surface-hover)}
.file-mention-menu svg{flex:none;color:var(--text-muted)}
.file-mention-menu strong,.file-mention-menu small{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.file-mention-menu strong{max-width:72%;font-weight:500}
.file-mention-menu small,.file-mention-menu p{color:var(--text-secondary);font-size:12px}
.file-mention-menu p{margin:7px 9px}
.file-mention-menu .file-mention-empty{padding:5px 0;text-align:center}
.file-mention-menu>button{padding:6px 9px;font-size:12px}
</style>
