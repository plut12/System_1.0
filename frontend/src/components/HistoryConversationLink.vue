<script setup lang="ts">
import { computed, h, inject, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Archive, Ellipsis, ExternalLink, FolderInput, FolderOpen, Pencil } from 'lucide-vue-next'
import { NDropdown, useMessage, type DropdownOption } from 'naive-ui'
import { useConversationActions } from '../composables/useConversationActions'
import { historyPreviewKey } from '../composables/useHistoryPreview'
import { useAuth } from '../stores/auth'
import { useConversationActivity } from '../stores/conversationActivity'
import { useConversations, type Conversation } from '../stores/conversations'
import ConversationActivityIcon from './ConversationActivityIcon.vue'
import HistoryHoverCard from './HistoryHoverCard.vue'

const props = defineProps<{ item: Conversation }>()
const emit = defineEmits<{ navigate: [] }>()
const activity = useConversationActivity(), route = useRoute()
const router = useRouter(), auth = useAuth(), chats = useConversations(), toast = useMessage()
const actions = useConversationActions()
const menuOpen = ref(false)
const preview = inject(historyPreviewKey)!
const anchor = computed(() => preview.anchor.value?.id === props.item.id ? preview.anchor.value : undefined)
function dismissPreview() { preview.close(props.item.id) }
function enter(event: PointerEvent | FocusEvent) {
  if (!menuOpen.value) preview.enter(props.item.id, event)
}
watch(menuOpen, dismissPreview)
onBeforeUnmount(dismissPreview)
watch(() => route.fullPath, () => { menuOpen.value = false })
const indicator = computed(() => activity.indicators[props.item.id])
const busy = computed(() => indicator.value?.kind === 'running' || indicator.value?.kind === 'waiting')
const target = computed(() => `/chat/${props.item.id}`)
const shortDate = computed(() => new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
}).format(new Date(props.item.updated_at)))

const options = computed<DropdownOption[]>(() => [
  { key: 'rename', label: '重命名', icon: () => h(Pencil, { size: 15 }) },
  { key: 'new-tab', label: '在新标签页打开', icon: () => h(ExternalLink, { size: 15 }) },
  { key: 'workspace', label: props.item.project_workspace_id ? '切换工作空间' : '移入工作空间',
    disabled: busy.value, icon: () => h(FolderInput, { size: 15 }) },
  ...(props.item.project_workspace_id && auth.can('files:read') ? [
    { key: 'files', label: '查看空间文件与产物', icon: () => h(FolderOpen, { size: 15 }) },
  ] : []),
  { key: 'archive-divider', type: 'divider' },
  { key: 'archive', label: '归档', disabled: busy.value, icon: () => h(Archive, { size: 15 }) },
])
const menuProps = () => ({ role: 'menu', 'aria-label': `会话操作 ${props.item.title}` })
const optionProps = (option: DropdownOption) => ({ role: 'menuitem', 'aria-disabled': option.disabled ? 'true' as const : undefined })

async function select(key: string) {
  menuOpen.value = false
  const item = props.item
  switch (key) {
    case 'rename': actions.rename(item); break
    case 'archive': actions.archive(item); break
    case 'new-tab': window.open(router.resolve(target.value).href, '_blank', 'noopener,noreferrer'); break
    case 'workspace':
    case 'files':
      try {
        await router.push(target.value)
        if (route.params.id !== item.id) return
        chats.workspaceRequest = { id: item.id, action: key === 'workspace' ? 'select' : 'files' }
        emit('navigate')
      } catch (error) { toast.error((error as Error).message) }
  }
}
</script>
<template>
  <div class="history-conversation-row" :class="{ 'menu-open': menuOpen, 'preview-open': anchor }"
    @pointerenter="enter" @pointerleave="preview.leave(item.id)">
    <RouterLink :to="target" class="history-item dated-history-item"
      :class="{ selected: route.params.id === item.id }"
      :aria-label="indicator ? `${item.title}，${indicator.label}` : item.title"
      :aria-describedby="anchor ? preview.tooltipId : undefined"
      @focus="enter" @blur="dismissPreview" @click="dismissPreview(); emit('navigate')">
      <span class="history-conversation-title">{{ item.title }}</span>
      <ConversationActivityIcon :indicator="indicator" />
      <time :datetime="item.updated_at">{{ shortDate }}</time>
    </RouterLink>
    <NDropdown v-model:show="menuOpen" trigger="click" placement="bottom-end" :options="options" :width="172"
      :menu-props="menuProps" :node-props="optionProps" @select="select">
      <button type="button" class="history-conversation-more" :aria-label="`${item.title} 的更多操作`"
        aria-haspopup="menu" :aria-expanded="menuOpen" title="更多操作" @keydown.down.prevent="menuOpen = true">
        <Ellipsis :size="17" aria-hidden="true" />
      </button>
    </NDropdown>
    <HistoryHoverCard v-if="anchor" :item="item" :x="anchor.x" :y="anchor.y" :tooltip-id="preview.tooltipId"
      @enter="preview.keep" @leave="preview.leave(item.id)" />
  </div>
</template>
<style scoped>
.history-conversation-row { position: relative; }
a.history-item.dated-history-item { display: flex; align-items: center; gap: 5px; min-width: 0; min-height: 34px; margin: 1px 0; padding: 5px 10px; line-height: 1.4; }
.history-conversation-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
a.history-item.dated-history-item time { flex: 0 0 32px; margin: 0; color: var(--text-muted); font-size: 11px; font-variant-numeric: tabular-nums; text-align: right; }
.history-conversation-more { position: absolute; inset: 2px 5px 2px auto; display: grid; place-items: center; width: 36px; padding: 0; border: 0; border-radius: 6px; color: var(--text-muted); background: transparent; cursor: pointer; }
.history-conversation-more:hover, .history-conversation-more[aria-expanded="true"] { background: var(--accent-soft); color: var(--accent); }
.history-conversation-row:is(:hover, :focus-within, .menu-open, .preview-open) > a { background: var(--surface-raised); }
@media (hover: hover) and (pointer: fine) {
  .history-conversation-row:is(:hover, :focus-within, .menu-open) time { visibility: hidden; }
}
@media (min-width: 761px) and (hover: hover) and (pointer: fine) {
  .history-conversation-row:not(:hover):not(:focus-within):not(.menu-open) .history-conversation-more { opacity: 0; pointer-events: none; }
}
@media (max-width: 760px), (hover: none), (pointer: coarse) {
  a.history-item.dated-history-item { min-height: 44px; padding-right: 50px; }
  .history-conversation-more { inset: 0 2px 0 auto; width: 44px; }
}
</style>
