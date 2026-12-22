<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArchiveRestore, ChevronRight, FolderPlus, Maximize2, Minimize2 } from 'lucide-vue-next'
import { NButton, NInput, NModal, NTooltip, useMessage } from 'naive-ui'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'
import { useSidebarHistory } from '../stores/sidebarHistory'
import { ApiError } from '../api/client'
import { editSpace, refreshWorkspaceNavigation, type Workspace } from '../api/workspaces'
import WorkspaceFiles from './WorkspaceFiles.vue'
import WorkspaceCreateDialog from './WorkspaceCreateDialog.vue'
import WorkspaceHistoryRow from './WorkspaceHistoryRow.vue'
import HistoryConversationLink from './HistoryConversationLink.vue'
import HistoryPaging from './HistoryPaging.vue'

const emit = defineEmits<{ navigate: [] }>()
const history = useSidebarHistory(), chats = useConversations(), auth = useAuth()
const route = useRoute(), router = useRouter(), toast = useMessage()
const browsing = ref<Workspace>()
const menuId = ref<string>()
const editing = ref<{ space: Workspace; action: 'rename' | 'remove' }>()
const name = ref(''), saving = ref(false)
const editTitle = computed(() => editing.value?.action === 'rename' ? '重命名空间' : '从列表中移除')
const spacesId = useId()
const showCreate = ref(false)
const toggleLabel = computed(() => history.allSpacesExpanded ? '折叠所有工作空间' : '展开所有工作空间')
const creating = ref(false)
const requests = new Map<string, string>()
const groups = computed(() => history.spaces.items.map(space => ({ space, branch: history.branches.get(space.id) })))
watch([() => auth.user?.membership_id, () => auth.viewEpoch], () => {
  requests.clear()
  browsing.value = undefined
  editing.value = undefined
  menuId.value = undefined
  showCreate.value = false
})
watch(() => route.fullPath, () => { showCreate.value = false })
watch([() => route.fullPath, () => history.spacesExpanded], () => { menuId.value = undefined })
function workspaceCreated(space: Workspace) {
  showCreate.value = false
  history.spacesExpanded = true
  window.dispatchEvent(new CustomEvent('sidebar-workspace-created', { detail: space }))
  toast.success(`已创建工作空间“${space.name}”`)
}
function setMenu(id: string, show: boolean) {
  if (show) menuId.value = id
  else if (menuId.value === id) menuId.value = undefined
}
function edit(space: Workspace, action: 'rename' | 'remove') {
  editing.value = { space, action }
  name.value = space.name
}
async function save() {
  const current = editing.value
  if (!current || saving.value) return
  const rename = current.action === 'rename'
  if (rename && !name.value.trim()) return
  saving.value = true
  try {
    const updated = await editSpace(current.space, rename ? { name: name.value.trim() } : { archived: true })
    if (editing.value !== current) return
    editing.value = undefined
    refreshWorkspaceNavigation(updated)
  } catch (error) {
    if (editing.value !== current) return
    if (error instanceof ApiError && error.code === 'WORKSPACE_REVISION_CHANGED') {
      editing.value = undefined
      refreshWorkspaceNavigation()
    }
    toast.error((error as Error).message)
  } finally {
    saving.value = false
  }
}
async function create(id: string) {
  if (creating.value) return
  const request = requests.get(id) || crypto.randomUUID()
  requests.set(id, request)
  creating.value = true
  try {
    const chat = await chats.create(undefined, undefined, 'ask', [], id, request)
    if (requests.get(id) !== request) return
    requests.delete(id)
    await router.push('/chat/' + chat.id)
    emit('navigate')
  } catch (e) {
    if (requests.get(id) === request) toast.error((e as Error).message)
  } finally {
    creating.value = false
  }
}
</script>
<template>
  <section class="ws-history" aria-label="空间">
    <div class="history-section-heading ws-heading">
      <h3><button type="button" class="history-section-toggle" :aria-expanded="history.spacesExpanded" :aria-controls="spacesId"
        @click="history.spacesExpanded = !history.spacesExpanded">
        <span>空间<span v-if="history.spaces.ready">（{{ history.spaces.total }}）</span></span>
        <ChevronRight :size="13" aria-hidden="true" />
      </button></h3>
      <NTooltip placement="top" :delay="250">
        <template #trigger>
          <button type="button" class="ws-heading-action" :aria-label="toggleLabel" :aria-controls="spacesId"
            :disabled="!history.spaces.total || history.spaces.loading || history.expandingAll" :aria-busy="history.expandingAll"
            @click="history.toggleAllSpaces()">
            <component :is="history.allSpacesExpanded ? Minimize2 : Maximize2" :size="14" aria-hidden="true" />
          </button>
        </template>
        {{ toggleLabel }}
      </NTooltip>
      <NTooltip placement="top" :delay="250" :disabled="showCreate">
        <template #trigger>
          <button type="button" class="ws-heading-action" aria-label="新建工作空间" aria-haspopup="dialog"
            @click="showCreate = true">
            <FolderPlus :size="16" aria-hidden="true" />
          </button>
        </template>
        新建工作空间
      </NTooltip>
    </div>
    <div :id="spacesId" v-show="history.spacesExpanded">
      <p v-if="!groups.length && !history.spaces.error" class="history-empty">{{ history.spaces.ready ? '暂无工作空间' : '读取中…' }}</p>
      <div v-for="{ space, branch } in groups" :key="space.id" class="ws-history-folder">
        <WorkspaceHistoryRow :space="space" :expanded="!!branch" :creating="creating" :menu-open="menuId === space.id"
          @update:menu-open="setMenu(space.id, $event)" @toggle="history.toggle(space.id)" @create="create(space.id)"
          @manage="browsing = space" @edit="edit(space, $event)" />
        <section v-if="branch" class="ws-history-chats" :aria-label="space.name + '的会话'">
          <p v-if="!branch.items.length && !branch.error" class="history-empty">{{ branch.ready ? '暂无已发送的会话' : '读取中…' }}</p>
          <HistoryConversationLink v-for="item in branch.items" :key="item.id" :item="item" @navigate="emit('navigate')" />
          <HistoryPaging :count="branch.items.length" :total="branch.total" :loading="branch.loading" :error="branch.error"
            @more="branch.more" @collapse="branch.collapse" @retry="branch.retry" />
        </section>
      </div>
      <HistoryPaging :count="groups.length" :total="history.spaces.total" :loading="history.spaces.loading" :error="history.spaces.error"
        @more="history.moreSpaces" @collapse="history.collapseSpaces" @retry="history.retrySpaces" />
    </div>
  </section>
  <WorkspaceCreateDialog v-if="showCreate" @cancel="showCreate = false" @created="workspaceCreated" />
  <WorkspaceFiles v-if="browsing" :key="browsing.id" :space="browsing" disabled @close="browsing = undefined" @changed="browsing = $event" />
  <NModal :show="!!editing" preset="card" :title="editTitle" :aria-label="editTitle" class="ws-modal"
    :mask-closable="!saving" :close-on-esc="!saving" :closable="!saving"
    @update:show="show => { if (!show) editing = undefined }">
    <template v-if="editing?.action === 'rename'">
      <NInput v-model:value="name" autofocus maxlength="255" :input-props="{ 'aria-label': '空间名称' }"
        :disabled="saving" @keydown.enter="!$event.isComposing && save()" />
      <p class="ws-edit-hint">仅修改空间显示名称，原文件夹路径保持不变。</p>
    </template>
    <div v-else-if="editing" class="ws-remove">
      <p>移除后，“<strong>{{ editing.space.name }}</strong>”<span>将归档为只读空间。</span></p>
      <p>已发送的会话会出现在任务列表中，<span>本地文件会保留。</span></p>
      <div class="ws-edit-hint ws-restore-hint">
        <ArchiveRestore :size="16" aria-hidden="true" />
        可在“选择工作空间”的已归档列表中恢复。
      </div>
    </div>
    <template #footer>
      <div class="ws-modal-actions">
        <NButton :disabled="saving" @click="editing = undefined">取消</NButton>
        <NButton type="primary" :loading="saving" :disabled="editing?.action === 'rename' && !name.trim()" @click="save">
          {{ editing?.action === 'rename' ? '保存' : '移除' }}
        </NButton>
      </div>
    </template>
  </NModal>
</template>
<style scoped>
.ws-history { margin-top: 18px; }
.ws-heading { display: flex; align-items: center; gap: 4px; padding-right: 9px; border-radius: 7px; }
.ws-heading h3 { flex: 1; min-width: 0; }
.ws-heading:is(:hover, :focus-within) { background: var(--surface-hover); }
.ws-heading:is(:hover, :focus-within) .history-section-toggle { background: transparent; color: var(--text-primary); }
.ws-heading:is(:hover, :focus-within) .history-section-toggle svg { opacity: 1; }
.ws-heading-action {
  display: inline-flex; align-items: center; justify-content: center;
  width: 24px; height: 24px; flex: none; padding: 0; border: 0; border-radius: 5px;
  color: var(--text-muted); background: transparent; cursor: pointer;
  transition: color .15s, opacity .15s;
}
.ws-heading-action:enabled:is(:hover, :focus-visible) { color: var(--text-primary); background: var(--surface); }
.ws-heading-action:disabled { opacity: .45; cursor: default; }
@media (min-width: 761px) and (hover: hover) and (pointer: fine) {
  .ws-heading:not(:hover, :focus-within) .ws-heading-action { visibility: hidden; opacity: 0; }
}
@media (max-width: 760px), (hover: none), (pointer: coarse) {
  .ws-heading { padding-right: 0; }
  .ws-heading-action { width: 42px; height: 42px; }
}
.ws-history-chats { margin: 0 0 5px 17px; padding-left: 4px; border-left: 1px solid var(--border-soft); }
.ws-remove { line-height: 1.7; overflow-wrap: anywhere; }
.ws-remove p { margin: 0; }
.ws-remove p + p { margin-top: 6px; }
.ws-remove span { display: inline-block; }
.ws-remove strong { color: var(--text-primary); font-weight: 600; }
.ws-edit-hint { margin: 12px 0 0; color: var(--text-muted); font-size: 13px; }
.ws-restore-hint {
  display: flex; align-items: flex-start; gap: 8px; padding: 10px 12px;
  border-radius: 8px; background: var(--surface-sunken);
}
.ws-restore-hint svg { flex: none; margin-top: 3px; }
</style>
