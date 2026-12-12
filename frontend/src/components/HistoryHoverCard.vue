<script setup lang="ts">
import { computed } from 'vue'
import { CalendarDays, Folder, Globe, Monitor } from 'lucide-vue-next'
import { NPopover } from 'naive-ui'
import type { Conversation } from '../stores/conversations'
import { useWorkspaceDesktop } from '../stores/workspaceDesktop'

const props = defineProps<{ item: Conversation; x: number; y: number; tooltipId: string }>()
const emit = defineEmits<{ enter: []; leave: [] }>()
const desktop = useWorkspaceDesktop()
const category = computed(() => {
  const item = props.item
  if (item.expert_release_id || item.agent_key) return '专家会话'
  if (item.skill_id) return '技能任务'
  if (item.chat_mode === 'plan') return '任务规划'
  if (item.knowledge_base_ids?.length) return '知识库问答'
  return '日常办公'
})
const updated = computed(() => {
  const date = new Date(props.item.updated_at)
  if (!Number.isFinite(date.getTime())) return ''
  return date.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  })
})
</script>

<template>
  <NPopover show trigger="manual" raw placement="right" :x="x" :y="y" :show-arrow="false"
    :animated="false" :width="272" style="box-shadow: none; background: transparent">
    <div :id="tooltipId" class="history-hover-card" role="tooltip"
      @pointerenter="emit('enter')" @pointerleave="emit('leave')">
      <div class="preview-title">{{ item.title }}</div>
      <div class="preview-details">
        <div class="preview-line">
          <component :is="desktop.available ? Monitor : Globe" :size="16" aria-hidden="true" />
          <span><span class="preview-sr">当前访问环境</span>{{ desktop.available ? '本地电脑' : '网页端' }}</span>
          <span class="preview-category">{{ category }}</span>
        </div>
        <div v-if="item.project_workspace_name" class="preview-line">
          <Folder :size="16" aria-hidden="true" />
          <span>所属空间 · {{ item.project_workspace_name }}{{ item.project_workspace_archived ? '（已归档）' : '' }}</span>
        </div>
        <div v-if="updated" class="preview-line">
          <CalendarDays :size="16" aria-hidden="true" />
          <time :datetime="item.updated_at">更新于 {{ updated }}</time>
        </div>
      </div>
    </div>
  </NPopover>
</template>

<style scoped>
.history-hover-card {
  box-sizing: border-box;
  display: grid;
  gap: 8px;
  max-height: calc(100dvh - 24px);
  overflow: auto;
  padding: 12px 16px;
  border: 1px solid var(--border-soft);
  border-radius: 16px;
  background: var(--surface);
  color: var(--text-muted);
  box-shadow: 0 6px 24px rgb(23 43 67 / 12%);
  font: 14px/22px var(--font-ui);
  text-align: left;
  overflow-wrap: anywhere;
}
.preview-title { color: var(--text-primary); font-weight: 600; }
.preview-details { display: grid; gap: 4px; min-width: 0; }
.preview-line { display: flex; align-items: center; gap: 6px; min-width: 0; }
.preview-line svg { flex: none; align-self: flex-start; margin-top: 3px; }
.preview-category { padding: 0 8px; font-size: 12px; line-height: 20px; border-radius: 4px; background: var(--surface-raised); color: var(--text-secondary); }
.preview-line time { font-variant-numeric: tabular-nums; }
.preview-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
</style>
