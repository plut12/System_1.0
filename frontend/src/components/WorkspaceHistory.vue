<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ChevronRight, Folder, FolderOpen, Plus } from 'lucide-vue-next'
import { useMessage } from 'naive-ui'
import { useAuth } from '../stores/auth'
import { useConversations } from '../stores/conversations'
import { useSidebarHistory } from '../stores/sidebarHistory'
import type { Workspace } from '../api/workspaces'
import WorkspaceFiles from './WorkspaceFiles.vue'
import HistoryConversationLink from './HistoryConversationLink.vue'
import HistoryPaging from './HistoryPaging.vue'

const emit = defineEmits<{ navigate: [] }>()
const history = useSidebarHistory(), chats = useConversations(), auth = useAuth()
const router = useRouter(), toast = useMessage()
const browsing = ref<Workspace>()
const creating = ref(false)
const requests = new Map<string, string>()
const groups = computed(() => history.spaces.items.map(space => ({ space, branch: history.branches.get(space.id) })))
watch(() => [auth.user?.membership_id, auth.viewEpoch], () => {
  requests.clear()
  browsing.value = undefined
})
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
    <div class="history-section-heading"><h3>空间<span v-if="history.spaces.ready">（{{ history.spaces.total }}）</span></h3></div>
    <p v-if="!groups.length && !history.spaces.error" class="history-empty">{{ history.spaces.ready ? '暂无工作空间' : '读取中…' }}</p>
    <div v-for="{ space, branch } in groups" :key="space.id" class="ws-history-folder">
      <div class="ws-history-row">
        <button class="ws-history-name" type="button" :aria-expanded="!!branch" :aria-label="space.name" :title="space.name" @click="history.toggle(space.id)">
          <ChevronRight class="ws-history-chevron" :size="12" aria-hidden="true" />
          <Folder :size="15" /><span>{{ space.name }}</span>
        </button>
        <button type="button" :aria-label="'浏览 ' + space.name + ' 的空间文件与产物'" title="浏览空间文件与产物" @click="browsing = space"><FolderOpen :size="14" /></button>
        <button type="button" :disabled="creating" :aria-label="'在 ' + space.name + ' 新建会话'" title="在此新建会话" @click="create(space.id)"><Plus :size="15" /></button>
      </div>
      <section v-if="branch" class="ws-history-chats" :aria-label="space.name + '的会话'">
        <p v-if="!branch.items.length && !branch.error" class="history-empty">{{ branch.ready ? '暂无已发送的会话' : '读取中…' }}</p>
        <HistoryConversationLink v-for="item in branch.items" :key="item.id" :item="item" @navigate="emit('navigate')" />
        <HistoryPaging :count="branch.items.length" :total="branch.total" :loading="branch.loading" :error="branch.error"
          @more="branch.more" @collapse="branch.collapse" @retry="branch.retry" />
      </section>
    </div>
    <HistoryPaging :count="groups.length" :total="history.spaces.total" :loading="history.spaces.loading" :error="history.spaces.error"
      @more="history.moreSpaces" @collapse="history.collapseSpaces" @retry="history.retrySpaces" />
  </section>
  <WorkspaceFiles v-if="browsing" :key="browsing.id" :space="browsing" disabled @close="browsing = undefined" @changed="browsing = $event" />
</template>
<style scoped>
.ws-history { margin-top: 18px; }
.ws-history-row { display: flex; align-items: center; gap: 1px; min-width: 0; padding: 0 3px; }
.ws-history-row button { display: inline-flex; justify-content: center; align-items: center; flex-shrink: 0; min-width: 26px; min-height: 32px; border: 0; border-radius: 6px; padding: 4px; background: transparent; color: var(--text-muted); font: inherit; font-size: 13px; cursor: pointer; }
.ws-history-row button:hover, .ws-history-row button:focus-visible { background: var(--accent-soft); color: var(--accent); }
.ws-history-row .ws-history-name { flex: 1; justify-content: flex-start; gap: 4px; min-width: 0; color: var(--text-secondary); text-align: left; }
.ws-history-name span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ws-history-name svg { flex-shrink: 0; }
.ws-history-chats { margin: 0 0 5px 17px; padding-left: 4px; border-left: 1px solid var(--border-soft); }
@media (hover: hover) { .ws-history-row:not(:hover):not(:focus-within) button:not(.ws-history-name) { opacity: 0; } }
@media (max-width: 760px) { .ws-history-row button { min-height: 42px; min-width: 34px; } .ws-history-row button:not(.ws-history-name) { opacity: 1 !important; } }
</style>
