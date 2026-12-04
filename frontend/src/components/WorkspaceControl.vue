<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { NButton, NCheckbox, NInput, NModal, NPopover, useMessage } from 'naive-ui'
import { Check, ChevronDown, Folder, FolderOpen, FolderPlus, FolderX, Upload } from 'lucide-vue-next'
import { useRouter } from 'vue-router'
import { api } from '../api/client'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'
import type { Attachment } from '../api/conversation'
import {
  createSpace,
  listSpaces,
  refreshWorkspaceNavigation,
  type WorkspaceChoice,
  type WorkspaceHost,
  type Workspace,
} from '../api/workspaces'
import WorkspaceFiles from './WorkspaceFiles.vue'
import WorkspaceImport from './WorkspaceImport.vue'

const props = defineProps<{ show: boolean; disabled: boolean }>()
const emit = defineEmits<{ 'update:show': [value: boolean]; reference: [file: Attachment] }>()
const host = inject<WorkspaceHost>('project-workspace'),
  auth = useAuth(),
  chats = useConversations(),
  router = useRouter(),
  toast = useMessage()
const choice = computed(() => host?.selection.value ?? null),
  conversation = computed(() => host?.conversation.value)
const trigger = ref<HTMLButtonElement>(),
  panel = ref<HTMLElement>(),
  q = ref(''),
  spaces = ref<Workspace[]>([]),
  archived = ref(false)
const page = ref(1),
  total = ref(0),
  loading = ref(false),
  failure = ref(''),
  modal = ref<'' | 'new' | 'switch' | 'import'>('')
const browsing = ref<WorkspaceChoice>(),
  target = ref<WorkspaceChoice | null>(null),
  oldFiles = ref<Attachment[]>([]),
  marked = ref<string[]>([])
const name = ref(''),
  request = ref(''),
  busy = ref(false),
  moveFilesLoading = ref(false),
  selectingMove = ref(false)
let loadEpoch = 0,
  artifactEpoch = 0
async function list(more = false) {
  const epoch = ++loadEpoch,
    number = more ? page.value + 1 : 1
  loading.value = true
  failure.value = ''
  if (!more) spaces.value = []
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
watch([() => conversation.value?.id, () => auth.viewEpoch], () => {
  close()
  modal.value = ''
  artifactEpoch++
  browsing.value = undefined
  spaces.value = []
  oldFiles.value = []
  marked.value = []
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
function openImport() {
  close()
  modal.value = 'import'
}
function openNew() {
  close()
  name.value = ''
  request.value = crypto.randomUUID()
  modal.value = 'new'
}
function chooseWorkspace(space: Workspace) {
  request.value = crypto.randomUUID()
  if (space.archived_at) manage(space)
  else select(space)
}
function select(space: WorkspaceChoice | null) {
  close()
  if (!host) return
  if (!conversation.value) {
    host.selectDraft(space)
    dismiss()
    return
  }
  if (choice.value?.id === space?.id) {
    dismiss()
    return
  }
  target.value = space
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
async function move() {
  if (!host || busy.value) return
  busy.value = true
  try {
    await host.rebind(target.value, marked.value)
    refreshWorkspaceNavigation()
    dismiss()
  } catch (e) {
    toast.error((e as Error).message)
  } finally {
    busy.value = false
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
async function create() {
  if (!name.value.trim() || busy.value) return
  busy.value = true
  try {
    const space = await createSpace(name.value.trim(), request.value)
    modal.value = ''
    refreshWorkspaceNavigation()
    select(space)
  } catch (e) {
    toast.error((e as Error).message)
  } finally {
    busy.value = false
  }
}
function manage(space: WorkspaceChoice) {
  close()
  browsing.value = space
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
  <NPopover
    v-if="host"
    :show="show"
    trigger="click"
    placement="top-start"
    raw
    :show-arrow="false"
    :disabled="disabled"
    @update:show="emit('update:show', $event)"
  >
    <template #trigger>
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
        :disabled="disabled"
        @keydown.down.prevent="emit('update:show', true)"
      >
        <Folder :size="15" />
        <span>{{ choice?.name || '工作空间' }}</span>
        <ChevronDown :size="12" />
      </button>
      </span>
    </template>
    <section
      v-if="show"
      ref="panel"
      class="ws-menu"
      role="dialog"
      aria-label="选择工作空间"
      @keydown="keyboard"
    >
      <input v-model="q" type="search" placeholder="搜索工作空间" aria-label="搜索工作空间" />
      <button v-if="choice" type="button" class="ws-row ws-accent" @click="manage(choice)">
        <FolderOpen :size="16" />
        {{ auth.can('files:read') ? '查看空间文件与产物' : '管理空间' }}
      </button>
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
        <button type="button" class="ws-row" @click="openNew">
          <FolderPlus :size="16" />
          新建工作空间
        </button>
        <button
          v-if="auth.can('files:write') && auth.can('files:read')"
          type="button"
          class="ws-row"
          @click="openImport"
        >
          <Upload :size="16" />
          导入本地文件夹
        </button>
        <button type="button" class="ws-row" @click="select(null)">
          <FolderX :size="16" />
          不使用工作空间
        </button>
        <button type="button" class="ws-row ws-minor" @click="archived = !archived">
          {{ archived ? '返回可用空间' : '查看已归档空间' }}
        </button>
      </div>
    </section>
  </NPopover>
  <NModal
    :show="modal === 'new'"
    preset="card"
    title="新建工作空间"
    class="ws-modal"
    :mask-closable="!busy"
    @update:show="
      (v) => {
        if (!v) dismiss()
      }
    "
  >
    <label>
      空间名称
      <NInput
        v-model:value="name"
        maxlength="120"
        placeholder="例如：海上风机基础复核"
        @keydown.enter="create"
      />
    </label>
    <template #footer>
      <div class="ws-actions">
        <NButton @click="dismiss">取消</NButton>
        <NButton type="primary" :loading="busy" :disabled="!name.trim()" @click="create">创建</NButton>
      </div>
    </template>
  </NModal>
  <NModal
    :show="modal === 'switch'"
    preset="card"
    :title="target ? '切换到 ' + target.name : '移出工作空间'"
    class="ws-modal"
    :mask-closable="!busy"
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
        <NButton :disabled="busy" @click="dismiss">取消</NButton>
        <template v-if="target && !selectingMove">
          <NButton :disabled="busy" @click="chooseMove">移动当前会话</NButton>
          <NButton type="primary" :loading="busy" @click="newInTarget">在此新建会话</NButton>
        </template>
        <NButton v-else type="primary" :loading="busy" :disabled="moveFilesLoading" @click="move">
          {{ target ? '确认移动' : '确认移出' }}
        </NButton>
      </div>
    </template>
  </NModal>
  <WorkspaceImport v-if="modal === 'import'" @done="select" @close="modal === 'import' && dismiss()" />
  <WorkspaceFiles
    v-if="browsing"
    :key="browsing.id"
    :space="browsing"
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
  width: min(282px, calc(100vw - 24px));
  max-height: calc(100dvh - 115px);
  overflow: auto;
  padding: 9px;
  border: 1px solid var(--border-soft);
  border-radius: 12px;
  background: var(--surface);
  box-shadow: 0 8px 30px rgb(23 43 67 / 14%);
  color: var(--text-primary);
}
.ws-menu input {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--border-soft);
  border-radius: 7px;
  background: var(--surface);
  color: var(--text-primary);
  font: inherit;
}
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
  padding-top: 5px;
}
.ws-scroll {
  max-height: min(234px, 27vh);
  overflow: auto;
  padding-block: 4px;
}
.ws-scroll p,
.ws-menu .ws-minor {
  font-size: 12px;
  color: var(--text-muted);
}
.ws-accent {
  color: var(--accent);
}
.ws-modal {
  width: min(460px, calc(100vw - 24px));
  max-height: 90dvh;
  overflow: auto;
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
