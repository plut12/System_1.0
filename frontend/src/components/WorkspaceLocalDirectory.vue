<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { NButton, NInput, NModal, useMessage } from 'naive-ui'
import { FileText, FolderOpen, Monitor, RefreshCw, Search } from 'lucide-vue-next'
import { ApiError, formatBytes, formatTime, type Page } from '../api/client'
import type { Attachment } from '../api/conversation'
import {
  connectorStatus, localFiles, localWrites, removeBinding, requestLocalFile, startPairing, writebackLabel,
  type ConnectorStatus, type LocalFile, type LocalWrite, type Pairing,
} from '../api/workspaceConnector'
import { useAuth } from '../stores/auth'

const props = defineProps<{ spaceId: string; archived: boolean; disabled?: boolean }>()
const emit = defineEmits<{ reference: [file: Attachment] }>()
const auth = useAuth()
const toast = useMessage()
const connection = ref<ConnectorStatus>()
const pairing = ref<Pairing>()
const now = ref(Date.now())
const binding = computed(() => connection.value?.binding)
const connected = computed(() => binding.value?.status === 'connected')
const canManage = computed(() => auth.can('files:read') && auth.can('files:write'))
const canQueue = computed(() => canManage.value && connection.value?.writable && !props.archived)
const codeValid = computed(() => pairing.value && Date.parse(pairing.value.expires_at) > now.value)
const address = window.location.origin
const launchCommand = 'python haigong-directory-connector.pyz'
const loading = ref(true)
const actionBusy = ref(false)
const error = ref('')
const listError = ref('')
const confirmBinding = ref<{ id: string; name: string }>()
const view = ref<'files' | 'writes'>('files')
const search = ref('')
const page = ref(1)
const files = ref<Page<LocalFile>>()
const writes = ref<Page<LocalWrite>>()
const totalPages = computed(() => {
  const list = view.value === 'files' ? files.value : writes.value
  return list ? Math.ceil(list.total / list.page_size) : 0
})
const selection = ref<LocalFile>()
const pending = ref(false)
let alive = true
let updateNumber = 0
let listNumber = 0
let readNumber = 0
let timer: ReturnType<typeof setTimeout> | undefined

function isTemporary(e: unknown) {
  return e instanceof ApiError && (!e.status || e.status >= 500)
}
function syncReason(code?: string | null) {
  const reasons: Record<string, string> = {
    SOURCE_CHANGED: '本机文件版本已改变，请刷新目录后重新选择',
    SOURCE_MISSING: '原文件已移动或删除，请在本机确认位置',
    UNSAFE_PATH: '路径包含无法同步的链接或目录，请检查本机目录',
    LOCAL_IO: '本机暂时无法读写，请检查文件占用和目录权限',
    CONNECTOR_UNBOUND: '目录绑定已解除',
  }
  return code ? reasons[code] || code : ''
}

function clearRead() {
  selection.value = undefined
  pending.value = false
  readNumber++
}
function clearLists() {
  files.value = undefined
  writes.value = undefined
  listError.value = ''
  listNumber++
}
async function loadList() {
  const generation = ++listNumber
  if (!connected.value) return
  const currentView = view.value
  try {
    if (currentView === 'files') {
      const result = await localFiles(props.spaceId, search.value.trim(), page.value)
      if (!alive || generation !== listNumber) return
      files.value = result
    } else {
      const result = await localWrites(props.spaceId, page.value)
      if (!alive || generation !== listNumber) return
      writes.value = result
    }
    listError.value = ''
    if (page.value > 1 && page.value > totalPages.value) page.value = Math.max(1, totalPages.value)
  } catch (e) {
    if (alive && generation === listNumber) {
      files.value = undefined
      writes.value = undefined
      listError.value = (e as Error).message
    }
  }
}
async function refresh() {
  const generation = ++updateNumber
  now.value = Date.now()
  try {
    const status = await connectorStatus(props.spaceId)
    if (!alive || generation !== updateNumber) return
    if (binding.value?.id !== status.binding?.id) {
      clearRead()
      clearLists()
      confirmBinding.value = undefined
      page.value = 1
    }
    connection.value = status
    error.value = ''
    if (connected.value) {
      pairing.value = undefined
      await loadList()
    }
  } catch (e) {
    if (alive && generation === updateNumber) {
      error.value = (e as Error).message
      if (!isTemporary(e)) {
        connection.value = undefined
        pairing.value = undefined
        clearLists()
        clearRead()
      }
    }
  } finally {
    if (alive && generation === updateNumber) loading.value = false
  }
}
async function readSelected() {
  const file = selection.value
  if (!file || props.disabled) return clearRead()
  const generation = ++readNumber
  try {
    const result = await requestLocalFile(props.spaceId, file)
    if (!alive || generation !== readNumber) return
    if (props.disabled) return clearRead()
    if (result.status === 'pending') {
      pending.value = true
      return
    }
    if (result.status !== 'synced' || !result.file || !result.entry_id || result.file.id !== result.file_id) {
      throw new Error(syncReason(result.error_code) || '未取得所选文件版本，请刷新后重试。')
    }
    clearRead()
    emit('reference', { ...result.file, workspace_entry_id: result.entry_id })
  } catch (e) {
    if (alive && generation === readNumber) {
      if (isTemporary(e)) {
        pending.value = true
        return
      }
      clearRead()
      toast.error((e as Error).message)
      void loadList()
    }
  }
}
function choose(file: LocalFile) {
  if (props.disabled || selection.value || (!file.file_id && !canQueue.value)) return
  selection.value = file
  void readSelected()
}
async function poll() {
  await refresh()
  if (!alive) return
  if (connected.value && pending.value) await readSelected()
  if (alive) timer = setTimeout(poll, pairing.value || pending.value ? 1800 : 5000)
}
onMounted(poll)
onBeforeUnmount(() => {
  alive = false
  clearTimeout(timer)
})
watch([view, search], () => {
  if (page.value !== 1) page.value = 1
  else void loadList()
})
watch(page, loadList)

async function pair() {
  if (actionBusy.value || !canQueue.value) return
  actionBusy.value = true
  try {
    const code = await startPairing(props.spaceId)
    if (alive) {
      pairing.value = code
      now.value = Date.now()
      await refresh()
    }
  } catch (e) {
    if (alive) toast.error((e as Error).message)
  } finally { actionBusy.value = false }
}
async function unlink() {
  const target = confirmBinding.value
  if (actionBusy.value || !target || !canManage.value) return
  actionBusy.value = true
  try {
    await removeBinding(props.spaceId, target.id)
    if (alive) {
      pairing.value = undefined
      confirmBinding.value = undefined
      clearRead()
      await refresh()
    }
  } catch (e) {
    if (alive) {
      toast.error((e as Error).message)
      if (e instanceof ApiError && e.status === 409) await refresh()
    }
  } finally { actionBusy.value = false }
}
async function copy(text: string, label: string) {
  try {
    await navigator.clipboard.writeText(text)
    toast.success(label + '已复制')
  } catch { toast.warning('请选中文本后复制。') }
}
</script>
<template>
  <section class="local-directory" aria-label="本地目录连接">
    <p v-if="loading" role="status">正在读取设备状态…</p>
    <div v-else-if="error" role="alert">
      <p class="inline-error">{{ error }}</p>
      <NButton size="small" @click="refresh">重试</NButton>
    </div>
    <template v-else-if="!connected">
      <h4><FolderOpen :size="18" /> 连接电脑上的目录</h4>
      <p>在目录所在的电脑上启动连接器。连接后，可按需引用文件，正式产物会写回所选目录。</p>
      <div v-if="canQueue" class="pairing">
        <NButton v-if="!codeValid" type="primary" size="small" :loading="actionBusy" @click="pair">
          {{ binding?.status === 'pairing' ? '重新生成配对码' : '生成配对码' }}
        </NButton>
        <p v-if="pairing && !codeValid" role="status">配对码已过期，请重新生成。</p>
        <template v-if="codeValid && pairing">
          <div class="code-line">
            <strong class="pair-code">{{ pairing.pairing_code }}</strong>
            <NButton size="tiny" @click="copy(pairing.pairing_code, '配对码')">复制配对码</NButton>
          </div>
          <small>配对码有效至 {{ formatTime(pairing.expires_at) }}</small>
          <ol>
            <li><a href="/downloads/haigong-directory-connector.pyz" download>下载桌面连接器</a>，在装有 Python 3.10 或更高版本的电脑上打开，或在下载目录运行
              <div class="code-line"><code>{{ launchCommand }}</code><NButton size="tiny" @click="copy(launchCommand, '启动命令')">复制命令</NButton></div>
            </li>
            <li>在连接器中填写工作台地址与配对码，选择目录并连接。网页关闭后，请保持连接器运行。</li>
          </ol>
          <div class="code-line"><code>{{ address }}</code><NButton size="tiny" @click="copy(address, '工作台地址')">复制地址</NButton></div>
        </template>
      </div>
      <p v-else>{{ archived ? '此空间已归档。' : '连接设备需要文件写入权限。' }}</p>
    </template>
    <template v-else-if="binding">
      <div class="device-heading">
        <Monitor :size="18" /><strong>{{ binding.device_name }}</strong>
        <span class="device-state" :class="{online:binding.online}">{{ binding.online ? '在线' : '离线' }}</span>
      </div>
      <dl>
        <div><dt>绑定目录</dt><dd>{{ binding.root_name }}</dd></div>
        <div><dt>最近同步</dt><dd>{{ binding.last_sync_at ? formatTime(binding.last_sync_at) : '等待首次同步' }}</dd></div>
      </dl>
      <p v-if="!binding.online" class="muted">在已绑定的电脑上打开连接器，即可继续读取和回写。</p>
      <div class="local-tabs">
        <NButton size="small" :type="view === 'files' ? 'primary' : 'default'" @click="view='files'">本机文件</NButton>
        <NButton size="small" :type="view === 'writes' ? 'primary' : 'default'" @click="view='writes'">回写记录</NButton>
        <NButton size="small" quaternary aria-label="刷新目录状态" title="刷新目录状态" @click="refresh"><RefreshCw :size="15"/></NButton>
      </div>
      <p class="muted">待写回 {{ binding.pending_writes }} 项 · 冲突 {{ binding.conflicts }} 项</p>
      <NInput v-if="view === 'files'" v-model:value="search" clearable placeholder="按文件名或相对路径搜索" :input-props="{'aria-label':'搜索本机文件'}">
        <template #prefix><Search :size="15"/></template>
      </NInput>
      <p v-if="selection" role="status">
        {{ pending ? (binding.online ? '正在同步' : '设备离线，等候读取') : '正在请求' }}「{{ selection.relative_path }}」。
        <NButton v-if="pending" text size="tiny" @click="clearRead">取消自动引用</NButton>
      </p>
      <p v-if="listError" role="alert" class="inline-error">{{ listError }}</p>
      <template v-else-if="view === 'files'">
        <p v-if="!files" role="status">正在读取文件清单…</p>
        <p v-else-if="!files.items.length">{{ search ? '没有匹配的本机文件' : '目录中暂无可用文件' }}</p>
        <ul v-else>
          <li v-for="file in files.items" :key="file.id">
            <FileText :size="15"/><span class="row-copy"><strong>{{ file.relative_path }}</strong>
              <small>{{ formatBytes(file.size_bytes) }} · {{ file.file_id ? '当前版本已读取' : '仅目录信息' }}</small></span>
            <NButton v-if="!disabled && (file.file_id || canQueue)" text size="small" :disabled="!!selection"
              :aria-label="'引用本机文件 '+file.relative_path" @click="choose(file)">引用</NButton>
          </li>
        </ul>
      </template>
      <template v-else>
        <p v-if="!writes" role="status">正在读取回写记录…</p>
        <p v-else-if="!writes.items.length">暂无正式产物回写记录</p>
        <ul v-else>
          <li v-for="write in writes.items" :key="write.id">
            <FileText :size="15"/><span class="row-copy"><strong>{{ write.relative_path }}</strong>
              <small>{{ writebackLabel[write.status] }}<template v-if="write.error_code"> · {{ syncReason(write.error_code) }}</template></small>
              <small v-if="write.actual_path && write.actual_path !== write.relative_path">本机副本：{{ write.actual_path }}</small>
            </span>
          </li>
        </ul>
      </template>
      <div v-if="totalPages > 1" class="local-tabs">
        <NButton size="small" :disabled="page < 2" @click="page--">上一页</NButton>
        {{ page }} / {{ totalPages }}
        <NButton size="small" :disabled="page >= totalPages" @click="page++">下一页</NButton>
      </div>
    </template>
    <NButton v-if="binding && canManage" class="disconnect" text size="small"
      @click="confirmBinding = {id:binding.id,name:binding.device_name || '此设备'}">
      {{ connected ? '解除目录绑定' : '取消配对' }}
    </NButton>
    <NModal :show="!!confirmBinding" preset="dialog" title="解除目录绑定" positive-text="确认解除" negative-text="取消"
      :loading="actionBusy" @positive-click="unlink" @negative-click="confirmBinding=undefined"
      @update:show="v => {if (!v && !actionBusy) confirmBinding=undefined}">
      解除后将停止与{{ confirmBinding?.name }}交换文件，已同步的项目文件和本机文件会保留。
    </NModal>
  </section>
</template>
<style scoped>
.local-directory{margin-top:16px;overflow-wrap:anywhere}
.local-directory h4,.device-heading,.local-tabs,.code-line{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.local-directory h4{margin:0;font-size:15px}
.local-directory p,.local-directory ol{line-height:1.65}
.local-directory ol{padding-left:21px}
.local-directory ol li{padding:3px 0}
.local-directory a{color:var(--accent)}
.pairing,.device-heading{margin:12px 0}
.code-line{margin:6px 0}
.code-line code,.pair-code{user-select:all;background:var(--surface-raised);padding:3px 6px}
.pair-code{font-size:20px;letter-spacing:.08em}
.device-state{font-size:12px;color:var(--text-muted)}
.device-state.online{color:var(--success)}
.local-directory dl{margin:10px 0 16px}
.local-directory dl div{display:flex;gap:12px}
.local-directory dt,.muted,.local-directory small{color:var(--text-muted)}
.local-directory dd{margin:0;min-width:0}
.local-directory ul{list-style:none;padding:0;margin:8px 0}
.local-directory ul li{display:flex;align-items:center;gap:8px;padding:8px 0;border-bottom:1px solid var(--border-soft)}
.local-directory li svg{flex-shrink:0}
.row-copy{display:grid;flex:1;min-width:0}
.row-copy small{font-size:12px}
.disconnect{margin-top:16px}
</style>
