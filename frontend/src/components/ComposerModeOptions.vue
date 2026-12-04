<script setup lang="ts">
import { Check, ListChecks, MessageCircle } from 'lucide-vue-next'
import type { ChatMode } from '../api/conversation'

withDefaults(defineProps<{ mode?: ChatMode }>(), { mode: 'ask' })
const emit = defineEmits<{ select: [mode: ChatMode] }>()
const modes = [
  { key: 'ask' as const, name: '仅问答', english: 'Ask', icon: MessageCircle, description: '回答问题、分析材料、讨论思路。' },
  { key: 'plan' as const, name: '规划', english: 'Plan', icon: ListChecks, description: '澄清要求，确认清单后调用工具和子 Agent 执行。' },
]
</script>

<template>
  <p class="composer-mode-current">当前：{{ mode === 'plan' ? '规划' : '仅问答' }}</p>
  <div class="composer-mode-options" role="group" aria-label="对话模式">
    <button v-for="item in modes" :key="item.key" type="button" class="composer-mode-option"
      :class="{ selected: mode === item.key }" :aria-label="`${item.name} ${item.english}`"
      :aria-pressed="mode === item.key" @click="emit('select', item.key)">
      <component :is="item.icon" :size="18" />
      <span><strong>{{ item.name }}<small>{{ item.english }}</small></strong><span>{{ item.description }}</span></span>
      <Check v-if="mode === item.key" :size="16" />
    </button>
  </div>
  <p class="composer-add-note">先确认任务清单，再按需执行；联网和生成文件会单独确认。</p>
</template>
