<!-- 将会话的运行、等待、完成、失败或停止状态映射为带文字说明的侧栏图标。 -->
<script setup lang="ts">
import { CircleAlert, CircleCheck, CircleHelp, LoaderCircle, Square } from 'lucide-vue-next'
import type { ActivityIndicator } from '../lib/conversationActivity'
defineProps<{ indicator: ActivityIndicator | null | undefined }>()
</script>
<template>
  <span v-if="indicator" class="conversation-activity-icon" :class="`activity-${indicator.kind}`" role="img" :aria-label="indicator.label" :title="indicator.label">
    <LoaderCircle v-if="indicator.kind === 'running'" :size="15" />
    <CircleHelp v-else-if="indicator.kind === 'waiting'" :size="15" />
    <CircleCheck v-else-if="indicator.kind === 'completed'" :size="15" />
    <CircleAlert v-else-if="indicator.kind === 'failed'" :size="15" />
    <Square v-else :size="13" />
  </span>
</template>
<style>
.conversation-activity-icon{display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;width:20px;height:20px;border-radius:50%;color:var(--text-muted)}
.conversation-activity-icon.activity-running{color:var(--accent)}.conversation-activity-icon.activity-running>svg{animation:conversation-activity-spin 1.2s linear infinite}
.conversation-activity-icon.activity-completed{color:#16845d;background:#e8f6ee}.conversation-activity-icon.activity-waiting{color:#996313;background:#fff4da}.conversation-activity-icon.activity-failed{color:#c03e43;background:#fcecef}
@keyframes conversation-activity-spin{to{transform:rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.conversation-activity-icon.activity-running>svg{animation:none}}
</style>
