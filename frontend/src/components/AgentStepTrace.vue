<!-- 将专家运行步骤和技能信息整理为轨迹，供会话消息展示执行过程。 -->
<script setup lang="ts">
import { computed } from 'vue'

export interface TraceEntry {
  phase: string; message: string; attempt?: number; at?: string
  issues?: { path: string; code: string }[]
  normalizations?: string[]
}
const props = defineProps<{ details?: Record<string, unknown> }>()
/** entries: 读取服务端持久阶段记录，缺失历史时使用空列表。 */
const entries = computed(() => (props.details?.history || []) as TraceEntry[])
/** skill: 提取本阶段实际技能名称及版本，不伪造执行来源。 */
const skill = computed(() => props.details?.skill as { display_name: string; version: string } | undefined)
</script>
<template>
  <details v-if="entries.length" class="agent-step-trace">
    <summary>执行记录<span v-if="skill">{{ skill.display_name }} · v{{ skill.version }}</span></summary>
    <div v-for="(entry, i) in entries" :key="i" class="agent-trace-entry" :class="entry.phase">
      <span class="agent-trace-attempt" v-if="entry.attempt">第 {{ entry.attempt }} 次</span>
      <span>{{ entry.message }}</span>
      <code v-for="(issue, j) in entry.issues || []" :key="j">{{ issue.path }}：{{ issue.code }}</code>
      <small v-if="entry.normalizations?.length">已转换兼容格式：{{ entry.normalizations.join('、') }}</small>
    </div>
  </details>
</template>
