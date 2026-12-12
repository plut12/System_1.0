<script setup lang="ts">
import { computed, h, ref, watch } from 'vue'
import { Ellipsis, Folder, FolderOpen, MessageCirclePlus, Pencil, Trash2 } from 'lucide-vue-next'
import { NDropdown, type DropdownOption } from 'naive-ui'
import type { Workspace } from '../api/workspaces'
import { useAuth } from '../stores/auth'
import { useWorkspaceDesktop } from '../stores/workspaceDesktop'
import WorkspaceFolderButton from './WorkspaceFolderButton.vue'

const props = defineProps<{ space: Workspace; expanded: boolean; creating: boolean; menuOpen: boolean }>()
const emit = defineEmits<{
  'update:menuOpen': [show: boolean]
  toggle: []
  create: []
  manage: []
  edit: [action: 'rename' | 'remove']
}>()
const auth = useAuth(), desktop = useWorkspaceDesktop()
const folder = ref<InstanceType<typeof WorkspaceFolderButton>>()
const more = ref<HTMLButtonElement>()
const directory = ref<string>()
let pathEpoch = 0, nextLookup = 0
watch([() => props.space.id, () => auth.user?.membership_id, () => auth.viewEpoch, () => desktop.available], () => {
  pathEpoch++
  directory.value = undefined
  nextLookup = 0
}, { flush: 'sync' })

async function showPath() {
  if (!desktop.available || Date.now() < nextLookup) return
  const request = ++pathEpoch
  nextLookup = Date.now() + 10000
  try {
    const path = await desktop.path(props.space.id)
    if (request === pathEpoch) directory.value = path
  } catch {
    // A path hint is optional. The open action reports any directory errors.
    if (request === pathEpoch) directory.value = undefined
  }
}

const options = computed<DropdownOption[]>(() => [
  { key: 'open', label: '打开文件夹', icon: () => h(Folder, { size: 16 }),
    disabled: !auth.can('files:read') || desktop.checking || desktop.opening },
  { key: 'rename', label: '重命名', icon: () => h(Pencil, { size: 16 }) },
  { key: 'remove', label: '从列表中移除', icon: () => h(Trash2, { size: 16 }) },
])
const menuProps = () => ({ role: 'menu', 'aria-label': '空间操作 ' + props.space.name, class: 'ws-history-menu' })
const nodeProps = (option: DropdownOption) => ({ role: 'menuitem', 'aria-disabled': option.disabled ? 'true' as const : undefined })
function showMenu() {
  more.value?.focus({ preventScroll: true })
  emit('update:menuOpen', true)
}
function select(key: string) {
  emit('update:menuOpen', false)
  if (key === 'open') {
    nextLookup = 0
    void folder.value?.open()
  } else if (key === 'rename' || key === 'remove') {
    emit('edit', key)
  }
}
</script>

<template>
  <div class="ws-history-row" :class="{ 'menu-open': menuOpen }"
    @mouseenter="showPath" @focusin="showPath" @contextmenu.prevent="showMenu" @keydown.shift.f10.prevent="showMenu">
    <button class="ws-history-name" type="button" :aria-expanded="expanded" :aria-label="space.name"
      :title="directory || space.name" @click="emit('toggle')">
      <component :is="expanded ? FolderOpen : Folder" :size="16" aria-hidden="true" />
      <span>{{ space.name }}</span>
    </button>
    <button type="button" :disabled="creating" :aria-label="'在 ' + space.name + ' 新建会话'" title="新建任务"
      @click="emit('create')"><MessageCirclePlus :size="16" aria-hidden="true" /></button>
    <NDropdown :show="menuOpen" trigger="click" placement="bottom-start" :options="options" :width="160"
      :menu-props="menuProps" :node-props="nodeProps" @update:show="emit('update:menuOpen', $event)" @select="select">
      <button ref="more" type="button" :aria-label="space.name + ' 的更多操作'" aria-haspopup="menu"
        :aria-expanded="menuOpen" title="更多操作" @keydown.down.prevent="showMenu">
        <Ellipsis :size="16" aria-hidden="true" />
      </button>
    </NDropdown>
  </div>
  <WorkspaceFolderButton ref="folder" :space="space" sidebar @manage="emit('manage')" />
</template>

<style scoped>
.ws-history-row { display: flex; align-items: center; min-width: 0; padding: 0 5px; border-radius: 10px; }
.ws-history-row:is(:hover, :focus-within, .menu-open) { background: var(--surface-raised); }
.ws-history-row button { display: inline-flex; justify-content: center; align-items: center; flex-shrink: 0; min-width: 26px; min-height: 32px; border: 0; border-radius: 6px; padding: 4px; background: transparent; color: var(--text-muted); font: inherit; font-size: 13px; cursor: pointer; }
.ws-history-row button:is(:hover, :focus-visible), .ws-history-row.menu-open button[aria-haspopup] { color: var(--accent); }
.ws-history-row .ws-history-name { flex: 1; justify-content: flex-start; gap: 8px; min-width: 0; min-height: 34px; padding-left: 6px; color: var(--text-secondary); text-align: left; }
.ws-history-name span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ws-history-name svg { flex-shrink: 0; }
@media (min-width: 761px) and (hover: hover) and (pointer: fine) {
  .ws-history-row:not(:hover, :focus-within, .menu-open) button:not(.ws-history-name) { opacity: 0; }
}
@media (max-width: 760px), (hover: none), (pointer: coarse) {
  .ws-history-row button, .ws-history-row .ws-history-name { min-height: 44px; }
  .ws-history-row button:not(.ws-history-name) { min-width: 40px; }
}
</style>

<style>
.ws-history-menu.n-dropdown-menu.n-dropdown { display: grid; gap: 2px; padding: 8px; border: 0.5px solid var(--border-soft); border-radius: 16px; }
.ws-history-menu.n-dropdown-menu .n-dropdown-option .n-dropdown-option-body { height: 32px; font-size: 14px; line-height: 22px; align-items: center; }
.ws-history-menu.n-dropdown-menu .n-dropdown-option .n-dropdown-option-body::before { inset: 0; border-radius: 8px; }
.ws-history-menu.n-dropdown-menu .n-dropdown-option .n-dropdown-option-body__prefix { width: 32px; }
.ws-history-menu.n-dropdown-menu .n-dropdown-option .n-dropdown-option-body__suffix { min-width: 8px; padding: 0; }
</style>
