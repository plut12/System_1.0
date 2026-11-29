<!-- 将规划任务的事件按执行记录和决策过程展示，便于回看每一步的依据。 -->
<script setup lang="ts">
import { computed } from 'vue'
import type { TaskRun } from '../api/tasks'
import { taskEventTrace } from '../lib/task-events'

const props = defineProps<{ run: TaskRun }>()
// 从运行记录提取可显示的事件轨迹。
const entries = computed(() => taskEventTrace(props.run))
// 将普通事件与决策记录分开展示。
const events = computed(() => entries.value.filter(event => !event.deciding))
// 提取决策记录以供展开查看。
const decisions = computed(() => entries.value.filter(event => event.deciding))
</script>

<template>
  <details v-if="entries.length" class="task-trace">
    <summary>状态事件 <span>{{ entries.length }} 条</span></summary>
    <ol class="task-events" aria-label="任务状态事件">
      <li v-for="event in events" :key="event.sequence" class="task-event" :data-sequence="event.sequence">
        <small class="task-event-sequence">{{ event.sequence }}</small>
        <div class="task-event-content"><span class="task-event-label" :class="`event-${event.tone}`">{{ event.label }}</span><span v-if="event.waiting" class="task-event-label event-warning">等待许可</span><span class="task-event-message">{{ event.message }}</span></div>
      </li>
    </ol>
    <details v-if="decisions.length" class="task-decision-trace">
      <summary>协调决策 <span>{{ decisions.length }} 次，展开查看</span></summary>
      <ol class="task-events" aria-label="协调决策记录">
        <li v-for="event in decisions" :key="event.sequence" class="task-event" :data-sequence="event.sequence"><small class="task-event-sequence">{{ event.sequence }}</small><span class="task-event-message">{{ event.message }}</span></li>
      </ol>
    </details>
  </details>
</template>

<style scoped>
.task-trace{margin:14px 0;font-size:12px;min-width:0}.task-trace summary{cursor:pointer;color:var(--text-secondary);padding:8px 0;width:fit-content;line-height:1.7}.task-trace summary>span{margin-left:8px;font-size:11px;color:var(--text-muted)}.task-trace summary:focus-visible{outline:2px solid var(--focus-ring);outline-offset:3px;border-radius:3px}
.task-events{list-style:none;padding:0;margin:4px 0}.task-event{display:flex;align-items:baseline;gap:10px;padding:7px 0;line-height:1.85;min-width:0}.task-event-sequence{flex-shrink:0;min-width:22px;color:var(--text-muted);font-size:10px;font-variant-numeric:tabular-nums}.task-event-content{flex:1;min-width:0;overflow-wrap:anywhere}.task-event-message{white-space:pre-wrap;overflow-wrap:anywhere;color:var(--text-secondary);min-width:0}
.task-event-label{display:inline-block;vertical-align:baseline;margin-right:7px;margin-bottom:2px;padding:0 5px;border:1px solid var(--border-soft);border-radius:4px;font-size:10px;line-height:1.7;color:var(--text-muted);background:var(--surface)}.event-info{color:var(--accent);background:var(--accent-soft);border-color:var(--border-accent)}.event-success{color:var(--success);background:var(--success-soft);border-color:var(--success-border)}.event-warning{color:var(--warning);background:var(--warning-soft);border-color:var(--warning-border)}.event-danger{color:var(--danger);background:var(--danger-soft);border-color:var(--danger-border)}
.task-decision-trace{margin-top:10px;padding-top:5px;border-top:1px solid var(--border-soft)}.task-decision-trace summary{font-size:11px;color:var(--text-muted)}.task-decision-trace .task-event-message{font-size:11px;color:var(--text-muted)}
@media(max-width:520px){.task-event{gap:7px}.task-event-sequence{min-width:18px}.task-trace summary>span{margin-left:5px}}
</style>
