<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ChevronRight, Search } from 'lucide-vue-next'
import { firstSubmissionDrafts } from '../lib/conversationDrafts'
import { useAuth } from '../stores/auth'
import { useSidebarHistory } from '../stores/sidebarHistory'
import { provideHistoryPreview } from '../composables/useHistoryPreview'
import { useConversationActivity } from '../stores/conversationActivity'
import ConversationSearch from './ConversationSearch.vue'
import WorkspaceHistory from './WorkspaceHistory.vue'
import HistoryConversationLink from './HistoryConversationLink.vue'
import HistoryPaging from './HistoryPaging.vue'

const emit = defineEmits<{ navigate: [] }>()
const history = useSidebarHistory(), activity = useConversationActivity()
const route = useRoute(), auth = useAuth()
const preview = provideHistoryPreview()
watch([() => route.fullPath, () => auth.viewEpoch, () => history.tasksExpanded, () => history.spacesExpanded],
  () => preview.close())
const unsentDrafts = computed(() => {
  const current = route.params.id
  const user = auth.user
  return user ? firstSubmissionDrafts(user.org.id, user.membership_id).filter(item => item.id !== current) : []
})
const searchOpen = ref(false)
const tasksId = useId()
</script>
<template>
  <div class="conversation-history" aria-label="历史会话">
    <div class="history-toolbar">
      <button type="button" class="history-search-trigger" @click="searchOpen = true"><Search :size="15" />搜索会话与归档</button>
      <ConversationSearch v-model:show="searchOpen" @navigate="emit('navigate')" />
      <p v-if="activity.summary" class="history-activity-count history-activity-notice" :title="activity.summary" aria-live="polite">全部会话 · {{ activity.unreadCount ? `${activity.unreadCount} 未查看` : `${activity.runningCount} 处理中` }}</p>
      <p v-if="activity.error" class="history-activity-notice" role="status">任务状态暂未同步 <button type="button" @click="activity.refresh">重试</button></p>
      <p v-else-if="activity.storageError" class="history-activity-notice" role="status">已读提示仅在本次浏览中保留</p>
    </div>
    <div class="history-list">
      <section v-if="unsentDrafts.length" aria-label="未发送草稿">
        <div class="history-section-heading"><h3 class="history-drafts-heading">未发送草稿</h3></div>
        <RouterLink v-for="item in unsentDrafts" :key="item.id" :to="'/chat/' + item.id" class="history-item"
          :title="item.label" @click="emit('navigate')">{{ item.label }}</RouterLink>
      </section>
      <section class="history-tasks" aria-label="任务">
        <div class="history-section-heading">
          <h3><button type="button" class="history-section-toggle" :aria-expanded="history.tasksExpanded" :aria-controls="tasksId"
            @click="history.tasksExpanded = !history.tasksExpanded">
            <span>任务<span v-if="history.tasks.ready">（{{ history.tasks.total }}）</span></span>
            <ChevronRight :size="13" aria-hidden="true" />
          </button></h3>
        </div>
        <div :id="tasksId" v-show="history.tasksExpanded">
          <p v-if="!history.tasks.items.length && !history.tasks.error" class="history-empty">
            {{ history.tasks.ready ? '暂无独立任务' : '读取中…' }}
          </p>
          <HistoryConversationLink v-for="item in history.tasks.items" :key="item.id" :item="item" @navigate="emit('navigate')" />
          <HistoryPaging :count="history.tasks.items.length" :total="history.tasks.total" :loading="history.tasks.loading" :error="history.tasks.error"
            @more="history.tasks.more" @collapse="history.tasks.collapse" @retry="history.tasks.retry" />
        </div>
      </section>
      <WorkspaceHistory @navigate="emit('navigate')" />
    </div>
  </div>
</template>
<style>
.conversation-history {
  --history-heading-background: var(--surface);
  --history-heading-height: 30px;
  display: flex; flex: 1; flex-direction: column; min-height: 0;
}
.desktop-sidebar .conversation-history { --history-heading-background: var(--canvas); }
.history-toolbar { flex: none; }
.history-list {
  flex: 1; min-height: 0; padding-bottom: 10px; overflow: hidden auto;
  overscroll-behavior: contain; scrollbar-width: thin; scroll-padding-top: var(--history-heading-height);
}
.history-search-trigger { display: flex; align-items: center; gap: 8px; width: calc(100% - 12px); min-height: 36px; margin: 0 6px 12px; padding: 8px; border: 1px solid var(--border-soft); border-radius: 8px; background: var(--surface); color: var(--text-muted); font-size: 12px; text-align: left; cursor: pointer; }
.history-search-trigger:hover { border-color: var(--border-accent); color: var(--accent); }
.conversation-history .history-section-heading {
  position: sticky; top: 0; z-index: 1; margin: 2px 0; border-radius: 7px;
  background: var(--history-heading-background);
}
.history-section-heading h3 { margin: 0; color: var(--text-muted); font-weight: 600; font-size: 12px; line-height: 20px; }
.history-section-heading h3 span { font-variant-numeric: tabular-nums; }
.history-drafts-heading { padding: 4px 10px; }
.history-section-toggle { display: flex; align-items: center; gap: 4px; width: 100%; min-height: var(--history-heading-height); padding: 4px 10px; border: 0; border-radius: 7px; background: transparent; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.history-section-toggle:hover, .history-section-toggle:focus-visible { background: var(--surface-hover); color: var(--text-primary); }
.history-section-toggle:focus-visible { outline-offset: -2px; }
.history-section-toggle[aria-expanded="true"] svg { transform: rotate(90deg); }
@media (min-width: 761px) and (hover: hover) and (pointer: fine) {
  .history-section-toggle:not(:hover):not(:focus-visible) svg { opacity: 0; }
}
.conversation-history .history-empty { margin: 0; padding: 4px 10px 8px; color: var(--text-muted); font-size: 12px; }
.history-activity-notice { padding: 4px 12px; color: var(--text-muted); font-size: 11px; white-space: normal; line-height: 1.7; }
.history-activity-notice > button { border: 0; background: transparent; color: var(--accent); cursor: pointer; font: inherit; padding: 2px 4px; }
@media (max-width: 760px), (pointer: coarse) {
  .conversation-history { --history-heading-height: 42px; }
}
@media (max-width: 760px) { .conversation-history .history-search-trigger { margin-top: 12px; min-height: 42px; } }
</style>
