<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NInput, NModal } from 'naive-ui'
import { api, formatBytes } from '../api/client'
import { createSpace, refreshWorkspaceNavigation, type WorkspaceChoice } from '../api/workspaces'
import { useAuth } from '../stores/auth'

interface ImportOptions { formats: string[]; max_upload_bytes: number }
interface Item {
  item_id: string
  relative_path: string
  size_bytes: number
  sha256: string
}
interface Result extends Item {
  status: 'pending' | 'completed' | 'failed' | 'conflict' | 'skipped'
  error_code?: string
}
interface Batch {
  id: string
  items: Result[]
}
interface Intent {
  request: string
  createRequest: string
  name: string
  items: Item[]
  space?: WorkspaceChoice
  batch?: string
}
const props = defineProps<{ space?: WorkspaceChoice }>()
const emit = defineEmits<{ close: []; done: [space: WorkspaceChoice] }>()
const auth = useAuth()
const key =
  'haigong:workspace-import:' +
  JSON.stringify([auth.user?.org.id, auth.user?.membership_id, props.space?.id || 'new'])
const intent = ref<Intent>(),
  batch = ref<Batch>(),
  name = ref(props.space?.name || '')
const files = new Map<string, File>()
const options = ref<ImportOptions>()
let optionsRequest: Promise<ImportOptions> | undefined
function importOptions(): Promise<ImportOptions> {
  if (options.value) return Promise.resolve(options.value)
  if (!optionsRequest) {
    optionsRequest = api<ImportOptions>('/workspaces/import-options')
      .then(result => { options.value = result; return result })
      .finally(() => { optionsRequest = undefined })
  }
  return optionsRequest
}
const rejected = ref<string[]>([]),
  error = ref(''),
  busy = ref(false),
  hashing = ref(false)
const picker = ref<HTMLInputElement>(),
  progress = ref(''),
  cancelled = ref(false)
const count = computed(() => batch.value?.items.filter((i) => i.status === 'completed').length || 0)
const finished = computed(
  () =>
    !!batch.value?.items.length &&
    batch.value.items.every((i) => ['completed', 'skipped', 'conflict'].includes(i.status)),
)
function persist() {
  if (cancelled.value) return
  try {
    if (intent.value) sessionStorage.setItem(key, JSON.stringify(intent.value))
    else sessionStorage.removeItem(key)
  } catch {
    /* 已打开页面仍可继续导入。 */
  }
}
function clear() {
  intent.value = undefined
  batch.value = undefined
  files.clear()
  rejected.value = []
  error.value = ''
  persist()
}
onBeforeUnmount(() => {
  cancelled.value = true
})
onMounted(async () => {
  void importOptions().catch(cause => { error.value = (cause as Error).message })
  try {
    const previous = JSON.parse(sessionStorage.getItem(key) || 'null') as Intent | null
    if (previous?.request && Array.isArray(previous.items)) {
      intent.value = previous
      name.value = previous.name
      if (previous.space && previous.batch)
        batch.value = await api('/workspaces/' + previous.space.id + '/imports/' + previous.batch)
    }
  } catch (e) {
    error.value = (e as Error).message
  }
})
function end() {
  if (intent.value?.space && batch.value && count.value) emit('done', intent.value.space)
  if (finished.value) clear()
  emit('close')
}
async function select(event: Event) {
  const input = event.target as HTMLInputElement,
    selected = [...(input.files || [])]
  input.value = ''
  if (!selected.length) return
  hashing.value = true
  error.value = ''
  rejected.value = []
  try {
    const entries: Item[] = []
    const previous = intent.value
    const limits = await importOptions()
    const allowed = new Set(limits.formats.map(suffix => suffix.toLowerCase()))
    for (const file of selected) {
      const path = file.webkitRelativePath.split('/').slice(1).join('/') || file.name
      if (cancelled.value) return
      if (!allowed.has(file.name.slice(file.name.lastIndexOf('.')).toLowerCase()) || file.size > limits.max_upload_bytes) {
        rejected.value.push(path)
        continue
      }
      progress.value = path
      const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer()))
      const sha = Array.from(digest, (b) => b.toString(16).padStart(2, '0')).join('')
      const old = previous?.items.find((i) => i.relative_path === path && i.sha256 === sha)
      if (previous && !old) {
        rejected.value.push(path)
        continue
      }
      const item = old || {
        item_id: crypto.randomUUID(),
        relative_path: path,
        size_bytes: file.size,
        sha256: sha,
      }
      files.set(item.item_id, file)
      entries.push(item)
    }
    if (!entries.length) {
      error.value = '没有可上传的文件，请检查文件类型、大小或是否选中了原目录。'
      return
    }
    if (!previous) {
      if (!props.space) name.value = selected[0].webkitRelativePath.split('/')[0] || '新工作空间'
      intent.value = {
        request: crypto.randomUUID(),
        createRequest: crypto.randomUUID(),
        name: name.value,
        items: entries,
        space: props.space,
      }
      persist()
    }
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    hashing.value = false
    progress.value = ''
  }
}
async function upload() {
  const row = intent.value
  if (!row || busy.value || !name.value.trim()) return
  busy.value = true
  error.value = ''
  try {
    row.name = name.value.trim()
    persist()
    if (!row.space) {
      const space = await createSpace(row.name, row.createRequest)
      row.space = { id: space.id, name: space.name }
      persist()
      refreshWorkspaceNavigation()
    }
    if (cancelled.value) return
    const root = '/workspaces/' + row.space.id + '/imports'
    batch.value = row.batch
      ? await api<Batch>(root + '/' + row.batch)
      : await api<Batch>(root, {
          method: 'POST',
          body: JSON.stringify({ client_request_id: row.request, items: row.items }),
        })
    row.batch = batch.value.id
    persist()
    for (const item of batch.value.items) {
      if (cancelled.value || ['completed', 'conflict', 'skipped'].includes(item.status)) continue
      const file = files.get(item.item_id)
      if (!file) continue
      progress.value = item.relative_path
      const data = new FormData()
      data.append('file', file, file.name)
      try {
        batch.value = await api<Batch>(root + '/' + row.batch + '/items/' + item.item_id, {
          method: 'PUT',
          body: data,
        })
      } catch (e) {
        if (cancelled.value) return
        batch.value = await api<Batch>(root + '/' + row.batch)
        const persisted = batch.value.items.find((result) => result.item_id === item.item_id)
        if (persisted?.status !== 'completed') error.value = item.relative_path + '：' + (e as Error).message
      }
    }
    if (!finished.value && !error.value)
      error.value = '仍有文件待传。请选择原目录并继续，已成功的文件会跳过。'
    refreshWorkspaceNavigation()
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    busy.value = false
    progress.value = ''
  }
}
</script>
<template>
  <NModal
    :show="true"
    preset="card"
    title="导入本地文件夹"
    class="ws-modal"
    :mask-closable="!busy && !hashing"
    @update:show="
      (v) => {
        if (!v) end()
      }
    "
  >
    <p>保留子目录结构，将所选文件复制到项目中。</p>
    <p v-if="options">支持 {{ options.formats.join('、') }}，单个文件最多 {{ formatBytes(options.max_upload_bytes) }}。</p>
    <label v-if="intent && !space">
      工作空间名称
      <NInput v-model:value="name" :disabled="busy || !!intent.space" maxlength="120" />
    </label>
    <p v-if="space">目标空间 · {{ space.name }}</p>
    <input ref="picker" type="file" webkitdirectory multiple hidden @change="select" />
    <NButton :disabled="busy || hashing" @click="picker?.click()">
      {{ intent ? '重新选择原目录' : '选择文件夹' }}
    </NButton>
    <p v-if="intent">
      {{ intent.items.length }} 个待处理文件
      <span v-if="batch">，已完成 {{ count }} 个</span>
    </p>
    <p v-if="progress" role="status">{{ hashing ? '核对文件' : '上传中' }} · {{ progress }}</p>
    <details v-if="rejected.length">
      <summary>跳过 {{ rejected.length }} 个不符合条件的文件</summary>
      <p v-for="path in rejected" :key="path">{{ path }}</p>
    </details>
    <ul v-if="batch" class="ws-import-list">
      <li v-for="item in batch.items" :key="item.item_id">
        {{ item.relative_path }} ·
        {{
          { pending: '待上传', completed: '已完成', conflict: '路径冲突', failed: '失败', skipped: '已跳过' }[
            item.status
          ]
        }}
        {{ item.error_code || '' }}
      </li>
    </ul>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <template #footer>
      <div class="ws-modal-actions">
        <NButton v-if="intent && !busy && !finished" quaternary @click="clear">清除本次待办</NButton>
        <NButton :disabled="hashing || busy" @click="end">{{ finished ? '完成' : '关闭' }}</NButton>
        <NButton
          v-if="!finished"
          type="primary"
          :loading="busy"
          :disabled="hashing || !intent || !name.trim()"
          @click="upload"
        >
          {{ batch ? '继续导入' : '开始导入' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>
<style scoped>
.ws-import-list {
  max-height: 30vh;
  overflow: auto;
  padding-inline-start: 20px;
  overflow-wrap: anywhere;
}
</style>
