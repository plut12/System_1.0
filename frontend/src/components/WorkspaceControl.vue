<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, watch, type Component } from 'vue'
import { NButton, NCheckbox, NModal, NPopover, useMessage } from 'naive-ui'
import { Archive, Check, ChevronDown, Folder, FolderOpen, FolderX, Plus, Search } from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'
import type { Attachment } from '../api/conversation'
import {
  listSpaces,
  refreshWorkspaceNavigation,
  type WorkspaceChoice,
  type WorkspaceHost,
  type Workspace,
} from '../api/workspaces'
import WorkspaceFiles from './WorkspaceFiles.vue'
import WorkspaceCreateDialog from './WorkspaceCreateDialog.vue'
import { useWorkspaceDesktop } from '../stores/workspaceDesktop'
import { directoryOwner, directoryPicker, openDirectorySpace, workspaceDirectory } from '../lib/browserDirectories'

const props = defineProps<{ show: boolean; disabled: boolean }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; reference: [file: Attachment]; 'focus-input': []; blocked: [value: boolean] }>()
const host = inject<WorkspaceHost>('project-workspace'),
  auth = useAuth(),
  chats = useConversations(),
  router = useRouter(),
  toast = useMessage()
const choice = computed(() => host?.selection.value ?? null),
  conversation = computed(() => host?.conversation.value)
const desktop = useWorkspaceDesktop()
const showTrigger = computed(() => !!host?.showSelector.value)
const pickerSurface = computed<Component>(() => showTrigger.value ? NPopover : NModal)
const pickerOptions = computed(() => showTrigger.value
  ? { trigger: 'click', placement: 'top-start', raw: true, showArrow: false, disabled: props.disabled || binding.value }
  : { preset: 'card', title: '选择工作空间', 'aria-label': '选择工作空间', class: 'ws-modal ws-picker-modal', autoFocus: false })
const trigger = ref<HTMLButtonElement>(),
  panel = ref<HTMLElement>(),
  q = ref(''),
  spaces = ref<Workspace[]>([]),
  archived = ref(false)
const page = ref(1),
  total = ref(0),
  loading = ref(false),
  failure = ref(''),
  modal = ref<'' | 'new' | 'switch' | 'connector'>('')
type FileTab = 'files' | 'browser' | 'local'
const fileTab = ref<FileTab>('files'), afterSwitch = ref<FileTab>(), opening = ref(false), binding = ref(false)
const browsing = ref<WorkspaceChoice>(),
  target = ref<WorkspaceChoice | null>(null),
  oldFiles = ref<Attachment[]>([]),
  marked = ref<string[]>([])
const request = ref(''),
  busy = ref(false),
  moveFilesLoading = ref(false),
  selectingMove = ref(false)
let loadEpoch = 0,
  artifactEpoch = 0,
  scopeEpoch = 0
let pickerRequest: AbortController | undefined
watch(() => opening.value || binding.value, value => emit('blocked', value), { flush: 'sync' })
onBeforeUnmount(() => {
  scopeEpoch++
  pickerRequest?.abort()
  opening.value = false
  binding.value = false
})
async function list(more = false) {
  const epoch = ++loadEpoch,
    number = more ? page.value + 1 : 1
  loading.value = true
  failure.value = ''
  if (!more) {
    spaces.value = []
    total.value = 0
  }
  try {
    const result = await listSpaces(q.value.trim(), number, archived.value)
    if (epoch === loadEpoch) {
      spaces.value = more ? [...spaces.value, ...result.items] : result.items
      page.value = number
      total.value = result.total
    }
  } catch (e) {
    if (epoch === loadEpoch) failure.value = (e as Error).message
  } finally {
    if (epoch === loadEpoch) loading.value = false
  }
}
function close(focus = false) {
  emit('update:show', false)
  if (focus) void nextTick(() => trigger.value?.focus())
}
function dismiss() {
  modal.value = ''
  artifactEpoch++
  void nextTick(() => trigger.value?.focus())
}
watch(
  () => props.show,
  (open) => {
    if (open) {
      q.value = ''
      archived.value = false
      void list()
      void nextTick(() => panel.value?.querySelector('input')?.focus())
    } else loadEpoch++
  },
)
watch([q, archived], () => {
  if (props.show) void list()
})
watch([() => conversation.value?.id, () => auth.viewEpoch, () => directoryOwner(auth.user)], () => {
  scopeEpoch++
  pickerRequest?.abort()
  close()
  modal.value = ''
  artifactEpoch++
  browsing.value = undefined
  spaces.value = []
  oldFiles.value = []
  marked.value = []
  afterSwitch.value = undefined
})
function keyboard(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    close(true)
    return
  }
  if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
  if ((event.key === 'Home' || event.key === 'End') && event.target instanceof HTMLInputElement) return
  const buttons = [...(panel.value?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') || [])]
  if (!buttons.length) return
  event.preventDefault()
  const i = buttons.indexOf(document.activeElement as HTMLButtonElement)
  const to =
    event.key === 'Home'
      ? 0
      : event.key === 'End'
        ? buttons.length - 1
        : event.key === 'ArrowUp'
          ? i <= 0
            ? buttons.length - 1
            : i - 1
          : (i + 1) % buttons.length
  buttons[to]?.focus()
}
async function openFolder() {
  if (opening.value || desktop.checking || desktop.opening || props.disabled || !auth.can('files:read') || !auth.can('files:write')) return
  close()
  const native = desktop.available
  const pick = native ? undefined : directoryPicker()
  if (!native && !pick) {
    if (choice.value) manage(choice.value, 'local')
    else openNew('connector')
    return
  }
  const epoch = scopeEpoch
  const owner = directoryOwner(auth.user)
  const ensureCurrent = () => {
    if (epoch !== scopeEpoch || owner !== directoryOwner(auth.user) || props.disabled || !auth.can('files:write') || !auth.can('files:read')) {
      throw new DOMException('工作空间已改变', 'AbortError')
    }
  }
  opening.value = true
  try {
    let space: Workspace
    if (pick) {
      const root = await pick({ mode: 'read', id: 'haigong-workspace' })
      ensureCurrent()
      space = await openDirectorySpace(owner, root, ensureCurrent)
    } else {
      pickerRequest = new AbortController()
      const selection = await desktop.pick(pickerRequest.signal)
      ensureCurrent()
      if (!selection || selection.status === 'cancelled') {
        void nextTick(() => trigger.value?.focus())
        return
      }
      space = selection.space
    }
    ensureCurrent()
    refreshWorkspaceNavigation()
    if (space.archived_at) {
      manage(space)
      toast.info('该目录所属工作空间已归档，可在此恢复。')
    } else select(space, 'browser')
  } catch (e) {
    if (epoch === scopeEpoch) {
      if ((e as Error).name !== 'AbortError') toast.error((e as Error).message)
      void nextTick(() => trigger.value?.focus())
    }
  } finally {
    pickerRequest = undefined
    opening.value = false
  }
}
function openNew(kind: 'new' | 'connector' = 'new') {
  close()
  modal.value = kind
}
function chooseWorkspace(space: Workspace) {
  request.value = crypto.randomUUID()
  if (space.archived_at) manage(space)
  else select(space)
}
function select(space: WorkspaceChoice | null, openTab?: FileTab) {
  close()
  if (!host || binding.value) return
  if (!conversation.value || choice.value?.id === space?.id) {
    if (!conversation.value) host.selectDraft(space)
    dismiss()
    if (openTab === 'browser') void nextTick(() => emit('focus-input'))
    if (space && openTab === 'local') manage(space, openTab)
    return
  }
  // 空会话直接保存空间归属，首条消息等待绑定成功或明确失败后才可提交。
  if (showTrigger.value) {
    void bind(space, openTab, [])
    return
  }
  target.value = space
  afterSwitch.value = openTab
  request.value = crypto.randomUUID()
  oldFiles.value = []
  marked.value = []
  moveFilesLoading.value = false
  selectingMove.value = !space
  modal.value = 'switch'
}
async function chooseMove() {
  selectingMove.value = true
  oldFiles.value = []
  marked.value = []
  if (!target.value || !auth.can('files:write') || !auth.can('files:read') || !conversation.value) return
  const epoch = ++artifactEpoch
  moveFilesLoading.value = true
  try {
    const result = await api<{ items: Attachment[] }>(
      '/conversations/' + conversation.value.id + '/workspace-artifacts',
    )
    if (epoch === artifactEpoch) oldFiles.value = result.items
  } catch (e) {
    if (epoch === artifactEpoch) toast.error((e as Error).message)
  } finally {
    if (epoch === artifactEpoch) moveFilesLoading.value = false
  }
}
async function bind(space: WorkspaceChoice | null, tab: FileTab | undefined, artifacts: string[]) {
  if (!host || binding.value) return
  binding.value = true
  const epoch = scopeEpoch
  try {
    await host.rebind(space, artifacts)
    if (scopeEpoch !== epoch) return
    refreshWorkspaceNavigation()
    dismiss()
    if (tab === 'browser') void nextTick(() => emit('focus-input'))
    if (space && tab === 'local') manage(space, tab)
  } catch (e) {
    if (scopeEpoch === epoch) toast.error((e as Error).message)
  } finally {
    binding.value = false
  }
}
async function newInTarget() {
  if (busy.value) return
  busy.value = true
  try {
    const row = await chats.create(
      undefined,
      undefined,
      'ask',
      [],
      target.value?.id,
      request.value || (request.value = crypto.randomUUID()),
    )
    dismiss()
    await router.push('/chat/' + row.id)
    refreshWorkspaceNavigation()
  } catch (e) {
    toast.error((e as Error).message)
  } finally {
    busy.value = false
  }
}
function created(space: Workspace) {
  if (modal.value !== 'new' && modal.value !== 'connector') return
  const tab = modal.value === 'connector' ? 'local' : undefined
  modal.value = ''
  select(space, tab)
}
function manage(space: WorkspaceChoice, tab: FileTab = 'files') {
  close()
  fileTab.value = tab
  browsing.value = space
}
watch([() => chats.workspaceRequest, () => conversation.value?.id, () => props.disabled], ([request, id, disabled]) => {
  if (!request || request.id !== id) return
  if (request.action === 'select' && disabled) return
  chats.workspaceRequest = undefined
  if (request.action === 'select') emit('update:show', true)
  else if (choice.value && auth.can('files:read')) manage(choice.value)
}, { immediate: true, flush: 'post' })
async function browseChoice(space: WorkspaceChoice) {
  const epoch = scopeEpoch
  close()
  let tab: FileTab = 'files'
  if (auth.can('files:read')) {
    try {
      if (await workspaceDirectory(directoryOwner(auth.user), space.id)) tab = 'browser'
    } catch { /* The hosted file tree remains usable when browser storage is unavailable. */ }
  }
  if (epoch === scopeEpoch) manage(space, tab)
}
watch(
  () => host?.showFilesRequest.value,
  () => {
    if (choice.value && auth.can('files:read')) manage(choice.value)
  },
)
function workspaceChanged(space: Workspace) {
  browsing.value = space
}
function reference(file: Attachment) {
  if (!browsing.value) return
  emit('reference', {
    ...file,
    workspace_source_id: browsing.value.id,
    workspace_source_name: browsing.value.name,
  })
  browsing.value = undefined
}
defineExpose({ browse: manage })
</script>
<template>
  <component
    v-if="host"
    :is="pickerSurface"
    :show="show"
    v-bind="pickerOptions"
    @update:show="emit('update:show', $event)"
  >
    <template v-if="showTrigger" #trigger>
      <span class="composer-context-anchor workspace-anchor">
      <button
        ref="trigger"
        type="button"
        class="ws-trigger"
        :class="{ bound: choice }"
        aria-haspopup="dialog"
        :aria-expanded="show"
        :aria-label="'选择工作空间，当前' + (choice?.name || '不使用工作空间')"
        :title="choice?.name || '选择工作空间'"
        :disabled="disabled || opening || binding"
        @keydown.down.prevent="emit('update:show', true)"
      >
        <Folder :size="15" />
        <span>{{ choice?.name || '选择工作空间' }}</span>
        <ChevronDown class="ws-chevron" :size="12" />
      </button>
      </span>
    </template>
    <section
      v-if="show"
      ref="panel"
      class="ws-menu"
      :role="showTrigger ? 'dialog' : undefined"
      :aria-label="showTrigger ? '选择工作空间' : undefined"
      @keydown="keyboard"
    >
      <div class="ws-search">
        <Search :size="15" aria-hidden="true" />
        <input v-model="q" maxlength="200" type="search" :placeholder="archived ? '搜索已归档空间' : '搜索工作空间'" aria-label="搜索工作空间" />
      </div>
      <div class="ws-scroll">
        <p v-if="failure" role="alert">
          {{ failure }}
          <button @click="list()">重试</button>
        </p>
        <p v-else-if="loading && !spaces.length">读取中…</p>
        <p v-else-if="!spaces.length">
          {{ q ? '没有匹配的空间' : '暂无' + (archived ? '已归档' : '可用') + '空间' }}
        </p>
        <button
          v-for="s in spaces"
          :key="s.id"
          type="button"
          class="ws-row"
          :aria-pressed="choice?.id === s.id"
          @click="chooseWorkspace(s)"
        >
          <Folder :size="16" />
          <span>{{ s.name }}</span>
          <Check v-if="choice?.id === s.id" :size="16" />
        </button>
        <button v-if="spaces.length < total && !loading" type="button" class="ws-row" @click="list(true)">
          加载更多
        </button>
      </div>
      <div class="ws-menu-actions">
        <button type="button" class="ws-row" @click="openNew()">
          <Plus :size="16" />
          新建工作空间
        </button>
        <button
          v-if="auth.can('files:write') && auth.can('files:read')"
          type="button"
          class="ws-row"
          :disabled="opening || desktop.checking || desktop.opening"
          @click="openFolder"
        >
          <FolderOpen :size="16" />
          打开本地文件夹
        </button>
      </div>
      <div v-if="choice" class="ws-menu-actions">
        <button type="button" class="ws-row" @click="browseChoice(choice)">
          <FolderOpen :size="16" />
          {{ auth.can('files:read') ? '查看空间文件与产物' : '管理空间' }}
        </button>
        <button type="button" class="ws-row" @click="select(null)">
          <FolderX :size="16" />
          不使用工作空间
        </button>
      </div>
      <button type="button" class="ws-archive" :aria-pressed="archived" :title="archived ? '返回可用空间' : '查看已归档空间'"
        :aria-label="archived ? '返回可用空间' : '查看已归档空间'" @click="archived = !archived">
        <Archive :size="14" />
      </button>
    </section>
  </component>
  <WorkspaceCreateDialog v-if="modal === 'new' || modal === 'connector'" :connector="modal === 'connector'"
    @created="created" @cancel="dismiss" />
  <NModal
    :show="modal === 'switch'"
    preset="card"
    :title="target ? '切换到 ' + target.name : '移出工作空间'"
    class="ws-modal"
    :mask-closable="!busy && !binding"
    @update:show="
      (v) => {
        if (!v) dismiss()
      }
    "
  >
    <p v-if="target && !selectingMove">可以在目标空间新建会话，也可以将当前会话移入。</p>
    <template v-else>
      <p>保留此会话的历史消息，已有文件条目留在原空间。</p>
      <p v-if="moveFilesLoading">读取可收录产物…</p>
      <fieldset v-if="oldFiles.length">
        <legend>同时收录已有产物（可选）</legend>
        <label v-for="f in oldFiles" :key="f.id">
          <NCheckbox
            :checked="marked.includes(f.id)"
            @update:checked="(on) => (marked = on ? [...marked, f.id] : marked.filter((id) => id !== f.id))"
          >
            {{ f.name }}
          </NCheckbox>
        </label>
      </fieldset>
    </template>
    <template #footer>
      <div class="ws-actions">
        <NButton :disabled="busy || binding" @click="dismiss">取消</NButton>
        <template v-if="target && !selectingMove">
          <NButton :disabled="busy" @click="chooseMove">移动当前会话</NButton>
          <NButton type="primary" :loading="busy" @click="newInTarget">在此新建会话</NButton>
        </template>
        <NButton v-else type="primary" :loading="binding" :disabled="moveFilesLoading" @click="bind(target, afterSwitch, marked)">
          {{ target ? '确认移动' : '确认移出' }}
        </NButton>
      </div>
    </template>
  </NModal>
  <WorkspaceFiles
    v-if="browsing"
    :key="browsing.id"
    :space="browsing"
    :initial-tab="fileTab"
    :disabled="disabled"
    @close="browsing = undefined"
    @reference="reference"
    @changed="workspaceChanged"
  />
</template>
<style>
.ws-trigger {
  max-width: 148px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 32px;
  padding: 4px 7px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.ws-trigger.bound,
.ws-trigger:hover,
.ws-trigger[aria-expanded='true'] {
  color: var(--accent);
  background: var(--accent-soft);
}
.ws-trigger span,
.ws-row > span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-trigger svg,
.ws-row svg {
  flex-shrink: 0;
}
.ws-menu {
  position: relative;
  box-sizing: border-box;
  width: min(248px, calc(100vw - 24px));
  max-height: calc(100dvh - 115px);
  overflow: auto;
  padding: 8px;
  border: 1px solid var(--border-soft);
  border-radius: 12px;
  background: var(--surface);
  box-shadow: 0 8px 30px rgb(23 43 67 / 14%);
  color: var(--text-primary);
}
.ws-picker-modal .ws-menu { width: 100%; max-height: 65dvh; padding: 0; border: 0; box-shadow: none; }
.ws-picker-modal .ws-archive { top: 2px; right: 2px; }
.ws-search {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 34px 0 8px;
  border-radius: 7px;
  background: var(--surface-raised);
  color: var(--text-muted);
}
.ws-search:focus-within { box-shadow: inset 0 0 0 1px var(--border-soft); }
.ws-search input {
  width: 100%;
  min-width: 0;
  height: 32px;
  border: 0;
  padding: 0;
  outline: 0;
  background: transparent;
  color: var(--text-primary);
  font: inherit;
  font-size: 13px;
}
.ws-archive {
  position: absolute;
  top: 10px;
  right: 10px;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}
.ws-archive:hover, .ws-archive[aria-pressed='true'] { background: var(--accent-soft); color: var(--accent); }
.ws-trigger[aria-expanded='true'] .ws-chevron { transform: rotate(180deg); }
.ws-row {
  border: 0;
  border-radius: 7px;
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  min-height: 34px;
  padding: 7px 9px;
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.ws-row > span {
  flex: 1;
}
.ws-row:hover,
.ws-row[aria-pressed='true'] {
  background: var(--accent-soft);
  color: var(--accent);
}
.ws-row:focus-visible,
.ws-trigger:focus-visible {
  outline: 2px solid var(--focus-ring);
}
.ws-menu-actions {
  border-top: 1px solid var(--border-soft);
  margin-top: 3px;
  padding-top: 5px;
}
.ws-scroll {
  max-height: min(234px, 27vh);
  overflow: auto;
  padding-block: 4px;
}
.ws-scroll p {
  margin: 8px 9px;
  font-size: 12px;
  color: var(--text-muted);
}
.ws-modal {
  width: min(460px, calc(100vw - 24px));
  max-height: 90dvh;
  overflow: auto;
}
.ws-modal code {
  overflow-wrap: anywhere;
}
.ws-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin: 8px 0;
}
.ws-modal fieldset {
  border: 1px solid var(--border-soft);
  max-height: 30vh;
  overflow: auto;
}
.ws-modal fieldset label {
  display: block;
}
.ws-preview {
  width: min(820px, calc(100vw - 24px));
  max-height: 88dvh;
  overflow: auto;
}
@media (max-width: 640px) {
  .ws-trigger {
    max-width: 82px;
    padding: 4px;
  }
  .ws-trigger {
    min-height: 36px;
  }
}
</style>
