<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { NButton, NDrawer, NDrawerContent, NInput, NModal, useMessage } from 'naive-ui'
import { ArrowLeft, Download, FileText, Folder, Paperclip, Search, Trash2 } from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import { api, formatBytes, type Page } from '../api/client'
import { downloadAttachment, type Attachment } from '../api/conversation'
import {
  editSpace,
  listEntries,
  refreshWorkspaceNavigation,
  type Workspace,
  type WorkspaceEntry,
  type WorkspaceChoice,
} from '../api/workspaces'
import { useAuth } from '../stores/auth'
import WorkspaceImport from './WorkspaceImport.vue'
import WorkspaceLocalDirectory from './WorkspaceLocalDirectory.vue'
import WorkspaceBrowserDirectory from './WorkspaceBrowserDirectory.vue'
import { directoryOwner, workspaceDirectory, type DirectoryHandle } from '../lib/browserDirectories'
import { writebackLabel } from '../api/workspaceConnector'
import MarkdownReply from './MarkdownReply.vue'

const props = defineProps<{ space: WorkspaceChoice; disabled?: boolean; initialTab?: 'files' | 'browser' | 'local' }>()
const emit = defineEmits<{ close: []; reference: [file: Attachment]; changed: [space: Workspace] }>()
const auth = useAuth(),
  router = useRouter(),
  toast = useMessage()
const current = ref<Workspace>(),
  trail = ref<{ id: string; name: string }[]>([]),
  tab = ref<'files' | 'artifacts' | 'browser' | 'local'>(props.initialTab || 'files')
const browserRoot = shallowRef<DirectoryHandle>()
const storedFiles = computed(() => tab.value === 'files' || tab.value === 'artifacts')
const q = ref(''),
  page = ref(1),
  data = ref<Page<WorkspaceEntry>>(),
  loading = ref(false),
  failure = ref('')
const action = ref<'' | 'folder' | 'link' | 'rename' | 'archive' | 'remove'>(''),
  value = ref(''),
  busy = ref(false)
const pendingRemove = ref<WorkspaceEntry>(),
  importing = ref(false),
  preview = ref<{ id: string; name: string; content: string }>()
const existing = ref<Page<Attachment>>(),
  sourcePage = ref(1),
  sourceQuery = ref(''),
  existingLoading = ref(false)
const canRead = computed(() => auth.can('files:read'))
const canWrite = computed(
  () => canRead.value && auth.can('files:write') && current.value && !current.value.archived_at,
)
const restoring = computed(() => action.value === 'archive' && !!current.value?.archived_at)
const parent = computed(() => trail.value.at(-1)?.id)
let fetchGeneration = 0,
  sourceGeneration = 0,
  previewGeneration = 0
const groups = computed(() => {
  const items = data.value?.items || []
  if (tab.value === 'files') return [{ id: 'files', name: '', items }]
  const byConversation = new Map<string, { id: string; name: string; items: WorkspaceEntry[] }>()
  for (const item of items) {
    const id = item.source_conversation_id || 'other'
    if (!byConversation.has(id))
      byConversation.set(id, {
        id,
        name:
          item.source_conversation_title ||
          (item.source_conversation_id ? '来源会话 ' + id.slice(0, 8) : '其他交付'),
        items: [],
      })
    byConversation.get(id)!.items.push(item)
  }
  return [...byConversation.values()]
})
function closeImport() {
  importing.value = false
  void reload()
}
async function reload(quiet = false) {
  const epoch = ++fetchGeneration
  if (!quiet) loading.value = true
  failure.value = ''
  try {
    const [space, entries] = await Promise.all([
      api<Workspace>('/workspaces/' + props.space.id),
      canRead.value && storedFiles.value
        ? listEntries(props.space.id, {
            parent_id: tab.value === 'files' && !q.value ? parent.value : undefined,
            q: q.value.trim(),
            page: page.value,
            artifacts: tab.value === 'artifacts',
          })
        : undefined,
    ])
    if (epoch === fetchGeneration) {
      current.value = space
      data.value = entries
    }
  } catch (e) {
    if (epoch === fetchGeneration) {
      failure.value = (e as Error).message
      data.value = undefined
    }
  } finally {
    if (epoch === fetchGeneration) loading.value = false
  }
}
watch(
  [() => props.space.id, () => directoryOwner(auth.user), canRead],
  async ([id, owner, allowed], _, cleanup) => {
    let active = true
    cleanup(() => { active = false })
    browserRoot.value = undefined
    if (!allowed || !owner) return
    try {
      const root = await workspaceDirectory(owner, id)
      if (active) browserRoot.value = root
    } catch (e) {
      if (active && tab.value === 'browser') toast.error((e as Error).message)
    }
  }, { immediate: true },
)
watch(
  [() => props.space.id, () => auth.viewEpoch],
  () => {
    trail.value = []
    q.value = ''
    action.value = ''
    preview.value = undefined
    previewGeneration++
    current.value = undefined
    data.value = undefined
    page.value = 1
    void reload()
  },
  { immediate: true },
)
watch([q, tab, parent], () => {
  page.value = 1
  void reload()
})
watch(page, () => void reload())
let refreshTimer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  refreshTimer = setInterval(() => {
    if (!document.hidden && !loading.value && tab.value === 'artifacts' &&
        data.value?.items.some(item => item.writeback?.status === 'pending')) void reload(true)
  }, 5000)
})
onBeforeUnmount(() => { clearInterval(refreshTimer); fetchGeneration++ })
function openFolder(item: WorkspaceEntry) {
  trail.value = [...trail.value, { id: item.id, name: item.name }]
  q.value = ''
  page.value = 1
}
async function showFile(file: Attachment) {
  const epoch = ++previewGeneration
  try {
    if (!/\.(md|markdown)$/i.test(file.name)) {
      await downloadAttachment(file)
      return
    }
    const p = await api<{ id: string; name: string; content: string }>('/files/' + file.id + '/preview')
    if (epoch === previewGeneration) preview.value = p
  } catch (e) {
    toast.error((e as Error).message)
  }
}
async function listExisting() {
  const epoch = ++sourceGeneration
  existingLoading.value = true
  try {
    const found = await api<Page<Attachment>>(
      '/files?owned_only=true&status=ready&page_size=20&page=' +
        sourcePage.value +
        '&q=' +
        encodeURIComponent(sourceQuery.value.trim()),
    )
    if (epoch === sourceGeneration) existing.value = found
  } catch (e) {
    if (epoch === sourceGeneration) toast.error((e as Error).message)
  } finally {
    if (epoch === sourceGeneration) existingLoading.value = false
  }
}
watch([sourcePage, sourceQuery], () => {
  if (action.value === 'link') void listExisting()
})
function begin(which: typeof action.value, item?: WorkspaceEntry) {
  action.value = which
  value.value = which === 'rename' || restoring.value ? current.value?.name || '' : ''
  if (which === 'link') {
    sourcePage.value = 1
    sourceQuery.value = ''
    existing.value = undefined
    void listExisting()
  }
  if (which === 'remove') pendingRemove.value = item
}
async function apply(file?: Attachment) {
  if (busy.value) return
  busy.value = true
  try {
    const base = '/workspaces/' + props.space.id
    if (action.value === 'rename' || action.value === 'archive') {
      if (!current.value) return
      const next = await editSpace(
        current.value,
        action.value === 'rename'
          ? { name: value.value.trim() }
          : restoring.value
            ? { archived: false, name: value.value.trim() }
            : { archived: true },
      )
      current.value = next
      emit('changed', next)
      refreshWorkspaceNavigation(next)
    } else if (action.value === 'remove' && pendingRemove.value)
      await api(base + '/entries/' + pendingRemove.value.id, { method: 'DELETE' })
    else
      await api(base + '/entries', {
        method: 'POST',
        body: JSON.stringify({
          kind: file ? 'file' : 'folder',
          name: file?.name || value.value.trim(),
          file_id: file?.id,
          parent_id: parent.value,
        }),
      })
    action.value = ''
    await reload()
  } catch (e) {
    toast.error((e as Error).message)
  } finally {
    busy.value = false
  }
}
function goToSource(item: WorkspaceEntry) {
  emit('close')
  if (item.source_conversation_id)
    void router.push({
      path: '/chat/' + item.source_conversation_id,
      hash: item.source_message_id ? '#message-' + item.source_message_id : undefined,
    })
}
</script>
<template>
  <NDrawer
    :show="true"
    placement="right"
    :width="'min(480px, 100vw)'"
    @update:show="
      (v) => {
        if (!v) emit('close')
      }
    "
  >
    <NDrawerContent :title="current?.name || space.name" header-class="ws-files-header" closable>
      <div v-if="canRead" class="ws-actions">
        <NButton size="small" :type="tab === 'files' ? 'primary' : 'default'" @click="tab = 'files'">
          空间文件
        </NButton>
        <NButton size="small" :type="tab === 'artifacts' ? 'primary' : 'default'" @click="tab = 'artifacts'">
          产物
        </NButton>
        <NButton v-if="browserRoot" size="small" :type="tab === 'browser' ? 'primary' : 'default'" @click="tab = 'browser'">
          原目录
        </NButton>
        <NButton size="small" :type="tab === 'local' ? 'primary' : 'default'" @click="tab = 'local'">
          本地目录
        </NButton>
        <NButton v-if="storedFiles" size="small" quaternary @click="reload()">刷新</NButton>
      </div>
      <div class="ws-actions" v-if="current && storedFiles">
        <NButton size="tiny" text :disabled="!!current.archived_at" @click="begin('rename')">改名</NButton>
        <NButton size="tiny" text @click="begin('archive')">
          {{ current.archived_at ? '恢复空间' : '归档空间' }}
        </NButton>
      </div>
      <div class="ws-actions" v-if="tab === 'files' && canWrite">
        <NButton size="small" @click="begin('folder')">新建目录</NButton>
        <NButton size="small" @click="begin('link')">从文件空间添加</NButton>
        <NButton size="small" @click="importing = true">导入文件夹</NButton>
      </div>
      <NInput
        v-if="canRead && storedFiles"
        v-model:value="q"
        clearable
        placeholder="在项目中搜索文件"
        :input-props="{ 'aria-label': '在项目中搜索文件' }"
      >
        <template #prefix><Search :size="15" /></template>
      </NInput>
      <div v-if="canRead && tab === 'files' && !q" class="ws-path">
        <button v-if="trail.length" type="button" @click="trail = trail.slice(0, -1)">
          <ArrowLeft :size="15" />
          上一级
        </button>
        {{ [space.name, ...trail.map((i) => i.name)].join(' / ') }}
      </div>
      <p v-if="failure" role="alert" class="inline-error">{{ failure }}</p>
      <template v-else-if="canRead && tab === 'browser'">
        <WorkspaceBrowserDirectory v-if="current && browserRoot" :root="browserRoot" :space-id="space.id"
          :archived="!!current.archived_at" :disabled="disabled" @reference="file => emit('reference', file)" />
        <p v-else-if="!loading">请从工作空间菜单重新打开原目录。</p>
      </template>
      <WorkspaceLocalDirectory v-else-if="canRead && tab === 'local' && current" :key="space.id + ':' + auth.viewEpoch"
        :space-id="space.id" :archived="!!current.archived_at" :disabled="disabled" @reference="file => emit('reference', file)" />
      <p v-else-if="loading" role="status">读取中…</p>
      <p v-else-if="!canRead">项目文件需要文件读取权限。</p>
      <p v-else-if="!data?.items.length">
        {{ tab === 'artifacts' ? '暂无交付产物' : q ? '没有匹配的文件' : '此目录暂无文件' }}
      </p>
      <template v-else>
        <section v-for="group in groups" :key="group.id">
          <h4 v-if="group.name">{{ group.name }}</h4>
          <ul class="ws-entries">
            <li v-for="item in group.items" :key="item.id">
              <button
                type="button"
                class="ws-entry-main"
                @click="item.kind === 'folder' ? openFolder(item) : item.file && showFile(item.file)"
              >
                <Folder v-if="item.kind === 'folder'" :size="18" />
                <FileText v-else :size="18" />
                <span>
                  <strong>{{ item.name }}</strong>
                  <small>
                    {{
                      q || tab === 'artifacts'
                        ? item.relative_path
                        : item.file
                          ? formatBytes(item.file.size_bytes)
                          : '目录'
                    }}
                  </small>
                  <small v-if="item.source_kind === 'local'">来源：本地目录</small>
                  <small v-if="item.writeback">
                    {{ writebackLabel[item.writeback.status] }}
                    <template v-if="item.writeback.actual_path && item.writeback.status === 'conflict'"> · {{ item.writeback.actual_path }}</template>
                  </small>
                </span>
              </button>
              <button
                v-if="item.file && !disabled"
                type="button"
                class="icon-button"
                :aria-label="'引用到输入框 ' + item.name"
                title="引用到输入框"
                @click="emit('reference', { ...item.file, workspace_entry_id: item.id })"
              >
                <Paperclip :size="16" />
              </button>
              <button
                v-if="item.file"
                type="button"
                class="icon-button"
                :aria-label="'下载 ' + item.name"
                title="下载"
                @click="downloadAttachment(item.file).catch((e) => toast.error(e.message))"
              >
                <Download :size="16" />
              </button>
              <button
                v-if="canWrite"
                type="button"
                class="icon-button"
                :aria-label="'移除 ' + item.name"
                title="移出工作空间"
                @click="begin('remove', item)"
              >
                <Trash2 :size="15" />
              </button>
              <NButton
                size="tiny"
                text
                v-if="tab === 'artifacts' && item.source_conversation_id"
                @click="goToSource(item)"
              >
                来源会话
              </NButton>
            </li>
          </ul>
        </section>
      </template>
      <div v-if="storedFiles && data && data.total > data.page_size" class="ws-actions">
        <NButton size="small" :disabled="page <= 1" @click="page--">上一页</NButton>
        {{ page }} / {{ Math.ceil(data.total / data.page_size) }}
        <NButton size="small" :disabled="page * data.page_size >= data.total" @click="page++">下一页</NButton>
      </div>
    </NDrawerContent>
  </NDrawer>
  <WorkspaceImport v-if="importing" :space="space" @close="closeImport" />
  <NModal
    :show="!!action"
    preset="card"
    class="ws-modal"
    :title="
      {
        folder: '新建目录',
        link: '从文件空间添加',
        rename: '重命名空间',
        archive: current?.archived_at ? '恢复空间' : '归档空间',
        remove: '从空间移除',
        '': '',
      }[action]
    "
    @update:show="
      (v) => {
        if (!v) action = ''
      }
    "
  >
    <template v-if="action === 'link'">
      <NInput v-model:value="sourceQuery" placeholder="搜索个人文件" @update:value="sourcePage = 1" />
      <p v-if="existingLoading">读取中…</p>
      <p v-else-if="!existing?.items.length">没有可用文件</p>
      <ul class="ws-entries">
        <li v-for="f in existing?.items" :key="f.id">
          <span>{{ f.name }}</span>
          <NButton size="small" :disabled="busy" @click="apply(f)">添加</NButton>
        </li>
      </ul>
      <div v-if="existing && existing.total > existing.page_size" class="ws-actions">
        <NButton :disabled="sourcePage <= 1" @click="sourcePage--">上一页</NButton>
        <NButton :disabled="sourcePage * existing.page_size >= existing.total" @click="sourcePage++">
          下一页
        </NButton>
      </div>
    </template>
    <NInput
      v-else-if="action === 'rename' || action === 'folder' || restoring"
      v-model:value="value"
      :placeholder="restoring ? '恢复后的空间名称' : '输入名称'"
      maxlength="120"
      @keydown.enter="value.trim() && apply()"
    />
    <p v-else>
      {{
        action === 'remove'
          ? '仅移除本空间中的引用，原文件仍保留。'
          : current?.archived_at
            ? '恢复后可以继续添加文件及发送任务。'
            : '归档后此空间只读，可从已归档列表恢复。'
      }}
    </p>
    <template #footer>
      <div class="ws-modal-actions">
        <NButton @click="action = ''">取消</NButton>
        <NButton
          v-if="action !== 'link'"
          type="primary"
          :loading="busy"
          :disabled="(action === 'folder' || action === 'rename' || restoring) && !value.trim()"
          @click="apply()"
        >
          确认
        </NButton>
      </div>
    </template>
  </NModal>
  <NModal
    :show="!!preview"
    preset="card"
    :title="preview?.name"
    class="ws-modal ws-preview"
    @update:show="
      (v) => {
        if (!v) preview = undefined
      }
    "
  >
    <MarkdownReply v-if="preview" :content="preview.content" />
  </NModal>
</template>
<style scoped>
.ws-path {
  overflow-wrap: anywhere;
  margin: 12px 0;
  color: var(--text-muted);
  font-size: 12px;
}
.ws-path button,
.ws-entry-main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 0;
  background: none;
  color: var(--text-primary);
  cursor: pointer;
  font: inherit;
  text-align: left;
}
.ws-entries {
  list-style: none;
  padding: 0;
}
.ws-entries li {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 8px 0;
  border-bottom: 1px solid var(--border-soft);
  flex-wrap: wrap;
}
.ws-entries li > span {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
.ws-entry-main {
  flex: 1;
  min-width: 100px;
  overflow-wrap: anywhere;
}
.ws-entry-main svg {
  flex-shrink: 0;
}
.ws-entry-main span {
  display: grid;
  min-width: 0;
}
.ws-entry-main small {
  color: var(--text-muted);
  line-height: 1.5;
}
</style>
