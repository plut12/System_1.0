<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { formatTime } from '../api/client'
import { useConversationActivity } from '../stores/conversationActivity'
import type { Conversation } from '../stores/conversations'
import ConversationActivityIcon from './ConversationActivityIcon.vue'

const props = defineProps<{ item: Conversation }>()
const emit = defineEmits<{ navigate: [] }>()
const activity = useConversationActivity(), route = useRoute()
const indicator = computed(() => activity.indicators[props.item.id])
const updated = computed(() => formatTime(props.item.updated_at))
const shortDate = computed(() => new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
}).format(new Date(props.item.updated_at)))
</script>
<template>
  <RouterLink :to="`/chat/${item.id}`" class="history-item dated-history-item"
    :class="{ selected: route.params.id === item.id }"
    :aria-label="indicator ? `${item.title}，${indicator.label}` : item.title"
    :title="`${item.title}\n更新于 ${updated}${indicator ? '\n' + indicator.label : ''}`" @click="emit('navigate')">
    <span class="history-conversation-title">{{ item.title }}</span>
    <ConversationActivityIcon :indicator="indicator" />
    <time :datetime="item.updated_at">{{ shortDate }}</time>
  </RouterLink>
</template>
<style scoped>
a.history-item.dated-history-item { display: flex; align-items: center; gap: 5px; min-width: 0; min-height: 34px; margin: 1px 0; padding: 5px 10px; line-height: 1.4; }
.history-conversation-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
a.history-item.dated-history-item time { flex-shrink: 0; margin: 0; color: var(--text-muted); font-size: 11px; font-variant-numeric: tabular-nums; }
@media (max-width: 760px) { a.history-item.dated-history-item { min-height: 42px; } }
</style>
