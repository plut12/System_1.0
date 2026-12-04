<script setup lang="ts">
import { ref } from 'vue'
import { Search } from 'lucide-vue-next'
import { useSidebarHistory } from '../stores/sidebarHistory'
import { useConversationActivity } from '../stores/conversationActivity'
import ConversationSearch from './ConversationSearch.vue'
import WorkspaceHistory from './WorkspaceHistory.vue'
import HistoryConversationLink from './HistoryConversationLink.vue'
import HistoryPaging from './HistoryPaging.vue'

const emit = defineEmits<{ navigate: [] }>()
const history = useSidebarHistory(), activity = useConversationActivity()
const searchOpen = ref(false)
</script>
<template>
  <div class="conversation-history" aria-label="历史会话">
    <button type="button" class="history-search-trigger" @click="searchOpen = true"><Search :size="15" />搜索会话与归档</button>
    <ConversationSearch v-model:show="searchOpen" @navigate="emit('navigate')" />
    <p v-if="activity.summary" class="history-activity-count history-activity-notice" :title="activity.summary" aria-live="polite">全部会话 · {{ activity.unreadCount ? `${activity.unreadCount} 未查看` : `${activity.runningCount} 处理中` }}</p>
    <p v-if="activity.error" class="history-activity-notice" role="status">任务状态暂未同步 <button type="button" @click="activity.refresh">重试</button></p>
    <p v-else-if="activity.storageError" class="history-activity-notice" role="status">已读提示仅在本次浏览中保留</p>
    <section class="history-tasks" aria-label="任务">
      <div class="history-section-heading">
        <h3>任务<span v-if="history.tasks.ready">（{{ history.tasks.total }}）</span></h3>
      </div>
      <p v-if="!history.tasks.items.length && !history.tasks.error" class="history-empty">
        {{ history.tasks.ready ? '暂无独立任务' : '读取中…' }}
      </p>
      <HistoryConversationLink v-for="item in history.tasks.items" :key="item.id" :item="item" @navigate="emit('navigate')" />
      <HistoryPaging :count="history.tasks.items.length" :total="history.tasks.total" :loading="history.tasks.loading" :error="history.tasks.error"
        @more="history.tasks.more" @collapse="history.tasks.collapse" @retry="history.tasks.retry" />
    </section>
    <WorkspaceHistory @navigate="emit('navigate')" />
  </div>
</template>
<style>
.history-search-trigger { display: flex; align-items: center; gap: 8px; width: calc(100% - 12px); min-height: 36px; margin: 0 6px 12px; padding: 8px; border: 1px solid var(--border-soft); border-radius: 8px; background: var(--surface); color: var(--text-muted); font-size: 12px; text-align: left; cursor: pointer; }
.history-search-trigger:hover { border-color: var(--border-accent); color: var(--accent); }
.conversation-history .history-section-heading { display: flex; justify-content: space-between; align-items: center; gap: 6px; padding: 3px 10px 6px; }
.history-section-heading h3 { margin: 0; color: var(--text-muted); font-weight: 600; font-size: 12px; line-height: 20px; }
.history-section-heading h3 span { font-variant-numeric: tabular-nums; }
.conversation-history .history-empty { margin: 0; padding: 4px 10px 8px; color: var(--text-muted); font-size: 12px; }
.history-activity-notice { padding: 4px 12px; color: var(--text-muted); font-size: 11px; white-space: normal; line-height: 1.7; }
.history-activity-notice > button { border: 0; background: transparent; color: var(--accent); cursor: pointer; font: inherit; padding: 2px 4px; }
@media (max-width: 760px) { .conversation-history .history-search-trigger { margin-top: 12px; min-height: 42px; } }
</style>
